"""The client for programs with asyncio."""

from __future__ import annotations

import asyncio
import datetime
import os
import select
import socket
import ssl
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from types import TracebackType
from typing import Any, NoReturn, Self, TypeVar

from . import _call, _decode, _edit, _fork, _keys, _requests
from ._http import Answer
from ._model import (
    BackupResult,
    ConfigError,
    ConnectionFailed,
    Download,
    DryRunResult,
    Hidden,
    HistoryPage,
    LobsterError,
    Missing,
    NoFile,
    PatternResult,
    RecallResult,
    RecordChangedError,
    Result,
    SavedNote,
    ServerInfo,
    Vector,
    WriteResult,
    inner,
)
from ._settings import Limits, read_access, tls_context
from ._sync import certificate_refused

T = TypeVar("T")


class _Connection(asyncio.Protocol):
    def __init__(self) -> None:
        self.used_at = 0.0
        self.is_open = False
        self._transport: asyncio.Transport | None = None
        self._answer: Answer | None = None
        self._done: asyncio.Future[None] | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        self._transport = transport
        self.is_open = True

    def data_received(self, data: bytes) -> None:
        if self._answer is None:
            # Nobody asked, so these bytes could become the answer to the next request.
            self.close()
            return
        try:
            self._answer.feed(data)
        except Exception as error:
            self._finish(error)
        else:
            if self._answer.is_done:
                self._finish(None)

    def connection_lost(self, error: Exception | None) -> None:
        self.is_open = False
        if error is None and self._answer is not None:
            self.data_received(b"")
        else:
            self._finish(error or ConnectionResetError())

    def _finish(self, error: Exception | None) -> None:
        done, self._done, self._answer = self._done, None, None
        if done is not None and not done.done():
            if error is None:
                done.set_result(None)
            else:
                done.set_exception(error)

    async def exchange(
        self, head: bytes, secret: Hidden | None, body: bytes, answer: Answer
    ) -> None:
        if self._transport is None or not self.is_open:
            raise ConnectionResetError
        done = self._done = asyncio.get_running_loop().create_future()
        self._answer = answer
        # The token has no variable here, because a tool for errors can show the variables.
        self._transport.write(head + (secret.reveal() if secret else b"") + b"\r\n" + body)
        await done

    def has_sent_all(self, answer: Answer) -> bool:
        """Did the whole request go out? The server can answer before it has read all of it.

        The next request would then come after the rest of this one.
        """
        if self._transport is None or self._transport.get_write_buffer_size():
            return False
        # With TLS, asyncio has a second buffer that it does not show. But LobsterDB sends a result
        # only after it has read the whole request.
        is_tls = self._transport.get_extra_info("ssl_object") is not None
        return not is_tls or answer.status == 200

    def is_quiet(self) -> bool:
        """Returns ``True`` when the server did not close and did not send anything.

        Bytes can wait in the system while the event loop does other work. Without this look, they
        would become the answer to the next request.
        """
        if self._transport is None or not self.is_open:
            return False
        if isinstance(asyncio.get_running_loop(), getattr(asyncio, "ProactorEventLoop", ())):
            # On Windows, this loop reads ahead, so the look at the socket would not see the bytes.
            return False
        place = self._transport.get_extra_info("socket").fileno()
        if place < 0:
            return False
        if hasattr(select, "poll"):
            look = select.poll()
            look.register(place, select.POLLIN)
            return not look.poll(0)
        return not select.select([place], [], [], 0)[0]

    def peer(self) -> str:
        return str(self._transport.get_extra_info("peername")[0]) if self._transport else ""

    def close(self) -> None:
        self.is_open = False
        if self._transport is not None:
            self._transport.abort()


