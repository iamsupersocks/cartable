#!/usr/bin/env python3
"""Zero-dependency stdio-to-HTTP bridge for ``cartable-mcp-http``.

Lets an MCP client that only launches stdio servers share one running
``cartable-mcp-http`` backend. It reads newline-delimited JSON-RPC on stdin,
POSTs each message to the server URL with the bearer token, and writes the
replies on stdout. The token comes from ``--token-file`` or the
``CARTABLE_MCP_TOKEN`` environment variable, never from argv.

- Plain ``http://`` is accepted only for loopback hosts (use an SSH tunnel or
  ``https://`` with certificate verification for anything else).
- No HTTP proxy environment variables and no redirects are followed, so the
  token goes only to the configured URL.
- When the server forgets the session (restart or idle expiry), the bridge
  replays the client's ``initialize`` once and retries the request.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import ssl
import sys
from typing import Any, TextIO
from urllib.parse import urlsplit

from cartable_cli import mcp_server as core
from cartable_cli.mcp_http import ConfigError, _check_token_shape, is_loopback, read_token_file

PROG = "cartable-mcp-proxy"
TOKEN_ENV = "CARTABLE_MCP_TOKEN"
_UPSTREAM_ERROR = -32000


class UpstreamError(Exception):
    pass


class HttpBridge:
    """Forward JSON-RPC messages to one Streamable HTTP endpoint."""

    def __init__(self, url: str, token: str, *, timeout: float = 60.0) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError("--url must be http(s)://host:port/path")
        if parts.username or parts.password:
            raise ConfigError("--url must not embed credentials")
        if parts.scheme == "http" and not is_loopback(parts.hostname):
            raise ConfigError(
                "plain http is allowed only to a loopback host; use an SSH tunnel or https"
            )
        self.scheme = parts.scheme
        self.host = parts.hostname
        self.port = parts.port or (443 if parts.scheme == "https" else 80)
        self.path = parts.path or "/"
        if parts.query:
            self.path += "?" + parts.query
        self.token = _check_token_shape(token, "token")
        self.timeout = timeout
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self._init_message: dict[str, Any] | None = None

    def _connection(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=ssl.create_default_context()
            )
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _request(self, method: str, body: bytes | None) -> tuple[int, dict[str, str], bytes]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        conn = self._connection()
        try:
            conn.request(method, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        except (OSError, http.client.HTTPException) as exc:
            raise UpstreamError(f"upstream unavailable ({type(exc).__name__})") from exc
        finally:
            conn.close()

    def _post(self, message: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        return self._request("POST", json.dumps(message, ensure_ascii=False).encode("utf-8"))

    def _reinitialize(self) -> bool:
        if self._init_message is None:
            return False
        self.session_id = None
        status, headers, data = self._post(self._init_message)
        if status != 200 or "mcp-session-id" not in headers:
            return False
        self.session_id = headers["mcp-session-id"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return True

    def forward(self, message: dict[str, Any]) -> dict[str, Any] | None:
        is_request = "id" in message and "method" in message
        try:
            if message.get("method") == "initialize":
                self._init_message = message
                self.session_id = None
            status, headers, data = self._post(message)
            if status == 404 and message.get("method") != "initialize" and self._reinitialize():
                status, headers, data = self._post(message)
        except UpstreamError as exc:
            return core._error(message.get("id"), _UPSTREAM_ERROR, str(exc)) if is_request else None
        if status == 200:
            if message.get("method") == "initialize" and "mcp-session-id" in headers:
                self.session_id = headers["mcp-session-id"]
            try:
                reply = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return core._error(message.get("id"), _UPSTREAM_ERROR, "upstream returned invalid JSON")
            if message.get("method") == "initialize" and isinstance(reply, dict):
                version = (reply.get("result") or {}).get("protocolVersion")
                if isinstance(version, str):
                    self.protocol_version = version
            return reply
        if status == 202 or not is_request:
            return None
        if status == 401:
            detail = "unauthorized (check the token)"
        else:
            try:
                detail = str(json.loads(data.decode("utf-8")).get("error", ""))[:200]
            except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                detail = ""
        return core._error(
            message.get("id"), _UPSTREAM_ERROR, f"upstream HTTP {status}" + (f": {detail}" if detail else "")
        )

    def close(self) -> None:
        if not self.session_id:
            return
        try:
            self._request("DELETE", None)
        except UpstreamError:
            pass
        self.session_id = None


def run(bridge: HttpBridge, *, stdin: TextIO, stdout: TextIO) -> int:
    try:
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except (ValueError, RecursionError) as exc:
                reply: Any = core._error(None, core._JSONRPC_PARSE_ERROR, f"invalid JSON: {exc}")
            else:
                if not isinstance(message, dict):
                    reply = core._error(None, core._JSONRPC_INVALID_REQUEST, "request must be an object")
                else:
                    reply = bridge.forward(message)
            if reply is not None:
                stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                stdout.flush()
    finally:
        bridge.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Bridge a stdio MCP client to a running cartable-mcp-http server.",
    )
    parser.add_argument("--url", required=True, help="Server URL, e.g. http://127.0.0.1:8765/mcp")
    parser.add_argument(
        "--token-file",
        default=None,
        help=f"Private file holding the bearer token (default: ${TOKEN_ENV}).",
    )
    parser.add_argument("--timeout", type=float, default=60.0, help="Seconds per network step (connect, send, one read).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.token_file:
            token = read_token_file(args.token_file)
        else:
            token = os.environ.get(TOKEN_ENV, "").strip()
            if not token:
                raise ConfigError(f"pass --token-file or set {TOKEN_ENV}")
        bridge = HttpBridge(args.url, token, timeout=args.timeout)
    except ConfigError as exc:
        parser.error(str(exc))
    return run(bridge, stdin=sys.stdin, stdout=sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
