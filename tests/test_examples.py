"""Runs each example against a real server, and compares the README and the guide with the files.

An example runs as a copy, in which only the address of the server is another one.
"""

from __future__ import annotations

import re
import shutil
import socket
import tempfile
import unittest
from pathlib import Path

import honkdb
import programs
from support import MARKER, FalseServer, RealServer, answer, make_certificates

EXAMPLES = programs.PACKAGE / "examples"
README = (programs.PACKAGE / "README.md").read_text(encoding="utf-8")
GUIDE = (programs.PACKAGE / "docs/guide.md").read_text(encoding="utf-8")
CODE = re.compile(r"```python\n(.*?)```", re.DOTALL)
ADDRESS = re.compile(r'"https?://[^"]+"')
# Only these files run. The value is the role of the token that each one needs.
ROLES = {
    "query.py": "read",
    "query_async.py": "read",
    "edit.py": "write",
    "write.py": "write",
    "write_keys.py": "write",
    "write_unknown.py": "write",
    "create_collection.py": "write",
    "files.py": "write",
    "replace_file.py": "write",
    "add_fields.py": "write",
    "rename_field.py": "write",
    "memory.py": "write",
    "memory_links.py": "write",
    "memory_record.py": "write",
    "pages.py": "read",
    "publish.py": "admin",
    "try_pattern.py": "read",
    "schema.py": "read",
    "export.py": "read",
    "load.py": "write",
    "errors.py": "read",
    "connection.py": "read",
}


def answer_in(document: str, name: str) -> str:
    """Returns the block after the code of this file."""
    code = f"```python\n{(EXAMPLES / name).read_text()}```\n"
    found = re.search(r"\A[^`#]*```text\n(.*?)```", document.partition(code)[2], re.DOTALL)
    assert found, name
    return found[1].strip()


def forward(port: int, request: bytes) -> bytes:
    """Gives a request to the real server, and returns its complete answer."""
    with socket.create_connection(("127.0.0.1", port), 10) as connection:
        connection.sendall(request)
        answer = b""
        while b"\r\n\r\n" not in answer:
            answer += connection.recv(65536)
        head, _, body = answer.partition(b"\r\n\r\n")
        length = re.search(rb"(?i)content-length: (\d+)", head)
        assert length
        while len(body) < int(length[1]):
            body += connection.recv(65536)
        # The false server in between adds the header again.
        head = re.sub(rb"(?i)\r\nhonk-request-check: [0-9a-f]{32}", b"", head)
        return head + b"\r\n\r\n" + body


