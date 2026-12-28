"""Certificates and old versions of TLS."""

from __future__ import annotations

import os
import socket
import ssl
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

import honkdb
from honkdb import _clock, _fork, _sync
from support import MARKER, OK, WRITE, Attack, RealServer, answer, both, make_certificates


class Tls(Attack):
    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        make_certificates(cls.folder)

    def context(self, name: str) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.folder / name / "cert.pem", self.folder / name / "key.pem")
        return context

    @both
    def test_sdk_03_a_real_server_with_a_private_authority(self, kind) -> None:
        server = RealServer(tls=self.folder / "good")
        self.addCleanup(server.close)
        ca = self.folder / "ca.pem"
        with kind(server.url, server.token, ca=ca) as client:
            self.assertIn("no collections", client.describe())
            client.describe()
        # The system does not know this authority.
        with kind(server.url, server.token) as client:
            error = self.fails(honkdb.ConnectionFailed, client.describe)
            self.assertEqual(error.code, "certificate_refused")

    @both
    def test_sdk_02_a_real_server_and_https_with_localhost(self, kind) -> None:
        server = RealServer(tls=self.folder / "good")
        self.addCleanup(server.close)
        url = f"https://localhost:{server.port}"
        with kind(url, server.token, ca=self.folder / "ca.pem") as client:
            self.assertIn("no collections", client.describe())

    @both
    def test_sdk_03_wrong_certificates_get_no_token(self, kind) -> None:
        for name in ("wrong-name", "old", "other"):
            server = self.false(OK, context=self.context(name))
            with self.subTest(name):
                with kind(server.url, MARKER, ca=self.folder / "ca.pem") as client:
                    error = self.fails(honkdb.ConnectionFailed, lambda c=client: c.query("x"))
                    self.assertEqual(error.code, "certificate_refused")
                    self.assertEqual((server.requests, server.connections), ([], 1))
                    self.fails(honkdb.ConnectionFailed, lambda c=client: c.write(WRITE))

    def test_an_error_before_the_handshake_closes_the_connection(self) -> None:
        # The list keeps the sockets, so that Python does not close them on its own.
        seen: list[socket.socket] = []
        guard = _fork.guard

        def stop(file, *values, **options):
            seen.append(file)
            if isinstance(file, ssl.SSLSocket):
                raise KeyboardInterrupt
            return guard(file, *values, **options)

        server = self.false(OK, context=self.context("good"))
        with (
            honkdb.Client(server.url, MARKER, ca=self.folder / "ca.pem") as client,
            mock.patch("honkdb._fork.guard", stop),
            self.assertRaises(KeyboardInterrupt),
        ):
            client.query("things")
        self.assertIsInstance(seen[-1], ssl.SSLSocket)
        self.assertEqual({one.fileno() for one in seen}, {-1})
        self.assertEqual(server.requests, [])

    @both
    def test_sdk_03_old_tls_is_refused(self, kind) -> None:
        context = self.context("good")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            context.minimum_version = ssl.TLSVersion.TLSv1
            context.maximum_version = ssl.TLSVersion.TLSv1_1
        context.set_ciphers("ALL:@SECLEVEL=0")
        server = self.false(OK, context=context)
        with kind(server.url, MARKER, ca=self.folder / "ca.pem", retries=0) as client:
            self.fails(honkdb.ConnectionFailed, lambda: client.query("things"))
        self.assertEqual(server.requests, [])
        # The server is not the reason: a program that permits the old version gets a connection.
        other = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        other.check_hostname, other.verify_mode = False, ssl.CERT_NONE
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            other.minimum_version = ssl.TLSVersion.TLSv1
        other.set_ciphers("ALL:@SECLEVEL=0")
        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as plain:
            with other.wrap_socket(plain) as old:
                self.assertEqual(old.version(), "TLSv1.1")

    @both
    def test_the_keys_of_a_connection_are_not_written(self, kind) -> None:
        keys = self.folder / f"keys-{kind.__name__}"
        server = self.false(OK, context=self.context("good"))
        with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": str(keys)}):
            with kind(server.url, MARKER, ca=self.folder / "ca.pem") as client:
                client.query("things")
            self.assertFalse(keys.exists())
            # The usual context of Python does write them.
            ssl.create_default_context()
            self.assertTrue(keys.exists())

    @both
    def test_the_authorities_of_the_environment(self, kind) -> None:
        """OpenSSL reads these variables. The person who runs the program decides about them."""
        good, wrong = self.context("good"), self.context("wrong-name")
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.folder / "ca.pem")}):
            with kind(self.false(OK, context=good).url, MARKER) as client:
                client.query("things")
            # They add an authority, but the name must still fit.
            server = self.false(OK, context=wrong)
            with kind(server.url, MARKER) as client:
                self.fails(honkdb.ConnectionFailed, lambda: client.query("things"))
            self.assertEqual(server.requests, [])

    @both
    def test_a_repeat_looks_at_the_clocks_after_the_handshake(self, kind) -> None:
        info = answer({"name": "honkdb", "idempotency": {"seconds": 3600}})
        saved = answer({"committed": True, "inserted_ids": [], "change": 2})
        now, connect, connect_async = (
            _clock.now,
            _sync._Connection.__init__,
            honkdb.AsyncClient._connect,
        )
        for clock in (None, "wall", "steady"):
            writes = []
            opened = []

            def reply(request: bytes, _: int, writes=writes) -> bytes | None:
                if b"/v1/info" in request:
                    return info
                writes.append(request)
                return None if len(writes) == 1 else saved

            def moved(clock=clock, opened=opened) -> _clock.Moment:
                here = now()
                # The third connection is the one of the repeat. The key is good for much longer.
                is_late = clock is not None and len(opened) == 3
                return here._replace(**{clock: getattr(here, clock) + 61}) if is_late else here

            def after(self, *arguments, opened=opened) -> None:
                connect(self, *arguments)
                opened.append(1)

            async def after_async(self, *arguments, opened=opened) -> object:
                found = await connect_async(self, *arguments)
                opened.append(1)
                return found

            server = self.false(reply, context=self.context("good"))
            options = {"ca": self.folder / "ca.pem", "write_keys": True, "timeout": 60}
            with (
                self.subTest(clock=clock),
                mock.patch.object(_clock, "now", moved),
                mock.patch.object(_sync._Connection, "__init__", after),
                mock.patch.object(honkdb.AsyncClient, "_connect", after_async),
                kind(server.url, MARKER, **options) as client,
            ):
                if clock is None:
                    self.assertEqual(client.write(WRITE).change, 2)
                else:
                    self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertEqual(len(opened), 3)
                self.assertEqual(len(writes), 2 if clock is None else 1)

    @both
    def test_plain_http_to_a_tls_server_and_back(self, kind) -> None:
        plain, tls = self.false(OK), self.false(OK, context=self.context("good"))
        with kind(f"https://127.0.0.1:{plain.port}", MARKER, retries=0) as client:
            self.fails(honkdb.ConnectionFailed, lambda: client.query("things"))
        self.assertGreater(len(plain.received), 0)
        self.assertNotIn(MARKER.encode(), plain.received)
        with kind(f"http://127.0.0.1:{tls.port}", MARKER, retries=0, timeout=5) as client:
            self.fails(honkdb.HonkError, lambda: client.query("things"))


if __name__ == "__main__":
    unittest.main()