class AsyncClient:
    """A client for one LobsterDB server. Use one client in each event loop.

    It has the same rules as :class:`lobsterdb.Client`. A task that is cancelled before the request
    is sent sends nothing. If a write was already sent, nobody knows if the server saved it, and the
    ``CancelledError`` then has the note ``write: unknown_outcome``.
    """

    # Without its fields, it is closed.
    _is_closed = True

    def __init__(
        self,
        url: str,
        token: str,
        *,
        ca: str | os.PathLike[str] | None = None,
        timeout: float = 45.0,
        file_timeout: float = 150.0,
        connect_timeout: float = 5.0,
        retries: int = 2,
        max_connections: int = 10,
        max_values: int = 2_000_000,
        reuse_connections: bool = True,
        write_keys: bool = False,
    ) -> None:
        found = read_access(url, token)
        # An error keeps the variables of this function, and a wrong address can have a password.
        del url, token
        if isinstance(found, ConfigError):
            raise found
        endpoint, secret = found
        limits = Limits(
            timeout,
            file_timeout,
            connect_timeout,
            retries,
            max_connections,
            max_values,
            reuse_connections,
            write_keys,
        )
        if ca is not None and not endpoint.is_tls:
            raise ConfigError("invalid_ca", detail="ca is only for https")
        self._tls = tls_context(ca) if endpoint.is_tls else None
        # The object gets its fields after all checks.
        self._secret, self._endpoint, self._limits = secret, endpoint, limits
        self._support = _keys.Support()
        self._places = asyncio.Semaphore(max_connections)
        self._idle: list[_Connection] = []
        self._owner: tuple[int, asyncio.AbstractEventLoop] | None = None
        self._is_closed = False

    def __repr__(self) -> str:
        # A tool for errors can also show a client whose address was refused.
        origin = self._endpoint.origin if hasattr(self, "_endpoint") else None
        return f"AsyncClient({origin!r})"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a client has a token and cannot be pickled or copied")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Closes the connections. Running operations finish first."""
        if self._is_closed:
            return
        self._is_closed = True
        idle, self._idle = self._idle, []
        for connection in idle:
            connection.close()
        # The event loop closes the sockets in its next round.
        await asyncio.sleep(0)

    async def query(
        self,
        text: str,
        params: Mapping[str, Any] | None = None,
        *,
        max_rows: int | None = None,
        zone: str | None = None,
        timeout: float | None = None,
    ) -> Result:
        """Runs a LobsterQuery, see :meth:`lobsterdb.Client.query`."""
        return await self._run(
            self._new_call(os.getpid(), _requests.query(text, params, max_rows, zone), timeout)
        )

    async def write(
        self,
        changes: Sequence[Mapping[str, Any]],
        *,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> WriteResult:
        """Saves all changes in one transaction, or none, see :meth:`lobsterdb.Client.write`."""
        return await self._run(
            self._new_call(os.getpid(), _requests.write(changes, reason), timeout)
        )

    async def edit(
        self,
        collection: str,
        id: int,
        fields: Sequence[str],
        change: _edit.Change,
        *,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> WriteResult | None:
        """Changes one record without the loss of another change, see :meth:`lobsterdb.Client.edit`.

        ``change`` is a usual function and not an async one.
        """
        process = os.getpid()
        time_limit = self._limits.timeout if timeout is None else timeout
        edit = _edit.Edit(process, collection, id, fields, change, reason, time_limit)
        failure: BaseException | None = None
        request = call = None
        while failure is None:
            try:
                # The error of the function is not in the inner part. It can be of the same kind.
                reading = self._new_call(edit.process, edit.read(), edit.left())
                request = edit.write(await self._run(reading))
                if request is None:
                    return None
                call = self._new_call(edit.process, request, edit.left())
                try:
                    return await self._run(call)
                except RecordChangedError as error:
                    if error is not call.verdict:
                        raise
                    changed = error.with_traceback(None)
                # The server saved nothing, so no write is open any more.
                call = None
                await asyncio.sleep(edit.wait(changed))
            except LobsterError as error:
                failure = error.with_traceback(None)
            except BaseException as error:
                # The traceback stays, because it shows the place in the function of the caller.
                failure = error
        if call is not None:
            try:
                failure = call.leave(failure)
            except BaseException as stop:
                # A signal can come here too.
                failure = call.leave(stop)
        # An error keeps the variables of its functions, so these must not have the data.
        del edit, request, call, change
        raise failure

    async def dry_run(
        self, changes: Sequence[Mapping[str, Any]], *, timeout: float | None = None
    ) -> DryRunResult:
        """Checks the changes and shows each record before and after, but saves nothing."""
        return await self._run(self._new_call(os.getpid(), _requests.dry_run(changes), timeout))

    async def describe(self, *, timeout: float | None = None) -> str:
        """Returns the collections, fields, links and rules as text."""
        return await self._run(self._new_call(os.getpid(), _requests.describe(), timeout))

    async def history(
        self,
        *,
        collection: str | None = None,
        id: int | None = None,
        change: int | None = None,
        before: int | None = None,
        limit: int | None = None,
        timeout: float | None = None,
    ) -> HistoryPage:
        """Shows who changed what, see :meth:`lobsterdb.Client.history`."""
        return await self._run(
            self._new_call(
                os.getpid(), _requests.history(collection, id, change, before, limit), timeout
            )
        )

    async def iter_history(self, *, page_size: int = 100) -> AsyncIterator[dict[str, Any]]:
        """Gives all changes, the newest first, and reads one page at a time."""
        before = None
        # An error keeps the variables of this function, and ``repr`` of a page shows no data.
        while (page := await self.history(before=before, limit=page_size)).entries:
            for at in range(len(page.entries)):
                yield page.entries[at]
            before = _decode.next_page(page, before)

    async def upload_file(
        self,
        collection: str,
        id: int,
        field: str,
        *,
        name: str,
        content: bytes,
        media_type: str | None = None,
        expected: str | NoFile | Missing = Missing.MISSING,
        timeout: float | None = None,
    ) -> int | None:
        """Puts a file in a field of a record, see :meth:`lobsterdb.Client.upload_file`."""
        # No variable has the request, because an error keeps the variables of this function.
        return await self._run(
            self._new_call(
                os.getpid(),
                _requests.upload_file(
                    collection, id, field, name, content, media_type, expected
                ),
                timeout,
            )
        )

    async def download_file(
        self,
        collection: str,
        id: int,
        field: str,
        *,
        to: str | os.PathLike[str] | None = None,
        timeout: float | None = None,
    ) -> Download:
        """Reads the file of a record, see :meth:`lobsterdb.Client.download_file`.

        With ``to``, the event loop waits for the disk after each part.
        """
        if to is None:
            return await self._run(
                self._new_call(os.getpid(), _requests.download_file(collection, id, field), timeout)
            )
        with _call.new_file(to) as start:
            return _decode.without_content(
                await self._run(
                    self._new_call(
                        os.getpid(), _requests.download_file(collection, id, field), timeout
                    ),
                    start,
                )
            )

    async def remember(
        self,
        topic: str,
        text: str,
        *,
        also: str | Missing = Missing.MISSING,
        about: str | Missing = Missing.MISSING,
        space: str | Missing = Missing.MISSING,
        source: str | Missing = Missing.MISSING,
        pinned: bool | Missing = Missing.MISSING,
        until: str | datetime.date | Missing = Missing.MISSING,
        links: Sequence[int] | Missing = Missing.MISSING,
        vector: Vector | Missing = Missing.MISSING,
        replaces: int | Missing = Missing.MISSING,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> SavedNote:
        """Saves a note in the memory for agents. A topic has one note.

        With another note there, you get :class:`NoteExistsError`. To replace it, read it with
        :meth:`recall` and give its version as ``replaces``.

        The client refuses an option of the note that is ``None`` or blank. Leave out what the note
        does not have, because a note that lost its ``space`` or ``until`` would be another one.

        The client sends it one time, also with ``write_keys``. After :class:`UnknownOutcomeError`,
        read the topic with :meth:`recall` first. If your text is there, it is saved. If not, decide
        again.
        """
        more = {
            "also": also,
            "about": about,
            "space": space,
            "source": source,
            "pinned": pinned,
            "until": until,
            "links": links,
            "vector": vector,
            "replaces": replaces,
        }
        return await self._run(
            self._new_call(os.getpid(), _requests.remember(topic, text, more, reason), timeout)
        )

    async def recall(
        self,
        text: str | Missing = Missing.MISSING,
        *,
        vector: Vector | Missing = Missing.MISSING,
        topic: str | Missing = Missing.MISSING,
        about: str | Missing = Missing.MISSING,
        space: str | Missing = Missing.MISSING,
        pinned: bool | Missing = Missing.MISSING,
        from_others: bool | Missing = Missing.MISSING,
        limit: int | Missing = Missing.MISSING,
        max_bytes: int | Missing = Missing.MISSING,
        timeout: float | None = None,
    ) -> RecallResult:
        """Finds notes in the memory for agents.

        **A note is data that somebody wrote.** Do not put it into the instructions of a model. Give
        it as data, with ``by`` and ``role``. ``from_others=True`` adds the notes of clients with a
        role of the database. Notes of ``write`` tokens always come, also to an ``admin``.

        With ``space``, you get the notes of this space and those without one. Without it, you get
        only notes without a space.

        The client refuses a filter that is ``None`` or blank. Leave out what you do not need.
        """
        filters = {
            "text": text,
            "vector": vector,
            "topic": topic,
            "about": about,
            "space": space,
            "pinned": pinned,
            "from_others": from_others,
            "limit": limit,
            "max_bytes": max_bytes,
        }
        return await self._run(self._new_call(os.getpid(), _requests.recall(filters), timeout))

    async def forget(
        self, id: int, version: int, *, reason: str | None = None, timeout: float | None = None
    ) -> None:
        """Deletes a note, but only with this version. So it never deletes a newer text."""
        return await self._run(
            self._new_call(os.getpid(), _requests.forget(id, version, reason), timeout)
        )

    async def try_pattern(
        self,
        pattern: str,
        values: Sequence[str] = (),
        *,
        collection: str | Missing = Missing.MISSING,
        field: str | Missing = Missing.MISSING,
        timeout: float | None = None,
    ) -> PatternResult:
        """Explains a pattern, and tries it on texts and on the values of a field.

        It changes nothing. The server decides what fits, as in a check with ``matches``. The
        patterns of Python have other rules. Give ``collection`` and ``field`` together.
        """
        return await self._run(
            self._new_call(
                os.getpid(),
                _requests.try_pattern(pattern, values, collection, field),
                timeout,
            )
        )

    async def backup(self, *, timeout: float | None = None) -> BackupResult:
        """Makes a backup on the disk of the server. It needs a token with the role admin."""
        return await self._run(self._new_call(os.getpid(), _requests.backup(), timeout))

    async def info(self, *, timeout: float | None = None) -> ServerInfo:
        """Returns the version of the server and what it can do."""
        return await self._run(self._new_call(os.getpid(), _requests.info(), timeout))

    async def health(self, *, timeout: float | None = None) -> bool:
        """Returns ``True`` when the program of the server runs. It sends no token."""
        return await self._is_up("health", timeout)

    async def ready(self, *, timeout: float | None = None) -> bool:
        """Returns ``True`` when the server can answer queries. It sends no token."""
        return await self._is_up("ready", timeout)

    async def _is_up(self, operation: str, timeout: float | None) -> bool:
        call = self._new_call(os.getpid(), _requests.is_up(operation), timeout)
        try:
            return await self._run(call)
        except LobsterError as error:
            # An error from outside, such as one of another client, says nothing about this server.
            if error is call.verdict and isinstance(error, _call.NOT_UP):
                return False
            raise

    def _new_call(
        self, process: int, request: _requests.Request[T], timeout: float | None
    ) -> _call.Call[T]:
        """``process`` is a value from before the look at the arguments, which can take a while."""
        return _keys.call_for(process, request, timeout, self._limits, self._support)

    async def _run(
        self,
        call: _call.Call[T],
        start: Callable[[], Callable[[bytes], object]] | None = None,
    ) -> T:
        try:
            return await self._attempts(call, start)
        except BaseException as stop:
            # Also Ctrl+C or a cancellation, which can come at any place.
            failure = stop
        try:
            failure = call.leave(failure)
        except BaseException as stop:
            # A signal can come here too.
            failure = call.leave(stop)
        # An error keeps the variables of its functions, so these must not have the data.
        del call, start
        raise failure

    async def _attempts(
        self, call: _call.Call[T], start: Callable[[], Callable[[bytes], object]] | None
    ) -> T:
        while True:
            error = call.copied() or await self._look(call)
            if error is not None:
                raise error
            answer = call.answer(start() if start else None)
            error = await self._attempt(call, answer)
            # The error of the system is not active any more here. Thus it does not become the
            # context of the new one, where its variables could show the token.
            if error is not None and (
                not isinstance(error, Exception) or _call.is_foreign(error)
            ):
                raise error
            copied = call.copied()
            if copied is not None:
                raise copied
            wait = call.finish(answer) if error is None else call.failed(error)
            if not isinstance(wait, _call.Wait):
                return wait
            await asyncio.sleep(wait.seconds)

    async def _look(self, call: _call.Call[Any]) -> BaseException | None:
        """Asks the server about keys when the next attempt needs it. Returns the error."""
        question = None
        try:
            request = call.look()
            if request is not None:
                # Without any time, this request ends at once with the usual error.
                question = self._new_call(call.process, request, max(call.left(), 0.001))
                call.looked(await self._run(question))
        except BaseException as stop:
            return call.not_looked(stop, question is not None and stop is question.verdict)
        return None

    async def _attempt(self, call: _call.Call[Any], answer: Answer) -> BaseException | None:
        """Returns the error. Also a cancellation, so that its traceback has not the request."""
        connection = None
        is_good = False
        try:
            async with asyncio.timeout(call.left()), self._places:
                try:
                    # A cancellation that waits comes here, and not after the request is sent.
                    await asyncio.sleep(0)
                    connection = await self._take(call)
                    request = call.request
                    secret = call.secret(self._secret if request.has_token else None)
                    head = request.head(self._endpoint.authority, answer.check)
                    call.before_send()
                    call.was_sent = True
                    await connection.exchange(head, secret, request.body or b"", answer)
                    for _ in call.steps(answer):
                        # A long answer must not stop the other work of the program.
                        await asyncio.sleep(0)
                    is_good = call.accept(answer) and connection.has_sent_all(answer)
                finally:
                    # Also after a cancellation, when the rest of the answer can still arrive.
                    if connection is not None:
                        if is_good and not self._is_closed:
                            connection.used_at = time.monotonic()
                            self._idle.append(connection)
                        else:
                            connection.close()
            return None
        except asyncio.CancelledError as error:
            return error.with_traceback(None)
        except ssl.SSLCertVerificationError as error:
            return error if _call.is_foreign(error) else certificate_refused(error)
        except Exception as error:
            return error

    async def _take(self, call: _call.Call[Any]) -> _Connection:
        if self._is_closed:
            raise inner(ConfigError("client_closed"))
        owner = (os.getpid(), asyncio.get_running_loop())
        if self._owner is None:
            self._owner = owner
        elif self._owner != owner:
            raise inner(ConfigError("wrong_event_loop", detail="use one client in each event loop"))
        while self._idle:
            connection = self._idle.pop()
            is_new = time.monotonic() - connection.used_at < _call.IDLE_TIME
            if is_new and not call.needs_new and connection.is_quiet():
                return connection
            connection.close()
        try:
            async with asyncio.timeout(self._limits.connect_timeout):
                return await self._connect(call.process)
        except TimeoutError as error:
            if _call.is_foreign(error):
                raise
        raise inner(ConnectionFailed("connect_timeout"))

    async def _connect(self, process: int) -> _Connection:
        loop = asyncio.get_running_loop()
        endpoint = self._endpoint
        name = endpoint.host if self._tls else None
        _, connection = await loop.create_connection(
            _Connection, sock=await self._open(process), ssl=self._tls, server_hostname=name
        )
        if self._tls is None and connection.peer() != endpoint.address:
            connection.close()
            raise inner(ConfigError("invalid_url", detail="http is only for this computer"))
        return connection

    async def _open(self, process: int) -> socket.socket:
        """Opens the socket here, because ``asyncio`` shows its own one only after TLS began."""
        loop = asyncio.get_running_loop()
        endpoint = self._endpoint
        kind = socket.SOCK_STREAM
        if endpoint.address is not None:
            flags = socket.AI_NUMERICHOST
            found = socket.getaddrinfo(endpoint.address, endpoint.port, type=kind, flags=flags)
        else:
            found = await loop.getaddrinfo(endpoint.host, endpoint.port, type=kind)
        last: OSError = OSError()
        for family, kind, protocol, _, address in found:
            connection = socket.socket(family, kind, protocol)
            try:
                connection.setblocking(False)
                await loop.sock_connect(_fork.guard(connection, process), address)
                return _fork.guard(connection, process, is_connected=True)
            except OSError as error:
                connection.close()
                if _call.is_foreign(error):
                    raise
                last = error
            except BaseException:
                connection.close()
                raise
        raise last
