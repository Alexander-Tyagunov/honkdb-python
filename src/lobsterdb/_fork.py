"""Keeps the connections of a process away from its copy.

``os.fork`` copies the whole process, also in the middle of a call when a function for a signal uses
it. Both processes would then read from one connection, and one could take the answer of the other.
"""

from __future__ import annotations

import os
import weakref
from typing import Protocol, TypeVar


class File(Protocol):
    def fileno(self) -> int: ...


F = TypeVar("F", bound=File)

DETAIL = "the process was copied during the call, and this copy sent nothing"
# Not a ``WeakSet``: it runs code in Python when an object goes away, and Python drops the error of
# a signal that comes there.
_OPEN: set[weakref.ref[File]] = set()


def guard(file: F, process: int) -> F:
    """Makes this socket or file useless in each later copy of the process.

    It raises an error in a copy that began before this call.
    """
    for old in list(_OPEN):
        if old() is None:
            _OPEN.discard(old)
    _OPEN.add(weakref.ref(file))
    if os.getpid() != process:
        raise OSError
    return file


def _in_copy() -> None:
    """Runs in the copy before any other code of it.

    The number stays in use, because the code for TLS keeps it. But it now means a device that is
    always empty, so the copy reads nothing and also cannot send the end of a TLS connection.
    """
    for one in list(_OPEN):
        file = one()
        if file is None:
            continue
        try:
            number = file.fileno()
        except (OSError, ValueError):
            continue
        if number < 0:
            continue
        try:
            empty = os.open(os.devnull, os.O_RDWR)
        except OSError:
            # Without a free number, closing is the only way.
            os.close(number)
            continue
        os.dup2(empty, number, inheritable=False)
        os.close(empty)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_in_copy)
