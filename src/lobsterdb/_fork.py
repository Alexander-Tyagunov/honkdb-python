"""Keeps the connections of a process away from its copy.

``os.fork`` copies the whole process, also in the middle of a call when a function for a signal uses
it. Both processes would then read from one connection, and one could take the answer of the other.
"""

from __future__ import annotations

import contextlib
import io
import os
import socket
import stat
import weakref
from typing import Any, NamedTuple, TypeVar

F = TypeVar("F", bound="socket.socket | io.BufferedWriter")

DETAIL = "the process was copied during the call, and this copy sent nothing"


class _Mark(NamedTuple):
    """What belongs to the number of a file. The program can close it and use the number again."""

    kind: tuple[int, int, int]
    # macOS gives all sockets for TCP the same kind, but no two connections have the same address.
    address: Any


# Not a ``WeakKeyDictionary``: it runs code in Python when an object goes away, and Python drops the
# error of a signal that comes there.
_OPEN: dict[weakref.ref[Any], _Mark] = {}


def guard(file: F, process: int, *, is_connected: bool = False) -> F:
    """Makes this socket or file useless in each later copy of the process.

    It raises an error in a copy that began before this call. Use it again after a connection, which
    gives the socket its address.
    """
    for old in list(_OPEN):
        if old() is None:
            _OPEN.pop(old, None)
    address = file.getsockname() if is_connected and isinstance(file, socket.socket) else None
    _OPEN[weakref.ref(file)] = _Mark(_kind(file.fileno()), address)
    if os.getpid() != process:
        raise OSError
    return file


def _kind(number: int) -> tuple[int, int, int]:
    found = os.fstat(number)
    return stat.S_IFMT(found.st_mode), found.st_dev, found.st_ino


def _is_ours(file: socket.socket | io.BufferedWriter, mark: _Mark) -> bool:
    try:
        if _kind(file.fileno()) != mark.kind:
            return False
    except (OSError, ValueError):
        return False
    if mark.address is None or not isinstance(file, socket.socket):
        return True
    try:
        return bool(file.getsockname() == mark.address)
    except OSError:
        # A connection that broke can have no address.
        return True


def _in_copy() -> None:
    """Runs in the copy before any other code of it."""
    for one, mark in list(_OPEN.items()):
        file = one()
        if file is not None and _is_ours(file, mark):
            _replace(file, file.fileno())
    # The next copy must not look at these numbers again.
    _OPEN.clear()


def _replace(file: socket.socket | io.BufferedWriter, number: int) -> None:
    """Puts a device that is always empty in the place of the file.

    The number stays in use, because the code for TLS keeps it. The copy reads nothing from it, and
    also cannot send the end of a TLS connection.
    """
    try:
        try:
            empty = os.open(os.devnull, os.O_RDWR)
        except OSError:
            # Perhaps no number was free. Now this one is.
            os.close(number)
            empty = os.open(os.devnull, os.O_RDWR)
        if empty != number:
            try:
                os.dup2(empty, number, inheritable=False)
            finally:
                os.close(empty)
    except OSError:
        # The object must forget the number, or it would later close another file that gets it.
        with contextlib.suppress(OSError):
            if isinstance(file, socket.socket):
                os.close(file.detach())
            else:
                file.raw.close()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_in_copy)
