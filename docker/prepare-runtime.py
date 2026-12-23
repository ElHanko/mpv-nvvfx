#!/usr/bin/env python3
"""Prepare only the manifest's NvVFX and NVRTC libraries inside the container."""

from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import urlopen
from zipfile import ZipFile


def verify(path, expected_hash):
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected_hash:
        sys.exit(f"prepare.sh: SHA256 falsch für {path.name}: "
                 f"{actual}, erwartet {expected_hash}; Datei wird nicht verwendet.")
    print(f"SHA256 verifiziert: {actual}", flush=True)


def get_wheel(vfx, downloads):
    filename = vfx["wheel"]
    expected_hash = vfx["sha256"]
    wheel = downloads / filename
    if wheel.exists():
        verify(wheel, expected_hash)
        print(f"Wheel wiederverwendet: {filename}", flush=True)
        return wheel

    index = vfx["index"]

    class WheelLinks(HTMLParser):
        url = None

        def handle_starttag(self, tag, attrs):
            href = dict(attrs).get("href")
            if self.url is None and tag == "a" and href:
                url = urljoin(index, href)
                parts = urlsplit(url)
                if parts.scheme == "https" and unquote(parts.path).rsplit("/", 1)[-1] == filename:
                    self.url = url

    parser = WheelLinks()
    with urlopen(index, timeout=60) as response:
        parser.feed(response.read().decode("utf-8"))
    if not parser.url:
        sys.exit(f"prepare.sh: Exakter Wheel {filename} fehlt auf {index}.")

    with NamedTemporaryFile(prefix=filename + ".", suffix=".part", dir=downloads,
                            delete=False) as out:
        partial = Path(out.name)
    try:
        print(f"Download von NVIDIA: {filename}", flush=True)
        with urlopen(parser.url, timeout=60) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        verify(partial, expected_hash)
        partial.replace(wheel)
    finally:
        partial.unlink(missing_ok=True)
    return wheel


def prepare_runtime(sources, runtime, cuda_libdir):
    vfx = sources["nvidia_vfx"]
    cuda = sources["cuda"]
    downloads = runtime / "downloads"
    libdir = runtime / "nvvfx/lib"
    downloads.mkdir(parents=True, exist_ok=True)
    libdir.mkdir(parents=True, exist_ok=True)
    wheel = get_wheel(vfx, downloads)

    # Keep the old runtime intact if an archive member or a matching NVRTC is missing.
    with TemporaryDirectory(prefix=".prepare-", dir=libdir.parent) as directory:
        stage = Path(directory)
        with ZipFile(wheel) as archive:
            for member in vfx["common"] + vfx["vsr"] + vfx["truehdr"]:
                name = Path(member).name
                try:
                    with archive.open(member) as source, (stage / name).open("wb") as target:
                        shutil.copyfileobj(source, target)
                except KeyError:
                    sys.exit(f"prepare.sh: Benötigte Library {name} fehlt im Wheel.")
                print(f"Extrahiert: {name}", flush=True)

        for name in (cuda["nvrtc"], cuda["nvrtc_builtins"]):
            library = stage / name
            shutil.copyfile(cuda_libdir / name, library)
            dynamic = subprocess.check_output(["readelf", "-d", library], text=True)
            soname = re.search(r"\(SONAME\).*\[([^\]]+)\]", dynamic)
            if not soname or soname[1] != name:
                sys.exit(f"prepare.sh: Falscher SONAME für {name}; erwartet {name}.")
            print(f"SONAME verifiziert: {name}", flush=True)

        for library in stage.iterdir():
            if not library.stat().st_size:
                sys.exit(f"prepare.sh: Benötigte Runtime-Datei ist leer: {library.name}.")
        for library in stage.iterdir():
            library.replace(libdir / library.name)

        stamp = stage / "PREPARED.txt"
        stamp.write_text(f"NVIDIA_VFX_VERSION={vfx['version']}\n"
                         f"NVIDIA_VFX_WHEEL={wheel.name}\n"
                         f"NVIDIA_VFX_WHEEL_SHA256={vfx['sha256']}\n"
                         f"CUDA_VERSION={cuda['version']}\n"
                         f"PREPARED_AT={datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}\n")
        stamp.replace(libdir.parent / stamp.name)


if __name__ == "__main__":
    manifest, runtime = map(Path, sys.argv[1:])
    prepare_runtime(json.loads(manifest.read_text()), runtime, Path(os.environ["CUDA_PATH"]) / "lib64")
