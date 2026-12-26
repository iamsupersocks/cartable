#!/usr/bin/env python3
"""Zero-dependency Streamable HTTP transport for the Cartable MCP server.

One long-running process serves several independent MCP clients over a URL,
with the exact tool rules of the stdio server (``cartable_cli.mcp_server``).
Every JSON-RPC message is handed to ``mcp_server.handle_message`` with the
``ServerConfig`` of the authenticated profile, so read-only defaults, hidden
orchestrator tools, refused ``human`` role, missing grant tool, and pinned root
are shared, not re-implemented.

Transport boundaries enforced in code:
- ``--root`` is mandatory and fixed at startup; per-call ``root`` is refused.
- Authentication is mandatory: one bearer token (``--token-file``) or several
  profiles (``--profiles``) that store only SHA-256 digests of their tokens.
  No token is accepted on argv and none is ever written to logs.
- Each profile is read-only unless it opts in *and* the server was started
  with ``--allow-mutations``; profile roles must be a subset of the server's
  ``--allowed-roles``.
- Loopback bind by default; any other address needs ``--allow-non-loopback``.
- ``Host`` must be in an allow-list (DNS rebinding); a present ``Origin`` must
  be explicitly allowed. No CORS: browsers are not supported clients.
- Body size, connections, concurrent requests, open sessions, idle sessions, and socket
  read time are bounded. Tool calls are serialised under one lock so two
  clients never interleave writes to the same card file.
- Sessions (``Mcp-Session-Id``) are bound to the profile that opened them.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import socketserver
import stat
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable, TextIO

from cartable_cli import mcp_server as core

PROG = "cartable-mcp-http"
ENDPOINT = "/mcp"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MAX_BODY = 1_048_576
DEFAULT_MAX_CONCURRENCY = 8
DEFAULT_MAX_CONNECTIONS = 128
DEFAULT_MAX_SESSIONS = 64
DEFAULT_SESSION_TTL = 3600
DEFAULT_REQUEST_TIMEOUT = 30
MIN_TOKEN_LENGTH = 32

_PROFILE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PROFILE_KEYS = {"name", "token_sha256", "allow_mutations", "allowed_roles"}
_JSONRPC_INTERNAL_ERROR = -32603


def _parse_length(raw: str) -> int | None:
    """Content-Length as an int, or None when it is not a short run of ASCII digits."""
    raw = raw.strip()
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 18:
        return None
    return int(raw)


class ConfigError(ValueError):
    """Startup configuration problem; message never contains a token."""


# ─── Tokens and profiles ─────────────────────────────────────────────────────


def hash_token(token: str) -> str:
    """Return the lowercase SHA-256 hex digest stored in a profiles file."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check_token_shape(token: str, source: str) -> str:
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(f"{source}: token must be at least {MIN_TOKEN_LENGTH} characters")
    if not token.isascii() or not token.isprintable() or " " in token:
        raise ConfigError(f"{source}: token must be one line of ASCII characters without spaces")
    return token


