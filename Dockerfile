ARG BASE_IMAGE
FROM ${BASE_IMAGE} AS toolchain

ENV DEBIAN_FRONTEND=noninteractive
ENV MEDIA_PREFIX=/opt/mpv-deps
ENV PKG_CONFIG_PATH=${MEDIA_PREFIX}/lib/pkgconfig

RUN sed -i \
      's/^Components: main$/Components: main contrib non-free non-free-firmware/' \
      /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential \
      ca-certificates \
      curl \
      git \
      meson \
      ninja-build \
      pkgconf \
      python3 \
      libass-dev \
      libarchive-dev \
      libasound2-dev \
      libdisplay-info-dev \
      libdrm-dev \
      libegl-dev \
      libgbm-dev \
      libgl-dev \
      libjpeg-dev \
      liblcms2-dev \
      libpipewire-0.3-dev \
      libuchardet-dev \
      libvulkan-dev \
      libx11-dev \
      libxinerama-dev \
      libxkbcommon-dev \
      libxpresent-dev \
      libxrandr-dev \
      libxss-dev \
      libluajit-5.1-dev \
 && rm -rf /var/lib/apt/lists/*

ARG CUDA_VERSION
ARG CUDA_REPOSITORY
ARG CUDA_KEYRING_VERSION
ENV CUDA_PATH=/usr/local/cuda-${CUDA_VERSION}
ENV PATH=${CUDA_PATH}/bin:${PATH}

RUN curl -fsSLo /tmp/cuda-keyring.deb \
      "${CUDA_REPOSITORY}/cuda-keyring_${CUDA_KEYRING_VERSION}_all.deb" \
 && dpkg -i /tmp/cuda-keyring.deb \
 && rm /tmp/cuda-keyring.deb \
 && apt-get update \
 && cuda_series="$(printf '%s' "$CUDA_VERSION" | tr . -)" \
 && apt-get install -y --no-install-recommends \
      "cuda-minimal-build-${cuda_series}" \
      "cuda-driver-dev-${cuda_series}" \
      "cuda-nvrtc-${cuda_series}" \
      "cuda-nvrtc-dev-${cuda_series}" \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src

FROM toolchain AS codec-headers
ARG NV_CODEC_HEADERS_REPOSITORY
ARG NV_CODEC_HEADERS_TAG
ARG NV_CODEC_HEADERS_COMMIT
RUN git clone --depth 1 --branch "$NV_CODEC_HEADERS_TAG" "$NV_CODEC_HEADERS_REPOSITORY" /tmp/nv-codec-headers \
 && test "$(git -C /tmp/nv-codec-headers rev-parse HEAD)" = "$NV_CODEC_HEADERS_COMMIT" \
 && make -C /tmp/nv-codec-headers PREFIX="$MEDIA_PREFIX" install \
 && rm -rf /tmp/nv-codec-headers

FROM toolchain AS libplacebo
RUN apt-get update \
 && apt-get install -y --no-install-recommends glslang-dev libdovi-dev libunwind-dev libxxhash-dev \
 && rm -rf /var/lib/apt/lists/*

ARG LIBPLACEBO_REPOSITORY
ARG LIBPLACEBO_TAG
ARG LIBPLACEBO_COMMIT
RUN git clone --depth 1 --branch "$LIBPLACEBO_TAG" "$LIBPLACEBO_REPOSITORY" /tmp/libplacebo \
 && test "$(git -C /tmp/libplacebo rev-parse HEAD)" = "$LIBPLACEBO_COMMIT" \
 && git -C /tmp/libplacebo submodule update --init --recursive --depth 1 \
 && meson setup /tmp/libplacebo/build /tmp/libplacebo \
      --prefix="$MEDIA_PREFIX" --libdir=lib --buildtype=release --wrap-mode=nofallback \
      -Ddefault_library=shared -Ddemos=false -Dvulkan=enabled -Dopengl=enabled \
      -Dglslang=enabled -Dshaderc=disabled -Dlcms=enabled -Dlibdovi=enabled \
 && ninja -C /tmp/libplacebo/build install \
 && rm -rf /tmp/libplacebo

FROM libplacebo AS builder

# Preserve the external codecs, filters, protocols and accelerators of the
# previous Forky FFmpeg. Device-I/O and GUI tools are not used by this mpv build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      clang frei0r-plugins-dev glslang-tools ladspa-sdk nasm patchelf spirv-headers \
      libaom-dev libbluray-dev libbs2b-dev libbz2-dev libchromaprint-dev \
      libcodec2-dev libcurl4-gnutls-dev libdav1d-dev libdvdnav-dev libdvdread-dev \
      flite1-dev libfontconfig-dev libfreetype-dev libfribidi-dev libgme-dev \
      libgnutls28-dev libgsm1-dev libharfbuzz-dev libjxl-dev liblilv-dev \
      liblzma-dev libmp3lame-dev libmysofa-dev libopenjp2-7-dev libopenmpt-dev \
      libopus-dev librabbitmq-dev librav1e-dev librist-dev librsvg2-dev \
      librubberband-dev libshine-dev libsnappy-dev libsoxr-dev libspeex-dev \
      libsrt-gnutls-dev libssh-dev libsvtav1enc-dev libtheora-dev libtwolame-dev \
      libva-dev libvdpau-dev libvidstab-dev libvorbis-dev libvpl-dev libvpx-dev \
      libwebp-dev libx264-dev libx265-dev libxml2-dev libxvidcore-dev libzimg-dev \
      libzmq3-dev libzvbi-dev ocl-icd-opencl-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

COPY --from=codec-headers /opt/mpv-deps/ /opt/mpv-deps/
ARG FFMPEG_REPOSITORY
ARG FFMPEG_TAG
ARG FFMPEG_COMMIT
RUN git clone --depth 1 --branch "$FFMPEG_TAG" "$FFMPEG_REPOSITORY" /tmp/ffmpeg \
 && test "$(git -C /tmp/ffmpeg rev-parse HEAD)" = "$FFMPEG_COMMIT" \
 && cd /tmp/ffmpeg \
 && ./configure --prefix="$MEDIA_PREFIX" --enable-shared --disable-static \
      --disable-doc --disable-avdevice --disable-ffplay --disable-ffprobe \
      --enable-gpl --enable-ffnvcodec --enable-nvdec --enable-nvenc --enable-cuvid \
      --enable-cuda-llvm --enable-vulkan --enable-vaapi --enable-vdpau --enable-opencl \
      --enable-chromaprint --enable-frei0r --enable-gnutls --enable-ladspa --enable-libaom \
      --enable-libass --enable-libbluray --enable-libbs2b --enable-libcodec2 --enable-libcurl \
      --enable-libdav1d --enable-libdrm --enable-libdvdnav --enable-libdvdread --enable-libflite \
      --enable-libfontconfig --enable-libfreetype --enable-libfribidi --enable-libgme \
      --enable-libgsm --enable-libharfbuzz --enable-libjxl --enable-libmp3lame --enable-libmysofa \
      --enable-libopenjpeg --enable-libopenmpt --enable-libopus --enable-libplacebo \
      --enable-librabbitmq --enable-librav1e --enable-librist --enable-librsvg --enable-librubberband \
      --enable-libshine --enable-libsnappy --enable-libsoxr --enable-libspeex --enable-libsrt \
      --enable-libssh --enable-libsvtav1 --enable-libtheora --enable-libtwolame \
      --enable-libvidstab --enable-libvorbis --enable-libvpl --enable-libvpx --enable-libwebp \
      --enable-libx264 --enable-libx265 --enable-libxml2 --enable-libxvid --enable-libzimg \
      --enable-libzmq --enable-libzvbi --enable-lv2 \
 && grep -qx '#define CONFIG_NVDEC 1' config.h \
 && grep -qx '#define CONFIG_SCALE_CUDA_FILTER 1' config_components.h \
 && grep -qx '#define CONFIG_LIBPLACEBO_FILTER 1' config_components.h \
 && make -j"$(nproc)" \
 && make install \
 && cd /src \
 && rm -rf /tmp/ffmpeg

FROM toolchain AS mpv-source
ARG MPV_REPOSITORY
ARG MPV_TAG
ARG MPV_COMMIT
RUN git clone --depth 1 --branch "$MPV_TAG" "$MPV_REPOSITORY" /tmp/mpv \
 && test "$(git -C /tmp/mpv rev-parse HEAD)" = "$MPV_COMMIT"

COPY docker/apply-mpv-patches.sh /tmp/apply-mpv-patches.sh
COPY patches/mpv/ /tmp/mpv-patches/
RUN sh /tmp/apply-mpv-patches.sh /tmp/mpv /tmp/mpv-patches \
 && git -C /tmp/mpv checkout-index --all --prefix=/opt/mpv/

FROM builder AS mpv-builder
COPY --from=mpv-source /opt/mpv/ /opt/mpv/
COPY sources.json /opt/mpv/sources.json
COPY docker/sources.py /opt/mpv/docker/sources.py
