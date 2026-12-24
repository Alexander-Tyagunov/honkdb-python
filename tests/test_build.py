"""The check of the built package finds each kind of wrong file. This builds nothing."""

from __future__ import annotations

import unittest

import build
from test_package import SOURCE


class Build(unittest.TestCase):
    def setUp(self) -> None:
        self.files = {
            name: (SOURCE / name).read_bytes() if name.startswith("lobsterdb/") else b"text"
            for name in build.WHEEL
        }

    def test_bld_06_the_right_files_are_accepted(self) -> None:
        build.check(self.files, build.WHEEL)

    def test_bld_06_a_wrong_package_is_refused(self) -> None:
        about = f"{build.ABOUT}/METADATA"
        wrong = {
            "one more file": self.files | {"lobsterdb/shop.lobster": b""},
            "a file is missing": {k: v for k, v in self.files.items() if k != about},
            "another content": self.files | {"lobsterdb/_sync.py": b"pass"},
            "a token": self.files | {about: b"lob_" + b"0" * 64},
            "a home folder": self.files | {about: b"/Users/a"},
        }
        for name, files in wrong.items():
            with self.subTest(name), self.assertRaises(SystemExit):
                build.check(files, build.WHEEL)


if __name__ == "__main__":
    unittest.main()
