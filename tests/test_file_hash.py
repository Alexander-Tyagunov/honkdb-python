"""The SHA-256 of a file: the check of a download, and an upload that replaces only a known file."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from typing import Any

import lobsterdb
from support import MARKER, Attack, RealServer, answer, both, result, silence
from test_real import COLLECTION, insert

NO_FILE = lobsterdb.NO_FILE
NAME = "Content-Disposition: attachment; filename*=UTF-8''a.txt"
OLD, NEW = b"old", b"new"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_answer(content: bytes, *hashes: str) -> bytes:
    headers = [f"Lobster-File-Sha256: {one}" for one in hashes]
    return answer(content, 200, NAME, *headers, kind="application/octet-stream")


class Downloads(Attack):
    @both
    def test_the_hash_is_the_one_of_the_bytes(self, kind) -> None:
        for content in (b"", b"abc", b"x" * 300_000):
            server = self.false(file_answer(content, sha256(content)))
            with kind(server.url, MARKER) as client, tempfile.TemporaryDirectory() as folder:
                found = client.download_file("a", 1, "scan")
                self.assertEqual((found.content, found.sha256), (content, sha256(content)))
                self.assertNotIn(sha256(content), repr(found))
                to = Path(folder) / "copy"
                found = client.download_file("a", 1, "scan", to=to)
                self.assertEqual((to.read_bytes(), found.sha256), (content, sha256(content)))
            self.assertEqual(server.connections, 1)

    @both
    def test_a_damaged_file_is_an_error(self, kind) -> None:
        for content in (b"", b"abd", b"x" * 300_000):
            server = self.false(file_answer(content, sha256(b"abc")))
            with kind(server.url, MARKER) as client, tempfile.TemporaryDirectory() as folder:
                to = Path(folder) / "copy"
                for more in ({}, {"to": to}):
                    error = self.fails(
                        lobsterdb.ProtocolError,
                        lambda c=client, m=more: c.download_file("a", 1, "scan", **m),
                    )
                    self.assertEqual(error.code, "file_hash_mismatch")
                    for data in (b"abc", content):
                        self.assertNotIn(sha256(data), str(error) + repr(vars(error)))
                self.assertFalse(to.exists())
            self.assertEqual(len(server.requests), 2)

    @both
    def test_other_forms_of_the_header(self, kind) -> None:
        good = sha256(b"abc")
        server = self.false(file_answer(b"abc"))
        with kind(server.url, MARKER) as client:
            self.assertIsNone(client.download_file("a", 1, "scan").sha256)
        for hashes in ([good, good], [""], [good.upper()], [good[1:]], [good + "0"], ["sha256"]):
            server = self.false(file_answer(b"abc", *hashes))
            with kind(server.url, MARKER) as client:
                error = self.fails(
                    lobsterdb.ProtocolError, lambda c=client: c.download_file("a", 1, "scan")
                )
                self.assertEqual(error.code, "invalid_answer")

    @both
    def test_the_hash_in_a_value(self, kind) -> None:
        file: dict[str, Any] = {"name": "a", "type": "text/plain", "size": 3}
        good = file | {"sha256": sha256(b"abc")}
        for value in (file, good, None):
            server = self.false(answer(result([[value]], "file")))
            with kind(server.url, MARKER) as client:
                self.assertEqual(client.query("x").rows, [[value]])
        for wrong in (None, "", sha256(b"abc").upper(), "a" * 63, 1):
            server = self.false(answer(result([[file | {"sha256": wrong}]], "file")))
            with kind(server.url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("x"))


class Uploads(Attack):
    def setUp(self) -> None:
        self.server = RealServer()
        self.addCleanup(self.server.close)
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            client.write([COLLECTION])

    def put(self, client: Any, id: int, content: bytes, **more: Any) -> Any:
        return client.upload_file("things", id, "scan", name="a.txt", content=content, **more)

    @both
    def test_only_the_expected_file_is_replaced(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            [id] = client.write([insert(n=1)]).inserted_ids
            read = lambda: client.download_file("things", id, "scan").content  # noqa: E731

            def changed(content: bytes, expected: Any) -> None:
                before = read()
                error = self.fails(
                    lobsterdb.RecordChangedError,
                    lambda: self.put(client, id, content, expected=expected),
                )
                self.assertEqual((error.code, error.status), ("record_changed", 409))
                self.assertNotIn(sha256(before), str(error) + repr(error))
                self.assertEqual(read(), before)

            self.put(client, id, OLD, expected=NO_FILE)
            changed(NEW, NO_FILE)
            changed(NEW, sha256(NEW))
            [[value]] = client.query("things | where id = $id | select scan", {"id": id}).rows
            self.assertEqual(value["sha256"], sha256(OLD))
            # Only the content counts, and not the name.
            self.put(client, id, NEW, expected=value["sha256"])
            self.assertEqual(read(), NEW)
            self.put(client, id, OLD)

            def remove(expected: Any) -> Any:
                change = {"op": "update", "collection": "things", "id": id}
                return client.write([change | {"expected": expected, "record": {"scan": None}}])

            self.fails(lobsterdb.RecordChangedError, lambda: remove({"scan": sha256(NEW)}))
            self.assertEqual(read(), OLD)
            remove({"scan": sha256(OLD)})
            self.fails(lobsterdb.RecordChangedError, lambda: remove({"scan": sha256(OLD)}))
            remove({"scan": None})

    @both
    def test_the_value_of_an_answer_is_no_file(self, kind) -> None:
        with kind(self.server.url, self.server.token) as client:
            [id] = client.write([insert(n=1)]).inserted_ids
            self.put(client, id, OLD)
            [[value]] = client.query("things | where id = $id | select scan", {"id": id}).rows
            update = {"op": "update", "collection": "things", "id": id}
            for change in (
                insert(scan=value),
                update | {"record": {"scan": value}},
                update | {"expected": {"scan": value}, "record": {"scan": None}},
            ):
                error = self.fails(lobsterdb.RequestError, lambda c=change: client.write([c]))
                self.assertEqual(error.code, "invalid_value")
                self.assertNotIn(sha256(OLD), str(error))
            self.fails(
                lobsterdb.ConfigError,
                lambda: client.edit("things", id, ["scan"], lambda one: {"scan": None}),
            )
            self.assertEqual(client.download_file("things", id, "scan").content, OLD)

    @both
    def test_where_the_hash_goes(self, kind) -> None:
        server = self.false(answer({"committed": True}))
        with kind(server.url, MARKER) as client:
            for more in ({"expected": sha256(OLD)}, {"expected": NO_FILE}, {}):
                self.put(client, 1, NEW, **more)
        with_hash, without_file, without = (one.split(b"\r\n\r\n")[0] for one in server.requests)
        line = b"\r\nLobster-File-Expected: " + sha256(OLD).encode()
        self.assertIn(b"&expected=sha256 HTTP/1.1\r\n", with_hash)
        self.assertEqual((with_hash.count(line), with_hash.count(sha256(OLD).encode())), (1, 1))
        self.assertIn(b"&expected=null HTTP/1.1\r\n", without_file)
        self.assertNotIn(b"expected", without)
        for one in (without_file, without):
            self.assertNotIn(b"Lobster-File-Expected", one)

    @both
    def test_a_wrong_value_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        good = sha256(OLD)
        wrong = (None, "", good.upper(), good[1:], good + "0", good + "\n", " " + good, "null")
        with kind(server.url, MARKER) as client:
            for expected in (*wrong, "sha256", good.encode(), 0, False, {}, NO_FILE.value):
                error = self.fails(
                    lobsterdb.ConfigError,
                    lambda e=expected: self.put(client, 1, NEW, expected=e),
                )
                self.assertIn("leave expected out", str(error))
                self.assertNotIn(good, str(error))
        self.assertEqual(server.requests, [])

    @both
    def test_a_file_is_never_sent_again(self, kind) -> None:
        for keys in (False, True):
            server = self.false(silence)
            with kind(server.url, MARKER, write_keys=keys) as client:
                error = self.fails(
                    lobsterdb.UnknownOutcomeError,
                    lambda c=client: self.put(c, 1, NEW, expected=sha256(OLD)),
                )
            self.assertNotIn(sha256(OLD), str(error) + repr(vars(error)))
            self.assertEqual(len(server.requests), 1)


if __name__ == "__main__":
    unittest.main()
