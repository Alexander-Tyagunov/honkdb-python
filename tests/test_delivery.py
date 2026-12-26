"""Repeated requests, and connections that many callers share."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
import unittest
import warnings
from unittest import mock

import lobsterdb
from lobsterdb import _async
from support import CLIENTS, MARKER, OK, WRITE, Attack, answer, both, is_query, result, silence


class Retries(Attack):
    @both
    def test_sdk_13_a_write_is_sent_one_time(self, kind) -> None:
        answers = {
            "closed": silence,
            "cut": answer({"committed": True})[:-5],
            "busy": answer({"error": {"message": "busy"}}, 503, "Retry-After: 0"),
            "failed": answer({}, 500),
            "gateway": answer({}, 502),
        }
        for name, data in answers.items():
            for action in (
                lambda c: c.write(WRITE),
                lambda c: c.upload_file("a", 1, "f", name="n", content=b"x"),
                lambda c: c.backup(),
                lambda c: c.remember("a", "b"),
                lambda c: c.forget(1, 1),
            ):
                extra = (lambda s: s.close()) if name == "cut" else None
                server = self.false(data, extra=extra)
                with self.subTest(name), kind(server.url, MARKER, retries=5) as client:
                    error = self.fails(
                        lobsterdb.UnknownOutcomeError, lambda c=client, a=action: a(c)
                    )
                    self.assertTrue(error.reason)
                    self.assertEqual(len(server.requests), 1)

    @both
    def test_a_write_without_a_connection_is_clearly_not_saved(self, kind) -> None:
        server = self.false(OK)
        server.close()
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ConnectionFailed, lambda: client.write(WRITE))

    @both
    def test_a_read_tries_again_but_not_for_ever(self, kind) -> None:
        busy = answer({}, 503, "Retry-After: 0")
        server = self.false(lambda _, count: [busy, None, OK][count - 1])
        with kind(server.url, MARKER) as client:
            self.assertEqual(client.query("things").rows, [[1]])
        server = self.false(busy)
        with kind(server.url, MARKER, retries=2) as client:
            self.fails(lobsterdb.BusyError, lambda: client.query("things"))
            self.assertEqual(len(server.requests), 3)
        for wait in ("99999999", "3600", "9" * 5000, "Wed, 21 Oct 2099 07:28:00 GMT"):
            server = self.false(answer({}, 503, f"Retry-After: {wait}"))
            with kind(server.url, MARKER, timeout=3) as client:
                start = time.monotonic()
                self.fails(lobsterdb.BusyError, lambda c=client: c.query("things"))
                self.assertLess(time.monotonic() - start, 1)
        server = self.false(answer({}, 500))
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ServerError, lambda: client.query("things"))
            self.assertEqual(len(server.requests), 1)

    @both
    def test_a_closed_client_sends_nothing(self, kind) -> None:
        server = self.false(OK)
        with kind(server.url, MARKER) as client:
            client.close()
            self.fails(lobsterdb.ConfigError, lambda: client.query("things"))
        self.assertEqual(server.connections, 0)


class Sharing(Attack):
    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_child_process_uses_its_own_connection(self) -> None:
        server = self.false(OK)
        with lobsterdb.Client(server.url, MARKER) as client:
            client.query("things")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                child = os.fork()
            if child == 0:
                is_well = client.query("things").rows == [[1]]
                os._exit(0 if is_well else 1)
            self.assertEqual(os.waitpid(child, 0)[1], 0)
            client.query("things")
        self.assertEqual((server.connections, len(server.requests)), (2, 3))

    def cancel(self, server, act, wait, **options) -> asyncio.CancelledError:
        """Runs ``act`` in a task and cancels it when ``wait`` is over."""

        async def run() -> asyncio.CancelledError:
            async with lobsterdb.AsyncClient(server.url, MARKER, **options) as client:
                task = asyncio.create_task(act(client))
                await wait()
                task.cancel()
                # ``assertRaises`` would remove the traceback.
                stopped = None
                try:
                    await task
                except asyncio.CancelledError as error:
                    stopped = error
                self.assertIsNotNone(stopped)
                self.check_no_token(stopped)
                await asyncio.sleep(0.05)
                return stopped

        return asyncio.run(run())

    def test_a_cancelled_task_sends_no_write(self) -> None:
        async def cancelled_before(client) -> None:
            asyncio.current_task().cancel()
            await client.write(WRITE)

        async def with_an_open_connection(client) -> None:
            await client.query("things")
            await cancelled_before(client)

        async def in_a_full_pool(client) -> None:
            await asyncio.gather(client.query("slow"), client.write(WRITE))

        async def write(client) -> None:
            await client.write(WRITE)

        async def soon() -> None:
            await asyncio.sleep(0.1)

        def slow(request: bytes, _: int) -> bytes:
            time.sleep(0.3 if is_query(request, "slow") else 0)
            return OK

        cases = {cancelled_before: 0, with_an_open_connection: 1, in_a_full_pool: 1}
        for act, count in cases.items():
            with self.subTest(act.__name__):
                server = self.false(slow)
                error = self.cancel(server, act, soon, max_connections=1)
                self.assertFalse(hasattr(error, "__notes__"))
                self.assertEqual(len(server.requests), count)
                self.assertNotIn(b"/v1/write", b"".join(server.requests))
        with self.subTest("during the start of TLS"):
            # This server never answers the start of TLS.
            server = self.false(OK)
            server.url = server.url.replace("http:", "https:")
            self.cancel(server, write, soon)
            self.assertEqual((server.requests, server.connections), ([], 1))

    def test_a_cancelled_task_does_not_try_again(self) -> None:
        server = self.false(answer({}, 503, "Retry-After: 1"))
        self.cancel(server, lambda c: c.query("things"), lambda: asyncio.sleep(0.2))
        time.sleep(1.2)
        self.assertEqual(len(server.requests), 1)

    def test_a_write_that_is_cancelled_too_late_has_a_note(self) -> None:
        server = self.false(lambda *_: (time.sleep(0.3), OK)[1])
        error = self.cancel(server, lambda c: c.write(WRITE), lambda: asyncio.sleep(0.1))
        self.assertEqual(error.__notes__, ["write: unknown_outcome"])
        self.assertEqual(len(server.requests), 1)

    def test_a_cancelled_request_does_not_give_its_answer_to_another(self) -> None:
        def reply(request: bytes, _: int) -> bytes:
            if is_query(request, "slow"):
                time.sleep(0.2)
                return answer(result([["slow"]], "string"))
            return OK

        server = self.false(reply)

        async def run() -> None:
            async with lobsterdb.AsyncClient(server.url, MARKER, max_connections=1) as client:
                await client.query("things")
                task = asyncio.create_task(client.query("slow"))
                await asyncio.sleep(0.05)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await asyncio.sleep(0.2)
                self.assertEqual((await client.query("things")).rows, [[1]])

        asyncio.run(run())
        self.assertEqual(server.connections, 2)

    @both
    def test_an_answer_before_the_end_of_the_request_ends_the_connection(self, kind) -> None:
        refused = answer({"error": {"code": "request_too_large", "message": "x"}}, 413)

        def wait(connection: socket.socket) -> None:
            # It reads no more, and closes the connection later.
            time.sleep(0.5)
            raise OSError

        def reply(request: bytes, _: int) -> bytes:
            return refused if request.startswith(b"PUT") else OK

        server = self.false(reply, extra=wait, reads_body=False)
        with kind(server.url, MARKER, retries=0) as client:
            # More than the system keeps for a server that does not read: 8 MiB on macOS.
            content = bytes(20 << 20)
            with self.assertRaises(lobsterdb.LobsterError):
                client.upload_file("a", 1, "f", name="n", content=content)
            self.assertTrue(client.health())
        self.assertEqual(server.connections, 2)

    def test_what_asyncio_did_not_send_ends_the_connection(self) -> None:
        def is_good(waiting: int, tls: object, status: int) -> bool:
            transport = mock.Mock(asyncio.Transport)
            transport.get_write_buffer_size.return_value = waiting
            transport.get_extra_info.return_value = tls
            connection = _async._Connection()
            connection.connection_made(transport)
            return connection.has_sent_all(mock.Mock(status=status))

        self.assertTrue(is_good(0, None, 200) and is_good(0, None, 413))
        self.assertTrue(is_good(0, object(), 200))
        # With TLS, a part can wait where asyncio does not show it.
        self.assertFalse(is_good(0, object(), 413))
        self.assertFalse(is_good(1, None, 200) or is_good(1, object(), 200))

    def test_the_loop_of_windows_uses_a_new_connection_each_time(self) -> None:
        server = self.false(OK)

        async def run() -> None:
            async with lobsterdb.AsyncClient(server.url, MARKER) as client:
                loop = type(asyncio.get_running_loop())
                with mock.patch.object(asyncio, "ProactorEventLoop", loop, create=True):
                    for _ in range(3):
                        await client.query("things")

        asyncio.run(run())
        self.assertEqual(server.connections, 3)

    def test_a_slow_dns_does_not_break_the_time_limit(self) -> None:
        real = socket.getaddrinfo

        def slow(host, *arguments, **options):
            if host == "example.com":
                time.sleep(2)
                raise OSError
            return real(host, *arguments, **options)

        with mock.patch("socket.getaddrinfo", slow):
            for kind in CLIENTS.values():
                for options in ({"timeout": 0.2}, {"connect_timeout": 0.2, "retries": 0}):
                    start = time.monotonic()
                    with kind("https://example.com", MARKER, **options) as client:
                        self.fails(lobsterdb.LobsterError, lambda c=client: c.write(WRITE))
                    self.assertLess(time.monotonic() - start, 1)

    def test_many_tasks_get_their_own_answers_and_share_connections(self) -> None:
        def reply(request: bytes, _: int) -> bytes:
            number = json.loads(request.split(b"\r\n\r\n")[1])["query"]
            return answer(result([[number]], "string"))

        server = self.false(reply)

        async def run() -> None:
            async with lobsterdb.AsyncClient(server.url, MARKER, max_connections=5) as client:
                got = await asyncio.gather(*(client.query(f"q{at}") for at in range(200)))
                self.assertEqual([one.rows for one in got], [[[f"q{at}"]] for at in range(200)])

        asyncio.run(run())
        self.assertLessEqual(server.connections, 5)

    def test_a_client_belongs_to_one_event_loop(self) -> None:
        last = answer(result([[1]], "int"), 200, "Connection: close")
        client = lobsterdb.AsyncClient(self.false(last).url, MARKER)
        asyncio.run(client.query("things"))
        self.fails(lobsterdb.ConfigError, lambda: asyncio.run(client.query("things")))

    def test_a_full_pool_waits_only_until_the_time_is_over(self) -> None:
        server = self.false(lambda *_: (time.sleep(0.5), OK)[1])
        with lobsterdb.Client(server.url, MARKER, max_connections=1) as client:
            thread = threading.Thread(target=lambda: client.query("things"))
            thread.start()
            time.sleep(0.1)
            self.fails(lobsterdb.RequestTimeout, lambda: client.query("things", timeout=0.1))
            # It never was sent, so this is no unknown outcome.
            self.fails(lobsterdb.RequestTimeout, lambda: client.write(WRITE, timeout=0.1))
            thread.join()


if __name__ == "__main__":
    unittest.main()
