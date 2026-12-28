"""The client for programs without asyncio."""

from __future__ import annotations

import datetime
import os
import queue
import socket
import ssl
import time
from _thread import start_new_thread
from collections.abc import Callable, Iterator, Mapping, Sequence
from types import TracebackType
from typing import Any, NoReturn, Self, TypeVar

from . import _call, _decode, _edit, _export, _fork, _keys, _requests
from ._export import Rows
from ._http import Answer
from ._model import (
    BackupResult,
    ConfigError,
    ConnectionFailed,
    ContentResult,
    Download,
    DryRunResult,
    Hidden,
    HistoryPage,
    LoadDryRun,
    LoadResult,
    HonkError,
    Missing,
    NoFile,
    PatternResult,
    RecallResult,
    RecordChangedError,
    RequestTimeout,
    Result,
    SavedNote,
    Schema,
    ServerInfo,
    Vector,
    WriteResult,
    inner,
)
from ._pool import Pool
from ._settings import Endpoint, Limits, read_access, tls_context

T = TypeVar("T")
_READ = 256 << 10
_NO_PLACE = "all connections were in use, so nothing was sent"


def certificate_refused(error: ssl.SSLCertVerificationError) -> ConnectionFailed:
    detail = f"the certificate of the server is not valid (OpenSSL code {error.verify_code})"
    return inner(ConnectionFailed("certificate_refused", detail=detail))


class _Connection:
    def __init__(
        self, endpoint: Endpoint, tls: ssl.SSLContext | None, end: float, process: int
    ) -> None:
        self.used_at = 0.0
        self._socket = _connect(endpoint, end, process)
        try:
            self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if tls is not None:
                self._socket.settimeout(_left(end))
                # It is a new object, which must be in the list before the first byte goes out.
                self._socket = tls.wrap_socket(
                    self._socket, server_hostname=endpoint.host, do_handshake_on_connect=False
                )
                _fork.guard(self._socket, process, is_connected=True)
                self._socket.do_handshake()
            elif self._socket.getpeername()[0] != endpoint.address:
                raise inner(ConfigError("invalid_url", detail="http is only for this computer"))
        except BaseException:
            self.close()
            raise

    def exchange(self, head: bytes, secret: Hidden | None, body: bytes, answer: Answer,
                 end: float) -> None:
        self._socket.settimeout(_left(end))
        # The token has no variable here, because a tool for errors can show the variables.
        self._socket.sendall(head + (secret.reveal() if secret else b"") + b"\r\n" + body)
        while not answer.is_ready:
            self.read(answer, end)

    def read(self, answer: Answer, end: float) -> None:
        self._socket.settimeout(_left(end))
        answer.feed(self._socket.recv(_READ))

    def is_quiet(self) -> bool:
        """Returns ``True`` when the server did not close and did not send anything."""
        if isinstance(self._socket, ssl.SSLSocket) and self._socket.pending():
            return False
        try:
            self._socket.settimeout(0)
            # The method of the plain socket, because the one for TLS cannot look without reading.
            socket.socket.recv(self._socket, 1, socket.MSG_PEEK)
        except OSError as error:
            if _call.is_foreign(error):
                raise
            return isinstance(error, BlockingIOError)
        return False

    def close(self) -> None:
        self._socket.close()


def _left(end: float) -> float:
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _find(endpoint: Endpoint, end: float) -> list[Any]:
    """Asks the system for the addresses of a host, but only until ``end``."""
    kind = socket.SOCK_STREAM
    if endpoint.address is not None:
        flags = socket.AI_NUMERICHOST
        return socket.getaddrinfo(endpoint.address, endpoint.port, type=kind, flags=flags)
    found: queue.SimpleQueue[list[Any] | OSError] = queue.SimpleQueue()

    def ask() -> None:
        try:
            found.put(socket.getaddrinfo(endpoint.host, endpoint.port, type=kind))
        except (OSError, UnicodeError):
            found.put(OSError())

    # The question to the DNS has no time limit of its own. This thread can wait for it alone, and
    # does not keep the program alive. ``threading.Thread`` would first wait for the new thread.
    start_new_thread(ask, ())
    try:
        answer = found.get(timeout=_left(end))
    except queue.Empty as error:
        if _call.is_foreign(error):
            raise
        answer = TimeoutError()
    if isinstance(answer, OSError):
        raise answer
    return answer


