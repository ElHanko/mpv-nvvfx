/*
 * TrueHDR effect setup and RGB10A2 layout based on zhangmq/vsr-player,
 * commit 7b41763e4ec9aa08294e9d355a4c40c7174889fd, vf_truehdr.c.
 * SPDX-License-Identifier: GPL-2.0-only
 */

#include <libavutil/pixfmt.h>

#include "common/msg.h"
#include "filters/filter_internal.h"
#include "filters/user_filters.h"
#include "options/m_option.h"
#include "video/fmt-conversion.h"
#include "vsr_internal.h"
#include "yuv_to_rgba.h"

struct truehdr_opts {
    int luminance;
    int middle_gray;
    int contrast;
    int saturation;
};

struct priv {
    struct truehdr_opts *opts;
    struct vsr_runtime runtime;
    CudaFunctions *cu;
    AVBufferRef *input_frames;
    CUcontext ctx;
    CUstream stream;
    CUevent ready;
    struct yuv_to_rgba converter;
    void *effect;
    NvCVImage input, output;
    struct mp_image_params params;
    bool unavailable;
};

static bool cuda_ok(struct mp_filter *f, CudaFunctions *cu,
                    CUresult result, const char *operation)
{
    if (result == CUDA_SUCCESS)
        return true;
    const char *message = NULL;
    cu->cuGetErrorString(result, &message);
    MP_WARN(f, "TrueHDR: %s failed (%d): %s\n", operation, result,
            message ? message : "unknown CUDA error");
    return false;
}

#define CUDA_OK(call) cuda_ok(f, p->cu, p->cu->call, #call)

static bool vfx_ok(struct mp_filter *f, int result, const char *operation)
{
    if (!result)
        return true;
    MP_WARN(f, "TrueHDR: %s failed (NvVFX status %d).\n", operation, result);
    return false;
}

#define VFX_OK(call) vfx_ok(f, p->runtime.call, #call)

static void release_pipeline(struct mp_filter *f)
{
    struct priv *p = f->priv;
    if (p->ctx) {
        CUcontext previous;
        // Keep the device and all handles intact so destroy can retry a failed push.
        if (!CUDA_OK(cuCtxPushCurrent(p->ctx)))
            return;
        if (p->stream)
            CUDA_OK(cuStreamSynchronize(p->stream));
        if (p->effect)
            p->runtime.destroy(p->effect);
        if (p->input.pixels)
            p->runtime.dealloc(&p->input);
        if (p->output.pixels)
            p->runtime.dealloc(&p->output);
        yuv_to_rgba_destroy(&p->converter, p->cu);
        if (p->ready)
            CUDA_OK(cuEventDestroy(p->ready));
        if (p->stream)
            CUDA_OK(cuStreamDestroy(p->stream));
        CUDA_OK(cuCtxPopCurrent(&previous));
    }
    p->effect = NULL;
    p->input = (NvCVImage){0};
    p->output = (NvCVImage){0};
    p->stream = NULL;
    p->ready = NULL;
    p->ctx = NULL;
    av_buffer_unref(&p->input_frames);
}

static bool configure(struct mp_filter *f, struct mp_image *input,
                      enum yuv_matrix matrix)
{
    struct priv *p = f->priv;
    struct truehdr_opts *o = p->opts;
    int w = input->w, h = input->h;
    bool rgba = input->params.hw_subfmt == IMGFMT_RGBA;
    int depth = input->params.hw_subfmt == IMGFMT_P010 ? 16 : 8;
    enum yuv_range range = input->params.repr.levels == PL_COLOR_LEVELS_FULL
                         ? YUV_RANGE_FULL : YUV_RANGE_LIMITED;

    // The effect uses the legacy default stream internally in SDK 1.3.
    if (!CUDA_OK(cuStreamCreate(&p->stream, CU_STREAM_DEFAULT)) ||
        !CUDA_OK(cuEventCreate(&p->ready, CU_EVENT_DISABLE_TIMING)) ||
        (!rgba && !yuv_to_rgba_init(&p->converter, p->cu, f->log,
                                   p->runtime.dir, depth, matrix, range)))
        return false;

    // Packed CUDA images: RGBA/U8 input, RGB10A2/P32 output.
    if (!VFX_OK(create("TrueHDR", &p->effect)) || !p->effect ||
        !VFX_OK(alloc(&p->input, w, h, 6, 1, 0, 1, 32)) ||
        !VFX_OK(alloc(&p->output, w, h, 13, 11, 0, 1, 32)) ||
        !VFX_OK(set_u32(p->effect, "Luminance", o->luminance)) ||
        !VFX_OK(set_u32(p->effect, "MiddleGray", o->middle_gray)) ||
        !VFX_OK(set_u32(p->effect, "Contrast", o->contrast)) ||
        !VFX_OK(set_u32(p->effect, "Saturation", o->saturation)) ||
        !VFX_OK(set_image(p->effect, "SrcImage0", &p->input)) ||
        !VFX_OK(set_image(p->effect, "DstImage0", &p->output)) ||
        !VFX_OK(set_stream(p->effect, "CudaStream", p->stream)) ||
        !VFX_OK(load(p->effect)))
        return false;

