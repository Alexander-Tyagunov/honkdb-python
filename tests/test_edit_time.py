"""The time limit of ``edit``. A server without an answer keeps the client in one step.

Thus each moment is tested on purpose, and not by chance.
"""

from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

import lobsterdb
from lobsterdb import _edit
from support import MARKER, Attack, FalseServer, answer, both, result

LIMIT = 1.0
RECORD = answer(result([["1", "1"]], "int", "int", columns=["id", "n"]))
CHANGED = answer({"error": {"code": "record_changed", "message": "changed", "position": 1}}, 409)


def is_read(request: bytes) -> bool:
    return request.startswith(b"POST /v1/query ")


def kinds_of(server: FalseServer) -> list[str]:
    return ["read" if is_read(one) else "write" for one in server.requests]


def later(_: object) -> dict[str, int]:
    time.sleep(LIMIT)
    return {"n": 2}


class Time(Attack):
    def serve(self, *answers: bytes) -> FalseServer:
        """Gives the answers one after the other, and then none."""
        over = threading.Event()
        self.addCleanup(over.set)

        def reply(_: bytes, count: int) -> bytes | None:
            if count <= len(answers):
                return answers[count - 1]
            over.wait()
            return None

        return self.false(reply)

    @both
    def test_the_time_ends_while_a_request_has_no_answer(self, kind) -> None:
        cases = [
            ([], lobsterdb.RequestTimeout, ["read"]),
            # The server has the write, so nobody knows if it is saved.
            ([RECORD], lobsterdb.UnknownOutcomeError, ["read", "write"]),
            ([RECORD, CHANGED], lobsterdb.RequestTimeout, ["read", "write", "read"]),
        ]
        for answers, error_kind, kinds in cases:
            server = self.serve(*answers)
            with self.subTest(kinds=kinds), kind(server.url, MARKER) as client:
                error = self.fails(
                    error_kind,
                    lambda c=client: c.edit("b", 1, ["n"], lambda _: {"n": 2}, timeout=LIMIT),
                )
                self.assertIs(type(error), error_kind)
                self.assertIn("timeout", str(error))
                self.assertEqual(kinds_of(server), kinds)

    @both
    def test_the_time_ends_between_the_read_and_the_write(self, kind) -> None:
        server = self.serve(RECORD)
        with kind(server.url, MARKER) as client:
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], later, timeout=LIMIT),
            )
        self.assertIn("nothing was saved", str(error))
        self.assertEqual(kinds_of(server), ["read"])

    @both
    def test_the_next_wait_would_be_longer_than_the_time_that_is_left(self, kind) -> None:
        server = self.serve(RECORD, CHANGED)
        with (
            kind(server.url, MARKER) as client,
            mock.patch.object(_edit.random, "uniform", return_value=30.0),
        ):
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], lambda _: {"n": 2}, timeout=5),
            )
        self.assertIn("nothing was saved", str(error))
        self.assertEqual(kinds_of(server), ["read", "write"])

    def test_the_time_ends_before_the_first_request(self) -> None:
        server = self.serve()
        with lobsterdb.Client(server.url, MARKER, max_connections=1) as client:
            other = threading.Thread(target=self.query, args=(client,))
            other.start()
            while not server.requests:
                time.sleep(0.001)
            self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], self.fail, timeout=LIMIT / 10),
            )
            self.assertEqual(len(server.requests), 1)
            other.join()

    def query(self, client: lobsterdb.Client) -> None:
        with self.assertRaises(lobsterdb.RequestTimeout):
            client.query("things", timeout=LIMIT)


if __name__ == "__main__":
    unittest.main()
