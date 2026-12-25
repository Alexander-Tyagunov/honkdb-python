"""Wrong settings, and what a request has in it."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import os
import pickle
import socket
import sys
import traceback
import unittest
import warnings
from datetime import datetime
from unittest import mock

import lobsterdb
from lobsterdb._settings import read_url
from support import MARKER, OK, WRITE, Attack, answer, both, is_of_package, is_query, silence


class Settings(Attack):
    @both
    def test_sdk_01_02_08_only_safe_addresses(self, kind) -> None:
        for url in [
            "http://example.com",
            "http://localhost.example.com",
            "http://127.0.0.1.example.com",
            "http://127.0.0.1@example.com",
            "http://localhost.",
            "http://a.localhost",
            "http://localhost.localdomain",
            "http://ip6-localhost",
            "http://127.1",
            "http://2130706433",
            "http://0x7f.0.0.1",
            "http://0177.0.0.1",
            "http://0.0.0.0",
            "http://192.168.0.1",
            "http://[::]",
            "http://[::ffff:127.0.0.1]",
            "http://[::1%25lo0]",
            "http://ｌocalhost",
            "https://user:PRIVATE@example.com",
            "https://example.com/PRIVATE",
            "https://example.com?token=PRIVATE",
            "https://example.com#PRIVATE",
            "https://exa\nmple.com",
            "https://example.com\r\nX: PRIVATE",
            "https://example.com\n",
            "https://a..b",
            "https://example.com:0",
            "https://example.com:99999",
            "ftp://127.0.0.1",
            "127.0.0.1:7600",
            "",
            None,
            b"http://127.0.0.1",
        ]:
            with self.subTest(url=url):
                error = self.fails(lobsterdb.ConfigError, lambda url=url: kind(url, MARKER))
                self.assertEqual(error.code, "invalid_url")
                frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
                held = [f.f_locals for f in frames if is_of_package(f.f_code.co_filename)]
                self.assertTrue(held)
                self.assertNotIn("PRIVATE", f"{error} {held}")
        for url in ["http://127.0.0.1:7600", "http://127.9.9.9", "http://LOCALHOST:1/",
                    "http://[::1]:7600", "https://example.com", "https://10.0.0.1:7600"]:
            with kind(url, MARKER):
                pass

    @both
    def test_sdk_09_a_token_cannot_change_the_request(self, kind) -> None:
        wrong = ["\r\nX: 1", "\n", "\r", "\0", " ", "é", "\x7f", "\t", '"']
        tokens = [MARKER + end for end in wrong] + ["", "short", MARKER * 20, None, MARKER.encode()]
        for token in tokens:
            with self.subTest(token=token):
                action = lambda token=token: kind("http://127.0.0.1:1", token)  # noqa: E731
                self.assertEqual(self.fails(lobsterdb.ConfigError, action).code, "invalid_token")

    @both
    def test_sdk_06_the_token_is_in_no_text_of_the_client(self, kind) -> None:
        with kind("http://127.0.0.1:1", MARKER) as client:
            inner = getattr(client, "inner", client)
            self.assertIn(MARKER.encode(), vars(inner)["_secret"].reveal())
            self.assertNotIn(MARKER, repr(inner) + str(inner) + repr(vars(inner)))
            for action in (pickle.dumps, copy.copy, copy.deepcopy):
                with self.assertRaises(TypeError):
                    action(inner)
            with self.assertRaises(TypeError):
                pickle.dumps(vars(inner)["_secret"])
            with self.assertRaises(TypeError):
                json.dumps(inner)

    def test_a_client_that_was_refused_can_be_shown_and_closed(self) -> None:
        for kind in (lobsterdb.Client, lobsterdb.AsyncClient):
            for url, token in (("http://example.com", MARKER), ("http://127.0.0.1", "x")):
                error = self.fails(
                    lobsterdb.ConfigError, lambda k=kind, u=url, t=token: k(u, t)
                )
                frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
                found = [f.f_locals["self"] for f in frames if f.f_code.co_name == "__init__"]
                [client] = [one for one in found if isinstance(one, kind)]
                self.assertEqual((repr(client), vars(client)), (f"{kind.__name__}(None)", {}))
                if kind is lobsterdb.Client:
                    client.close()
                else:
                    asyncio.run(client.close())

    @both
    def test_wrong_limits(self, kind) -> None:
        for options in [{"timeout": 0}, {"timeout": None}, {"timeout": float("inf")},
                        {"timeout": float("nan")}, {"connect_timeout": -1}, {"retries": 100},
                        {"retries": True}, {"max_connections": 0}, {"reuse_connections": 0},
                        {"ca": "/dev/null"}]:
            with self.subTest(options=options):
                self.fails(
                    lobsterdb.ConfigError,
                    lambda options=options: kind("http://127.0.0.1:1", MARKER, **options),
                )
        self.fails(
            lobsterdb.ConfigError, lambda: kind("https://127.0.0.1:1", MARKER, ca="/dev/null")
        )

    def test_sdk_03_10_no_unsafe_option_or_function(self) -> None:
        names = set(lobsterdb.__all__) | set(dir(lobsterdb.Client))
        for kind in (lobsterdb.Client, lobsterdb.AsyncClient):
            names |= set(inspect.signature(kind).parameters)
        for name in names:
            for word in ("verify", "insecure", "escape", "quote", "literal", "context", "format"):
                if name != "__format__":
                    self.assertNotIn(word, name.lower())


class Requests(Attack):
    @both
    def test_sdk_11_names_stay_in_their_part_of_the_address(self, kind) -> None:
        server = self.false(answer({"committed": True}))
        with kind(server.url, MARKER) as client:
            name = "..a?c=d&id=9#x%2e+é.pdf"
            client.upload_file("../v1/write", 7, "a&b=c", name=name, content=b"x")
            lines = server.requests[0].split(b"\r\n")
            self.assertEqual(
                lines[0],
                b"PUT /v1/file?collection=..%2Fv1%2Fwrite&id=7&field=a%26b%3Dc HTTP/1.1",
            )
            self.assertIn(
                b"Lobster-File-Name: ..a%3Fc%3Dd%26id%3D9%23x%252e%2B%C3%A9.pdf", lines
            )
            self.assertIn(b"Content-Type: application/octet-stream", lines)
            for wrong in ["a/b", "a\\b", "C:a", "..", " . ", "", "a\r\nX: 1", "é" * 128]:
                self.fails(
                    lobsterdb.ConfigError,
                    lambda wrong=wrong: client.upload_file("a", 1, "f", name=wrong, content=b""),
                )
            for wrong in ["text", "a/b\r\nX: 1", "a/b; x=y", "é/b", 5]:
                self.fails(
                    lobsterdb.ConfigError,
                    lambda wrong=wrong: client.upload_file(
                        "a", 1, "f", name="n", content=b"", media_type=wrong
                    ),
                )
            for wrong in ["a\r\nX: 1", "a\nb", "\0", "\x7f", "\x85", "", "\ud800", None, 5]:
                with self.subTest(name=wrong):
                    error = self.fails(
                        lobsterdb.ConfigError,
                        lambda wrong=wrong: client.download_file("things", 1, wrong),
                    )
                    self.assertNotIn(repr(wrong), str(error))
            for wrong in [0, -1, 2**63, True, "1", 1.0]:
                self.fails(
                    lobsterdb.ConfigError,
                    lambda wrong=wrong: client.download_file("things", wrong, "scan"),
                )
            self.assertEqual(len(server.requests), 1)

    @both
    def test_a_request_that_is_too_large_or_has_no_json_form_is_not_sent(self, kind) -> None:
        server = self.false(OK)
        with kind(server.url, MARKER) as client:
            loop: list[object] = []
            loop.append(loop)
            for value in ["x" * (4 << 20), float("nan"), object(), b"PRIVATE", "\ud800", loop,
                          datetime(2026, 1, 1)]:
                change = {"op": "insert", "collection": "a", "record": {"f": value}}
                error = self.fails(lobsterdb.ConfigError, lambda c=change: client.write([c]))
                self.assertNotIn("PRIVATE", str(error))
            large = b"x" * ((25 << 20) + 1)
            self.fails(
                lobsterdb.ConfigError,
                lambda: client.upload_file("a", 1, "f", name="n", content=large),
            )
            self.assertEqual(server.connections, 0)

    @both
    def test_sdk_08_the_token_is_only_in_its_header(self, kind) -> None:
        other = answer(b"ok\n")
        server = self.false(lambda one, _: OK if is_query(one, "things") else other)
        with kind(server.url, MARKER) as client:
            client.query("things")
            client.health()
        head, body = server.requests[0].split(b"\r\n\r\n")
        self.assertEqual(head.count(MARKER.encode()), 1)
        self.assertIn(f"\r\nAuthorization: Bearer {MARKER}\r\n".encode(), head + b"\r\n")
        self.assertNotIn(MARKER.encode(), body)
        self.assertNotIn(MARKER.encode(), server.requests[1])

    @both
    def test_sdk_02_localhost_needs_no_dns(self, kind) -> None:
        server = self.false(OK)
        asked: list[object] = []
        real = socket.getaddrinfo

        def spy(host, *arguments, **options):
            asked.append(host)
            if host == "example.com":
                raise OSError
            return real(host, *arguments, **options)

        with mock.patch("socket.getaddrinfo", spy):
            with kind(f"http://localhost:{server.port}", MARKER) as client:
                client.query("things")
            self.assertNotIn("localhost", asked)
            # The spy does see the question for another name.
            with kind("https://example.com", MARKER, retries=0) as client:
                self.fails(lobsterdb.ConnectionFailed, lambda: client.query("things"))
            self.assertIn("example.com", asked)
        self.assertEqual(len(server.requests), 1)
        self.assertIn(f"\r\nHost: 127.0.0.1:{server.port}\r\n".encode(), server.requests[0])

    @both
    def test_sdk_02_localhost_is_only_127_0_0_1(self, kind) -> None:
        server = self.false(OK)
        other = self.false(OK, place=("::1", server.port))
        url = f"http://LocalHost:{server.port}"
        with kind(url, MARKER) as client:
            for _ in range(2):
                client.query("things")
            server.close()
            # The connection from before, and then new ones.
            for _ in range(2):
                self.fails(lobsterdb.ConnectionFailed, lambda: client.query("things"))
        self.assertEqual((len(server.requests), server.connections), (2, 1))
        for start in (url, f"https://localhost:{server.port}"):
            with kind(start, MARKER) as client:
                self.fails(lobsterdb.ConnectionFailed, client.describe)
                self.fails(lobsterdb.ConnectionFailed, lambda c=client: c.write(WRITE))
                self.assertFalse(client.health())
        self.assertEqual(other.connections, 0)
        with kind(f"http://[::1]:{server.port}", MARKER) as client:
            client.query("things")
        self.assertEqual(other.connections, 1)

    def test_the_host_of_a_request(self) -> None:
        for url, host in {
            "http://localhost": "127.0.0.1",
            "http://localhost:7600": "127.0.0.1:7600",
            "http://[::1]:7600": "[::1]:7600",
            "https://localhost": "localhost:443",
            "https://LOCALHOST:7600": "localhost:7600",
            "https://db.example.com": "db.example.com",
            "https://db.example.com:7600": "db.example.com:7600",
        }.items():
            self.assertEqual(read_url(url).authority, host)

    @both
    def test_two_names_never_become_one(self, kind) -> None:
        server = self.false(OK)
        with kind(server.url, MARKER) as client:
            for record in ({1: "a", "1": "b"}, {None: "a"}, {"j": [{True: "a", "true": "b"}]}):
                change = {"op": "insert", "collection": "a", "record": record}
                self.fails(lobsterdb.ConfigError, lambda c=change: client.write([c]))
        self.assertEqual(server.connections, 0)

    @both
    def test_sdk_06_07_the_package_writes_no_log(self, kind) -> None:
        server = self.false(silence)
        logs: list[logging.LogRecord] = []
        handler = logging.Handler()
        handler.emit = logs.append
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                with mock.patch.dict(os.environ, {"PYTHONASYNCIODEBUG": "1"}):
                    with kind(server.url, MARKER, retries=0) as client:
                        self.fails(lobsterdb.LobsterError, lambda: client.query("PRIVATE"))
                logging.getLogger("asyncio").debug("a line of the test")
                warnings.warn("a warning of the test", stacklevel=1)
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        # The debug mode of asyncio writes its own lines.
        self.assertLessEqual({one.name for one in logs}, {"asyncio"})
        shown = "".join([one.getMessage() for one in logs] + [str(one.message) for one in seen])
        self.assertIn("a line of the test", shown)
        self.assertIn("a warning of the test", shown)
        self.assertNotIn(MARKER, shown)
        self.assertNotIn("PRIVATE", shown)

    @both
    def test_free_threaded_python_is_refused(self, kind) -> None:
        for is_enabled in (True, False):
            with mock.patch.object(sys, "_is_gil_enabled", lambda e=is_enabled: e, create=True):
                if is_enabled:
                    kind("http://127.0.0.1:1", MARKER).close()
                    continue
                with self.assertRaises(lobsterdb.ConfigError) as found:
                    kind("http://127.0.0.1:1", MARKER)
                self.assertEqual(found.exception.code, "free_threaded")


if __name__ == "__main__":
    unittest.main()