    p->params = input->params;
    MP_INFO(f, "TrueHDR: %dx%d SDR -> HDR10 (BT.2020/PQ, peak %d nits).\n",
            w, h, o->luminance);
    return true;
}

static bool upload_input(struct mp_filter *f, struct mp_image *input)
{
    struct priv *p = f->priv;
    if (input->params.hw_subfmt != IMGFMT_RGBA) {
        return yuv_to_rgba_convert(&p->converter, p->cu, f->log, input,
                                   p->input.pixels, p->input.pitch, p->stream);
    }

    CUDA_MEMCPY2D copy = {
        .srcMemoryType = CU_MEMORYTYPE_DEVICE,
        .srcDevice = (CUdeviceptr)input->planes[0],
        .srcPitch = input->stride[0],
        .dstMemoryType = CU_MEMORYTYPE_DEVICE,
        .dstDevice = (CUdeviceptr)p->input.pixels,
        .dstPitch = p->input.pitch,
        .WidthInBytes = (size_t)input->w * 4,
        .Height = input->h,
    };
    return CUDA_OK(cuMemcpy2DAsync(&copy, p->stream));
}

static struct mp_image *convert(struct mp_filter *f, struct mp_image *input,
                                AVCUDADeviceContext *device, enum yuv_matrix matrix)
{
    struct priv *p = f->priv;
    CUcontext previous;
    if (!CUDA_OK(cuCtxPushCurrent(p->ctx)))
        return NULL;

    struct mp_image *output = NULL;
    if ((!p->effect && !configure(f, input, matrix)) ||
        !CUDA_OK(cuEventRecord(p->ready, device->stream)) ||
        !CUDA_OK(cuStreamWaitEvent(p->stream, p->ready, 0)) ||
        !upload_input(f, input) ||
        !VFX_OK(run(p->effect, 0)) ||
        !CUDA_OK(cuStreamSynchronize(p->stream)))
        goto done;

    // Use a real packed RGB format for gpu-next's software-frame upload path.
    // The current CUDA/Vulkan mapper expects byte-aligned channels per plane.
    output = mp_image_alloc(pixfmt2imgfmt(AV_PIX_FMT_X2BGR10LE), input->w, input->h);
    if (!output)
        goto done;

    CUDA_MEMCPY2D copy = {
        .srcMemoryType = CU_MEMORYTYPE_DEVICE,
        .srcDevice = (CUdeviceptr)p->output.pixels,
        .srcPitch = p->output.pitch,
        .dstMemoryType = CU_MEMORYTYPE_HOST,
        .dstHost = output->planes[0],
        .dstPitch = output->stride[0],
        .WidthInBytes = (size_t)input->w * 4,
        .Height = input->h,
    };
    // This synchronous readback also supports ordinary pageable mp_image memory.
    if (!CUDA_OK(cuMemcpy2D(&copy))) {
        talloc_free(output);
        output = NULL;
        goto done;
    }

    mp_image_copy_attributes(output, input);
    av_buffer_unref(&output->icc_profile);
    output->params.repr = (struct pl_color_repr){
        .sys = PL_COLOR_SYSTEM_RGB,
        .levels = PL_COLOR_LEVELS_FULL,
    };
    output->params.color = pl_color_space_hdr10;
    output->params.color.hdr.max_luma = p->opts->luminance;
    output->params.primaries_orig = output->params.color.primaries;
    output->params.transfer_orig = output->params.color.transfer;
    output->params.sys_orig = PL_COLOR_SYSTEM_RGB;
    output->params.light = MP_CSP_LIGHT_DISPLAY;
    output->params.chroma_location = PL_CHROMA_UNKNOWN;

done:
    // Even a partially submitted frame must finish before its input is released.
    if (!output && p->stream)
        CUDA_OK(cuStreamSynchronize(p->stream));
    if (!CUDA_OK(cuCtxPopCurrent(&previous))) {
        talloc_free(output);
        output = NULL;
    }
    return output;
}

