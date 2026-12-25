"""The work with an answer that is made to be slow, compared with a usual one of the same size."""

from __future__ import annotations

import asyncio
import json
import time
import tracemalloc
import unittest
from collections.abc import Generator
from unittest import mock

import lobsterdb
from lobsterdb import _decode
from lobsterdb._decode import MAX_DEPTH, problem_of
from lobsterdb._http import Answer
from support import MARKER, WRITE, Attack, answer, both, result

SIZE = 4 << 20
MAX_VALUES = 2_000_000
# The slowest text needs about 6 times the time of the usual one. A way that does not grow evenly
# needs 40 times or more.
MOST_TIME = 20
MOST_MEMORY = 4


def text(part: bytes, start: bytes = b"", end: bytes = b"") -> bytes:
    return start + part * ((SIZE - len(start) - len(end)) // len(part)) + end


USUAL = text(b'["1","some name","2024-01-01"],', b'{"rows":[', b"[]]}")
NEST = b"[" * MAX_DEPTH + b"]" * MAX_DEPTH
SLOW = {
    "closing brackets": text(b"]"),
    "levels, then closing brackets": text(b"]", NEST),
    "closing brackets, then levels": text(b"]", end=NEST),
    "levels, then closing brackets that fit": NEST + b"[]" * 200000 + b"[" * 99000 + b"]" * 99000,
    "opening brackets": text(b"["),
    "pairs": text(b"[]"),
    "many deep lists": (NEST + b",") * 3500,
    "a quote and a bracket": text(b'"['),
    "a quote and a comma": text(b'",'),
    "brackets in texts": text(b'"[",'),
    "brackets in one text": text(b"[]", b'{"x":"', b'"}'),
    "a text without an end": text(b"[,", b'{"x":"'),
    "quotes": text(b'"'),
    "escaped quotes": text(b'\\"', b'{"x":"', b'"}'),
    "backslashes": text(b"\\"),
    "commas in a text": text(b",", b'{"x":"', b'"}'),
    "one number": text(b"7", b'{"x":', b"}"),
}


def time_of(data: bytes) -> float:
    # The time of this process, and not that of other programs. The best try has the least noise.
    tries = []
    for _ in range(3):
        start = time.process_time()
        problem_of(data, MAX_VALUES)
        tries.append(time.process_time() - start)
    return min(tries)


class Cost(Attack):
    def test_no_text_needs_much_more_time_than_a_usual_one(self) -> None:
        usual = time_of(USUAL)
        for name, data in SLOW.items():
            with self.subTest(name):
                most = max(usual, time_of(USUAL)) * MOST_TIME
                self.assertLess(time_of(data), most)

    def test_no_text_needs_much_more_memory_than_its_size(self) -> None:
        for name, data in {"usual": USUAL, **SLOW}.items():
            with self.subTest(name):
                tracemalloc.start()
                try:
                    problem_of(data, MAX_VALUES)
                    _, most = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                self.assertLess(most, SIZE * MOST_MEMORY)

    @both
    def test_a_long_number_is_refused_before_it_is_read(self, kind) -> None:
        body = json.dumps(result([["VALUE"]], "json")).replace('"VALUE"', "%s").encode()
        for sign in (b"", b"-"):
            with kind(self.false(answer(body % (sign + b"7" * 1000))).url, MARKER) as client:
                self.assertEqual(client.query("things").rows, [[int(sign + b"7" * 1000)]])
            with kind(self.false(answer(body % (sign + b"7" * 1001))).url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))

    @both
    def test_a_long_error_has_only_its_status(self, kind) -> None:
        for size, code in ((200 << 10, "invalid_query"), (300 << 10, "request_refused")):
            body = {"error": {"code": "invalid_query", "message": "x" * size}}
            with kind(self.false(answer(body, 400)).url, MARKER) as client:
                error = self.fails(lobsterdb.RequestError, lambda c=client: c.query("things"))
                self.assertEqual((error.code, error.status), (code, 400))
                # Without a clear error, nobody knows if the write is saved.
                kinds = lobsterdb.RequestError, lobsterdb.UnknownOutcomeError
                self.fails(kinds[code == "request_refused"], lambda c=client: c.write(WRITE))


def endless(_data: bytes, _max_values: int) -> Generator[None, None, str | None]:
    while True:
        time.sleep(0.01)
        yield


class TimeLimit(Attack):
    @both
    def test_the_time_limit_ends_the_check(self, kind) -> None:
        server = self.false(answer(USUAL))
        with (
            mock.patch.object(_decode, "_steps", endless),
            kind(server.url, MARKER, timeout=0.5) as client,
        ):
            self.fails(lobsterdb.RequestTimeout, lambda: client.query("things"))
            error = self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write(WRITE))
            self.assertEqual(error.reason, "timeout")
        self.assertEqual(len(server.requests), 2)

    def test_other_work_goes_on_during_the_check(self) -> None:
        server = self.false(answer(USUAL))

        async def run() -> int:
            count = 0
            async with lobsterdb.AsyncClient(server.url, MARKER, timeout=0.5) as client:
                query = asyncio.create_task(client.query("things"))
                while not query.done():
                    await asyncio.sleep(0)
                    count += checking
                self.assertIsInstance(query.exception(), lobsterdb.RequestTimeout)
            return count

        checking = False

        def steps(data: bytes, max_values: int) -> Generator[None, None, str | None]:
            nonlocal checking
            checking = True
            return endless(data, max_values)

        with mock.patch.object(_decode, "_steps", steps):
            self.assertGreater(asyncio.run(run()), 3)

    def test_a_short_answer_is_never_too_late(self) -> None:
        one = Answer(SIZE, MAX_VALUES, "")
        one.end_time = 0.0
        one.size = 1 << 16
        one.check_time()
        one.size += 1
        self.assertRaises(TimeoutError, one.check_time)


if __name__ == "__main__":
    unittest.main()
