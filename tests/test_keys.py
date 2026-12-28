"""A write with a key goes out again after a lost answer, and only then.

After each case, the tests look at the requests of the server and at what the program was told.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import signal
import socket
import threading
import time
import traceback
import unittest
from collections.abc import Callable
from unittest import mock

import honkdb
from honkdb import _call, _clock
from support import MARKER, WRITE, Attack, FalseServer, answer, both, result, silence

KEY = re.compile(rb"\r\nIdempotency-Key: ([^\r\n]*)\r\n")
SAVED = answer({"committed": True, "inserted_ids": ["7"], "change": 2})
REPEATED = answer(
    {"committed": True, "inserted_ids": ["0", "8"], "change": 2, "defaults_complete": False},
    200,
    "Honk-Replayed: yes",
)
RECORD = answer(result([["1", "1"]], "int", "int", columns=["id", "n"]))
# A false value is there, so the server does not add the right one.
PROXY = b"HTTP/1.1 %d X\r\nContent-Length: 0\r\n\r\n"

Reply = Callable[[bytes, int], bytes | None]


def refusal(status: int, code: str) -> bytes:
    return answer({"error": {"code": code, "message": "x"}}, status)


def info(seconds: int | None = 3600, **more: object) -> bytes:
    keys = None if seconds is None else {"seconds": seconds}
    return answer({"name": "honkdb", "idempotency": keys, **more})


def is_info(request: bytes) -> bool:
    return request.startswith(b"GET /v1/info ")


def is_write(request: bytes) -> bool:
    return request.startswith(b"POST /v1/write ")


def kinds_of(server: FalseServer) -> str:
    return "".join(
        "i" if is_info(one) else "W" if is_write(one) else "r" for one in server.requests
    )


def keys_of(server: FalseServer) -> list[bytes]:
    return [key for one in server.requests if is_write(one) for key in KEY.findall(one)]


class Clock:
    """The two clocks of the client. ``steady`` and ``wall`` are added to the true ones."""

    def __init__(self) -> None:
        self.steady = self.wall = 0.0

    def now(self) -> _clock.Moment:
        return _clock.Moment(time.monotonic() + self.steady, time.time() + self.wall)


class Base(Attack):
    def serve(self, *writes: object, info: object = None, read: bytes = RECORD) -> FalseServer:
        """Gives the answers one after the other, and the last one again and again.

        An answer can be a function, which runs first. A proxy gives an answer without the value.
        """
        left = {"i": list(info or [INFO]), "W": list(writes)}

        def reply(request: bytes, _count: int) -> bytes | None:
            if not is_info(request) and not is_write(request):
                return read
            answers = left["i" if is_info(request) else "W"]
            found = answers.pop(0) if len(answers) > 1 else answers[0]
            return found() if callable(found) else found

        return self.false(reply)

    def clock(self) -> Clock:
        clock = Clock()
        patch = mock.patch.object(_clock, "now", clock.now)
        patch.start()
        self.addCleanup(patch.stop)
        return clock

    def unknown(self, action: Callable[[], object]) -> honkdb.HonkError:
        error = self.fails(honkdb.UnknownOutcomeError, action)
        self.assertIsNone(error.status)
        return error


class Keys(Base):
    @both
    def test_without_the_option_there_is_one_request(self, kind) -> None:
        for reply in (silence, SAVED):
            server = self.false(reply)
            with kind(server.url, MARKER) as client:
                if reply is SAVED:
                    self.assertFalse(client.write(WRITE).replayed)
                else:
                    self.unknown(lambda c=client: c.write(WRITE))
            self.assertEqual((kinds_of(server), keys_of(server)), ("W", []))

    @both
    def test_the_repeat(self, kind) -> None:
        server = self.serve(lambda: None, REPEATED)
        with kind(server.url, MARKER, write_keys=True) as client:
            saved = client.write(WRITE)
        self.assertTrue(saved.replayed)
        self.assertEqual((saved.inserted_ids, saved.defaults), ([None, 8], []))
        self.assertFalse(saved.defaults_complete)
        self.assertEqual(kinds_of(server), "iWiW")
        one, two = (request for request in server.requests if is_write(request))
        self.assertEqual(one.partition(b"\r\n\r\n")[2], two.partition(b"\r\n\r\n")[2])
        [first, second] = keys_of(server)
        self.assertEqual(first, second)
        self.assertRegex(first, rb"\A[A-Za-z0-9_-]{22}\Z")
        checks = re.findall(rb"Honk-Request-Check: (\S+)", b"".join(server.requests))
        self.assertEqual(len(set(checks)), 4)
        # The repeat has a connection of its own, and not the one of the question.
        self.assertEqual(server.connections, 3)

    @both
    def test_an_answer_that_ends_too_early(self, kind) -> None:
        ends = iter([SAVED[:-5], SAVED])

        def reply(request: bytes, _: int) -> bytes | None:
            return INFO if is_info(request) else next(ends)

        # The connection ends after each answer, so the first one is not complete.
        # With a used connection, the write could go out just before the server closes it.
        server = self.false(reply, extra=lambda one: one.shutdown(2))
        options = {"write_keys": True, "reuse_connections": False}
        with kind(server.url, MARKER, **options) as client:
            self.assertEqual(client.write(WRITE).inserted_ids, [7])
        self.assertEqual(kinds_of(server), "iWiW")

    @both
    def test_an_answer_without_the_value_of_the_request(self, kind) -> None:
        for status in (200, 302, 400, 409, 500, 502, 503, 504):
            left = [PROXY % status, SAVED]

            def reply(request: bytes, _: int, left=left) -> bytes | None:
                if is_info(request):
                    return self.right(request, INFO)
                found = left.pop(0)
                return found if len(left) else self.right(request, found)

            server = self.false(reply, has_check=False)
            with self.subTest(status=status), kind(server.url, MARKER, write_keys=True) as client:
                self.assertEqual(client.write(WRITE).change, 2)
                self.assertEqual(kinds_of(server), "iWiW")

    @staticmethod
    def right(request: bytes, data: bytes) -> bytes:
        [value] = re.findall(rb"Honk-Request-Check: (\S+)", request)
        head, line, rest = data.partition(b"\r\n")
        return head + line + b"Honk-Request-Check: " + value + line + rest

    @both
    def test_an_answer_with_the_value_ends_it(self, kind) -> None:
        cases = [
            (refusal(409, "key_reused"), honkdb.RequestError, "key_reused"),
            (refusal(503, "busy"), honkdb.BusyError, "busy"),
            (refusal(507, "disk_full"), honkdb.ServerError, "disk_full"),
            (refusal(401, "unauthorized"), honkdb.AuthError, "unauthorized"),
            (refusal(500, "internal"), honkdb.UnknownOutcomeError, "unknown_outcome"),
            (answer(b"{", 200), honkdb.UnknownOutcomeError, "unknown_outcome"),
            (answer({}, 502, is_honk=False), honkdb.UnknownOutcomeError, "unknown_outcome"),
        ]
        for data, error_kind, code in cases:
            server = self.serve(data)
            with self.subTest(code=code), kind(server.url, MARKER, write_keys=True) as client:
                error = self.fails(error_kind, lambda c=client: c.write(WRITE))
                self.assertEqual((type(error), error.code), (error_kind, code))
                self.assertEqual(kinds_of(server), "iW")

    @both
    def test_after_a_lost_answer_only_a_success_counts(self, kind) -> None:
        for status, code in (
            (401, "unauthorized"),
            (409, "record_changed"),
            (409, "key_reused"),
            (503, "busy"),
            (500, "internal"),
        ):
            server = self.serve(lambda: None, refusal(status, code))
            with self.subTest(code=code), kind(server.url, MARKER, write_keys=True) as client:
                error = self.unknown(lambda c=client: c.write(WRITE))
                self.assertNotIn(code, str(error))
                self.assertIsNone(error.server_message())
                self.assertEqual(kinds_of(server), "iWiW")

    @both
    def test_there_are_three_tries(self, kind) -> None:
        server = self.serve(lambda: None)
        with kind(server.url, MARKER, write_keys=True) as client:
            self.unknown(lambda: client.write(WRITE))
        self.assertEqual(kinds_of(server), "iWiWiW")
        self.assertEqual(len(set(keys_of(server))), 1)

    @both
    def test_a_silent_server_gets_no_repeat(self, kind) -> None:
        server = self.serve(lambda: time.sleep(1))
        with kind(server.url, MARKER, write_keys=True) as client:
            error = self.unknown(lambda: client.write(WRITE, timeout=0.3))
        self.assertEqual(error.reason, "timeout")
        self.assertEqual(kinds_of(server), "iW")

    @both
    def test_a_server_without_keys(self, kind) -> None:
        nothing = answer({"name": "honkdb"})
        empty = answer({"idempotency": {}})
        for data in (
            info(None),
            nothing,
            empty,
            refusal(404, "not_found"),
            refusal(403, "not_allowed"),
        ):
            server = self.serve(SAVED, lambda: None, info=[data])
            with kind(server.url, MARKER, write_keys=True) as client:
                self.assertEqual(client.write(WRITE).change, 2)
                self.unknown(lambda c=client: c.write(WRITE))
            # The client asks one time, sends no key and repeats nothing.
            self.assertEqual((kinds_of(server), keys_of(server)), ("iWW", []))

    @both
    def test_other_members_of_the_question_do_not_count(self, kind) -> None:
        odd = {"version": None, "schema_changes": "x", "limits": [], "name": 5, "new": {"a": 1}}
        for more in (odd, {}):
            data = answer({"idempotency": {"seconds": 3600}} | more)
            server = self.serve(SAVED, info=[data])
            with kind(server.url, MARKER, write_keys=True) as client:
                self.assertEqual(client.write(WRITE).change, 2)
            self.assertEqual((kinds_of(server), len(keys_of(server))), ("iW", 1))

    @both
    def test_an_error_of_the_question_sends_no_write(self, kind) -> None:
        for data, error_kind in (
            (refusal(401, "unauthorized"), honkdb.AuthError),
            (refusal(500, "internal"), honkdb.ServerError),
            (info(0), honkdb.ProtocolError),
            (answer({"idempotency": {"seconds": "3600"}}), honkdb.ProtocolError),
            (answer({"idempotency": True}), honkdb.ProtocolError),
        ):
            server = self.serve(SAVED, info=[data, INFO])
            with kind(server.url, MARKER, write_keys=True) as client:
                error = self.fails(error_kind, lambda c=client: c.write(WRITE))
                self.assertEqual((type(error), error.operation), (error_kind, "write"))
                self.assertEqual(kinds_of(server), "i")
                # The error is not kept.
                self.assertEqual(client.write(WRITE).change, 2)
            self.assertEqual(kinds_of(server), "iiW")

    @both
    def test_the_question_before_a_repeat(self, kind) -> None:
        for data in (info(None), refusal(404, "not_found"), refusal(500, "internal")):
            server = self.serve(lambda: None, SAVED, info=[INFO, data])
            with kind(server.url, MARKER, write_keys=True) as client:
                self.unknown(lambda c=client: c.write(WRITE))
            self.assertEqual(kinds_of(server), "iWi")
        server = self.serve(lambda: None, SAVED, info=[INFO, info(instance="f" * 32)])
        with kind(server.url, MARKER, write_keys=True) as client:
            self.assertEqual(client.write(WRITE).change, 2)

    @both
    def test_only_a_write_has_a_key(self, kind) -> None:
        server = self.false(refusal(400, "invalid_request"))
        with kind(server.url, MARKER, write_keys=True) as client:
            for call in (
                lambda: client.dry_run(WRITE),
                lambda: client.upload_file("a", 1, "f", name="a", content=b"a"),
                client.backup,
            ):
                self.fails(honkdb.RequestError, call)
        self.assertEqual(len(server.requests), 3)
        self.assertNotIn(b"Idempotency-Key", b"".join(server.requests))

    @both
    def test_edit(self, kind) -> None:
        changed = refusal(409, "record_changed")
        runs: list[object] = []
        server = self.serve(changed, lambda: None, REPEATED)
        with kind(server.url, MARKER, write_keys=True) as client:
            saved = client.edit("b", 1, ["n"], lambda one: runs.append(one) or {"n": len(runs)})
        self.assertTrue(saved.replayed)
        # The lost answer does not start the function again.
        self.assertEqual((len(runs), kinds_of(server)), (2, "riWrWiW"))
        one, two, three = keys_of(server)
        self.assertNotEqual(one, two)
        self.assertEqual(two, three)

        runs.clear()
        server = self.serve(lambda: None, changed)
        with kind(server.url, MARKER, write_keys=True) as client:
            self.unknown(
                lambda: client.edit("b", 1, ["n"], lambda one: runs.append(one) or {"n": 2})
            )
        self.assertEqual((len(runs), kinds_of(server)), (1, "riWiW"))

    @both
    def test_no_random_values(self, kind) -> None:
        for name in ("token_urlsafe", "token_hex"):
            server = self.serve(SAVED)
            with kind(server.url, MARKER, write_keys=True) as client:
                client.write(WRITE)
                with mock.patch.object(secrets, name, side_effect=NotImplementedError):
                    error = self.fails(honkdb.ConfigError, lambda c=client: c.write(WRITE))
                self.assertEqual(error.code, "no_random_values")
            self.assertEqual(kinds_of(server), "iW")

    @both
    def test_no_error_shows_the_key(self, kind) -> None:
        for last in (lambda: None, refusal(500, "internal")):
            server = self.serve(lambda: None, last)
            with kind(server.url, MARKER, write_keys=True) as client:
                error = self.unknown(lambda c=client: c.write(WRITE))
                key = keys_of(server)[0].decode()
                shown = [repr(client), repr(error), str(error), str(vars(error))]
                shown += traceback.format_exception(error)
                shown.append(self.variables_of(error))
            self.assertNotIn(key, "".join(shown))
            self.assertIsNone(error.__context__)

    def test_a_cancellation_gets_no_repeat(self) -> None:
        async def cancel(server: FalseServer, kinds: str) -> asyncio.CancelledError:
            async with honkdb.AsyncClient(server.url, MARKER, write_keys=True) as client:
                task = asyncio.create_task(client.write(WRITE))
                while kinds_of(server) != kinds:
                    await asyncio.sleep(0.001)
                await asyncio.sleep(0.02)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError as error:
                    self.check_no_token(error)
                    return error
                raise AssertionError("not cancelled")

        def slow() -> None:
            time.sleep(0.5)

        note = ["write: unknown_outcome"]
        for server, kinds, notes in (
            (self.serve(SAVED, info=[slow]), "i", []),
            (self.serve(slow), "iW", note),
            (self.serve(lambda: None, SAVED, info=[INFO, slow]), "iWi", note),
            (self.serve(lambda: None, slow), "iWiW", note),
        ):
            error = asyncio.run(cancel(server, kinds))
            self.assertEqual(getattr(error, "__notes__", []), notes)
            self.assertEqual(kinds_of(server), kinds)

    def test_an_interrupt_gets_no_repeat(self) -> None:
        server = self.serve(lambda: None, SAVED)
        with (
            honkdb.Client(server.url, MARKER, write_keys=True) as client,
            mock.patch("honkdb._sync.time.sleep", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt) as caught,
        ):
            client.write(WRITE)
        self.assertEqual(kinds_of(server), "iW")
        self.assertEqual(caught.exception.__notes__, ["write: unknown_outcome"])

    def raise_on_signal(self, error: BaseException) -> None:
        def stop(_number: int, _frame: object) -> None:
            raise error

        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, stop))

    def check_stop(self, error: BaseException, action: Callable[[], object], notes: object) -> None:
        # assertRaises would remove the traceback.
        found = None
        try:
            action()
        except BaseException as stop:
            found = stop
            self.assertNotIn(MARKER, self.variables_of(stop))
        self.assertIs(found, error)
        self.assertEqual(getattr(error, "__notes__", []), notes)

    def test_an_error_after_a_signal_gets_no_repeat(self) -> None:
        def slow() -> None:
            signal.pthread_kill(threading.main_thread().ident, signal.SIGUSR1)
            time.sleep(0.2)

        note = ["write: unknown_outcome"]
        cases = (
            (True, [SAVED], [slow], "i", []),
            (True, [slow], [INFO], "iW", note),
            (True, [lambda: None, SAVED], [INFO, slow], "iWi", note),
            (True, [lambda: None, slow], [INFO], "iWiW", note),
            (False, [slow], [INFO], "W", note),
        )
        # The last three look like an error of the connection.
        for kind in (KeyboardInterrupt, LookupError, TimeoutError, ConnectionResetError, OSError):
            for write_keys, writes, infos, kinds, notes in cases:
                error = kind("stop")
                self.raise_on_signal(error)
                server = self.serve(*writes, info=infos)
                with (
                    self.subTest(kind=kind, kinds=kinds),
                    honkdb.Client(server.url, MARKER, write_keys=write_keys) as client,
                ):
                    self.check_stop(error, lambda c=client: c.write(WRITE), notes)
                    self.assertEqual(kinds_of(server), kinds)

    @both
    def test_an_error_after_a_signal_in_the_code_of_the_client(self, kind) -> None:
        def stop(*_: object, **__: object) -> None:
            signal.raise_signal(signal.SIGUSR1)

        is_sync = kind is honkdb.Client
        connect = "_sync.socket.socket.connect" if is_sync else "_async.AsyncClient._connect"
        for place, kinds, notes in (
            (f"honkdb.{connect}", "", []),
            ("honkdb._http.Answer.feed", "W", ["write: unknown_outcome"]),
        ):
            for error in (LookupError("stop"), TimeoutError("stop"), ConnectionResetError("stop")):
                self.raise_on_signal(error)
                server = self.serve(SAVED)
                with kind(server.url, MARKER) as client, mock.patch(place, stop):
                    self.check_stop(error, lambda c=client: c.write(WRITE), notes)
                self.assertEqual(kinds_of(server), kinds)

    @both
    def test_an_error_after_a_signal_closes_a_new_connection(self, kind) -> None:
        # The list keeps the sockets, so that Python does not close them on its own.
        seen: list[socket.socket] = []

        def connect(found: socket.socket, _address: object) -> None:
            seen.append(found)
            signal.raise_signal(signal.SIGUSR1)

        async def sock_connect(_loop: object, found: socket.socket, _address: object) -> None:
            connect(found, None)

        loop = asyncio.SelectorEventLoop
        is_sync = kind is honkdb.Client
        with (
            mock.patch("honkdb._sync.socket.socket.connect", connect)
            if is_sync
            else mock.patch.object(loop, "sock_connect", sock_connect)
        ):
            for error in (LookupError("stop"), ConnectionResetError("stop")):
                self.raise_on_signal(error)
                server = self.serve(SAVED)
                with self.subTest(error), kind(server.url, MARKER) as client:
                    self.check_stop(error, lambda c=client: c.write(WRITE), [])
        self.assertEqual([one.fileno() for one in seen], [-1, -1])

    def test_after_a_signal_the_client_tries_no_other_address(self) -> None:
        error = ConnectionResetError("stop")
        self.raise_on_signal(error)
        connects: list[object] = []

        def connect(*_: object) -> None:
            connects.append(1)
            signal.raise_signal(signal.SIGUSR1)

        server = self.serve(SAVED)
        place = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 1))
        with (
            honkdb.Client(server.url, MARKER) as client,
            mock.patch("honkdb._sync._find", lambda *_: [place, place]),
            mock.patch("honkdb._sync.socket.socket.connect", connect),
        ):
            self.check_stop(error, lambda: client.write(WRITE), [])
        self.assertEqual(len(connects), 1)

    def test_an_error_after_a_signal_during_a_read_has_no_note(self) -> None:
        error = TimeoutError("stop")
        self.raise_on_signal(error)

        def slow(_request: bytes, _: int) -> bytes:
            signal.pthread_kill(threading.main_thread().ident, signal.SIGUSR1)
            time.sleep(0.2)
            return RECORD

        server = self.false(slow)
        with honkdb.Client(server.url, MARKER) as client:
            self.check_stop(error, lambda: client.query("b"), [])
        self.assertEqual(len(server.requests), 1)

    def test_the_forms_of_a_function_for_a_signal(self) -> None:
        class Stop:
            def __call__(self, _number: int, _frame: object) -> None:
                raise TimeoutError("object")

            def method(self, *_: object) -> None:
                raise TimeoutError("method")

        for stop in (Stop(), Stop().method, lambda _number, _frame: Stop()(0, None)):
            old = signal.signal(signal.SIGUSR1, stop)
            self.addCleanup(signal.signal, signal.SIGUSR1, old)
            try:
                signal.raise_signal(signal.SIGUSR1)
            except TimeoutError as error:
                self.assertTrue(_call.is_of_program(error))
        try:
            socket.create_connection(("127.0.0.1", 1), 1)
        except OSError as error:
            self.assertFalse(_call.is_of_program(error))

    def test_an_interrupt_without_keys_has_the_note(self) -> None:
        stop = mock.patch("honkdb._sync._Connection.exchange", side_effect=KeyboardInterrupt)
        server = self.serve(SAVED)
        with honkdb.Client(server.url, MARKER) as client, stop:
            for call, notes in (
                (lambda: client.write(WRITE), ["write: unknown_outcome"]),
                (lambda: client.query("b"), []),
                (lambda: client.dry_run(WRITE), []),
            ):
                with self.assertRaises(KeyboardInterrupt) as caught:
                    call()
                self.assertEqual(getattr(caught.exception, "__notes__", []), notes)


class Clocks(Base):
    """The computer can sleep between two steps. Then one clock stands still."""

    def moved(self, clock: Clock, data: object, **by: float) -> Callable[[], object]:
        def move() -> object:
            for name, value in by.items():
                setattr(clock, name, value)
            return data

        return move

    @both
    def test_a_repeat(self, kind) -> None:
        for by, is_repeated in (
            ({}, True),
            ({"wall": 5.0, "steady": 5.0}, True),
            ({"wall": 1801.0}, False),
            ({"steady": 1801.0}, False),
            ({"wall": -60.0}, False),
        ):
            # Between the write and its answer, or between the question and the repeat.
            for place in (0, 1):
                clock = self.clock()
                move = self.moved(clock, INFO if place else None, **by)
                writes = [lambda: None, REPEATED] if place else [move, REPEATED]
                server = self.serve(*writes, info=[INFO, move] if place else None)
                with (
                    self.subTest(by=by, place=place),
                    kind(server.url, MARKER, write_keys=True, timeout=3600) as client,
                ):
                    if is_repeated:
                        self.assertTrue(client.write(WRITE).replayed)
                    else:
                        self.unknown(lambda c=client: c.write(WRITE))
                    self.assertEqual(kinds_of(server), "iWiW" if is_repeated else "iWi")

    @both
    def test_the_time_limit_of_the_call(self, kind) -> None:
        clock = self.clock()
        server = self.serve(self.moved(clock, None, wall=61.0), SAVED)
        with kind(server.url, MARKER, write_keys=True, timeout=60) as client:
            self.unknown(lambda: client.write(WRITE))
        self.assertEqual(kinds_of(server), "iWi")

    @both
    def test_before_the_first_try(self, kind) -> None:
        for by in ({"wall": 61.0}, {"steady": 61.0}):
            for answer_of in (INFO, info(None)):
                clock = self.clock()
                server = self.serve(SAVED, info=[self.moved(clock, answer_of, **by)])
                with kind(server.url, MARKER, write_keys=True, timeout=60) as client:
                    error = self.fails(
                        honkdb.RequestTimeout, lambda c=client: c.write(WRITE)
                    )
                self.assertIn("nothing was sent", str(error))
                self.assertEqual(kinds_of(server), "i")
        clock = self.clock()
        server = self.serve(SAVED, info=[self.moved(clock, INFO, wall=-3600.0)])
        with kind(server.url, MARKER, write_keys=True, timeout=60) as client:
            self.assertEqual(client.write(WRITE).change, 2)

    @both
    def test_edit_after_a_sleep(self, kind) -> None:
        clock = self.clock()
        server = self.serve(SAVED)
        with kind(server.url, MARKER, write_keys=True, timeout=60) as client:
            error = self.fails(
                honkdb.RequestTimeout,
                lambda: client.edit(
                    "b", 1, ["n"], lambda _: setattr(clock, "wall", 61.0) or {"n": 2}
                ),
            )
        self.assertIn("nothing was saved", str(error))
        self.assertEqual(kinds_of(server), "r")

    @both
    def test_how_long_the_answer_is_kept(self, kind) -> None:
        for by, kinds in (
            ({"wall": 599.0, "steady": 599.0}, "iWW"),
            ({"wall": 601.0}, "iWiW"),
            ({"steady": 601.0}, "iWiW"),
            ({"wall": -60.0}, "iWiW"),
        ):
            clock = self.clock()
            server = self.serve(SAVED)
            with kind(server.url, MARKER, write_keys=True) as client:
                client.write(WRITE)
                self.moved(clock, None, **by)()
                client.write(WRITE)
            self.assertEqual(kinds_of(server), kinds, by)


class WithoutKeys(Base):
    """Also without keys, both clocks count for each request."""

    def sleep_after_the_start(self, **by: float) -> None:
        clock = Clock()
        seen: list[int] = []

        def now() -> _clock.Moment:
            seen.append(1)
            if len(seen) == 2:
                for name, value in by.items():
                    setattr(clock, name, value)
            return clock.now()

        patch = mock.patch.object(_clock, "now", now)
        patch.start()
        self.addCleanup(patch.stop)

    @both
    def test_a_late_request_does_not_go_out(self, kind) -> None:
        calls = {
            "write": lambda c: c.write(WRITE),
            "dry_run": lambda c: c.dry_run(WRITE),
            "upload_file": lambda c: c.upload_file("a", 1, "f", name="a", content=b"a"),
            "backup": lambda c: c.backup(),
            "remember": lambda c: c.remember("a", "b"),
            "forget": lambda c: c.forget(1, 1),
            "recall": lambda c: c.recall(),
            "try_pattern": lambda c: c.try_pattern("a"),
            "schema": lambda c: c.schema(),
            "export": lambda c: c.export("b", timeout=60),
            "load": lambda c: c.load(WRITE),
            "dry_run_load": lambda c: c.dry_run_load(WRITE),
            "query": lambda c: c.query("b"),
            "edit": lambda c: c.edit("b", 1, ["n"], lambda _: {"n": 2}),
        }
        for name, call in calls.items():
            for by in ({"wall": 61.0}, {"steady": 61.0}):
                server = self.serve(SAVED)
                self.sleep_after_the_start(**by)
                with (
                    self.subTest(name=name, by=by),
                    kind(server.url, MARKER, timeout=60, file_timeout=60) as client,
                ):
                    error = self.fails(honkdb.RequestTimeout, lambda f=call, c=client: f(c))
                    self.assertIs(type(error), honkdb.RequestTimeout)
                    self.assertEqual(error.operation, name)
                    self.assertIn("nothing was", str(error))
                self.assertEqual((server.requests, server.received), ([], b""))

    @both
    def test_a_clock_that_went_back_stops_nothing(self, kind) -> None:
        server = self.serve(SAVED)
        self.sleep_after_the_start(wall=-3600.0)
        with kind(server.url, MARKER, timeout=60) as client:
            self.assertEqual(client.write(WRITE).change, 2)
        self.assertEqual(kinds_of(server), "W")

    @both
    def test_a_read_that_is_late_is_not_sent_again(self, kind) -> None:
        clock = self.clock()

        def close(_request: bytes, _: int) -> None:
            clock.wall = 61.0

        server = self.false(close)
        with kind(server.url, MARKER, timeout=60) as client:
            error = self.fails(honkdb.RequestTimeout, lambda: client.query("b"))
        # It went out one time, so the error does not say that nothing was sent.
        self.assertNotIn("nothing", str(error))
        self.assertEqual(len(server.requests), 1)

    @both
    def test_edit_after_a_sleep(self, kind) -> None:
        clock = self.clock()
        server = self.serve(SAVED)

        def change(_: object) -> dict[str, int]:
            clock.wall = 61.0
            return {"n": 2}

        with kind(server.url, MARKER, timeout=60) as client:
            error = self.fails(honkdb.RequestTimeout, lambda: client.edit("b", 1, ["n"], change))
        self.assertIn("nothing was saved", str(error))
        self.assertEqual(kinds_of(server), "r")


INFO = info()
assert json.loads(INFO.partition(b"\r\n\r\n")[2])["idempotency"] == {"seconds": 3600}


if __name__ == "__main__":
    unittest.main()
