"""The tests themselves must not start other programs, or give them the variables of the caller."""

from __future__ import annotations

import os
import re
import time
import unittest
from pathlib import Path
from unittest import mock

import programs

# Each word also counts in a text, because a text can be a program for a new process. Here and in
# other tests, a word is in two parts when it only names something.
STARTS = re.compile(
    "|".join(
        (
            "sub" + "process",
            "multi" + "processing",
            r"\bos\.\w*(?:sys" + "tem|popen|exec|spawn)",
            r"from os " + "import",
            "shell" + " ?=",
        )
    )
)


class Programs(unittest.TestCase):
    def test_a_program_gets_no_variables_of_the_caller(self) -> None:
        code = "import os; print(sorted(os.environ))"
        with mock.patch.dict(os.environ, {"CREDENTIAL_OF_TEST": "x", "SSH_AUTH_SOCK": "x"}):
            shown = programs.run("python", "-c", code)
        allowed = {"HOME", "LC_ALL", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
        found = set(re.findall(r"'(\w+)'", shown))
        self.assertIn("HOME", found)
        self.assertLessEqual(found, allowed)

    def test_only_the_programs_of_the_list(self) -> None:
        self.assertEqual(set(programs.PROGRAMS), {"lobster", "openssl", "python"})
        self.assertTrue(all(path.is_absolute() for path in programs.PROGRAMS.values()))
        with self.assertRaises(KeyError):
            programs.start("curl")

    def test_bld_12_the_time_limit_stops_the_whole_group(self) -> None:
        code = """
import os, sys, time
child = os.fork()
if child:
    print(child, flush=True)
time.sleep(60)
"""
        with self.assertRaises(TimeoutError) as caught:
            try:
                programs.run("python", "-c", code, limit=2)
            except Exception as error:
                raise TimeoutError(error.output) from None
        child = int(caught.exception.args[0])
        end = time.monotonic() + 5
        with self.assertRaises(ProcessLookupError):
            while time.monotonic() < end:
                # The system can need a moment to remove a process that has ended.
                os.kill(child, 0)
                time.sleep(0.01)

    def test_no_other_file_starts_a_program(self) -> None:
        own = Path(programs.__file__).resolve()
        folders = ("src", "tests", "examples", "scripts")
        files = [file for name in folders for file in (programs.PACKAGE / name).rglob("*.py")]
        self.assertEqual([file for file in files if STARTS.search(file.read_text())], [own])
        self.assertLessEqual({"lobsterdb", "tests", "examples"}, {f.parent.name for f in files})

    def test_the_search_finds_each_way_to_start_a_program(self) -> None:
        for name in ("sub" + "process", "multi" + "processing"):
            for text in (f"import {name}", f"from {name} import run", f"import {name} as x"):
                self.assertRegex(text, STARTS)
        self.assertRegex("asyncio.create_sub" + "process_exec('x')", STARTS)
        for name in ("sys" + "tem", "po" + "pen", "exec" + "v", "spawn" + "l", "posix_" + "spawn"):
            self.assertRegex(f"os.{name}('x')", STARTS)
            self.assertRegex("from os " + f"import {name}", STARTS)
        self.assertRegex("start('x', shell" + "=True)", STARTS)
        self.assertNotRegex("os.environ, os.kill(child, 0), programs.run('python')", STARTS)


if __name__ == "__main__":
    unittest.main()
