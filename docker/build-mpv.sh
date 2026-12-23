#!/usr/bin/env bash
set -euo pipefail

cd /src
mpv_source=/opt/mpv

echo '=== Environment ==='
gcc --version | head -n 1
meson --version
ninja --version
nvcc --version | tail -n 1
echo

media_libraries=(libavcodec libavfilter libavformat libavutil libswresample libswscale libplacebo)
for dependency in "${media_libraries[@]}" ffnvcodec; do
  pc_dir="$(pkgconf --variable=pcfiledir "$dependency")"
  if [[ "$pc_dir" != "$MEDIA_PREFIX/lib/pkgconfig" ]]; then
    echo "Expected private $dependency, found '${pc_dir:-nothing}'." >&2
    exit 1
  fi
done

rm -rf build

echo '=== Configure mpv ==='

meson setup build "$mpv_source" \
  --wrap-mode=nofallback \
  -Dgpl=true \
  -Dcplayer=true \
  -Dlibmpv=false \
  -Dvulkan=enabled \
  -Dx11=enabled \
  -Dwayland=disabled \
  -Dcuda-hwaccel=enabled \
  -Dcuda-interop=enabled \
  -Dnvvfx-vsr=enabled \
  -Dpipewire=enabled \
  -Dalsa=enabled \
  -Dlua=luajit \
  -Dlcms2=enabled \
  -Dlibcurl=disabled \
  --buildtype=release

echo
echo '=== Build mpv ==='

ninja -C build

# The host-side quality mapping test checks the source used by this build.
mkdir -p build/test-inputs
cp "$mpv_source/video/filter/vf_vsr.c" build/test-inputs/

echo '=== Bundle and verify private libraries ==='
mkdir -p build/lib
for library in "${media_libraries[@]}"; do
  cp -P "$MEDIA_PREFIX/lib/$library".so.* build/lib/
done
for library in build/lib/*.so.*; do
  if [[ ! -L "$library" ]]; then
    patchelf --set-rpath '$ORIGIN' "$library"
  fi
done
patchelf --set-rpath '$ORIGIN/lib' build/mpv

resolved="$(env -u LD_LIBRARY_PATH -u LD_PRELOAD ldd build/mpv)"
if grep -q 'not found' <<< "$resolved"; then
  echo "$resolved" >&2
  exit 1
fi
for library in "${media_libraries[@]}"; do
  path="$(awk -v prefix="$library.so." 'index($1, prefix) == 1 {print $3}' <<< "$resolved")"
  if [[ -z "$path" || "$path" == *$'\n'* ]] ||
     [[ "$(realpath -e -- "$path")" != "$PWD/build/lib/$library".so.* ]]; then
    echo "Expected bundled $library, resolved to '${path:-nothing}'." >&2
    exit 1
  fi
  echo "$library => $path"
done

echo
echo '=== Result ==='

env -u LD_LIBRARY_PATH -u LD_PRELOAD build/mpv --version

echo
echo 'Binary: /src/build/mpv'
