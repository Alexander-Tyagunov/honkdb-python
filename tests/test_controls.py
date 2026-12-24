"""The checks of the other tests can fail. Each case here has the fault that a check looks for."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from decimal import Decimal
from unittest import mock

import lobsterdb
from lobsterdb import _sync
from lobsterdb._model import Hidden
from lobsterdb._requests import describe
from support import MARKER, WRITE, Attack, answer, both, result

# The checks look only at the functions of the package, so this code gets a name like one of them.
FAULTS = {
    "a variable with the token": "line = token; raise error",
    "the token in a list": "line = [{'a': token}]; raise error",
    "a request in a variable": "line = request; raise error",
    "the token in the text": "error.detail = token; raise error",
    "the token in the code": "error.code = token; raise error",
    "the token in a field": "error.other = token; raise error",
    "the token in a note": "error.add_note(token); raise error",
    "an object in a field": "error.other = request; raise error",
    "a hidden token in a field": "error.other = Hidden(token); raise error",
    "a cause": "raise error from ValueError(token)",
    "a context": "\n try: raise ValueError(token)\n except ValueError: raise error",
}


class Controls(Attack):
    def raise_with(self, code: str) -> None:
        names = {"error": lobsterdb.RequestError("x"), "request": describe(), "Hidden": Hidden}
        # The parameter would be a variable with the token in each case, so it is a name of the
        # module instead.
        source = f"def fault():\n line = None\n {code.strip()}\n"
        exec(compile(source, "lobsterdb/fault.py", "exec"), names | {"token": MARKER}, names)
        names["fault"]()

    def test_the_check_of_an_error_finds_each_fault(self) -> None:
        self.fails(lobsterdb.RequestError, lambda: self.raise_with("raise error"))
        for name, code in FAULTS.items():
            with self.subTest(name):
                with self.assertRaises(AssertionError):
                    self.fails(lobsterdb.RequestError, lambda c=code: self.raise_with(c))

    def test_an_error_without_a_frame_of_the_package_is_not_a_success(self) -> None:
        def other() -> None:
            raise lobsterdb.RequestError("x")

        with self.assertRaises(AssertionError):
            self.fails(lobsterdb.RequestError, other)

    @both
    def test_an_error_during_the_history_has_no_data(self, kind) -> None:
        entry = {"change": 7, "after": {"s": "PRIVATE"}}
        pages = {
            "the server goes away": lambda _, count: answer({"changes": [entry], "more": 1})
            if count == 1
            else None,
            "a wrong order": answer({"changes": [entry], "more": 1}),
        }
        for name, page in pages.items():
            server = self.false(page)
            with self.subTest(name), kind(server.url, MARKER, retries=0) as client:
                error = self.fails(
                    lobsterdb.LobsterError, lambda c=client: list(c.iter_history(page_size=1))
                )
                self.assertEqual(len(server.requests), 2)
                self.assertNotIn("PRIVATE", self.variables_of(error))

    def test_ctrl_c_shows_no_request(self) -> None:
        server = self.false(answer({"changes": [], "more": 0}))
        stop = mock.patch.object(_sync._Connection, "exchange", side_effect=KeyboardInterrupt)
        with lobsterdb.Client(server.url, MARKER) as client, stop:
            stopped = None
            try:
                client.query("things", {"a": "PRIVATE"})
            except KeyboardInterrupt as error:
                stopped = error
            self.assertIsNotNone(stopped)
            self.check_no_token(stopped)

    def test_a_fault_in_the_reader_does_not_wait_for_the_time_limit(self) -> None:
        server = self.false(answer({"changes": [], "more": 0}))

        async def run() -> None:
            async with lobsterdb.AsyncClient(server.url, MARKER, timeout=5) as client:
                await client.write(WRITE)

        start = time.monotonic()
        with mock.patch("lobsterdb._http.Answer.feed", side_effect=ValueError("PRIVATE")):
            error = self.fails(lobsterdb.UnknownOutcomeError, lambda: asyncio.run(run()))
        self.assertNotIn("PRIVATE", str(error))
        self.assertLess(time.monotonic() - start, 3)

    @both
    def test_a_number_with_a_large_exponent_is_refused(self, kind) -> None:
        # As a decimal, it would need a gigabyte when somebody writes it out.
        cases = [("decimal", "1e999999999"), ("money EUR", "1"), ("float", "1e999"),
                 ("float", "-1e999")]
        for type, number in cases:
            text = json.dumps(result([["#"]], type)).replace('"#"', number)
            with self.subTest(type=type, number=number):
                with kind(self.false(answer(text.encode())).url, MARKER) as client:
                    self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
        good = answer(result([["1.50", 1.5]], "decimal", "float"))
        with kind(self.false(good).url, MARKER) as client:
            self.assertEqual(client.query("things").rows, [[Decimal("1.50"), 1.5]])


if __name__ == "__main__":
    unittest.main()
