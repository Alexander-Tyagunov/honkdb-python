"""Builds the wheel and the sdist, and checks each file in them. Give it the folder for them."""

from __future__ import annotations

import os
import sys
import tarfile
import zipfile
from pathlib import Path

from test_package import FILES, PRIVATE, SOURCE, VERSION

NAME = f"lobsterdb-{VERSION}"
ABOUT = f"{NAME}.dist-info"
WHEEL = [
    *(f"lobsterdb/{name}" for name in FILES),
    *(f"{ABOUT}/{name}" for name in ("METADATA", "RECORD", "WHEEL", "licenses/LICENSE")),
]
SDIST = [
    *(f"{NAME}/src/lobsterdb/{name}" for name in FILES),
    *(f"{NAME}/{name}" for name in ("LICENSE", "PKG-INFO", "README.md", "pyproject.toml")),
]


def read_wheel(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as file:
        return {name: file.read(name) for name in file.namelist()}


def read_sdist(path: Path) -> dict[str, bytes]:
    with tarfile.open(path) as file:
        members = file.getmembers()
        others = [one.name for one in members if not one.isfile()]
        if others:
            raise SystemExit(f"not a file: {others}")
        found = {}
        for one in members:
            content = file.extractfile(one)
            assert content
            found[one.name] = content.read()
        return found


def check(found: dict[str, bytes], expected: list[str]) -> None:
    """Stops when a file is missing, is not on the list, is changed or has private data."""
    if sorted(found) != sorted(expected):
        raise SystemExit(f"wrong files: {sorted(set(found) ^ set(expected))}")
    for name, content in found.items():
        if PRIVATE.search(content.decode("utf-8")):
            raise SystemExit(f"private data in {name}")
        source = SOURCE / "lobsterdb" / name.rpartition("/")[2]
        if "/lobsterdb/" in f"/{name}" and content != source.read_bytes():
            raise SystemExit(f"{name} is not the file of this folder")


def main(folder: Path) -> None:
    from flit_core import buildapi

    folder.mkdir(parents=True, exist_ok=True)
    os.chdir(SOURCE.parent)
    wheel = folder / buildapi.build_wheel(str(folder))
    sdist = folder / buildapi.build_sdist(str(folder))
    check(read_wheel(wheel), WHEEL)
    check(read_sdist(sdist), SDIST)
    print(wheel.name, sdist.name)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