class Examples(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="honk-sdk-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def serve(self, **options: object) -> RealServer:
        server = RealServer(content="demo", **options)
        self.addCleanup(server.close)
        return server

    def run_example(
        self, name: str, url: str, token: str, *arguments: str, **variables: str
    ) -> str:
        code, count = ADDRESS.subn(f'"{url}"', (EXAMPLES / name).read_text())
        self.assertEqual(count, 1, name)
        (self.folder / name).write_text(code)
        variables |= {
            "HONK_TOKEN": token,
            "PYTHONPATH": str(programs.PACKAGE / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        return programs.run("python", name, *arguments, cwd=self.folder, variables=variables)

    def test_the_documents_have_the_code_of_the_files(self) -> None:
        blocks = CODE.findall(GUIDE)
        files = {path.name: path.read_text() for path in EXAMPLES.iterdir() if path.is_file()}
        self.assertEqual(sorted(files), sorted(ROLES))
        self.assertEqual(sorted(blocks), sorted(files.values()))
        shown = ("query.py", "edit.py", "write.py")
        self.assertEqual(CODE.findall(README), [files[name] for name in shown])
        for name in shown:
            self.assertEqual(answer_in(README, name), answer_in(GUIDE, name))

    def test_sdk_17_an_example_reads_its_token_from_outside(self) -> None:
        for name in ROLES:
            text = (EXAMPLES / name).read_text()
            self.assertRegex(text, r'os\.environ\["HONK_TOKEN(_FILE)?"\]', name)
            self.assertNotRegex(text, "hnk_|localhost", name)
            is_local = '"http://127.0.0.1:7600"' in text
            self.assertTrue(is_local or '"https://' in text, name)

    def test_the_answers_are_those_of_the_guide(self) -> None:
        server = self.serve()
        tokens = {role: server.add_token(role, role) for role in ("read", "write")}
        others = ("connection.py", "pages.py")
        reads = [name for name, role in ROLES.items() if role == "read" and name not in others]
        for name in (*reads, "edit.py", "write.py", "add_fields.py", "load.py"):
            with self.subTest(name):
                output = self.run_example(name, server.url, tokens[ROLES[name]])
                self.assertEqual(output, answer_in(GUIDE, name))
        # The texts for a person can change, so the test compares the other lines.
        shown = answer_in(GUIDE, "rename_field.py").splitlines()
        tried = self.run_example("rename_field.py", server.url, tokens["write"]).splitlines()
        self.assertEqual((tried[:2], tried[-1], len(tried)), (shown[:2], shown[-1], len(shown)))
        saved = self.run_example("rename_field.py", server.url, tokens["write"], "save")
        self.assertEqual(saved.splitlines()[-1], "saved")
        self.assertEqual(
            self.run_example("create_collection.py", server.url, tokens["write"]), ""
        )
        output = self.run_example("files.py", server.url, tokens["write"])
        self.assertEqual(output, answer_in(GUIDE, "files.py"))
        self.assertEqual((self.folder / "bill.txt").read_bytes(), b"24.50 EUR\n")
        output = self.run_example("replace_file.py", server.url, tokens["write"])
        self.assertEqual(output, answer_in(GUIDE, "replace_file.py"))
        with self.assertRaisesRegex(RuntimeError, "Nothing was written: .*file_exists"):
            self.run_example("files.py", server.url, tokens["write"])
        with self.assertRaisesRegex(RuntimeError, r"Not saved: dry_run: forbidden \(status 403\)"):
            self.run_example("write.py", server.url, tokens["read"])

    def test_new_fields_need_a_person(self) -> None:
        added = {"collection": "customers", "field": "language", "filled": 2}
        roles = ("visible_to_roles", "writable_by_roles")
        tried = {"committed": False, "dry_run": True, "records": [], "more": 0}
        cases = [({"added_fields": []}, "new fields"), ({}, "new fields")]
        cases += [({"added_fields": [added]}, "tell the roles")]
        for one, other, problem in (
            ([], [], None),
            (False, False, None),
            (["own"], [], "could use"),
            ([], ["own"], "could use"),
            (True, False, "could use"),
            (False, True, "could use"),
            (None, [], "tell the roles"),
            ([], None, "tell the roles"),
            (None, ["own"], "tell the roles"),
        ):
            told = dict(zip(roles, (one, other), strict=True))
            told = {name: value for name, value in told.items() if value is not None}
            cases.append(({"added_fields": [added | told]}, problem))
        for members, problem in cases:

            def reply(request: bytes, _: int, members=members) -> bytes:
                if b'"dry_run":true' in request:
                    return answer(tried | members)
                return answer({"committed": True, "inserted_ids": []} | members)

            server = FalseServer(reply)
            self.addCleanup(server.close)
            with self.subTest(members):
                if problem is None:
                    output = self.run_example("add_fields.py", server.url, MARKER)
                    self.assertTrue(output.endswith("saved"))
                else:
                    with self.assertRaisesRegex(RuntimeError, f"{problem}.*: ask a person"):
                        self.run_example("add_fields.py", server.url, MARKER)
                self.assertEqual(len(server.requests), 2 if problem is None else 1)

    def test_the_memory(self) -> None:
        server = self.serve()
        token = server.add_token("agent", "write")
        with self.assertRaisesRegex(RuntimeError, "not_allowed"):
            self.run_example("memory.py", server.url, token)
        with honkdb.Client(server.url, server.token) as client:
            client.write([{"op": "create_memory"}])
            for name in ("memory.py", "memory_links.py", "memory_record.py"):
                output = self.run_example(name, server.url, token)
                self.assertEqual(output, answer_in(GUIDE, name))
        with honkdb.Client(server.url, token) as client:
            note = client.recall(topic="bakery").notes[0]
            client.remember("bakery", "It is closed.", replaces=note.version)
        with self.assertRaisesRegex(RuntimeError, "Another note is there"):
            self.run_example("memory.py", server.url, token)
        silent = FalseServer(lambda *_: None)
        self.addCleanup(silent.close)
        with self.assertRaisesRegex(RuntimeError, "read the topic with recall first"):
            self.run_example("memory.py", silent.url, MARKER)

    def test_the_content_of_a_website(self) -> None:
        server = self.serve()
        reader = server.add_token("reader", "read")
        page = {
            "document": True,
            "slots": [{"name": "main"}],
            "settings": [{"name": "title", "type": "text"}],
            "template": [{"slot": "main"}],
            "head": {"title": "title", "lang": "en"},
        }
        first = {"type": "page", "settings": {"title": "A page"}}
        publish = {"op": "publish", "documents": [1, 2], "expected": None}
        with honkdb.Client(server.url, server.token) as client:
            client.write(
                [
                    {"op": "create_content"},
                    {"op": "set_type", "name": "page", "definition": page},
                    {"op": "add_document", "path": "index", "block": first},
                    {"op": "add_document", "path": "about", "block": first},
                ]
            )
            with self.assertRaisesRegex(RuntimeError, "record_not_found"):
                self.run_example("pages.py", server.url, reader)
            tried = client.dry_run([publish]).content
            assert tried
            client.write([publish | {"sha256": tried[0]["sha256"]}])
            output = self.run_example("pages.py", server.url, reader)
            self.assertEqual(output, answer_in(GUIDE, "pages.py"))
            block = client.content("draft", {"document": 1}).answer["blocks"][0]["id"]
            new = {"op": "set_block", "block": block, "seen": 1, "settings": {"title": "Home"}}
            client.write([new])
        output = self.run_example("publish.py", server.url, server.token)
        self.assertEqual(output, answer_in(GUIDE, "publish.py"))

    def test_a_write_without_an_answer(self) -> None:
        server = self.serve()
        token = server.add_token("writer", "write")
        saved = "no clear answer: connection_failed\nit is saved"
        self.assertEqual(saved, answer_in(GUIDE, "write_unknown.py"))
        for arrives in (True, False):

            def reply(request: bytes, _count: int, arrives: bool = arrives) -> bytes | None:
                is_write = request.startswith(b"POST /v1/write ")
                answer = forward(server.port, request) if arrives or not is_write else None
                return None if is_write else answer

            with self.subTest(arrives=arrives):
                between = FalseServer(reply)
                self.addCleanup(between.close)
                output = self.run_example("write_unknown.py", between.url, token)
                missing = saved.replace("it is saved", "it is not in the history")
                self.assertEqual(output, saved if arrives else missing)
                writes = [one for one in between.requests if one.startswith(b"POST /v1/write ")]
                self.assertEqual(len(writes), 1)
        self.assertEqual(self.run_example("write_unknown.py", server.url, token), "saved")

    def test_a_connection_with_a_private_authority(self) -> None:
        make_certificates(self.folder)
        server = self.serve(tls=self.folder / "good")
        secret = self.folder / "secret"
        secret.write_text(server.add_token("reader", "read") + "\n")
        for authority, is_known in [("ca.pem", True), ("other-ca.pem", False)]:
            shutil.copy(self.folder / authority, self.folder / "company-ca.pem")
            with self.subTest(authority):
                try:
                    output = self.run_example(
                        "connection.py", server.url, "", HONK_TOKEN_FILE=str(secret)
                    )
                except RuntimeError as error:
                    self.assertFalse(is_known, error)
                    self.assertIn("certificate_refused", str(error))
                else:
                    self.assertTrue(is_known)
                    self.assertEqual(output, answer_in(GUIDE, "connection.py"))

    def test_a_write_with_a_key(self) -> None:
        server = self.serve()
        token = server.add_token("writer", "write")
        output = self.run_example("write_keys.py", server.url, token)
        self.assertEqual(output, answer_in(GUIDE, "write_keys.py"))
        writes = []

        def reply(request: bytes, _count: int) -> bytes | None:
            answer = forward(server.port, request)
            if not request.startswith(b"POST /v1/write "):
                return answer
            writes.append(request)
            return None if len(writes) == 1 else answer

        between = FalseServer(reply)
        self.addCleanup(between.close)
        output = self.run_example("write_keys.py", between.url, token)
        self.assertEqual(output, "saved, and the answer came again")
        self.assertEqual(len(writes), 2)
