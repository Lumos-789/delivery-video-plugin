#!/usr/bin/env python3
"""npm test starts here. The suite skips its rendering, preflight and narration tests
when a dependency is missing, so every dependency is named before a single test runs:
on an interpreter without them the suite would still report OK."""

import importlib.metadata
import shutil
import sys

EXECUTABLES = ("ffmpeg", "ffprobe")
DISTS = ("edge-tts", "Pillow")


def missing() -> list[str]:
    lost = [f"{name} is not on PATH" for name in EXECUTABLES if shutil.which(name) is None]
    for dist in DISTS:
        try:
            importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            lost.append(f"Python package {dist} is not installed")
    return lost


if __name__ == "__main__":
    lost = missing()
    if lost:
        print("FAIL: npm test needs ffmpeg and ffprobe on PATH and the Python packages "
              "edge-tts and Pillow in the interpreter that runs it", file=sys.stderr)
        for item in lost:
            print(f"  - {item}", file=sys.stderr)
        print(f"interpreter: {sys.executable} ({sys.version.split()[0]})", file=sys.stderr)
        print('install with: python3 -m pip install "edge-tts>=7.3.1" Pillow', file=sys.stderr)
        sys.exit(1)