static void process(struct mp_filter *f)
{
    struct priv *p = f->priv;
    if (!mp_pin_can_transfer_data(f->ppins[1], f->ppins[0]))
        return;
    struct mp_frame frame = mp_pin_out_read(f->ppins[0]);
    if (frame.type != MP_FRAME_VIDEO || p->unavailable)
        goto passthrough;

    struct mp_image *input = frame.data;
    // TrueHDR expects full-range Rec.709 SDR RGB. Conventional video SDR
    // transfers are close to the gamma 2.2 assumed by the model.
    enum pl_color_transfer transfer = input->params.color.transfer;
    if (input->params.color.primaries != PL_COLOR_PRIM_BT_709 ||
        (transfer != PL_COLOR_TRC_BT_1886 && transfer != PL_COLOR_TRC_SRGB &&
         transfer != PL_COLOR_TRC_GAMMA22) ||
        input->params.repr.sys == PL_COLOR_SYSTEM_DOLBYVISION)
        goto passthrough;

    AVCUDADeviceContext *device = vsr_cuda_device(input);
    int format = input->params.hw_subfmt;
    enum yuv_matrix matrix = YUV_MATRIX_BT709;
    if (!device || !device->cuda_ctx || input->w <= 0 || input->h <= 0 ||
        (format != IMGFMT_RGBA && format != IMGFMT_NV12 && format != IMGFMT_P010))
        goto passthrough;
    if (format != IMGFMT_RGBA) {
        enum pl_color_system system = input->params.repr.sys;
        if (system == PL_COLOR_SYSTEM_UNKNOWN)
            system = mp_csp_guess_colorspace(input->w, input->h);
        if (system == PL_COLOR_SYSTEM_BT_601)
            matrix = YUV_MATRIX_BT601;
        else if (system != PL_COLOR_SYSTEM_BT_709)
            goto passthrough;
    } else if (input->params.repr.levels != PL_COLOR_LEVELS_FULL) {
        goto passthrough;
    }

    if (!p->cu && (cuda_load_functions(&p->cu, NULL) < 0 ||
                   !truehdr_runtime_load(&p->runtime, f->log)))
        goto fail;
    if (p->ctx && (p->ctx != device->cuda_ctx ||
        p->params.w != input->w || p->params.h != input->h ||
        p->params.hw_subfmt != format ||
        p->params.repr.sys != input->params.repr.sys ||
        p->params.repr.levels != input->params.repr.levels)) {
        release_pipeline(f);
        if (p->ctx)
            goto fail;
    }
    if (!p->ctx) {
        p->input_frames = av_buffer_ref(input->hwctx);
        if (!p->input_frames)
            goto fail;
        p->ctx = device->cuda_ctx;
    }

    struct mp_image *output = convert(f, input, device, matrix);
    if (!output)
        goto fail;
    mp_frame_unref(&frame);
    mp_pin_in_write(f->ppins[1], MAKE_FRAME(MP_FRAME_VIDEO, output));
    return;

fail:
    p->unavailable = true;
    release_pipeline(f);
    MP_WARN(f, "TrueHDR: disabled after setup or processing failure; passing source through.\n");
passthrough:
    mp_pin_in_write(f->ppins[1], frame);
}

static void destroy(struct mp_filter *f)
{
    struct priv *p = f->priv;
    release_pipeline(f);
    av_buffer_unref(&p->input_frames);
    vsr_runtime_unload(&p->runtime);
    cuda_free_functions(&p->cu);
}

static const struct mp_filter_info filter = {
    .name = "truehdr",
    .priv_size = sizeof(struct priv),
    .process = process,
    .destroy = destroy,
};

static struct mp_filter *create(struct mp_filter *parent, void *options)
{
    struct mp_filter *f = mp_filter_create(parent, &filter);
    if (!f) {
        talloc_free(options);
        return NULL;
    }
    struct priv *p = f->priv;
    p->opts = talloc_steal(p, options);
    mp_filter_add_pin(f, MP_PIN_IN, "in");
    mp_filter_add_pin(f, MP_PIN_OUT, "out");
    return f;
}

#define OPT_BASE_STRUCT struct truehdr_opts
static const m_option_t options[] = {
    {"luminance", OPT_INT(luminance), M_RANGE(400, 2000)},
    {"middle-gray", OPT_INT(middle_gray), M_RANGE(10, 100)},
    {"contrast", OPT_INT(contrast), M_RANGE(0, 200)},
    {"saturation", OPT_INT(saturation), M_RANGE(0, 200)},
    {0}
};

const struct mp_user_filter_entry vf_truehdr = {
    .desc = {
        .name = "truehdr",
        .description = "NVIDIA NvVFX TrueHDR SDR to HDR10",
        .priv_size = sizeof(struct truehdr_opts),
        .priv_defaults = &(const struct truehdr_opts){
            .luminance = 650, .middle_gray = 50, .contrast = 100, .saturation = 100,
        },
        .options = options,
    },
    .create = create,
};
