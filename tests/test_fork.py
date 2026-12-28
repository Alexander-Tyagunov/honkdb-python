"""A function for a signal can copy the process in the middle of a call.

Only the first process goes on with the call. The copy must not touch its connection.
"""

import asyncio
import contextlib
import hashlib
import logging
import os
import random
import resource
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import honkdb
import test_tls
from honkdb import _fork
from support import MARKER, OK, WRITE, Attack, answer, make_certificates, result
from test_signals import INFO, PACKAGE, SAVED

NAME = "Content-Disposition: attachment; filename*=UTF-8''a.txt"
FILE = answer(b"x" * 300_000, 200, NAME, kind="application/octet-stream")
RECORD = answer(result([["1", "1"]], "int", "int", columns=["id", "n"]))

WAITS = "the copy waits"


def is_write(request: bytes) -> bool:
    return request.startswith(b"POST /v1/write ")


@unittest.skipUnless(hasattr(os, "fork"), "needs fork")
class Fork(Attack):
    context = test_tls.Tls.context

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory(prefix="honk-sdk-")
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        make_certificates(cls.folder)

    def setUp(self) -> None:
        self.copy = 0
        self.can_wait = False
        self.main = threading.main_thread().ident
        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, self.fork))
        found = warnings.catch_warnings()
        found.__enter__()
        self.addCleanup(found.__exit__, None, None, None)
        # Python warns about a fork in a program with threads.
        warnings.simplefilter("ignore", DeprecationWarning)

    def fork(self, *_: object) -> None:
        if self.copy:
            return
        self.copy = os.fork() or -1
        if self.copy == -1:
            sys.settrace(None)
            # The copy must not live for ever when a test fails.
            signal.signal(signal.SIGALRM, self.stop if self.can_wait else signal.SIG_DFL)
            signal.alarm(1 if self.can_wait else 20)

    def stop(self, *_: object) -> None:
        """Ends a copy that waits for ever, and tells it to the first process."""
        os.write(self.start, WAITS.encode())
        os._exit(0)

    def signal(self) -> None:
        signal.pthread_kill(self.main, signal.SIGUSR1)

    def both(self, action) -> tuple[str, str]:
        """Runs it, and returns what the first process and its copy got."""
        self.copy = 0
        end, start = os.pipe()
        self.start = start
        try:
            text = f"value {action()}"
        except BaseException as error:
            text = f"{type(error).__name__} {getattr(error, 'code', None)} {error}"
        if self.copy == -1:
            with contextlib.suppress(BaseException):
                os.write(start, text.encode()[:4000])
            os._exit(0)
        os.close(start)
        with os.fdopen(end, "rb") as pipe:
            other = pipe.read().decode()
        if self.copy:
            self.assertEqual(os.waitpid(self.copy, 0)[1], 0)
        return text, other

    def in_copy(self, action) -> str:
        """Runs it in a copy of the process, and returns its value or its error."""
        end, start = os.pipe()
        copy = os.fork()
        if copy == 0:
            signal.alarm(20)
            # The copy ends without closing its files.
            warnings.simplefilter("ignore")
            try:
                text = str(action())
            except BaseException as error:
                text = repr(error)
            os.write(start, text.encode()[:4000])
            os._exit(0)
        os.close(start)
        with os.fdopen(end, "rb") as pipe:
            text = pipe.read().decode()
        self.assertEqual(os.waitpid(copy, 0)[1], 0)
        return text

    def ways(self):
        """Gives the options of the server and the client: http and TLS, without and with keys."""
        good = {"context": self.context("good")}
        for keys in (False, True):
            for server, client in (({}, {}), (good, {"ca": self.folder / "ca.pem"})):
                with self.subTest(keys=keys, tls=bool(server)):
                    usual = {"write_keys": keys, "timeout": 10, "max_connections": 1}
                    yield server, usual | client

    def writes(self, server) -> list[bytes]:
        return [one for one in server.requests if is_write(one)]

    def test_after_the_write_was_sent(self) -> None:
        def reply(request: bytes, _: int) -> bytes:
            if not is_write(request):
                return INFO
            self.signal()
            time.sleep(0.05)
            return SAVED

        for of_server, of_client in self.ways():
            server = self.false(reply, **of_server)
            for _ in range(5):
                with honkdb.Client(server.url, MARKER, **of_client) as client:
                    first, other = self.both(lambda c=client: c.write(WRITE).change)
                    self.assertEqual(first, "value 2")
                    self.assertIn("UnknownOutcomeError unknown_outcome", other)
                    self.assertIn("other_process", other)
                    # The connection still belongs to the first process alone.
                    self.assertEqual(client.write(WRITE).change, 2)
            self.assertEqual(len(self.writes(server)), 10)
            self.assertEqual(server.connections, 5)

    def test_before_a_repeat(self) -> None:
        for of_server, of_client in self.ways():
            if not of_client["write_keys"]:
                continue

            def reply(request: bytes, _: int) -> bytes | None:
                if not is_write(request):
                    return INFO
                if len(self.writes(server)) > 1:
                    return SAVED
                threading.Timer(0.05, self.signal).start()
                return None

            server = self.false(reply, **of_server)
            with (
                honkdb.Client(server.url, MARKER, **of_client) as client,
                mock.patch.object(random, "uniform", return_value=0.15),
            ):
                first, other = self.both(lambda c=client: c.write(WRITE).change)
            self.assertEqual(first, "value 2")
            self.assertIn("UnknownOutcomeError unknown_outcome", other)
            self.assertEqual(len(self.writes(server)), 2)

    def test_at_the_lines_of_a_write(self) -> None:
        for of_server, of_client in self.ways():
            server = self.false(lambda r, _: SAVED if is_write(r) else INFO, **of_server)
            count = 0
            other = "first"
            while other:
                # Not each line, because a new process needs some milliseconds.
                count += 7
                seen = 0

                def look(frame, event, _, count=count):
                    nonlocal seen
                    if not frame.f_code.co_filename.startswith(PACKAGE):
                        return None
                    if event == "line":
                        seen += 1
                        if seen == count:
                            signal.raise_signal(signal.SIGUSR1)
                    return look

                before = len(self.writes(server))
                with honkdb.Client(server.url, MARKER, **of_client) as client:

                    def write(client=client, look=look) -> int:
                        sys.settrace(look)
                        try:
                            return client.write(WRITE).change
                        finally:
                            sys.settrace(None)

                    first, other = self.both(write)
                self.assertEqual(first, "value 2", count)
                self.assertEqual(len(self.writes(server)), before + 1, (count, other))
                # A copy after the end of the answer has the value too.
                self.assertRegex(other, "^$|^value 2$|other_process", count)
            self.assertGreater(count, 150)

    def test_a_large_upload_arrives_as_it_is(self) -> None:
        content = random.Random(1).randbytes(20_000_000)
        expected = hashlib.sha256(content).hexdigest()
        found = []

        def reply(request: bytes, _: int) -> bytes:
            found.append(hashlib.sha256(request.split(b"\r\n\r\n", 1)[1]).hexdigest())
            return OK

        for of_server, of_client in self.ways():
            if of_client["write_keys"]:
                continue
            server = self.false(reply, **of_server)

            def later(server=server) -> None:
                while not server.received:
                    time.sleep(0.0005)
                self.signal()

            threading.Thread(target=later).start()
            with honkdb.Client(server.url, MARKER, **of_client) as client:
                options = {"name": "a", "content": content}
                self.both(lambda c=client, o=options: c.upload_file("a", 1, "f", **o))
            self.assertEqual(found, [expected])
            found.clear()

    def test_a_download_keeps_its_file(self) -> None:
        def reply(_request: bytes, _: int) -> bytes:
            self.signal()
            time.sleep(0.05)
            return FILE

        server = self.false(reply)
        with tempfile.TemporaryDirectory(prefix="honk-sdk-") as folder:
            target = Path(folder) / "file"
            with honkdb.Client(server.url, MARKER) as client:
                first, other = self.both(lambda: client.download_file("a", 1, "f", to=target))
            self.assertIn("value", first)
            self.assertIn("ConfigError other_process", other)
            self.assertIn("sent nothing", other)
            self.assertEqual(target.read_bytes(), b"x" * 300_000)

    def test_idle_connections_stay_with_the_first_process(self) -> None:
        for of_server, of_client in self.ways():
            server = self.false(lambda r, _: SAVED if is_write(r) else INFO, **of_server)
            with honkdb.Client(server.url, MARKER, **of_client) as client:
                client.write(WRITE)

                def act(client=client) -> int:
                    self.fork()
                    if self.copy == -1:
                        client.close()
                        return 0
                    # The copy has closed its connections first.
                    time.sleep(0.05)
                    return client.write(WRITE).change

                self.assertEqual(self.both(act), ("value 2", "value 0"))
            self.assertEqual((server.connections, len(self.writes(server))), (1, 2))

    def own_files(self, number: int):
        """Puts a file and then a socket of the program at a number that it closed before."""
        os.close(number)
        with tempfile.TemporaryFile() as file:
            # The file can have this number already, so the test needs what it was before.
            expected = os.fstat(file.fileno()).st_ino
            os.dup2(file.fileno(), number)
            yield lambda: os.fstat(number).st_ino == expected
        with socket.create_server(("127.0.0.1", 0)) as listener:
            os.dup2(listener.fileno(), number)
            address = listener.getsockname()
            yield lambda: self.is_at(number, address)

    def is_at(self, number: int, address: object) -> bool:
        with socket.socket(fileno=os.dup(number)) as found:
            return found.getsockname() == address

    def test_a_later_copy_keeps_the_files_of_the_program(self) -> None:
        for of_server, of_client in self.ways():
            server = self.false(lambda r, _: SAVED if is_write(r) else INFO, **of_server)

            def act(is_second: bool, url=server.url, options=of_client) -> list[str]:
                client = honkdb.Client(url, MARKER, **options)
                client.write(WRITE)
                number = client._pool.idle[0]._socket.fileno()

                def look() -> list[str]:
                    return [self.in_copy(is_there) for is_there in self.own_files(number)]

                # As a daemon does it, or without a copy before.
                return self.in_copy(look) if is_second else look()

            for is_second in (True, False):
                found = self.in_copy(lambda s=is_second, act=act: act(s))
                self.assertEqual(found, "['True', 'True']", is_second)

    def test_without_a_free_number_the_copy_closes_no_file_of_the_program(self) -> None:
        for of_server, of_client in self.ways():
            server = self.false(lambda r, _: SAVED if is_write(r) else INFO, **of_server)

            def act(has_device: bool, url=server.url, options=of_client) -> str:
                client = honkdb.Client(url, MARKER, **options)
                client.write(WRITE)
                connection = client._pool.idle[0]._socket
                number = connection.fileno()
                peer = connection.getpeername()
                _, most = resource.getrlimit(resource.RLIMIT_NOFILE)
                end, start = os.pipe()
                resource.setrlimit(resource.RLIMIT_NOFILE, (64, most))
                with contextlib.suppress(OSError):
                    while True:
                        os.open("/dev/null", os.O_RDONLY)
                if not has_device:
                    os.devnull = "/no-such-device"
                copy = os.fork()
                if copy == 0:
                    signal.alarm(20)
                    is_replaced = connection.fileno() == (number if has_device else -1)
                    if has_device:
                        # The number belongs to the client, so another one must become free.
                        os.close(0)
                    own = os.open("/dev/zero", os.O_RDONLY)
                    client.close()
                    is_good = is_replaced and os.read(own, 1) == bytes(1)
                    os.write(start, b"good" if is_good else b"bad")
                    os._exit(0)
                self.assertEqual(os.waitpid(copy, 0)[1], 0)
                # The first process still has its connection.
                self.assertEqual(connection.getpeername(), peer)
                self.assertEqual(client.write(WRITE).change, 2)
                return os.read(end, 10).decode()

            for has_device in (True, False):
                found = self.in_copy(lambda h=has_device, act=act: act(h))
                self.assertEqual(found, "good", has_device)

    def test_a_file_without_a_device_forgets_its_number(self) -> None:
        def act() -> bool:
            os.devnull = "/no-such-device"
            with tempfile.TemporaryDirectory(prefix="honk-sdk-") as folder:
                file = _fork.guard(open(Path(folder) / "file", "wb"), os.getpid())
                file.write(b"part")
                number = file.fileno()

                def look() -> bool:
                    os.dup2(1, number)
                    file.close()
                    return os.fstat(number).st_ino == os.fstat(1).st_ino

                return self.in_copy(look) == "True"

        self.assertEqual(self.in_copy(act), "True")

    def test_edit_ends_in_a_copy(self) -> None:
        def reply(request: bytes, _: int) -> bytes:
            if is_write(request):
                return SAVED
            self.signal()
            time.sleep(0.05)
            return RECORD

        server = self.false(reply)
        with honkdb.Client(server.url, MARKER) as client:
            first, other = self.both(lambda: client.edit("b", 1, ["n"], lambda _: {"n": 2}).change)
        self.assertEqual(first, "value 2")
        self.assertIn("ConfigError other_process", other)
        self.assertEqual(len(self.writes(server)), 1)

    def test_the_async_client(self) -> None:
        # From Python 3.14, asyncio runs no task in a copy of a running loop, and the copy waits for
        # ever. This is so without the client too.
        self.can_wait = sys.version_info >= (3, 14)
        if self.can_wait:
            # In the copy, asyncio logs each task that it does not run.
            logger = logging.getLogger("asyncio")
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.CRITICAL + 1)

        def reply(request: bytes, _: int) -> bytes:
            if not is_write(request):
                return INFO
            self.signal()
            time.sleep(0.05)
            return SAVED

        for of_server, of_client in self.ways():
            server = self.false(reply, **of_server)

            async def run(url=server.url, options=of_client) -> int:
                async with honkdb.AsyncClient(url, MARKER, **options) as client:
                    return (await client.write(WRITE)).change

            for _ in range(3):
                first, other = self.both(lambda run=run: asyncio.run(run()))
                self.assertEqual(first, "value 2")
                self.assertNotIn("value", other)
            # The copies sent nothing, also not while they waited.
            self.assertEqual(len(self.writes(server)), 3)
            self.assertEqual(server.connections, 3)


if __name__ == "__main__":
    unittest.main()
