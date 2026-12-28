"""The files of the repository: no secret, no private path, no broken link, the right contract."""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

import programs

CONTRACT = programs.PACKAGE / "conformance"
# Folders that a tool makes. Git does not have them.
MADE = {".git", ".venv", "__pycache__", "build", "dist"}
# The words are in two parts, so that this file does not find itself.
SECRETS = re.compile(
    "|".join(
        (
            # Not a sample that has only one character, such as the wrong token of the cases.
            "hnk" + r"_(?!([0-9a-f])\1+\b)[0-9a-f]{16}",
            "BEGIN" + r" [A-Z ]*PRIVATE KEY",
            "gh" + r"[pousr]_[A-Za-z0-9]{20}",
            "github" + r"_pat_\w{20}",
            "py" + r"pi-[\w-]{20}",
            "np" + r"m_[A-Za-z0-9]{20}",
            r"\bAK" + r"IA[0-9A-Z]{16}",
            "sk" + r"-[\w-]{24}",
            r"://[^/\s\"'`:@]+:[^/\s\"'`@]+@github",
        )
    )
)
PLACES = re.compile("/Us" + r"ers/\w|/ho" + r"me/\w|/private/" + "tmp|claude" + r"\.ai")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def files() -> list[Path]:
    found = programs.PACKAGE.rglob("*")
    return sorted(
        path
        for path in found
        if path.is_file()
        # The banner of the README is a picture and has no text.
        and path.name != "banner.webp"
        and not MADE & set(path.relative_to(programs.PACKAGE).parts)
        and ".egg-info" not in str(path)
    )


def anchors(text: str) -> set[str]:
    """The names that GitHub gives to the headings."""
    titles = re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", text, flags=re.DOTALL), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


class Repository(unittest.TestCase):
    def test_no_secret_and_no_private_place(self) -> None:
        end = "0123456789" * 4
        for secret in ("hnk_", "ghp_", "github_pat_", "pypi-", "npm_", "AKIA", "sk-"):
            self.assertRegex(secret + end, SECRETS)
        self.assertRegex("-----BEGIN EC " + "PRIVATE KEY", SECRETS)
        self.assertRegex("https://a:b" + "@github.com", SECRETS)
        self.assertRegex("/Us" + "ers/a", PLACES)
        own = {"test_repository.py", "test_package.py", "test_build.py"}
        for path in files():
            with self.subTest(path.name):
                text = path.read_text("utf-8")
                # Not assertNotRegex, because it would show the secret.
                self.assertIsNone(re.search(SECRETS, text) and "a secret", path)
                # These files have such a path as a sample for the check of the package.
                if path.name not in own:
                    self.assertIsNone(re.search(PLACES, text) and "a private place", path)

    def test_the_form_of_the_files(self) -> None:
        for path in files():
            if CONTRACT in path.parents or path.name == "LICENSE":
                continue
            limit = 120 if path.suffix == ".md" else 100
            text = path.read_text("utf-8")
            with self.subTest(path.name):
                self.assertTrue(not text or re.search(r"[^\n]\n\Z", text))
                for number, line in enumerate(text.splitlines(), 1):
                    self.assertEqual(line, line.rstrip(), number)
                    self.assertNotIn("\t", line, number)
                    # A table and an address cannot be on two lines.
                    if not line.startswith("|") and "https://" not in line:
                        self.assertLessEqual(len(line), limit, number)

    def test_each_link_to_a_file_has_its_target(self) -> None:
        count = 0
        for path in files():
            # The links of the copied file are for the folders of HonkDB.
            if path.suffix != ".md" or CONTRACT in path.parents:
                continue
            for link in LINK.findall(path.read_text("utf-8")):
                if link.startswith("https://"):
                    continue
                name, _, anchor = link.partition("#")
                target = (path.parent / name).resolve() if name else path
                self.assertTrue(target.exists(), f"{path.name}: {link}")
                if anchor:
                    self.assertIn(anchor, anchors(target.read_text("utf-8")), link)
                count += 1
        self.assertGreater(count, 5)

    def test_the_contract_is_the_one_of_honkdb(self) -> None:
        first, *lines = (CONTRACT / "SOURCE").read_text().splitlines()
        self.assertRegex(first, r"^# HonkDB commit [0-9a-f]{40,64}$")
        self.assertIn(first.split()[-1], (programs.PACKAGE / "COMPATIBILITY.md").read_text())
        wanted = {name: digest for digest, name in (line.split("  ") for line in lines)}
        found = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in CONTRACT.iterdir()
            if path.name != "SOURCE"
        }
        self.assertIn("openapi.yaml", wanted)
        self.assertEqual(found, wanted)


if __name__ == "__main__":
    unittest.main()
