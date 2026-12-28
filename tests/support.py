"""Real and false servers on 127.0.0.1 for the tests, with databases and tokens that go away."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import re
import secrets
import socket
import tempfile
import threading
import traceback
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

import programs

import honkdb
from honkdb._http import Answer
from honkdb._model import Hidden
from honkdb._requests import Request

# It looks like a token, so that a test finds it in a text. No server knows it.
MARKER = "hnk_" + "marker" * 8


class Person:
    """A person who joins with a one-time password. The client can do neither this nor sign."""

    def __init__(self, server: RealServer, password: str) -> None:
        self._server = server
        self.token = f"hnk_{secrets.token_hex(32)}"
        self._key = server.folder / f"{self.token[4:12]}.pem"
        public = self._key.with_suffix(".der")
        programs.run("openssl", "genpkey", "-algorithm", "ed25519", "-out", self._key)
        programs.run(
            *("openssl", "pkey", "-in", self._key, "-pubout", "-outform", "DER", "-out", public)
        )
        body = {
            "password": password,
            "computer": "test",
            "key_sha256": sha256(self.token.encode()),
            # The key is the last part of its usual form.
            "confirm_key": public.read_bytes()[-32:].hex(),
        }
        status, answer = self._post("/v1/join", json.dumps(body).encode(), {})
        assert status == 200, answer

    def send(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        """Sends a request with the signature that docs/api/README.md of HonkDB describes."""
        data = json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.token}"}
        _, given = self._post("/v1/sign", b"", headers)
        lines = ["honk-signature-1", given["instance"], given["value"], f"POST {path}"]
        text, signed = self._key.with_suffix(".txt"), self._key.with_suffix(".sig")
        text.write_bytes("".join(f"{line}\n" for line in [*lines, sha256(data)]).encode())
        programs.run(
            *("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", self._key),
            *("-in", text, "-out", signed),
        )
        headers["Honk-Signature"] = f"{given['value']}.{signed.read_bytes().hex()}"
        return self._post(path, data, headers)

    def _post(self, path: str, data: bytes, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if data:
            headers = headers | {"Content-Type": "application/json"}
        connection = http.client.HTTPConnection("127.0.0.1", self._server.port, timeout=60)
        with contextlib.closing(connection):
            connection.request("POST", path, data, headers)
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RealServer:
    """``honk serve`` with an empty database, or with the shop when ``content`` is "demo".

    The owner of the file makes the ``changes`` before the start.
    """

    def __init__(
        self,
        *arguments: str,
        tls: Path | None = None,
        listen: str = "127.0.0.1:0",
        content: str = "new",
        changes: list[dict[str, Any]] | None = None,
    ) -> None:
        self._folder = tempfile.TemporaryDirectory(prefix="honk-sdk-")
        self.folder = Path(self._folder.name)
        self.db = self.folder / "shop.honk"
        self.command(content, self.db)
        if changes:
            file = self.folder / "changes.json"
            file.write_text(json.dumps({"changes": changes}), "utf-8")
            self.command("schema", "apply", self.db, "--file", file)
        self._owner: Person | None = None
        self.token = self.add_token("admin", "admin")
        if tls:
            arguments += ("--tls-cert", str(tls / "cert.pem"), "--tls-key", str(tls / "key.pem"))
        self._arguments = arguments
        self.log: list[str] = []
        self._start(listen)

    def _start(self, listen: str) -> None:
        self._process = programs.start(
            *("honk", "serve", self.db, "--listen", listen, *self._arguments),
            stderr=programs.PIPE,
        )
        assert self._process.stderr
        found = None
        # A warning can be before the address, for example when the root user runs the tests.
        for line in iter(self._process.stderr.readline, ""):
            found = re.search(r"https?://[0-9.:\[\]]+", line)
            if found:
                break
        assert found
        self.url = found[0]
        self.port = int(self.url.rsplit(":", 1)[1])
        self._reader = threading.Thread(
            target=lambda: self.log.extend(self._process.stderr), daemon=True
        )
        self._reader.start()

    def restart(self) -> None:
        """Ends the program without a warning, as a crash does, and starts it at its address."""
        self._process.kill()
        self._end()
        self._start(f"127.0.0.1:{self.port}")

    def command(self, *arguments: object) -> str:
        return programs.run("honk", *arguments)

    def add_token(self, name: str, role: str) -> str:
        """Adds an app that can also use the notes of agents, as far as its role permits it."""
        return self.add_user(name, role, {"read": "use", "write": "add"}.get(role, "none"))

    def add_user(self, name: str, role: str, knowledge: str, *more: str) -> str:
        """Returns the token of an app, or the one-time password of a person."""
        options = ("--role", role, "--knowledge", knowledge, "--days", "1", *more)
        return self.command("user", "add", self.db, name, *options)

    def add_person(self, name: str, role: str, knowledge: str) -> Person:
        return Person(self, self.add_user(name, role, knowledge, "--person"))

    def remove_user(self, name: str) -> None:
        self.command("user", "remove", self.db, name)

    def write_signed(self, *changes: dict[str, Any]) -> None:
        """Writes with the signature of a person, which a change of a role needs."""
        self._owner = self._owner or self.add_person("owner", "admin", "none")
        status, answer = self._owner.send("/v1/write", {"changes": changes})
        assert status == 200, answer

    def close(self) -> None:
        self._process.terminate()
        self._end()
        self._folder.cleanup()

    def _end(self) -> None:
        self._process.wait(40)
        self._reader.join()
        self._process.stderr.close()


def with_check(data: bytes, value: bytes) -> bytes:
    """Adds the header to the first answer in the bytes that is not an early one."""
    start = re.search(rb"HTTP/1\.1 [2-9][0-9]{2}[^\r\n]*\r\n", data)
    if not start:
        return data
    line = b"Honk-Request-Check: " + value + b"\r\n"
    return data[: start.end()] + line + data[start.end() :]


def check_of(request: bytes) -> bytes:
    """The random value of a request."""
    [value] = re.findall(rb"\r\nHonk-Request-Check: ([0-9a-f]{32})\r\n", request)
    return value


class FalseServer:
    """Gives each request to ``answer``, which returns bytes, or ``None`` to close.

    ``requests`` has the bytes of all complete requests, and ``connections`` counts the connections.
    ``received`` also has the bytes that are no request, but only the first ones. The server adds
    the random value of the request to each answer, but not when ``has_check`` is ``False``.
    """

    def __init__(
        self,
        answer: Callable[[bytes, int], bytes | None] | bytes,
        context: Any = None,
        extra: Callable[[socket.socket], None] | None = None,
        place: tuple[str, int] = ("127.0.0.1", 0),
        reads_body: bool = True,
        has_check: bool = True,
    ) -> None:
        self._has_check = has_check
        self._reads_body = reads_body
        self._answer = answer if callable(answer) else lambda *_: answer
        self._context, self._extra = context, extra
        self.requests: list[bytes] = []
        self.received = b""
        self.connections = 0
        self._open: list[socket.socket] = []
        family = socket.AF_INET6 if ":" in place[0] else socket.AF_INET
        self._listener = socket.create_server(place, family=family)
        self.port = self._listener.getsockname()[1]
        self.url = f"{'https' if context else 'http'}://127.0.0.1:{self.port}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            self._open.append(connection)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        try:
            if self._context:
                connection = self._context.wrap_socket(connection, server_side=True)
                self._open.append(connection)
            while request := self._read(connection):
                self.requests.append(request)
                answer = self._answer(request, len(self.requests))
                if answer is None:
                    break
                if self._has_check:
                    answer = with_check(answer, check_of(request))
                connection.sendall(answer)
                if self._extra:
                    self._extra(connection)
        except OSError:
            pass
        finally:
            connection.close()

    def _read(self, connection: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            part = connection.recv(65536)
            if not part:
                return b""
            data += part
            if len(self.received) < 1 << 16:
                self.received += part
        head = data.split(b"\r\n\r\n")[0]
        if not self._reads_body:
            return data
        length = re.search(rb"(?i)content-length: (\d+)", head)
        size = len(head) + 4 + (int(length[1]) if length else 0)
        while len(data) < size:
            data += connection.recv(65536)
        return data

    def close(self) -> None:
        # On Linux, only this ends the wait of another thread for a connection.
        with contextlib.suppress(OSError):
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        for connection in self._open:
            # On Linux, a thread that waits for data keeps the connection open without this.
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            connection.close()


REQUEST_ID = "0123456789abcdef" * 2


def is_query(request: bytes, text: str) -> bool:
    """Is this the text of the query? The other parts of a request have random values."""
    return b'{"query":%s' % json.dumps(text).encode() in request


def answer(
    body: object,
    status: int = 200,
    *headers: str,
    kind: str = "application/json",
    is_honk: bool = True,
) -> bytes:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    lines = [f"HTTP/1.1 {status} X", f"Content-Type: {kind}", f"Content-Length: {len(data)}"]
    if is_honk:
        lines += ["Honk-Api-Version: 1", f"Honk-Request-Id: {REQUEST_ID}"]
    return "\r\n".join([*lines, *headers, "", ""]).encode() + data


def result(rows: list[list[Any]], *types: str, columns: list[str] | None = None) -> dict[str, Any]:
    stats = {"plan": "", "rows": len(rows), "scanned": 0, "truncated": False, "elapsed_us": 1}
    names = columns or [f"c{at}" for at in range(len(types))]
    return {"columns": names, "types": list(types), "rows": rows, "stats": stats}


class BlockingExport:
    """Gives the export of the async client the methods of the sync one."""

    def __init__(self, inner: Any, run: Callable[[Any], Any]) -> None:
        self.inner, self._run = inner, run
        self.columns, self.types = inner.columns, inner.types

    def __enter__(self) -> BlockingExport:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._run(self.inner.close())

    def __iter__(self) -> Any:
        return self._each(aiter(self.inner))

    def records(self) -> Any:
        return self._each(self.inner.records())

    def _each(self, rows: Any) -> Any:
        end = object()

        async def following() -> Any:
            return await anext(rows, end)

        async def leave() -> None:
            await rows.aclose()

        try:
            while (row := self._run(following())) is not end:
                yield row
        finally:
            self._run(leave())


class Blocking:
    """Gives the async client the methods of the sync one, so that one test covers both."""

    def __init__(self, *arguments: Any, **options: Any) -> None:
        self.inner = honkdb.AsyncClient(*arguments, **options)
        self._loop = asyncio.new_event_loop()

    def __getattr__(self, name: str) -> Any:
        method = getattr(self.inner, name)
        if name == "export":
            run = self._loop.run_until_complete
            return lambda *a, **k: BlockingExport(run(method(*a, **k)), run)
        if name.startswith("iter_"):

            def collect(**options: Any) -> list[Any]:
                async def run() -> list[Any]:
                    return [entry async for entry in method(**options)]

                return self._loop.run_until_complete(run())

            return collect
        return lambda *a, **k: self._loop.run_until_complete(method(*a, **k))

    def __enter__(self) -> Blocking:
        return self

    def __exit__(self, *_: object) -> None:
        self._loop.run_until_complete(self.inner.close())
        self._loop.close()


def idle_of(client: Any) -> list[Any]:
    """The connections that wait for the next request."""
    return list(client.inner._idle if isinstance(client, Blocking) else client._pool.idle)


def is_of_package(file: str) -> bool:
    """Is it a file of the package? The folder of the repository can have a similar name."""
    return Path(file).parent.name == "honkdb"


CLIENTS: dict[str, Any] = {"sync": honkdb.Client, "async": Blocking}


def both(test: Callable[..., None]) -> Callable[..., None]:
    """Runs a test with each kind of client."""

    def run(self: Any) -> None:
        for name, kind in CLIENTS.items():
            with self.subTest(client=name):
                test(self, kind)

    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


def make_certificates(folder: Path) -> None:
    """Makes two authorities and four certificates: good, old, wrong name, other authority."""

    def openssl(*arguments: str) -> None:
        programs.run("openssl", *arguments, cwd=folder)

    key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
    authority = (
        *("-addext", "basicConstraints=critical,CA:TRUE"),
        *("-addext", "keyUsage=critical,keyCertSign,cRLSign"),
    )
    for name in ("ca", "other-ca"):
        openssl(
            *("req", "-x509", *key, "-keyout", f"{name}.key", "-out", f"{name}.pem"),
            *("-days", "2", "-subj", f"/CN=Test {name}", *authority),
        )
    now = ("-days", "2")
    past = ("-not_before", "20200101000000Z", "-not_after", "20200102000000Z")
    names = {
        "good": ("IP:127.0.0.1,IP:::1,DNS:localhost", "ca", now),
        "wrong-name": ("DNS:example.com,DNS:[::1]", "ca", now),
        "old": ("IP:127.0.0.1", "ca", past),
        "other": ("IP:127.0.0.1", "other-ca", now),
    }
    for name, (alternatives, issuer, days) in names.items():
        target = folder / name
        target.mkdir()
        (target / "ext").write_text(
            f"subjectAltName={alternatives}\nbasicConstraints=critical,CA:FALSE\n"
            "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
        )
        openssl(
            *("req", *key, "-keyout", f"{name}/key.pem", "-out", f"{name}/csr"),
            *("-subj", f"/CN={name}"),
        )
        openssl(
            *("x509", "-req", "-in", f"{name}/csr", "-CA", f"{issuer}.pem"),
            *("-CAkey", f"{issuer}.key", "-extfile", f"{name}/ext"),
            *("-out", f"{name}/cert.pem", *days),
        )


def silence(*_: object) -> None:
    """Closes the connection without an answer."""


OK = answer(result([[1]], "int"))
WRITE = [{"op": "delete", "collection": "things", "id": 1}]


class Attack(unittest.TestCase):
    def false(self, *arguments, **options) -> FalseServer:
        server = FalseServer(*arguments, **options)
        self.addCleanup(server.close)
        return server

    def fails(self, kind, action) -> honkdb.HonkError:
        # ``assertRaises`` removes the traceback, and the next check needs it.
        try:
            action()
        except kind as error:
            self.assertIsNotNone(error.__traceback__)
            self.check_no_token(error)
            return error
        raise AssertionError(f"{kind.__name__} expected")

    def variables_of(self, error: BaseException) -> str:
        """Returns the variables that a tool for errors shows for the functions of the package."""
        whole = traceback.TracebackException.from_exception(error, capture_locals=True)
        # The variables of the test itself are not those of the package.
        frames = [frame for frame in whole.stack if is_of_package(frame.filename)]
        # Without a frame, a check would look at nothing.
        self.assertTrue(frames)
        return str([frame.locals for frame in frames])

    def check_no_token(self, error: BaseException) -> None:
        """Looks at all that a log or a tool for errors shows, and at what the error holds."""
        for name, value in vars(error).items():
            if name == "__notes__":
                self.assertNotIn(MARKER, "".join(value))
                continue
            # Not an answer, a request or a socket. ``Hidden`` has only the text of the server.
            if isinstance(value, Hidden):
                self.assertIsInstance(value.reveal(), honkdb.ServerMessage | None)
            else:
                self.assertIsInstance(value, str | int | None)
        shown = [str(error), repr(error), repr(vars(error)), self.variables_of(error)]
        self.assertNotIn(MARKER, "".join(shown))
        for frame, _ in traceback.walk_tb(error.__traceback__):
            if is_of_package(frame.f_code.co_filename):
                kinds = Answer | Request | socket.socket
                self.assertFalse([k for k, v in frame.f_locals.items() if isinstance(v, kinds)])
        self.assertIsNone(error.__context__)
        if "error_in_program" in str(error):
            # The cause is an error of the program itself, which has no variable of this call.
            self.assertIsNone(error.__cause__.__traceback__)
            self.assertNotIn(MARKER, repr(error.__cause__) + repr(vars(error.__cause__)))
        else:
            self.assertIsNone(error.__cause__)
