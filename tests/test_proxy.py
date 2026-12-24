"""SDK-05: a proxy of the environment or of the system never gets a connection.

Each case runs in its own process, so that the variables do not reach other tests. Other
tests use the proxy on purpose, to show that the listener sees a connection.
"""

from __future__ import annotations

import json
import socket
import tempfile
import time
import unittest
from pathlib import Path

import programs
from support import OK, Attack, FalseServer, RealServer, make_certificates

NAMES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")

START = """
import asyncio, json, socket, sys
job = json.loads(sys.stdin.read())
if job["system"]:
    # The settings of the system, without a change to the real ones.
    port = job["system"]
    found = {name: f"http://127.0.0.1:{port}" for name in ("http", "https", "all")}
    try:
        import _scproxy
        _scproxy._get_proxies = lambda: found
        _scproxy._get_proxy_settings = lambda: {"exclude_simple": False, "exceptions": ()}
    except ImportError:
        import urllib.request
        urllib.request.getproxies = lambda: found
        urllib.request.proxy_bypass = lambda host, proxies=None: False
"""

CLIENT = START + """
import lobsterdb
real = socket.getaddrinfo
# A server with a name that is not of this computer, but without a real connection to it.
socket.getaddrinfo = lambda host, *a, **k: real(
    "127.0.0.1" if host in ("example.com", b"example.com") else host, *a, **k)

async def run(url, token, options):
    async with lobsterdb.AsyncClient(url, token, retries=0, **options) as client:
        return await client.describe()

for url, token, options in job["calls"]:
    with lobsterdb.Client(url, token, retries=0, **options) as client:
        assert "no collections" in client.describe()
    assert "no collections" in asyncio.run(run(url, token, options))
print("done", len(job["calls"]))
"""

OTHER = START + """
import urllib.request
try:
    urllib.request.urlopen(job["url"], timeout=5).read()
except OSError:
    pass
print("done")
"""


class Proxy(Attack):
    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        certificates = Path(folder.name)
        make_certificates(certificates)
        cls.calls = []
        for listen, hosts in (("127.0.0.1:0", ("127.0.0.1", "localhost")), ("[::1]:0", ("[::1]",))):
            server = RealServer(listen=listen)
            cls.addClassCleanup(server.close)
            cls.calls += [[f"http://{host}:{server.port}", server.token, {}] for host in hosts]
        # Its certificate is for example.com.
        server = RealServer("--host", "example.com", tls=certificates / "wrong-name")
        cls.addClassCleanup(server.close)
        ca = {"ca": str(certificates / "ca.pem")}
        cls.calls.append([f"https://example.com:{server.port}", server.token, ca])

    def run_python(self, code: str, proxy: FalseServer | None, **job: object) -> str:
        variables = {"PYTHONPATH": str(programs.PACKAGE / "src")}
        if proxy:
            variables |= dict.fromkeys(NAMES, proxy.url)
        text = json.dumps({"system": None} | job)
        return programs.run("python", "-c", code, text=text, variables=variables)

    def count(self, proxy: FalseServer) -> int:
        """Returns the number of connections. Its own one comes last, after all the others."""
        before = proxy.connections
        with socket.create_connection(("127.0.0.1", proxy.port)) as last:
            last.sendall(b"LAST\r\n\r\n")
            end = time.monotonic() + 5
            while b"LAST\r\n\r\n" not in proxy.requests and time.monotonic() < end:
                time.sleep(0.01)
        self.assertIn(b"LAST\r\n\r\n", proxy.requests)
        self.assertGreater(proxy.connections, before)
        return proxy.connections - 1

    def test_the_variables_of_the_environment(self) -> None:
        proxy = self.false(OK)
        self.assertEqual(self.run_python(CLIENT, proxy, calls=self.calls), "done 4")
        self.assertEqual(self.count(proxy), 0)

    def test_the_settings_of_the_system(self) -> None:
        proxy = self.false(OK)
        got = self.run_python(CLIENT, None, calls=self.calls, system=proxy.port)
        self.assertEqual(got, "done 4")
        self.assertEqual(self.count(proxy), 0)

    def test_the_listener_sees_a_program_that_uses_the_proxy(self) -> None:
        server = self.false(OK)
        for scheme in ("http", "https"):
            for is_system in (False, True):
                with self.subTest(scheme=scheme, is_system=is_system):
                    proxy = self.false(OK)
                    self.run_python(
                        OTHER,
                        None if is_system else proxy,
                        url=f"{scheme}://127.0.0.1:{server.port}",
                        system=proxy.port if is_system else None,
                    )
                    self.assertEqual(self.count(proxy), 1)
        self.assertEqual(server.connections, 0)


if __name__ == "__main__":
    unittest.main()
