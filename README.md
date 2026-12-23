# mpv-nvvfx

mpv-nvvfx is a standalone Docker build system for mpv with NVIDIA Video Super
Resolution (VSR) and TrueHDR. It builds upstream mpv, FFmpeg and libplacebo at
the revisions recorded in [sources.json](sources.json). Only the mpv patch
series, build recipes, documentation and tests live in this repository.

## Build and run

On Linux x86-64, run from a checkout of this build-system branch. Docker, Git
and Python 3 are required.

```sh
./prepare.sh
./build.sh
```

The build produces `build/mpv` and `build/lib/`. Keep them together when
moving the executable: relative ELF RUNPATHs select the private FFmpeg and
libplacebo libraries. The host still needs compatible system libraries.

`prepare.sh` is only needed for VSR and TrueHDR. It verifies and extracts the
pinned NVIDIA runtime into `local/nvvfx/lib/`; neither the runtime nor NVIDIA
models are distributed here. Ordinary playback does not load NvVFX.

```sh
MPV_NVVFX_LIBDIR="$PWD/local/nvvfx/lib" ./build/mpv \
  --vo=gpu-next --gpu-api=vulkan --hwdec=nvdec \
  --vf='vsr:scale=2:quality=high' video.mp4
```

GPU playback requires a compatible NVIDIA driver and GPU. See the [VSR and
TrueHDR guide](DOCS/nvvfx-vsr.md) for supported inputs, filter options and tests.

## Update sources

Change a component's tag and expected commit together in [sources.json](sources.json).
The Docker build verifies the mpv checkout, applies [the patch
series](patches/mpv/series) in listed order and fails if a patch does not apply.
Update the patches when an mpv release changes their context. A patch-only change
does not invalidate the FFmpeg, libplacebo or nv-codec-headers layers.
After changing the NVIDIA wheel or CUDA pins, rerun `./prepare.sh`.

The previous source-tree layout remains available in the branch
`nvvfx-v0.42.0`.

## Licenses

See the upstream [copyright notice](Copyright), [GPL](LICENSE.GPL) and
[LGPL](LICENSE.LGPL) texts. The NvVFX patches retain their source attribution
and licenses; the [filter guide](DOCS/nvvfx-vsr.md#provenance-and-license)
records their provenance.
