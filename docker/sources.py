#!/usr/bin/env python3
"""Pass source pins to Docker and generate NvVFX loader constants for Meson."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def build_image(target):
    sources = json.loads((ROOT / "sources.json").read_text())
    cuda = sources["cuda"]
    values = {
        "BASE_IMAGE": sources["base_image"],
        "CUDA_VERSION": cuda["version"],
        "CUDA_REPOSITORY": cuda["apt_repository"],
        "CUDA_KEYRING_VERSION": cuda["keyring_version"],
    }
    if target == "mpv-builder":
        for component in ("libplacebo", "nv_codec_headers", "ffmpeg", "mpv"):
            for key, value in sources[component].items():
                values[f"{component.upper()}_{key.upper()}"] = value

    with TemporaryDirectory(prefix="mpv-image-") as directory:
        image_id = Path(directory) / "id"
        command = [
            "docker", "build", "--platform", sources["platform"], "--target", target,
            "--iidfile", str(image_id), "-t", f"mpv-nvvfx-build:{target}",
            "-f", str(ROOT / "Dockerfile"),
        ]
        for name, value in values.items():
            command.extend(("--build-arg", f"{name}={value}"))
        subprocess.run([*command, str(ROOT)], stdout=sys.stderr, check=True)
        print(image_id.read_text().strip())


def write_header(manifest, output):
    sources = json.loads(manifest.read_text())
    vfx = sources["nvidia_vfx"]
    cuda = sources["cuda"]
    capacity = len(vfx["common"]) + max(len(vfx["vsr"]), len(vfx["truehdr"]))
    lines = ["/* Generated from sources.json. */", "#pragma once"]
    for group in ("common", "vsr", "truehdr"):
        libraries = ", ".join(json.dumps(Path(member).name) for member in vfx[group])
        lines.append(f"#define NVVFX_{group.upper()}_LIBRARIES {libraries}")
    lines.extend((
        f"#define NVVFX_LIBRARY_CAPACITY {capacity}",
        f"#define NVVFX_NVRTC {json.dumps(cuda['nvrtc'])}",
        f"#define NVVFX_NVRTC_BUILTINS {json.dumps(cuda['nvrtc_builtins'])}",
    ))
    output.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("image").add_argument("target", choices=("toolchain", "mpv-builder"))
    header = commands.add_parser("header")
    header.add_argument("manifest", type=Path)
    header.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "image":
        try:
            build_image(args.target)
        except subprocess.CalledProcessError as error:
            sys.exit(error.returncode)
    else:
        write_header(args.manifest, args.output)
