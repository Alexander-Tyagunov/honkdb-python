"""An error of this package can also come from a function of the program that runs in a call.

For example, a function for a signal writes a log entry with a client of its own. After a write went
out, such an error must not look like the result of this write.
"""

from __future__ import annotations

import signal
import socket
import threading
import time
from collections.abc import Callable
from unittest import mock

import lobsterdb
from lobsterdb import _call, _decode
from support import MARKER, OK, WRITE, both
from test_keys import INFO, SAVED, Base, kinds_of, refusal


def edit(client) -> object:
    return client.edit("b", 1, ["n"], lambda _: {"n": 2})


CALLS = {
    "write": lambda client: client.write(WRITE),
    "edit": edit,
    "upload_file": lambda client: client.upload_file("a", 1, "f", name="a", content=b"a"),
}


class Outside(Base):
    def closed_port(self) -> int:
        with socket.socket() as one:
            one.bind(("127.0.0.1", 0))
            return one.getsockname()[1]

    def functions(self) -> dict[str, Callable[[], object]]:
        """Functions of the program that fail with an error of this package."""
        port = self.closed_port()

        def no_server() -> None:
            with lobsterdb.Client(f"http://127.0.0.1:{port}", MARKER, retries=0) as client:
                client.query("log")

        def closed() -> None:
            client = lobsterdb.Client(f"http://127.0.0.1:{port}", MARKER)
            client.close()
            client.query("log")

        def fail(error: lobsterdb.LobsterError) -> Callable[[], object]:
            def run() -> None:
                raise error

            return run

        return {
            "no_server": no_server,
            "closed": closed,
            "timeout": fail(lobsterdb.RequestTimeout(operation="log")),
            "changed": fail(lobsterdb.RecordChangedError(operation="log")),
            "protocol": fail(lobsterdb.ProtocolError(operation="log")),
            "refused": fail(lobsterdb.BusyError(operation="log", status=503)),
            "unknown": fail(lobsterdb.UnknownOutcomeError(operation="log")),
        }

    def on_signal(self, function: Callable[[], object]) -> list[BaseException]:
        """Runs the function after each signal, and keeps its errors."""
        errors: list[BaseException] = []

        def stop(_number: int, frame: object) -> None:
            # Without the frame, nothing in the traceback says that this is a function for a signal.
            del frame
            try:
                function()
            except BaseException as error:
                errors.append(error)
                raise

        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, stop))
        return errors

    @staticmethod
    def slow() -> bytes:
        """The answer of a server that takes some time, and the signal comes before it."""
        signal.pthread_kill(threading.main_thread().ident, signal.SIGUSR1)
        time.sleep(0.2)
        return INFO

    def check(self, name: str, action: Callable[[], object], errors: list[BaseException]) -> None:
        """An open write has an unknown outcome, and the error of the program is its cause."""
        error = self.fails(lobsterdb.LobsterError, action)
        self.assertIs(type(error), lobsterdb.UnknownOutcomeError)
        self.assertEqual((error.operation, error.code), (name, "unknown_outcome"))
        self.assertIsNone(error.status)
        self.assertEqual(len(errors), 1)
        self.assertIs(error.__cause__, errors[0])
        self.assertIn(errors[0].operation, ("log", "query"))

    def test_while_the_client_waits_for_the_answer(self) -> None:
        for what, function in self.functions().items():
            for name, call in CALLS.items():
                for write_keys in (False, True):
                    errors = self.on_signal(function)
                    server = self.serve(self.slow) if name != "upload_file" else self.false(
                        lambda *_: self.slow() and OK
                    )
                    with (
                        self.subTest(what=what, name=name, write_keys=write_keys),
                        lobsterdb.Client(server.url, MARKER, write_keys=write_keys) as client,
                    ):
                        self.check(name, lambda f=call, c=client: f(c), errors)
                        writes = [one for one in server.requests if one.startswith(b"P")]
                        self.assertEqual(len(writes), 2 if name == "edit" else 1)

    def test_during_the_question_before_a_repeat(self) -> None:
        for what, function in self.functions().items():
            for name, kinds in (("write", "iWi"), ("edit", "riWi")):
                errors = self.on_signal(function)
                server = self.serve(lambda: None, SAVED, info=[INFO, self.slow])
                with (
                    self.subTest(what=what, name=name),
                    lobsterdb.Client(server.url, MARKER, write_keys=True) as client,
                ):
                    self.check(name, lambda f=CALLS[name], c=client: f(c), errors)
                self.assertEqual(kinds_of(server), kinds)

    def test_before_the_write_the_error_stays_as_it_is(self) -> None:
        for what, function in self.functions().items():
            for name, kinds in (("write", "i"), ("edit", "ri")):
                errors = self.on_signal(function)
                server = self.serve(SAVED, info=[self.slow])
                with (
                    self.subTest(what=what, name=name),
                    lobsterdb.Client(server.url, MARKER, write_keys=True) as client,
                ):
                    error = self.fails(
                        lobsterdb.LobsterError, lambda f=CALLS[name], c=client: f(c)
                    )
                    self.assertIs(error, errors[0])
                    self.assertNotEqual(error.operation, name)
                self.assertEqual(kinds_of(server), kinds)

    @both
    def test_after_record_changed_no_write_is_open(self, kind) -> None:
        for what, function in self.functions().items():
            errors = self.on_signal(function)
            server = self.serve(refusal(409, "record_changed"))
            feed = _call.Answer.feed

            def stop(answer, data, feed=feed, server=server) -> None:
                if kinds_of(server) == "rWr":
                    signal.raise_signal(signal.SIGUSR1)
                feed(answer, data)

            with (
                self.subTest(what=what),
                kind(server.url, MARKER) as client,
                mock.patch("lobsterdb._http.Answer.feed", stop),
            ):
                error = self.fails(lobsterdb.LobsterError, lambda c=client: edit(c))
                self.assertIs(error, errors[0])
            self.assertEqual(kinds_of(server), "rWr")

    @both
    def test_while_the_client_reads_a_refusal(self, kind) -> None:
        """The refusal says that nothing is saved, but the client does not know it yet."""
        for what, function in self.functions().items():
            errors = self.on_signal(function)
            server = self.serve(refusal(409, "key_reused"))
            read = _decode._object

            def stop(answer, read=read, errors=errors) -> object:
                if not errors:
                    signal.raise_signal(signal.SIGUSR1)
                return read(answer)

            with (
                self.subTest(what=what),
                kind(server.url, MARKER) as client,
                mock.patch("lobsterdb._decode._object", stop),
            ):
                self.check("write", lambda c=client: c.write(WRITE), errors)

    @both
    def test_in_the_code_of_the_client(self, kind) -> None:
        for what, function in self.functions().items():
            for name in ("write", "edit"):
                for write_keys in (False, True):
                    errors = self.on_signal(function)
                    server = self.serve(SAVED)
                    feed = _call.Answer.feed

                    def stop(answer, data, feed=feed, server=server) -> None:
                        # Only the answer to the write. The function of the program gets none.
                        if kinds_of(server).endswith("W"):
                            signal.raise_signal(signal.SIGUSR1)
                        feed(answer, data)

                    with (
                        self.subTest(what=what, name=name, write_keys=write_keys),
                        kind(server.url, MARKER, write_keys=write_keys) as client,
                        mock.patch("lobsterdb._http.Answer.feed", stop),
                    ):
                        self.check(name, lambda f=CALLS[name], c=client: f(c), errors)
                        self.assertEqual(kinds_of(server).count("W"), 1)

    @both
    def test_after_the_result_of_the_write(self, kind) -> None:
        """The signal can come when the client has its answer or its error already."""
        for place in ("finish", "failed", "leave"):
            for name in ("write", "edit"):
                errors = self.on_signal(self.functions()["timeout"])
                server = self.serve(SAVED if place == "finish" else lambda: None)
                old = getattr(_call.Call, place)

                def stop(call, *values, old=old, errors=errors) -> object:
                    if call.request.changes_data and not errors:
                        signal.raise_signal(signal.SIGUSR1)
                    return old(call, *values)

                with (
                    self.subTest(place=place, name=name),
                    kind(server.url, MARKER) as client,
                    mock.patch.object(_call.Call, place, stop),
                ):
                    self.check(name, lambda f=CALLS[name], c=client: f(c), errors)

    @both
    def test_the_function_of_edit(self, kind) -> None:
        """Nothing is sent when it runs, so its errors stay as they are."""
        for what, function in self.functions().items():
            server = self.serve(SAVED)
            with self.subTest(what=what), kind(server.url, MARKER) as client:
                runs: list[int] = []

                def change(_: object, runs=runs, function=function) -> dict[str, int]:
                    runs.append(1)
                    function()
                    return {"n": 2}

                error = self.fails(
                    lobsterdb.LobsterError, lambda c=client: c.edit("b", 1, ["n"], change)
                )
                self.assertNotEqual(error.operation, "edit")
                self.assertEqual((len(runs), kinds_of(server)), (1, "r"))

    def test_a_look_at_the_server(self) -> None:
        """An error from outside does not say that this server is down."""
        for name in ("health", "ready"):
            errors = self.on_signal(self.functions()["no_server"])
            server = self.false(lambda *_: self.slow())
            with lobsterdb.Client(server.url, MARKER) as client:
                with self.assertRaises(lobsterdb.ConnectionFailed) as caught:
                    getattr(client, name)()
            self.assertIs(caught.exception, errors[0])
            self.assertEqual(len(server.requests), 1)

    def test_a_read(self) -> None:
        errors = self.on_signal(self.functions()["no_server"])
        server = self.false(lambda *_: self.slow())
        with lobsterdb.Client(server.url, MARKER) as client:
            error = self.fails(lobsterdb.ConnectionFailed, lambda: client.query("b"))
        self.assertIs(error, errors[0])
        self.assertEqual(len(server.requests), 1)

    def test_an_error_of_the_client_itself_has_no_cause(self) -> None:
        with lobsterdb.Client(f"http://127.0.0.1:{self.closed_port()}", MARKER) as client:
            for _ in range(2):
                error = self.fails(lobsterdb.ConnectionFailed, lambda: client.write(WRITE))
                self.assertEqual((error.operation, error.__cause__), ("write", None))
