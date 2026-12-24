"""The rules of ``edit``, with a false server that answers as the test wants."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import unittest
import warnings
from unittest import mock

import lobsterdb
from lobsterdb import _edit
from support import MARKER, REQUEST_ID, Attack, FalseServer, answer, both, result, silence

SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})
CHANGED = answer({"error": {"code": "record_changed", "message": "changed", "position": 1}}, 409)
PRIVATE = "PRIVATE-7341"


def is_read(request: bytes) -> bool:
    return request.startswith(b"POST /v1/query ")


class Rules(Attack):
    def record(self, *values: object, types=("int",), columns=("n",)) -> bytes:
        row = ["1", *(values or ("1",))]
        return answer(result([row], "int", *types, columns=["id", *columns]))

    def serve(self, *writes: bytes | None, read: bytes | None = None) -> FalseServer:
        """Gives ``writes`` one after the other, and the last one again and again."""
        left = list(writes)

        def reply(request: bytes, _count: int) -> bytes | None:
            if is_read(request):
                return read or self.record()
            return left.pop(0) if len(left) > 1 else left[0]

        return self.false(reply)

    def writes_of(self, server: FalseServer) -> list[bytes]:
        return [one.partition(b"\r\n\r\n")[2] for one in server.requests if not is_read(one)]

    @both
    def test_the_requests(self, kind) -> None:
        values = ["8", "24.50", '"é\\']
        columns = ["id", "n", "d", "s"]
        kinds = ["int", "int", "decimal", "string"]
        text = json.dumps(result([["7", *values]], *kinds, columns=columns))
        # The same values, but not as Python writes them.
        text = text.replace('"8"', '"\\u0038"').replace("[[", "[ [\n ").replace(": ", " :\t")
        types = result([["7", "1.50"]], "int", "float", columns=["id", "n"])
        number = json.dumps(types).replace('"1.50"', "1.50E+0")
        cases = [
            (text, ["n", "d", "s"], r'"n":"\u0038","d":"24.50","s":"\"\u00e9\\"'),
            (number, ["n"], '"n":1.50E+0'),
        ]
        for body, fields, expected in cases:
            server = self.serve(SAVED, read=answer(body.encode()))
            with kind(server.url, MARKER) as client:
                client.edit("bills", 7, fields, lambda _: {"n": 2}, reason="why")
            [read, write] = [one.partition(b"\r\n\r\n")[2].decode() for one in server.requests]
            query = f"bills | where id = $id | select id, {', '.join(fields)}"
            self.assertEqual(
                json.loads(read), {"query": query, "params": {"id": 7}, "max_rows": 1}
            )
            whole = (
                f'{{"changes":[{{"expected":{{{expected}}},"op":"update","collection":"bills",'
                '"id":7,"record":{"n":2}}],"reason":"why"}'
            )
            self.assertEqual(write, whole)

    @both
    def test_wrong_arguments_send_nothing(self, kind) -> None:
        server = self.false(SAVED)
        with kind(server.url, MARKER) as client:
            others = [
                (1, [], self.fail),
                (1, "n", self.fail),
                (1, None, self.fail),
                (1, ["n", "s", "n"], self.fail),
                (1, ["n"], None),
                (0, ["n"], self.fail),
                ("1", ["n"], self.fail),
                (True, ["n"], self.fail),
            ]
            for arguments in others:
                with self.subTest(str(arguments)):
                    self.fails(
                        lobsterdb.ConfigError, lambda a=arguments: client.edit("bills", *a)
                    )
            for time_limit in (0, -1, "1", 3601):
                self.fails(
                    lobsterdb.ConfigError,
                    lambda t=time_limit: client.edit("b", 1, ["n"], self.fail, timeout=t),
                )
        self.assertEqual(server.connections, 0)

    @both
    def test_a_wrong_type_stops_before_the_function(self, kind) -> None:
        for type_, value in [("file", None), ("json", None), ("vector", "1"), ("", "1")]:
            server = self.serve(SAVED, read=self.record(value, types=[type_]))
            with self.subTest(type_), kind(server.url, MARKER) as client:
                self.fails(
                    lobsterdb.ConfigError, lambda c=client: c.edit("b", 1, ["n"], self.fail)
                )
                self.assertEqual(len(server.requests), 1)

    @both
    def test_a_wrong_answer_to_the_read(self, kind) -> None:
        both_ = [["1", "1"], ["1", "2"]]
        two = answer(result(both_, "int", "int", columns=["id", "n"]))
        other = answer(result([["2", "1"]], "int", "int", columns=["id", "n"]))
        without = answer(result([["1"]], "int", columns=["n"]))
        for read in (self.record(columns=["m"]), two, other, without, self.record("x")):
            server = self.serve(SAVED, read=read)
            with kind(server.url, MARKER) as client:
                self.fails(
                    lobsterdb.ProtocolError, lambda c=client: c.edit("b", 1, ["n"], self.fail)
                )
                self.assertEqual(self.writes_of(server), [])

    @both
    def test_a_lost_answer_to_the_read_is_no_unknown_outcome(self, kind) -> None:
        server = self.false(silence)
        with kind(server.url, MARKER, retries=1) as client:
            self.fails(
                lobsterdb.ConnectionFailed, lambda: client.edit("b", 1, ["n"], self.fail)
            )
        self.assertTrue(all(map(is_read, server.requests)))
        server = self.false(lambda *_: time.sleep(0.5))
        with kind(server.url, MARKER) as client:
            self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], self.fail, timeout=0.1),
            )

    @both
    def test_record_changed_starts_the_function_again(self, kind) -> None:
        server = self.serve(CHANGED, CHANGED, SAVED)
        runs = []
        with kind(server.url, MARKER) as client:
            saved = client.edit("b", 1, ["n"], lambda one: runs.append(one) or {"n": len(runs)})
        self.assertEqual((saved.change, len(runs)), (2, 3))
        self.assertEqual([is_read(one) for one in server.requests], [True, False] * 3)
        records = [json.loads(body)["changes"][0]["record"] for body in self.writes_of(server)]
        self.assertEqual(records, [{"n": 1}, {"n": 2}, {"n": 3}])

    @both
    def test_five_runs_and_their_waits(self, kind) -> None:
        server = self.serve(CHANGED, read=self.record(PRIVATE, types=["string"]))
        runs = []
        with (
            kind(server.url, MARKER) as client,
            mock.patch.object(_edit.random, "uniform", side_effect=lambda *_: 0) as chance,
        ):
            error = self.fails(
                lobsterdb.RecordChangedError,
                lambda: client.edit("b", 1, ["n"], lambda _: runs.append(1) or {"n": PRIVATE}),
            )
        self.assertEqual((len(runs), len(self.writes_of(server))), (5, 5))
        waits = [call.args[1] for call in chance.call_args_list]
        self.assertEqual(waits, [0.02, 0.04, 0.08, 0.16])
        self.assertEqual((error.code, error.operation), ("record_changed", "edit"))
        everything = [str(error), repr(error), repr(vars(error)), self.variables_of(error)]
        self.assertNotIn(PRIVATE, "".join(everything))

    @both
    def test_a_lost_answer_to_the_write_ends_it(self, kind) -> None:
        # The next answer would be record_changed. It would prove nothing.
        half = CHANGED[:-5]
        proxy = answer({"error": {"code": "record_changed", "message": "x"}}, 409, is_lobster=False)
        for name, lost in {"closed": None, "half": half, "proxy": proxy}.items():
            left, runs = [lost, CHANGED], []

            def reply(request: bytes, _count: int, left=left) -> bytes | None:
                return self.record() if is_read(request) else left.pop(0)

            def cut(connection, left=left) -> None:
                if len(left) == 1:
                    connection.close()

            server = self.false(reply, extra=cut)
            with self.subTest(name), kind(server.url, MARKER, retries=5) as client:
                self.fails(
                    lobsterdb.UnknownOutcomeError,
                    lambda c=client, r=runs: c.edit(
                        "b", 1, ["n"], lambda _: r.append(1) or {"n": 2}
                    ),
                )
                self.assertEqual((len(runs), len(left)), (1, 1))

    @both
    def test_an_answer_with_a_wrong_check_value_is_no_record_changed(self, kind) -> None:
        wrong = CHANGED.replace(
            b"\r\n", b"\r\nLobster-Request-Check: " + REQUEST_ID.encode() + b"\r\n", 1
        )
        runs = []
        server = self.serve(wrong)
        with kind(server.url, MARKER) as client:
            self.fails(
                lobsterdb.UnknownOutcomeError,
                lambda: client.edit("b", 1, ["n"], lambda _: runs.append(1) or {"n": 2}),
            )
        self.assertEqual((len(runs), len(self.writes_of(server))), (1, 1))

    @both
    def test_an_error_of_the_function_ends_it(self, kind) -> None:
        for error in (
            ValueError("mine"),
            KeyboardInterrupt(),
            lobsterdb.RecordChangedError(operation="write"),
            lobsterdb.BusyError(),
        ):
            server, runs = self.serve(SAVED), []

            def change(_: object, error=error, runs=runs) -> None:
                runs.append(1)
                raise error

            with self.subTest(repr(error)), kind(server.url, MARKER) as client:
                caught = None
                try:
                    client.edit("b", 1, ["n"], change)
                except BaseException as found:
                    caught = found
                self.assertIs(caught, error)
                self.assertEqual((len(runs), len(server.requests)), (1, 1))

    @both
    def test_what_the_function_returns(self, kind) -> None:
        async def later(_: object) -> dict[str, int]:
            return {"n": 2}

        wrong = {
            "another field": lambda _: {"n": 1, PRIVATE: 1},
            "the id": lambda _: {"id": 1},
            "no name": lambda _: {1: 1},
            "a list": lambda _: [("n", 1)],
            "a text": lambda _: "n",
            "true": lambda _: True,
            "zero": lambda _: 0,
            "a coroutine": later,
            "no value of JSON": lambda _: {"n": object()},
            "too much": lambda _: {"n": "x" * (4 << 20)},
        }
        server = self.serve(SAVED)
        with kind(server.url, MARKER) as client, warnings.catch_warnings():
            warnings.simplefilter("error")
            for name, change in wrong.items():
                with self.subTest(name):
                    error = self.fails(
                        lobsterdb.ConfigError, lambda c=change: client.edit("b", 1, ["n"], c)
                    )
                    self.assertEqual(error.operation, "edit")
                    self.assertNotIn(PRIVATE, str(error))
            for change in (lambda _: None, lambda _: {}, dict.clear):
                self.assertIsNone(client.edit("b", 1, ["n"], change))
        self.assertEqual(self.writes_of(server), [])

    @both
    def test_the_time_limit_is_for_all_runs(self, kind) -> None:
        def slow(_: object) -> dict[str, int]:
            time.sleep(0.15)
            return {"n": 2}

        server = self.serve(CHANGED)
        with kind(server.url, MARKER) as client:
            start = time.monotonic()
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], slow, timeout=0.4),
            )
            self.assertLess(time.monotonic() - start, 1)
            self.assertIn("nothing was saved", str(error))
            self.assertLess(len(self.writes_of(server)), 4)
        # The next wait would be longer than the time that is left.
        server = self.serve(CHANGED)
        with (
            kind(server.url, MARKER) as client,
            mock.patch.object(_edit.random, "uniform", return_value=30.0),
        ):
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], lambda _: {"n": 2}, timeout=5),
            )
            self.assertIn("nothing was saved", str(error))
        self.assertEqual(len(self.writes_of(server)), 1)

    def test_a_cancellation_works_during_and_between_the_runs(self) -> None:
        async def cancel(server: FalseServer, count: int) -> asyncio.CancelledError:
            async with lobsterdb.AsyncClient(server.url, MARKER) as client:
                task = asyncio.create_task(client.edit("b", 1, ["n"], lambda _: {"n": 2}))
                while len(server.requests) < count:
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError as error:
                    self.check_no_token(error)
                    return error
                raise AssertionError("not cancelled")

        with mock.patch.object(_edit.random, "uniform", return_value=30.0):
            server = self.serve(CHANGED)
            error = asyncio.run(cancel(server, 2))
            self.assertEqual(len(server.requests), 2)
            self.assertFalse(hasattr(error, "__notes__"))
        slow = self.false(lambda one, _: self.record() if is_read(one) else time.sleep(1))
        error = asyncio.run(cancel(slow, 2))
        self.assertEqual(error.__notes__, ["edit: unknown_outcome"])
        slow = self.false(lambda *_: time.sleep(1))
        error = asyncio.run(cancel(slow, 1))
        self.assertFalse(hasattr(error, "__notes__"))

    def test_both_clients_have_the_same_arguments(self) -> None:
        [one, two] = [
            inspect.signature(kind.edit) for kind in (lobsterdb.Client, lobsterdb.AsyncClient)
        ]
        self.assertEqual(one, two)


if __name__ == "__main__":
    unittest.main()