def read_token_file(path: str) -> str:
    """Read a bearer token from a private file (owner-only on POSIX)."""
    token_path = Path(path).expanduser()
    try:
        info = token_path.stat()
    except OSError as exc:
        raise ConfigError(f"cannot read token file {token_path}: {exc.strerror}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"token file is not a regular file: {token_path}")
    if os.name == "posix" and info.st_mode & 0o077:
        raise ConfigError(
            f"token file {token_path} is readable by group or others; run: chmod 600 {token_path}"
        )
    try:
        text = token_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read token file {token_path}") from exc
    return _check_token_shape(text.strip(), "token file")


@dataclass(frozen=True)
class Profile:
    """One authenticated access profile with its own MCP rules."""

    name: str
    token_sha256: str
    config: core.ServerConfig

    def describe(self) -> str:
        if self.config.allow_mutations:
            roles = ",".join(sorted(self.config.allowed_roles))
            return f"{self.name}[mutations; roles={roles}]"
        return f"{self.name}[read-only]"


def make_profile(
    *,
    name: str,
    token_sha256: str,
    root: str,
    allow_mutations: bool = False,
    allowed_roles: Iterable[str] | None = None,
    allowed_signers: str | None = None,
    require_expect_revision: bool = False,
) -> Profile:
    if not isinstance(name, str) or not _PROFILE_NAME.match(name):
        raise ConfigError(f"invalid profile name {name!r}; use [a-z][a-z0-9_-]{{0,31}}")
    if not isinstance(token_sha256, str) or not _SHA256_HEX.match(token_sha256):
        raise ConfigError(f"profile {name}: token_sha256 must be 64 lowercase hex characters")
    if not root:
        raise ConfigError("the HTTP server requires a fixed --root")
    roles = None if allowed_roles is None else frozenset(allowed_roles)
    try:
        config = core.ServerConfig(
            root=root,
            allow_mutations=allow_mutations,
            allowed_roles=roles,
            remote=True,
            allowed_signers=allowed_signers,
            require_expect_revision=require_expect_revision,
        )
    except ValueError as exc:
        raise ConfigError(f"profile {name}: {exc}") from exc
    return Profile(name=name, token_sha256=token_sha256, config=config)


def load_profiles(
    path: str,
    *,
    root: str,
    server_allow_mutations: bool,
    server_roles: frozenset[str],
    allowed_signers: str | None = None,
    require_expect_revision: bool = False,
) -> list[Profile]:
    """Load ``{"profiles": [...]}``; each profile is capped by the server flags."""
    profiles_path = Path(path).expanduser()
    try:
        data = json.loads(profiles_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read profiles file {profiles_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"profiles file {profiles_path} is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict) or set(data) != {"profiles"} or not isinstance(data["profiles"], list):
        raise ConfigError('profiles file must be {"profiles": [ ... ]}')
    if not data["profiles"]:
        raise ConfigError("profiles file defines no profile")
    profiles: list[Profile] = []
    names: set[str] = set()
    digests: set[str] = set()
    for entry in data["profiles"]:
        if not isinstance(entry, dict):
            raise ConfigError("each profile must be an object")
        extra = sorted(set(entry) - _PROFILE_KEYS)
        if extra:
            raise ConfigError(f"profile has unknown key(s): {', '.join(extra)}")
        name = entry.get("name")
        allow = entry.get("allow_mutations", False)
        if not isinstance(allow, bool):
            raise ConfigError(f"profile {name}: allow_mutations must be a boolean")
        if allow and not server_allow_mutations:
            raise ConfigError(
                f"profile {name} asks for mutations but the server was started without --allow-mutations"
            )
        raw_roles = entry.get("allowed_roles")
        if raw_roles is None:
            roles = server_roles
        else:
            if not isinstance(raw_roles, list) or not all(isinstance(r, str) for r in raw_roles):
                raise ConfigError(f"profile {name}: allowed_roles must be a list of strings")
            roles = frozenset(raw_roles)
            outside = sorted(roles - server_roles)
            if outside:
                raise ConfigError(
                    f"profile {name}: roles {outside} are not enabled by --allowed-roles"
                )
        profile = make_profile(
            name=name,
            token_sha256=entry.get("token_sha256"),
            root=root,
            allow_mutations=allow,
            allowed_roles=roles,
            allowed_signers=allowed_signers,
            require_expect_revision=require_expect_revision,
        )
        if profile.name in names:
            raise ConfigError(f"duplicate profile name {profile.name}")
        if profile.token_sha256 in digests:
            raise ConfigError(f"profile {profile.name} reuses another profile's token")
        names.add(profile.name)
        digests.add(profile.token_sha256)
        profiles.append(profile)
    return profiles


# ─── Shared state ────────────────────────────────────────────────────────────


@dataclass
class _Session:
    profile: str
    last_seen: float


class HttpState:
    """Authentication, sessions, and limits shared by all handler threads."""

    def __init__(
        self,
        *,
        profiles: Iterable[Profile],
        allowed_hosts: Iterable[str] = (),
        allowed_origins: Iterable[str] = (),
        max_body: int = DEFAULT_MAX_BODY,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        session_ttl: float = DEFAULT_SESSION_TTL,
        log_stream: TextIO | None = None,
    ) -> None:
        self.profiles = tuple(profiles)
        if not self.profiles:
            raise ConfigError("at least one authenticated profile is required")
        roots = {p.config.root for p in self.profiles}
        if None in roots or len(roots) != 1:
            raise ConfigError("all profiles must share one fixed root")
        if any(not p.config.remote for p in self.profiles):
            raise ConfigError("HTTP profiles must be built with make_profile")
        for label, value in (
            ("max_body", max_body),
            ("max_concurrency", max_concurrency),
            ("max_connections", max_connections),
            ("max_sessions", max_sessions),
        ):
            if not isinstance(value, int) or value < 1:
                raise ConfigError(f"{label} must be a positive integer")
        if session_ttl <= 0:
            raise ConfigError("session_ttl must be positive")
        self.root = next(iter(roots))
        self.allowed_hosts = frozenset(h.strip().lower() for h in allowed_hosts if h.strip())
        self.allowed_origins = frozenset(o.strip() for o in allowed_origins if o.strip())
        self.max_body = max_body
        self.max_concurrency = max_concurrency
        self.slots = threading.BoundedSemaphore(max_concurrency)
        self.connections = threading.BoundedSemaphore(max_connections)
        self.max_sessions = max_sessions
        self.session_ttl = float(session_ttl)
        self.sessions: dict[str, _Session] = {}
        self.sessions_lock = threading.Lock()
        self.tool_lock = threading.Lock()
        self.log_stream = log_stream
        self._log_lock = threading.Lock()

    def log(self, line: str) -> None:
        if self.log_stream is None:
            return
        with self._log_lock:
            self.log_stream.write(line + "\n")
            self.log_stream.flush()

    def authenticate(self, header: str | None) -> Profile | None:
        if not header:
            return None
        scheme, _, token = header.strip().partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return None
        digest = hash_token(token)
        match: Profile | None = None
        for profile in self.profiles:
            if hmac.compare_digest(digest, profile.token_sha256):
                match = profile
        return match

    def _prune(self, now: float) -> None:
        expired = [sid for sid, s in self.sessions.items() if now - s.last_seen > self.session_ttl]
        for sid in expired:
            del self.sessions[sid]

    def _evict_one(self) -> str:
        """Drop the least recently used session of the profile holding the most.

        Many clients never send DELETE, so a full table must not lock everyone
        out until the idle timeout. A profile that opens sessions in a loop
        loses its own first.
        """
        held = Counter(s.profile for s in self.sessions.values())
        most = max(held.values())
        sid = min(
            (sid for sid, s in self.sessions.items() if held[s.profile] == most),
            key=lambda sid: self.sessions[sid].last_seen,
        )
        return self.sessions.pop(sid).profile

    def open_session(self, profile: Profile) -> str:
        now = time.monotonic()
        evicted = None
        with self.sessions_lock:
            self._prune(now)
            if len(self.sessions) >= self.max_sessions:
                evicted = self._evict_one()
            sid = secrets.token_urlsafe(24)
            self.sessions[sid] = _Session(profile=profile.name, last_seen=now)
        if evicted is not None:
            self.log(f"session evicted profile={evicted} (--max-sessions reached)")
        return sid

    def touch_session(self, sid: str, profile: Profile) -> bool:
        now = time.monotonic()
        with self.sessions_lock:
            self._prune(now)
            session = self.sessions.get(sid)
            # A session opened by another profile is reported as unknown.
            if session is None or not hmac.compare_digest(session.profile, profile.name):
                return False
            session.last_seen = now
            return True

    def close_session(self, sid: str, profile: Profile) -> bool:
        with self.sessions_lock:
            self._prune(time.monotonic())
            session = self.sessions.get(sid)
            if session is None or session.profile != profile.name:
                return False
            del self.sessions[sid]
            return True

    def session_count(self) -> int:
        with self.sessions_lock:
            self._prune(time.monotonic())
            return len(self.sessions)


# ─── HTTP layer ──────────────────────────────────────────────────────────────


class _Handler(BaseHTTPRequestHandler):
    server_version = "cartable-mcp-http"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = DEFAULT_REQUEST_TIMEOUT

    @property
    def state(self) -> HttpState:
        return self.server.state  # type: ignore[attr-defined]

    # Logging: request line and status only; never headers or bodies.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        profile = getattr(self, "_profile_name", None) or "-"
        self.state.log(f"{self.address_string()} profile={profile} {format % args}")

    def _send(
        self,
        status: int,
        payload: Any | None = None,
        headers: Iterable[tuple[str, str]] = (),
    ) -> None:
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in headers:
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _discard_body(self) -> None:
        """Consume an unread request body so a refusal reaches the client intact."""
        if getattr(self, "_body_read", True):
            return
        self._body_read = True
        raw = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            return
        if raw is None:
            return
        length = _parse_length(raw)
        if length is None or length > self.state.max_body + 65536:
            self.close_connection = True
            return
        try:
            self.rfile.read(length)
        except OSError:
            self.close_connection = True

    def _refuse(self, status: int, message: str, headers: Iterable[tuple[str, str]] = ()) -> None:
        self._discard_body()
        self._send(status, {"error": message}, headers)

    def _single(self, name: str) -> str | None | bool:
        values = self.headers.get_all(name) or []
        if len(values) > 1:
            return False
        return values[0] if values else None

    def _guard(self) -> Profile | None:
        """Host, Origin, path, then authentication. Sends the refusal itself."""
        self._body_read = False
        self._profile_name = None
        host = self._single("Host")
        if host is False or host is None or host.strip().lower() not in self.state.allowed_hosts:
            self.close_connection = True
            self._refuse(403, "host not allowed")
            return None
        origin = self._single("Origin")
        if origin is False or (origin is not None and origin.strip() not in self.state.allowed_origins):
            self.close_connection = True
            self._refuse(403, "origin not allowed")
            return None
        if self.path != ENDPOINT:
            self._refuse(404, "not found")
            return None
        auth = self._single("Authorization")
        profile = None if auth is False else self.state.authenticate(auth)
        if profile is None:
            self.close_connection = True
            self._refuse(401, "unauthorized", (("WWW-Authenticate", 'Bearer realm="cartable-mcp"'),))
            return None
        self._profile_name = profile.name
        return profile

    def _version_ok(self) -> bool:
        version = self._single("MCP-Protocol-Version")
        if version is None or (version and version.strip() in core._SUPPORTED_PROTOCOL_VERSIONS):
            return True
        self._refuse(400, "unsupported MCP-Protocol-Version")
        return False

    def _read_body(self, *, optional: bool = False) -> bytes | None:
        """The body, or None once a refusal is sent or the client is gone."""
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            self._refuse(411, "Content-Length required; chunked bodies are not accepted")
            return None
        raw = self._single("Content-Length")
        if raw is None and optional:
            return b""
        if raw is None or raw is False:
            self.close_connection = True
            self._refuse(411, "Content-Length required")
            return None
        length = _parse_length(raw)
        if length is None:
            self.close_connection = True
            self._refuse(400, "invalid Content-Length")
            return None
        if length > self.state.max_body:
            self.close_connection = True
            self._refuse(413, f"body exceeds {self.state.max_body} bytes")
            return None
        self._body_read = True
        try:
            body = self.rfile.read(length)
        except OSError:
            self.close_connection = True
            return None
        if len(body) != length:
            self.close_connection = True
            return None
        return body

    def do_GET(self) -> None:  # noqa: N802
        if self._guard() is None:
            return
        # No server-initiated stream: every response comes back on its POST.
        self._refuse(405, "method not allowed", (("Allow", "POST, DELETE"),))

    def do_DELETE(self) -> None:  # noqa: N802
        profile = self._guard()
        if profile is None:
            return
        if not self._version_ok():
            return
        sid = self._single("Mcp-Session-Id")
        if not sid:
            self._refuse(400, "missing Mcp-Session-Id")
            return
        # A DELETE needs no body. One that is sent obeys the same limits as a POST.
        if self._read_body(optional=True) is None:
            return
        if self.state.close_session(sid.strip(), profile):
            self.state.log(f"session closed profile={profile.name}")
            self._send(204)
        else:
            self._refuse(404, "unknown session")

    def do_POST(self) -> None:  # noqa: N802
        profile = self._guard()
        if profile is None:
            return
        if not self._version_ok():
            return
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            self._refuse(415, "Content-Type must be application/json")
            return
        accept = self.headers.get("Accept")
        if accept is not None and not any(
            token in accept for token in ("application/json", "*/*", "application/*")
        ):
            self._refuse(406, "client must accept application/json")
            return
        body = self._read_body()
        if body is None:
            return
        if not self.state.slots.acquire(blocking=False):
            self._refuse(503, "server busy", (("Retry-After", "1"),))
            return
        try:
            self._dispatch(profile, body)
        finally:
            self.state.slots.release()

    def _dispatch(self, profile: Profile, body: bytes) -> None:
        try:
            message = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            # Bad UTF-8, bad JSON, an integer past the digit limit, or absurd nesting.
            self._send(400, core._error(None, core._JSONRPC_PARSE_ERROR, "invalid JSON"))
            return
        if isinstance(message, list):
            self._send(
                400, core._error(None, core._JSONRPC_INVALID_REQUEST, "batch requests are not supported")
            )
            return
        if not isinstance(message, dict):
            self._send(400, core._error(None, core._JSONRPC_INVALID_REQUEST, "request must be an object"))
            return

        if message.get("method") == "initialize":
            if "id" not in message:
                self._send(400, core._error(None, core._JSONRPC_INVALID_REQUEST, "initialize needs an id"))
                return
            reply = self._handle(profile, message)
            if reply is None or "result" not in reply:
                self._send(200, reply)
                return
            sid = self.state.open_session(profile)
            self.state.log(f"session opened profile={profile.name}")
            self._send(200, reply, (("Mcp-Session-Id", sid),))
            return

        sid = self._single("Mcp-Session-Id")
        if sid is False or not sid:
            self._refuse(400, "missing Mcp-Session-Id; send initialize first")
            return
        if not self.state.touch_session(sid.strip(), profile):
            self._refuse(404, "unknown session; send initialize again")
            return
        if "method" not in message or "id" not in message:
            # Notification or client response: accepted, nothing to return.
            self._handle(profile, message)
            self._send(202)
            return
        reply = self._handle(profile, message)
        if reply is None:
            self._send(202)
        else:
            self._send(200, reply)

    def _handle(self, profile: Profile, message: dict[str, Any]) -> dict[str, Any] | None:
        try:
            with self.state.tool_lock:
                return core.handle_message(message, profile.config)
        except Exception as exc:  # pragma: no cover - defensive
            self.state.log(f"internal error {type(exc).__name__} profile={profile.name}")
            if "id" not in message:
                return None
            return core._error(message.get("id"), _JSONRPC_INTERNAL_ERROR, "internal error")


class CartableHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server bound to one ``HttpState``."""

    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], state: HttpState, *, request_timeout: float) -> None:
        self.state = state
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        handler = type("CartableHandler", (_Handler,), {"timeout": request_timeout})
        super().__init__(address, handler)

    def server_bind(self) -> None:
        # Skip HTTPServer's reverse DNS lookup.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def process_request(self, request: Any, client_address: Any) -> None:
        # One thread per connection: bound them before any byte is read.
        if not self.state.connections.acquire(blocking=False):
            self.state.log("connection closed (--max-connections reached)")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.state.connections.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.state.connections.release()

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        host = self.server_address[0]
        shown = f"[{host}]" if ":" in host else host
        return f"http://{shown}:{self.port}{ENDPOINT}"


def is_loopback(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_literal(host: str) -> str:
    try:
        ipaddress.ip_address(host)
    except ValueError as exc:
        if host != "localhost":
            raise ConfigError(f"--host must be an IP address or localhost, got {host!r}") from exc
    return host


def default_allowed_hosts(bind_host: str, port: int) -> list[str]:
    shown = f"[{bind_host}]" if ":" in bind_host else bind_host
    hosts = [f"{shown}:{port}"]
    if is_loopback(bind_host):
        hosts += [f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"]
    return hosts


def build_server(
    *,
    profiles: Iterable[Profile],
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_non_loopback: bool = False,
    allowed_hosts: Iterable[str] = (),
    allowed_origins: Iterable[str] = (),
    max_body: int = DEFAULT_MAX_BODY,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    max_connections: int = DEFAULT_MAX_CONNECTIONS,
    max_sessions: int = DEFAULT_MAX_SESSIONS,
    session_ttl: float = DEFAULT_SESSION_TTL,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    log_stream: TextIO | None = None,
) -> CartableHTTPServer:
    """Bind the server (``port=0`` picks an ephemeral port); caller runs ``serve_forever``."""
    host = _host_literal(host)
    if host == "localhost":
        host = "127.0.0.1"
    if not is_loopback(host) and not allow_non_loopback:
        raise ConfigError(
            f"refusing to bind {host}: not a loopback address (pass --allow-non-loopback "
            "only behind a private network or TLS terminator)"
        )
    if request_timeout <= 0:
        raise ConfigError("request_timeout must be positive")
    state = HttpState(
        profiles=profiles,
        allowed_origins=allowed_origins,
        max_body=max_body,
        max_concurrency=max_concurrency,
        max_connections=max_connections,
        max_sessions=max_sessions,
        session_ttl=session_ttl,
        log_stream=log_stream,
    )
    root = Path(state.root)
    if not root.is_dir():
        raise ConfigError(f"--root is not a directory: {root}")
    server = CartableHTTPServer((host, port), state, request_timeout=request_timeout)
    state.allowed_hosts = frozenset(
        h.strip().lower()
        for h in (*default_allowed_hosts(host, server.port), *allowed_hosts)
        if h.strip()
    )
    return server


# ─── CLI ─────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Streamable HTTP MCP server for Cartable cards. Same tools and rules as "
            "cartable-mcp (stdio); read-only by default; authentication required."
        ),
    )
    parser.add_argument("--root", help="Project root (or cartable/ directory), fixed for the whole process.")
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--token-file", help="Private file holding one bearer token (single profile 'default').")
    auth.add_argument("--profiles", help='JSON file {"profiles": [...]} with token_sha256 digests.')
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind address (default 127.0.0.1).")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port; 0 picks a free port.")
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Allow binding a non-loopback address (private network or TLS terminator only).",
    )
    parser.add_argument(
        "--allow-mutations",
        action="store_true",
        help="Permit write tools for profiles that ask for them (or for --token-file).",
    )
    parser.add_argument(
        "--allowed-roles",
        default=None,
        help=f"Comma-separated agent roles the server permits (subset of: {', '.join(core.AGENT_ROLES)}).",
    )
    parser.add_argument(
        "--allowed-signers",
        default=None,
        help="Out-of-repo SSH allowed_signers file used by cartable_verify_grants.",
    )
    parser.add_argument(
        "--require-expect-revision",
        action="store_true",
        help="Require expect_revision on every mutation of an existing card.",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        help="Extra accepted Host header value, e.g. cartable.internal:443 (repeatable).",
    )
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        help="Accepted Origin header value (repeatable). Requests with any other Origin are refused.",
    )
    parser.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY)
    parser.add_argument("--max-concurrency", type=int, default=DEFAULT_MAX_CONCURRENCY)
    parser.add_argument("--max-connections", type=int, default=DEFAULT_MAX_CONNECTIONS)
    parser.add_argument("--max-sessions", type=int, default=DEFAULT_MAX_SESSIONS)
    parser.add_argument("--session-ttl", type=float, default=DEFAULT_SESSION_TTL, help="Idle seconds.")
    parser.add_argument("--request-timeout", type=float, default=DEFAULT_REQUEST_TIMEOUT, help="Socket seconds.")
    parser.add_argument("--quiet", action="store_true", help="Do not log requests to stderr.")
    parser.add_argument(
        "--hash-token",
        action="store_true",
        help="Read one token on stdin, print its token_sha256 for a profiles file, and exit.",
    )
    return parser


def _parse_roles(raw: str | None) -> frozenset[str]:
    if raw is None:
        return frozenset(core.AGENT_ROLES)
    roles = frozenset(item.strip() for item in raw.split(",") if item.strip())
    invalid = sorted(roles - set(core.AGENT_ROLES))
    if invalid or not roles:
        raise ConfigError(
            f"invalid --allowed-roles {sorted(roles)!r}; allowed: {', '.join(core.AGENT_ROLES)}"
        )
    return roles


def profiles_from_args(args: argparse.Namespace) -> list[Profile]:
    if not args.root:
        raise ConfigError("--root is required: the HTTP server serves one fixed project")
    root = str(Path(args.root).expanduser().resolve())
    roles = _parse_roles(args.allowed_roles)
    if args.token_file:
        token = read_token_file(args.token_file)
        return [
            make_profile(
                name="default",
                token_sha256=hash_token(token),
                root=root,
                allow_mutations=args.allow_mutations,
                allowed_roles=roles,
                allowed_signers=args.allowed_signers,
                require_expect_revision=args.require_expect_revision,
            )
        ]
    if args.profiles:
        return load_profiles(
            args.profiles,
            root=root,
            server_allow_mutations=args.allow_mutations,
            server_roles=roles,
            allowed_signers=args.allowed_signers,
            require_expect_revision=args.require_expect_revision,
        )
    raise ConfigError("authentication is required: pass --token-file or --profiles")


def main(argv: list[str] | None = None, *, stdin: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.hash_token:
        source = stdin if stdin is not None else sys.stdin
        try:
            token = _check_token_shape(source.readline().strip(), "stdin")
        except ConfigError as exc:
            parser.error(str(exc))
        print(hash_token(token))
        return 0
    try:
        profiles = profiles_from_args(args)
        server = build_server(
            profiles=profiles,
            host=args.host,
            port=args.port,
            allow_non_loopback=args.allow_non_loopback,
            allowed_hosts=args.allowed_host,
            allowed_origins=args.allowed_origin,
            max_body=args.max_body_bytes,
            max_concurrency=args.max_concurrency,
            max_connections=args.max_connections,
            max_sessions=args.max_sessions,
            session_ttl=args.session_ttl,
            request_timeout=args.request_timeout,
            log_stream=None if args.quiet else sys.stderr,
        )
    except (ConfigError, OSError) as exc:
        parser.error(str(exc))
    summary = ", ".join(p.describe() for p in profiles)
    sys.stderr.write(f"{PROG} listening on {server.url} (root pinned; profiles: {summary})\n")
    sys.stderr.flush()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
