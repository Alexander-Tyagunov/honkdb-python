"""A function for a signal can raise an error at any time, and the client must still work after it.

Each test has a time limit, because the fault that it looks for is a call that never ends.
"""

import asyncio
import functools
import os
import queue
import random
import signal
import socket
import ssl
import sys
import threading
import time
import unittest
from unittest import mock

import lobsterdb
import programs
from support import MARKER, OK, WRITE, Attack, answer

INFO = answer({"name": "lobsterdb", "idempotency": {"seconds": 3600}})
SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})
PLACES = 2
PACKAGE = os.path.dirname(lobsterdb.__file__)


class Stop(Exception):
    """The error of the program."""


class Late(BaseException):
    """The call did not end."""


def reply(request: bytes, _: int) -> bytes:
    if request.startswith(b"GET /v1/info "):
        return INFO
    return SAVED if request.startswith(b"POST /v1/write ") else OK


def stop(*_: object) -> None:
    raise Stop


def alone(test):
    """Runs the test in a process of its own.

    An error from ``settrace`` can come where no signal can. Python then keeps an older error active
    until the process ends, and each later error would have it as its context.
    """

    @functools.wraps(test)
    def run(self) -> None:
        if "ALONE" in os.environ:
            test(self)
            return
        folder = os.path.dirname(os.path.abspath(__file__))
        path = os.pathsep.join([os.path.dirname(PACKAGE), folder])
        variables = {"ALONE": "1", "PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1"}
        name = f"test_signals.Signals.{test.__name__}"
        programs.run("python", "-m", "unittest", name, variables=variables, limit=120)

    return run


