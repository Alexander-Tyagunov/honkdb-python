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

import lobsterdb
from support import MARKER, OK, WRITE, Attack, RealServer, both, make_certificates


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
            error = self.fails(lobsterdb.ConnectionFailed, client.describe)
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
                    error = self.fails(lobsterdb.ConnectionFailed, lambda c=client: c.query("x"))
                    self.assertEqual(error.code, "certificate_refused")
                    self.assertEqual((server.requests, server.connections), ([], 1))
                    self.fails(lobsterdb.ConnectionFailed, lambda c=client: c.write(WRITE))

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
            self.fails(lobsterdb.ConnectionFailed, lambda: client.query("things"))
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
                self.fails(lobsterdb.ConnectionFailed, lambda: client.query("things"))
            self.assertEqual(server.requests, [])

    @both
    def test_plain_http_to_a_tls_server_and_back(self, kind) -> None:
        plain, tls = self.false(OK), self.false(OK, context=self.context("good"))
        with kind(f"https://127.0.0.1:{plain.port}", MARKER, retries=0) as client:
            self.fails(lobsterdb.ConnectionFailed, lambda: client.query("things"))
        self.assertGreater(len(plain.received), 0)
        self.assertNotIn(MARKER.encode(), plain.received)
        with kind(f"http://127.0.0.1:{tls.port}", MARKER, retries=0, timeout=5) as client:
            self.fails(lobsterdb.LobsterError, lambda: client.query("things"))


if __name__ == "__main__":
    unittest.main()
