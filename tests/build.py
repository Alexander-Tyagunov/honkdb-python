"""Builds the wheel and the sdist, and checks each file in them. Give it the folder for them."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from types import ModuleType

from test_package import FILES, PRIVATE, SOURCE, VERSION

NAME = f"honkdb-{VERSION}"
ABOUT = f"{NAME}.dist-info"
WHEEL = [
    *(f"honkdb/{name}" for name in FILES),
    *(f"{ABOUT}/{name}" for name in ("METADATA", "RECORD", "WHEEL", "licenses/LICENSE")),
]
SDIST = [
    *(f"{NAME}/src/honkdb/{name}" for name in FILES),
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
        source = SOURCE / "honkdb" / name.rpartition("/")[2]
        if "/honkdb/" in f"/{name}" and content != source.read_bytes():
            raise SystemExit(f"{name} is not the file of this folder")


def absolute(text: str) -> str:
    """The README with complete addresses, because PyPI shows it without the other files."""
    place = "Alexander-Tyagunov/honkdb-python"
    pages = f"https://github.com/{place}/blob/v{VERSION}/"
    pictures = f"https://raw.githubusercontent.com/{place}/v{VERSION}/"

    def change(match: re.Match[str]) -> str:
        before, path = match[1], match[2]
        if re.match(r"[a-z]+:|#|/", path):
            return match[0]
        is_picture = re.search(r"\.(png|svg|jpe?g|gif|webp|avif)$", path)
        return before + (pictures if is_picture else pages) + path.removeprefix("./")

    text = re.sub(r"(\]\()([^)\s]+)", change, text)
    return re.sub(r"(\b(?:src|href|srcset)=\")([^\"\s]+)", change, text)


def main(folder: Path) -> None:
    from flit_core import buildapi

    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        for name in ("LICENSE", "README.md", "pyproject.toml"):
            shutil.copy(SOURCE.parent / name, work)
        shutil.copytree(SOURCE, Path(work) / "src", ignore=shutil.ignore_patterns("__pycache__"))
        readme = Path(work) / "README.md"
        readme.write_text(absolute(readme.read_text("utf-8")), "utf-8")
        os.chdir(work)
        build(folder, buildapi)
        os.chdir(SOURCE.parent)


def build(folder: Path, buildapi: ModuleType) -> None:
    wheel = folder / buildapi.build_wheel(str(folder))
    sdist = folder / buildapi.build_sdist(str(folder))
    check(read_wheel(wheel), WHEEL)
    check(read_sdist(sdist), SDIST)
    print(wheel.name, sdist.name)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
