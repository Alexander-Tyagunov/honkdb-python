"""The files and settings of the package. ``build.py`` builds it and checks the result."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
import unittest

import programs

SOURCE = programs.PACKAGE / "src"
FILES = [
    "__init__.py",
    "_async.py",
    "_call.py",
    "_clock.py",
    "_decode.py",
    "_edit.py",
    "_export.py",
    "_fork.py",
    "_http.py",
    "_keys.py",
    "_model.py",
    "_pool.py",
    "_requests.py",
    "_settings.py",
    "_sync.py",
    "py.typed",
]
# A token, a private key, and the folder of a person.
PRIVATE = re.compile(r"lob_[0-9a-f]{8}|BEGIN [A-Z ]*PRIVATE|/Users/|/home/|[A-Z]:\\Users")

with (programs.PACKAGE / "pyproject.toml").open("rb") as file:
    SETTINGS = tomllib.load(file)
VERSION = SETTINGS["project"]["version"]


class Package(unittest.TestCase):
    def test_bld_06_the_files_are_these(self) -> None:
        found = [path for path in SOURCE.rglob("*") if path.is_file()]
        names = [
            str(path.relative_to(SOURCE / "lobsterdb"))
            for path in found
            if "__pycache__" not in path.parts and ".egg-info" not in str(path)
        ]
        self.assertEqual(sorted(names), FILES)

    def test_bld_06_no_file_has_private_data(self) -> None:
        for name in ("lob_" + "0" * 64, "-----BEGIN EC " + "PRIVATE KEY", "/Users/a"):
            self.assertRegex(name, PRIVATE)
        for name in FILES:
            self.assertNotRegex((SOURCE / "lobsterdb" / name).read_text(), PRIVATE, name)

    def test_bld_01_it_needs_only_python(self) -> None:
        project = SETTINGS["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertNotIn("optional-dependencies", project)
        self.assertNotIn("scripts", project)
        # An index refuses a package with this line, so nobody uploads it by mistake.
        self.assertIn("Private :: Do Not Upload", project["classifiers"])

    def test_bld_02_05_the_build_tool_has_one_version_and_a_hash(self) -> None:
        build = SETTINGS["build-system"]
        self.assertEqual(build["requires"], ["flit_core==4.2.0"])
        self.assertNotIn("backend-path", build)
        text = (programs.PACKAGE / "requirements-build.txt").read_text()
        lines = [line for line in text.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "flit_core==4.2.0 \\")
        self.assertRegex(lines[1], r"^    --hash=sha256:[0-9a-f]{64}$")

    def test_the_modules_that_it_uses(self) -> None:
        used = set()
        for name in FILES[:-1]:
            tree = ast.parse((SOURCE / "lobsterdb" / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    used |= {part.name for part in node.names}
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    used.add(str(node.module))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"eval", "exec", "compile", "__import__"})
        self.assertIn("json", used)
        self.assertLessEqual({name.split(".")[0] for name in used}, sys.stdlib_module_names)
        programs_too = {"sub" + "process", "multi" + "processing"}
        unsafe = {"pickle", "marshal", "shelve", "urllib.request", "http.client"} | programs_too
        self.assertEqual(used & unsafe, set())


if __name__ == "__main__":
    unittest.main()