def _connect(endpoint: Endpoint, end: float, process: int) -> socket.socket:
    last: OSError = OSError()
    for family, kind, protocol, _, address in _find(endpoint, end):
        connection = socket.socket(family, kind, protocol)
        try:
            _fork.guard(connection, process)
            connection.settimeout(_left(end))
            connection.connect(address)
            return _fork.guard(connection, process, is_connected=True)
        except OSError as error:
            connection.close()
            if _call.is_foreign(error):
                raise
            last = error
        except BaseException:
            # Ctrl+C or an error from a function for a signal.
            connection.close()
            raise
    raise last


class Export:
    """The rows of an export, one after the other. Use it in ``with``, and in one loop.

    **The rows are complete only after the normal end of the loop.** After any error in the loop,
    rows are missing. The rows have the same values as those of a query.

    A second loop is an error. When the program stops earlier, the connection closes.
    """

    def __init__(self, rows: Rows) -> None:
        assert rows.call is not None
        # Without a reference in both directions, the connection closes with the last reference.
        self._call, rows.call = rows.call, None
        self._rows = rows
        self._has_begun = self._is_closed = False
        self.columns, self.types = rows.columns, rows.types

    def __repr__(self) -> str:
        return f"{type(self).__name__}({len(self.columns)} columns)"

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Closes the connection. The other rows do not come any more."""
        self._is_closed = True
        if self._call.kept is not None:
            self._call.kept.close()

    def __iter__(self) -> Iterator[list[Any]]:
        self._begin()
        return self._read()

    def records(self) -> Iterator[dict[str, Any]]:
        """Gives each row as a dictionary with the names of the columns."""
        names = _export.names_of(self.columns)
        self._begin()
        return (dict(zip(names, row, strict=True)) for row in self._read())

    def _begin(self) -> None:
        if self._has_begun:
            # An empty loop would look like an empty collection.
            raise ConfigError("already_read", operation="export", detail=_export.ALREADY_READ)
        self._has_begun = True

    def _read(self) -> Iterator[list[Any]]:
        try:
            while (row := self._next()) is not None:
                yield row
        finally:
            self.close()

    def _next(self) -> list[Any] | None:
        """Returns the next row, or ``None`` at the normal end."""
        try:
            while True:
                if self._is_closed:
                    raise inner(ConfigError("export_closed"))
                _left(self._call.end_time)
                row = self._rows.take()
                if row is not None or self._rows.is_complete:
                    return row
                connection = self._call.kept
                assert isinstance(connection, _Connection)
                connection.read(self._rows.answer, self._call.end_time)
        except BaseException as stop:
            failure = stop
        self._is_closed = True
        raise self._call.stopped(failure)


class Client:
    """A client for one HonkDB server. Threads can share it.

    ``http`` works only for this computer. The client connects to ``localhost`` as 127.0.0.1, never
    ::1. For ``https``, the client always checks the certificate: against the authorities of the
    system, or only against those in the PEM file ``ca``. It follows no redirect and uses no proxy
    from the environment.

    ``max_values`` limits the number of values in one answer, because many small values need far
    more memory than their text.

    The client uses a connection again. With ``reuse_connections=False``, it opens a new one for
    each request, which is slower.

    With ``write_keys=True``, each write has a random key, and the client sends it again after a
    lost answer. The server saves it one time.

    After Ctrl+C during a write that was already sent, nobody knows if the server saved it. The
    ``KeyboardInterrupt`` then has the note ``write: unknown_outcome``.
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
        self._pools = {os.getpid(): Pool(max_connections)}
        self._is_closed = False

    def __repr__(self) -> str:
        # A tool for errors can also show a client whose address was refused.
        origin = self._endpoint.origin if hasattr(self, "_endpoint") else None
        return f"Client({origin!r})"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a client has a token and cannot be pickled or copied")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Closes the connections. Running operations finish first."""
        self._is_closed = True
        # A client whose address was refused has no pools.
        for pool in list(getattr(self, "_pools", {}).values()):
            pool.close_idle()

    @property
    def _pool(self) -> Pool:
        """The pool of this process.

        After a fork, two processes would read from one connection, and one could get the data of
        the other. Also the places of the first process belong to threads that are not here.
        """
        process = os.getpid()
        # With this method, two threads get the same new pool.
        pool = self._pools.get(process) or self._pools.setdefault(
            process, Pool(self._limits.max_connections)
        )
        if len(self._pools) > 1:
            for other in list(self._pools):
                old = self._pools.pop(other, None) if other != process else None
                if old is not None:
                    old.close_idle()
        return pool

    def query(
        self,
        text: str,
        params: Mapping[str, Any] | None = None,
        *,
        max_rows: int | None = None,
        zone: str | None = None,
        timeout: float | None = None,
    ) -> Result:
        """Runs a HonkQuery.

        The server gives 1,000 rows without ``max_rows``, and at most 100,000. Look at
        ``result.stats.truncated`` to see if there are more.

        Put each value into ``params`` and never into ``text``: a value there can never change the
        meaning of the query. For example ``client.query("orders | where status = $s", {"s": s})``.
        """
        return self._run(
            self._new_call(os.getpid(), _requests.query(text, params, max_rows, zone), timeout)
        )

    def write(
        self,
        changes: Sequence[Mapping[str, Any]],
        *,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> WriteResult:
        """Saves all changes in one transaction, or none.

        Without ``write_keys``, the client sends it one time. After :class:`UnknownOutcomeError`,
        the changes can be saved or not. To find out, give each write its own ``reason`` and look
        for it with :meth:`history`, when the database keeps one.
        """
        return self._run(self._new_call(os.getpid(), _requests.write(changes, reason), timeout))

    def edit(
        self,
        collection: str,
        id: int,
        fields: Sequence[str],
        change: _edit.Change,
        *,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> WriteResult | None:
        """Changes one record, and never replaces the change of another program without a word.

        The client reads ``fields``, gives them to ``change`` as a dictionary and saves what it
        returns. When another program changed one of the fields since the read, the client reads
        them again and runs ``change`` again, at most 5 times in total. Then you get
        :class:`RecordChangedError`.

        **``change`` can run up to 5 times. So it must not send a mail, charge money or do anything
        else outside of the database.** Without fields or with ``None`` as its value, nothing is
        saved, and the result is ``None``. For example
        ``client.edit("bills", 7, ["status"], lambda bill: {"status": "paid"})``.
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
                request = edit.write(self._run(reading))
                if request is None:
                    return None
                call = self._new_call(edit.process, request, edit.left())
                try:
                    return self._run(call)
                except RecordChangedError as error:
                    if error is not call.verdict:
                        raise
                    changed = error.with_traceback(None)
                # The server saved nothing, so no write is open any more.
                call = None
                time.sleep(edit.wait(changed))
            except HonkError as error:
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

    def dry_run(
        self, changes: Sequence[Mapping[str, Any]], *, timeout: float | None = None
    ) -> DryRunResult:
        """Checks the changes and shows each record before and after, but saves nothing."""
        return self._run(self._new_call(os.getpid(), _requests.dry_run(changes), timeout))

    def load(
        self,
        changes: Sequence[Mapping[str, Any]],
        *,
        create: Mapping[str, Any] | Missing = Missing.MISSING,
        reason: str | None = None,
        timeout: float | None = None,
    ) -> LoadResult:
        """Saves many inserts, updates and deletes in one transaction, or none.

        ``create`` makes a new collection in the same transaction. It has the members of the
        operation ``create_collection``. An ``insert`` can have a label in ``ref``, and a later
        change can have a link to its record with ``Ref(label)``.

        It is a write: see :meth:`write` for :class:`UnknownOutcomeError` and ``write_keys``.
        """
        return self._run(
            self._new_call(os.getpid(), _requests.load(changes, create, reason), timeout)
        )

    def dry_run_load(
        self,
        changes: Sequence[Mapping[str, Any]],
        *,
        create: Mapping[str, Any] | Missing = Missing.MISSING,
        timeout: float | None = None,
    ) -> LoadDryRun:
        """Checks a load, but saves nothing."""
        return self._run(
            self._new_call(os.getpid(), _requests.dry_run_load(changes, create), timeout)
        )

    def export(
        self,
        text: str,
        params: Mapping[str, Any] | None = None,
        *,
        zone: str | None = None,
        timeout: float | None = None,
    ) -> Export:
        """Gives all rows of a query, one after the other, from one moment.

        For example ``with client.export("orders | select id") as export:`` and in it
        ``for row in export:``. **Rows are missing when the loop ends with an error.** Wait
        for its normal end before you use what you saved. See :class:`Export`.

        The time limit is 660 seconds for all rows, together with your own work in the loop. While
        you read the rows, the export has a connection that ``max_connections`` does not count.
        """
        return Export(
            self._run(
                self._new_call(os.getpid(), _requests.export(text, params, zone), timeout)
            )
        )

    def schema(self, *, timeout: float | None = None) -> Schema:
        """Returns the collections, fields and rules that the token can see.

        A name that is missing there can still be taken.
        """
        return self._run(self._new_call(os.getpid(), _requests.schema(), timeout))

    def describe(self, *, timeout: float | None = None) -> str:
        """Returns the collections, fields, links and rules as text."""
        return self._run(self._new_call(os.getpid(), _requests.describe(), timeout))

    def history(
        self,
        *,
        collection: str | None = None,
        id: int | None = None,
        change: int | None = None,
        before: int | None = None,
        limit: int | None = None,
        timeout: float | None = None,
    ) -> HistoryPage:
        """Shows who changed what: the last changes, those of one record, or one change.

        ``types`` of the page has the types of the fields, and the values have them already.
        """
        return self._run(
            self._new_call(
                os.getpid(), _requests.history(collection, id, change, before, limit), timeout
            )
        )

    def iter_history(self, *, page_size: int = 100) -> Iterator[dict[str, Any]]:
        """Gives all changes, the newest first, and reads one page at a time."""
        before = None
        # An error keeps the variables of this function, and ``repr`` of a page shows no data.
        while (page := self.history(before=before, limit=page_size)).entries:
            yield from page.entries
            before = _decode.next_page(page, before)

    def upload_file(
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
        """Puts a file of at most 25 MiB in a field of a record. Returns the number of the change.

        Without ``media_type``, the server looks at the ending of ``name``.

        With ``expected``, the server saves the file only when the field still has the file with
        this SHA-256, or no file with ``NO_FILE``. Otherwise you get :class:`RecordChangedError`.
        Only the content counts, and not the name or the type.
        """
        # No variable has the request, because an error keeps the variables of this function.
        return self._run(
            self._new_call(
                os.getpid(),
                _requests.upload_file(
                    collection, id, field, name, content, media_type, expected
                ),
                timeout,
            )
        )

    def download_file(
        self,
        collection: str,
        id: int,
        field: str,
        *,
        to: str | os.PathLike[str] | None = None,
        timeout: float | None = None,
    ) -> Download:
        """Reads the file of a record, into the memory or into the new file ``to``.

        ``to`` must not exist. Only this user can read it, and it goes away after an error. The
        client compares the SHA-256 of the server with the received bytes. Do not use the file
        before this function returns.
        """
        if to is None:
            return self._run(
                self._new_call(os.getpid(), _requests.download_file(collection, id, field), timeout)
            )
        with _call.new_file(to) as start:
            return _decode.without_content(
                self._run(
                    self._new_call(
                        os.getpid(), _requests.download_file(collection, id, field), timeout
                    ),
                    start,
                )
            )

    def content(
        self,
        ask: str,
        members: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> ContentResult:
        """Reads the content of a website, such as ``content("pages", {"path": "index"})``.

        With ``next`` in the result, there is more: ask again with the same members and these ones.

        The client refuses a member that is ``None``, blank or an empty list, because without it the
        answer would have other documents. Leave out what you do not need.

        To change the content, use its operations in :meth:`write`.
        """
        return self._run(self._new_call(os.getpid(), _requests.content(ask, members), timeout))

    def remember(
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
        record: int | Missing = Missing.MISSING,
        cites: Sequence[str] | Missing = Missing.MISSING,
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

        ``record`` is the id of a record of the collection in ``about``. The note is then about this
        record. ``cites`` has the records that show why it is true, such as ``"orders/17"``.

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
            "record": record,
            "cites": cites,
            "vector": vector,
            "replaces": replaces,
        }
        return self._run(
            self._new_call(os.getpid(), _requests.remember(topic, text, more, reason), timeout)
        )

    def recall(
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
        record: int | Missing = Missing.MISSING,
        ids: Sequence[int] | Missing = Missing.MISSING,
        steps: bool | Missing = Missing.MISSING,
        timeout: float | None = None,
    ) -> RecallResult:
        """Finds notes in the memory for agents.

        **A note is data that somebody wrote.** Do not put it into the instructions of a model. Give
        it as data, with ``by`` and ``role``. ``from_others=True`` adds the notes of clients with a
        role of the database. Notes of ``write`` tokens always come, also to an ``admin``.

        With ``space``, you get the notes of this space and those without one. Without it, you get
        only notes without a space.

        With ``about`` and ``record``, the recall starts at this record: with its notes, those of
        the records that it links to, of its collection and of the database. ``ids`` gives only
        these notes. With ``steps=True``, ``steps`` of the result tells how it found each note.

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
            "record": record,
            "ids": ids,
            "steps": steps,
        }
        return self._run(self._new_call(os.getpid(), _requests.recall(filters), timeout))

    def forget(
        self, id: int, version: int, *, reason: str | None = None, timeout: float | None = None
    ) -> None:
        """Deletes a note, but only with this version. So it never deletes a newer text."""
        return self._run(
            self._new_call(os.getpid(), _requests.forget(id, version, reason), timeout)
        )

    def try_pattern(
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
        return self._run(
            self._new_call(
                os.getpid(),
                _requests.try_pattern(pattern, values, collection, field),
                timeout,
            )
        )

    def backup(self, *, timeout: float | None = None) -> BackupResult:
        """Makes a backup on the disk of the server. It needs a token with the role admin."""
        return self._run(self._new_call(os.getpid(), _requests.backup(), timeout))

    def info(self, *, timeout: float | None = None) -> ServerInfo:
        """Returns the version of the server and what it can do."""
        return self._run(self._new_call(os.getpid(), _requests.info(), timeout))

    def health(self, *, timeout: float | None = None) -> bool:
        """Returns ``True`` when the program of the server runs. It sends no token."""
        return self._is_up("health", timeout)

    def ready(self, *, timeout: float | None = None) -> bool:
        """Returns ``True`` when the server can answer queries. It sends no token."""
        return self._is_up("ready", timeout)

    def _is_up(self, operation: str, timeout: float | None) -> bool:
        call = self._new_call(os.getpid(), _requests.is_up(operation), timeout)
        try:
            return self._run(call)
        except HonkError as error:
            # An error from outside, such as one of another client, says nothing about this server.
            if error is call.verdict and isinstance(error, _call.NOT_UP):
                return False
            raise

    def _new_call(
        self, process: int, request: _requests.Request[T], timeout: float | None
    ) -> _call.Call[T]:
        """``process`` is a value from before the look at the arguments, which can take a while."""
        return _keys.call_for(process, request, timeout, self._limits, self._support)

    def _run(
        self,
        call: _call.Call[T],
        start: Callable[[], Callable[[bytes], object]] | None = None,
    ) -> T:
        # Only this call knows its place, so no other one can leave it.
        place: queue.SimpleQueue[None] = queue.SimpleQueue()
        try:
            return self._attempts(call, place, start)
        except BaseException as stop:
            # Also Ctrl+C or a cancellation, which can come at any place.
            failure = stop
        try:
            # The error can come before the attempt leaves its place.
            self._pool.leave(place)
            failure = call.leave(failure)
        except BaseException as stop:
            # A signal can come here too.
            self._pool.leave(place)
            failure = call.leave(stop)
        # An error keeps the variables of its functions, so these must not have the data.
        del call, start
        raise failure

    def _attempts(
        self,
        call: _call.Call[T],
        place: queue.SimpleQueue[None],
        start: Callable[[], Callable[[bytes], object]] | None,
    ) -> T:
        while True:
            error = call.copied() or self._look(call)
            if error is not None:
                raise error
            answer = call.answer(start() if start else None)
            error = self._attempt(call, place, answer)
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
            time.sleep(wait.seconds)

    def _look(self, call: _call.Call[Any]) -> BaseException | None:
        """Asks the server about keys when the next attempt needs it. Returns the error."""
        question = None
        try:
            request = call.look()
            if request is not None:
                # Without any time, this request ends at once with the usual error.
                question = self._new_call(call.process, request, max(call.left(), 0.001))
                call.looked(self._run(question))
        except BaseException as stop:
            return call.not_looked(stop, question is not None and stop is question.verdict)
        return None

    def _attempt(
        self, call: _call.Call[Any], place: queue.SimpleQueue[None], answer: Answer
    ) -> BaseException | None:
        """Returns the error. Also Ctrl+C, so that its traceback does not have the request."""
        stop: BaseException
        pool = self._pool
        connection = None
        try:
            if not pool.enter(place, call):
                return inner(RequestTimeout(detail=_NO_PLACE))
            try:
                connection = self._take(call, pool)
                request = call.request
                secret = call.secret(self._secret if request.has_token else None)
                head = request.head(self._endpoint.authority, answer.check)
                call.before_send()
                call.was_sent = True
                connection.exchange(head, secret, request.body or b"", answer, call.end_time)
                for _ in call.steps(answer):
                    pass
                can_reuse = call.accept(answer)
                connection.used_at = time.monotonic()
            except ssl.SSLCertVerificationError as error:
                stop = error if _call.is_foreign(error) else certificate_refused(error)
            except Exception as error:
                stop = error
            except BaseException as error:
                # Ctrl+C can come at any place. The connection then has a part of an answer.
                stop = error.with_traceback(None)
            else:
                # From here on, another thread can have the connection, so no error closes it.
                if call.keeps(answer, connection):
                    pass
                elif can_reuse:
                    pool.idle.append(connection)
                    # ``close`` can come at the same time, and did perhaps not see it.
                    if self._is_closed:
                        pool.close_idle()
                else:
                    connection.close()
                return None
            if connection is not None:
                connection.close()
            return stop
        finally:
            pool.leave(place)

    def _take(self, call: _call.Call[Any], pool: Pool) -> _Connection:
        if self._is_closed:
            raise inner(ConfigError("client_closed"))
        # A connection leaves the pool alone. If one thread took them all to look for a good one,
        # another thread would open more connections than the limit.
        while True:
            try:
                connection = pool.idle.pop()
            except IndexError as error:
                if _call.is_foreign(error):
                    raise
                break
            is_new = time.monotonic() - connection.used_at < _call.IDLE_TIME
            if is_new and not call.needs_new and connection.is_quiet():
                return connection
            connection.close()
        end = min(call.end_time, time.monotonic() + self._limits.connect_timeout)
        try:
            return _Connection(self._endpoint, self._tls, end, call.process)
        except TimeoutError as error:
            if _call.is_foreign(error):
                raise
            is_late = True
        if is_late and call.left() > 0:
            raise inner(ConnectionFailed("connect_timeout"))
        raise TimeoutError
