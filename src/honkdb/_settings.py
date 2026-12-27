"""Checks the address, the token and the limits before anything goes to the network."""

from __future__ import annotations

import ipaddress
import os
import re
import ssl
import sys
from dataclasses import dataclass

from ._model import ConfigError, Hidden

# The host is ASCII. A name with other letters needs its "xn--" form, so that two names that look
# equal stay different.
_URL = re.compile(
    r"(?P<scheme>https?)://"
    r"(?:\[(?P<v6>[0-9A-Fa-f:.]{2,45})\]|(?P<name>[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?))"
    r"(?::(?P<port>[0-9]{1,5}))?/?"
)
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{8,512}")
_LOOPBACK_V4 = ipaddress.ip_network("127.0.0.0/8")
_LOOPBACK_V6 = ipaddress.ip_address("::1")


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where the server is."""

    is_tls: bool
    host: str
    port: int
    address: str | None
    """The address to use without a question to the DNS, or ``None``."""

    @property
    def authority(self) -> str:
        """The ``Host`` of each request."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        # The server accepts this one name only together with its port.
        is_usual = self.port == (443 if self.is_tls else 80) and host != "localhost"
        return host if is_usual else f"{host}:{self.port}"

    @property
    def origin(self) -> str:
        return f"{'https' if self.is_tls else 'http'}://{self.authority}"


def read_url(url: str) -> Endpoint:
    endpoint, problem = _parse(url)
    # A traceback can show the variables, and a wrong address can have a password in it.
    del url
    if endpoint is None:
        raise ConfigError("invalid_url", detail=problem)
    return endpoint


def _parse(url: object) -> tuple[Endpoint | None, str]:
    form = "write it as https://host:port, without a path, a user or a query"
    found = _URL.fullmatch(url) if isinstance(url, str) else None
    if found is None:
        return None, form
    is_tls = found["scheme"] == "https"
    port = int(found["port"]) if found["port"] else (443 if is_tls else 80)
    if not 0 < port < 65536:
        return None, form
    name = (found["v6"] or found["name"]).lower()
    address: str | None = None
    is_loopback = False
    if found["v6"] or name.rsplit(".", 1)[-1].isdigit():
        # Other forms of a number, such as 127.1, mean different things to different programs.
        try:
            parsed = ipaddress.ip_address(name)
        except ValueError:
            return None, "the address of the host is not valid"
        name = address = str(parsed)
        is_loopback = parsed == _LOOPBACK_V6 or (parsed.version == 4 and parsed in _LOOPBACK_V4)
    elif ".." in name:
        return None, form
    elif name == "localhost":
        # The name always means this one address. The DNS and the file "hosts" do not count.
        address = "127.0.0.1"
        # Only a certificate needs the name.
        name = name if is_tls else address
        is_loopback = True
    if not is_tls and not is_loopback:
        return None, "http is only for this computer (localhost, 127.0.0.0/8, ::1), use https"
    return Endpoint(is_tls, name, port, address), ""


def read_token(token: str) -> Hidden:
    """Returns the complete header line. Only the function that sends it reveals it."""
    line = None
    if isinstance(token, str) and _TOKEN.fullmatch(token):
        line = Hidden(b"Authorization: Bearer " + str.__str__(token).encode("ascii") + b"\r\n")
    del token
    if line is None:
        raise ConfigError(
            "invalid_token", detail="a token has 8 to 512 letters, digits and ._~+/=- characters"
        )
    return line


def read_access(url: str, token: str) -> tuple[Endpoint, Hidden] | ConfigError:
    """Returns the error, so that the caller can remove its variables before it raises it."""
    try:
        return read_url(url), read_token(token)
    except ConfigError as error:
        return error.with_traceback(None)


def tls_context(ca: str | os.PathLike[str] | None) -> ssl.SSLContext:
    """Makes a context that always checks the certificate and the name of the host.

    ``ssl.create_default_context`` also writes the keys of a connection to ``SSLKEYLOGFILE``. This
    function does not.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VerifyFlags.VERIFY_X509_STRICT
    context.set_alpn_protocols(["http/1.1"])
    if ca is None:
        context.load_default_certs(ssl.Purpose.SERVER_AUTH)
        return context
    is_loaded = False
    try:
        context.load_verify_locations(cafile=os.fspath(ca))
        is_loaded = bool(context.get_ca_certs())
    except (OSError, TypeError, ValueError):
        pass
    if not is_loaded:
        raise ConfigError("invalid_ca", detail="ca must be a PEM file with a CA certificate")
    return context


@dataclass(frozen=True, slots=True)
class Limits:
    """The times in seconds and the counts."""

    timeout: float
    file_timeout: float
    connect_timeout: float
    retries: int
    max_connections: int
    max_values: int
    reuse_connections: bool
    write_keys: bool

    def __post_init__(self) -> None:
        # Without the global lock, two threads could change a list of connections at the same time.
        if not getattr(sys, "_is_gil_enabled", lambda: True)():
            detail = "free-threaded Python is not supported, start it with PYTHON_GIL=1"
            raise ConfigError("free_threaded", detail=detail)
        for name in ("timeout", "file_timeout", "connect_timeout"):
            # This number, and not the object of the caller, is the limit.
            object.__setattr__(self, name, check_time(getattr(self, name), name))
        if type(self.retries) is not int or not 0 <= self.retries <= 5:
            raise ConfigError(detail="retries must be a whole number from 0 to 5")
        if type(self.max_connections) is not int or not 1 <= self.max_connections <= 256:
            raise ConfigError(detail="max_connections must be a whole number from 1 to 256")
        if type(self.max_values) is not int or not 1000 <= self.max_values <= 20_000_000:
            raise ConfigError(detail="max_values must be a whole number from 1000 to 20000000")
        if type(self.reuse_connections) is not bool:
            raise ConfigError(detail="reuse_connections must be True or False")
        if type(self.write_keys) is not bool:
            raise ConfigError(detail="write_keys must be True or False")


def check_time(seconds: float, name: str = "timeout") -> float:
    is_number = isinstance(seconds, int | float) and not isinstance(seconds, bool)
    # Before the change to a float, because a very large whole number has none.
    found = float(seconds) if is_number and 0 < seconds <= 3600 else 0.0
    if not 0 < found <= 3600:
        raise ConfigError(detail=f"{name} must be more than 0 and at most 3600 seconds")
    return found