@unittest.skipUnless(hasattr(signal, "setitimer"), "needs the timer of Unix")
class Signals(Attack):
    def setUp(self) -> None:
        self.server = self.false(reply)
        for number, action in ((signal.SIGALRM, self.late), (signal.SIGUSR1, stop)):
            self.addCleanup(signal.signal, number, signal.signal(number, action))

    @staticmethod
    def late(*_: object) -> None:
        raise Late

    def client(self, keys: bool = False, **options) -> lobsterdb.Client:
        options = {"timeout": 5, "max_connections": PLACES, "write_keys": keys, **options}
        client = lobsterdb.Client(self.server.url, MARKER, **options)
        self.addCleanup(client.close)
        return client

    def soon(self, action, *arguments, limit: float = 10):
        signal.setitimer(signal.ITIMER_REAL, limit)
        try:
            return action(*arguments)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)

    def still_works(self, client: lobsterdb.Client, where: object) -> None:
        # One more than the places, because each error could take one.
        for _ in range(PLACES + 1):
            try:
                self.assertEqual(self.soon(client.write, WRITE).change, 2)
            except (Late, lobsterdb.LobsterError) as error:
                self.fail(f"after an error at {where}: {error!r}")
        self.assertLessEqual(len(client._pool.idle), PLACES)

    def stop_at(self, count: int, action, error: Exception | None = None) -> str | None:
        """Raises an error at this line of the package, counted from the start of the call."""
        seen = 0
        where = None

        def look(frame, event, _):
            nonlocal seen, where
            file = frame.f_code.co_filename
            if not file.startswith(PACKAGE) and not file.endswith("threading.py"):
                return None
            if event == "line":
                seen += 1
                if seen == count:
                    where = f"{os.path.basename(file)}:{frame.f_lineno}"
                    raise error or Stop
            return look

        before = sys.gettrace()
        sys.settrace(look)
        try:
            action()
        except (Stop, lobsterdb.UnknownOutcomeError):
            pass
        finally:
            sys.settrace(before)
        return where

    @alone
    def test_an_error_at_each_line_of_a_write_takes_no_place(self) -> None:
        for keys in (False, True):
            client = self.client(keys)
            count = 0
            while True:
                count += 1
                where = self.stop_at(count, lambda c=client: self.soon(c.write, WRITE))
                if where is None:
                    break
                self.still_works(client, where)
            self.assertGreater(count, 100)

    @alone
    def test_no_error_of_the_program_disappears(self) -> None:
        # The client has a rule of its own for each of these when it comes from Python itself.
        kinds = [IndexError, queue.Empty, TimeoutError, ConnectionResetError, ssl.SSLError]
        for keys in (False, True):
            for kind in kinds:
                client = self.client(keys)
                count = 0
                is_over = False
                while not is_over:
                    count += 1
                    error = kind("own")
                    caught = None
                    try:
                        where = self.stop_at(count, lambda c=client: c.write(WRITE), error)
                    except Exception as found:
                        caught = found
                    else:
                        is_over = where is None
                        self.assertTrue(is_over, f"no error came from {where}: {error!r}")
                    if not is_over:
                        self.assertIs(caught, error, (count, kind))
                self.still_works(client, "all lines")

    def test_an_error_of_the_program_ends_each_wait(self) -> None:
        def find(*_: object, **__: object) -> None:
            time.sleep(1)
            raise OSError

        def stop_with_the_error_of_a_queue(*_: object) -> None:
            raise queue.Empty

        signal.signal(signal.SIGUSR1, stop_with_the_error_of_a_queue)
        main = threading.main_thread().ident
        full = self.client(max_connections=1)
        full._pool._line.append(queue.SimpleQueue())
        by_name = lobsterdb.Client("https://db.example", MARKER, timeout=5)
        self.addCleanup(by_name.close)
        for client in (full, by_name):
            with self.subTest(client), mock.patch.object(socket, "getaddrinfo", find):
                start = time.monotonic()
                sender = threading.Timer(0.1, signal.pthread_kill, (main, signal.SIGUSR1))
                sender.start()
                with self.assertRaises(queue.Empty):
                    self.soon(client.write, WRITE)
                self.assertLess(time.monotonic() - start, 1)
                sender.join()

    @alone
    def test_an_error_at_each_line_of_close_leaves_a_client_that_closes(self) -> None:
        count = 0
        while True:
            count += 1
            client = self.client()
            client.write(WRITE)
            where = self.stop_at(count, client.close)
            for _ in range(2):
                self.soon(client.close)
            self.assertFalse(client._pool.idle, where)
            if where is None:
                break
            # Not ``fails``: the trace also raises where no signal can come, and Python then keeps
            # the last ``IndexError`` as the context of all errors after it.
            with self.assertRaises(lobsterdb.ConfigError) as found:
                self.soon(client.write, WRITE)
            self.assertEqual(found.exception.code, "client_closed")
        self.assertGreater(count, 4)

    def test_a_real_signal_at_a_random_moment_takes_no_place(self) -> None:
        main = threading.main_thread().ident
        moments = random.Random(1)
        for keys in (False, True):
            client = self.client(keys)
            for _ in range(400):
                moment = time.perf_counter() + moments.uniform(0, 0.0008)

                def send(moment: float = moment) -> None:
                    while time.perf_counter() < moment:
                        pass
                    signal.pthread_kill(main, signal.SIGUSR1)

                sender = threading.Thread(target=send)
                is_over = False
                while not is_over:
                    try:
                        if sender.ident is None:
                            sender.start()
                            self.soon(client.write, WRITE)
                        sender.join()
                        is_over = True
                    except (Stop, lobsterdb.UnknownOutcomeError):
                        pass
                self.still_works(client, "a random moment")

    def test_a_function_for_a_signal_can_use_the_same_client(self) -> None:
        client = self.client()
        found = []
        signal.signal(signal.SIGUSR1, lambda *_: found.append(client.write(WRITE).change))
        count = 0
        while True:
            count += 1
            seen = 0

            def look(frame, event, _, count=count):
                nonlocal seen
                if not frame.f_code.co_filename.startswith(PACKAGE):
                    return None
                if event == "line":
                    seen += 1
                    if seen == count:
                        sys.settrace(None)
                        signal.raise_signal(signal.SIGUSR1)
                return look

            sys.settrace(look)
            try:
                self.assertEqual(self.soon(client.write, WRITE).change, 2)
            finally:
                sys.settrace(None)
            if seen < count:
                break
        self.assertEqual(found, [2] * (count - 1))
        self.assertGreater(count, 100)

    def test_a_function_for_a_signal_without_a_free_place_ends_with_its_time(self) -> None:
        errors = []

        def use(*_: object) -> None:
            try:
                client.write(WRITE, timeout=0.2)
            except lobsterdb.LobsterError as error:
                errors.append(error)

        signal.signal(signal.SIGUSR1, use)
        main = threading.main_thread().ident

        def slow(request: bytes, _: int) -> bytes:
            signal.pthread_kill(main, signal.SIGUSR1)
            time.sleep(0.5)
            return SAVED

        self.server = self.false(slow)
        client = self.client(max_connections=1)
        self.assertEqual(self.soon(client.write, WRITE).change, 2)
        (error,) = errors
        self.assertEqual((type(error), error.code), (lobsterdb.RequestTimeout, "timeout"))
        self.assertIn("nothing was sent", str(error))
        self.assertEqual(len(self.server.requests), 1)

    def test_a_function_for_a_signal_can_close_the_client(self) -> None:
        main = threading.main_thread().ident

        def slow(request: bytes, _: int) -> bytes:
            signal.pthread_kill(main, signal.SIGUSR1)
            time.sleep(0.1)
            return SAVED

        self.server = self.false(slow)
        client = self.client()
        signal.signal(signal.SIGUSR1, lambda *_: client.close())
        self.assertEqual(self.soon(client.write, WRITE).change, 2)
        self.assertFalse(client._pool.idle)

    def test_more_threads_than_places_all_get_their_turn(self) -> None:
        busy = 0
        most = 0
        lock = threading.Lock()

        def count(request: bytes, _: int) -> bytes:
            nonlocal busy, most
            with lock:
                busy += 1
                most = max(most, busy)
            time.sleep(0.002)
            with lock:
                busy -= 1
            return SAVED

        self.server = self.false(count)
        client = self.client(timeout=20)
        found = []
        threads = [
            threading.Thread(
                target=lambda: found.extend(client.write(WRITE).change for _ in range(5))
            )
            for _ in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(found, [2] * 100)
        self.assertEqual(most, PLACES)
        self.assertLessEqual(self.server.connections, PLACES)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_child_process_has_all_places(self) -> None:
        client = self.client(max_connections=1)
        # Another thread has the only place when the child starts.
        client._pool._line.append(object())
        child = os.fork()
        if not child:
            code = 1
            try:
                code = 0 if self.soon(client.write, WRITE).change == 2 else 1
            finally:
                os._exit(code)
        self.assertEqual(os.waitpid(child, 0)[1], 0)


class Cancel(Attack):
    def test_a_cancellation_at_each_step_takes_no_place(self) -> None:
        server = self.false(reply)

        async def run(keys: bool) -> int:
            options = {"timeout": 5, "max_connections": PLACES, "write_keys": keys}
            async with lobsterdb.AsyncClient(server.url, MARKER, **options) as client:
                steps = 0
                while True:
                    steps += 1
                    # More tasks than places, so that some of them wait for one.
                    tasks = [asyncio.create_task(client.write(WRITE)) for _ in range(PLACES + 2)]
                    for _ in range(steps):
                        await asyncio.sleep(0)
                    are_done = all(task.done() for task in tasks)
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    async with asyncio.timeout(10):
                        for _ in range(PLACES + 1):
                            self.assertEqual((await client.write(WRITE)).change, 2)
                    self.assertEqual(client._places._value, PLACES)
                    if are_done or steps > 300:
                        return steps

        for keys in (False, True):
            self.assertGreater(asyncio.run(run(keys)), 5)


if __name__ == "__main__":
    unittest.main()
