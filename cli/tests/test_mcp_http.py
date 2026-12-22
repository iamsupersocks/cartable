"""Live Streamable HTTP transport tests for cartable-mcp-http on ephemeral ports."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from cartable_cli import mcp_http
from cartable_cli import mcp_proxy
from cartable_cli import mcp_server as core

from conftest import invoke, open_card

READER_TOKEN = "reader-" + "r" * 40
WORKER_TOKEN = "worker-" + "w" * 40
TRUSTED_ORIGIN = "https://trusted.example"

READ_ONLY_TOOLS = {
    "cartable_list",
    "cartable_show",
    "cartable_check",
    "cartable_next",
    "cartable_explain",
    "cartable_stats",
    "cartable_verify_grants",
    "cartable_receipt_lookup",
    "cartable_receipt_export",
}


def _profiles(root: Path) -> list[mcp_http.Profile]:
    return [
        mcp_http.make_profile(
            name="reader", token_sha256=mcp_http.hash_token(READER_TOKEN), root=str(root)
        ),
        mcp_http.make_profile(
            name="worker",
            token_sha256=mcp_http.hash_token(WORKER_TOKEN),
            root=str(root),
            allow_mutations=True,
            allowed_roles=["worker"],
        ),
    ]


@pytest.fixture
def start_server(project: Path):
    servers: list[mcp_http.CartableHTTPServer] = []

    def _start(**overrides) -> mcp_http.CartableHTTPServer:
        kwargs = {
            "profiles": _profiles(project),
            "port": 0,
            "allowed_origins": [TRUSTED_ORIGIN],
            "request_timeout": 5,
        }
        kwargs.update(overrides)
        server = mcp_http.build_server(**kwargs)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        servers.append(server)
        return server

    yield _start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def server(start_server, project: Path):
    open_card(project)
    return start_server()


def _request(
    server: mcp_http.CartableHTTPServer,
    method: str = "POST",
    payload=None,
    *,
    token: str | None = None,
    session: str | None = None,
    headers: dict | None = None,
    raw: bytes | None = None,
    path: str = "/mcp",
):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    h = {"Accept": "application/json, text/event-stream"}
    body = None
    if method == "POST":
        h["Content-Type"] = "application/json"
        body = raw if raw is not None else json.dumps(payload).encode("utf-8")
    if token:
        h["Authorization"] = f"Bearer {token}"
    if session:
        h["Mcp-Session-Id"] = session
    h.update(headers or {})
    try:
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, (json.loads(data) if data else None)
    finally:
        conn.close()


class Client:
    def __init__(self, server: mcp_http.CartableHTTPServer, token: str) -> None:
        self.server = server
        self.token = token
        self.session: str | None = None
        self._id = 0

    def initialize(self) -> dict:
        status, headers, body = _request(
            self.server,
            payload={
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            token=self.token,
        )
        assert status == 200, body
        self.session = headers["mcp-session-id"]
        status, _h, body = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert status == 202 and body is None
        return body

    def post(self, message: dict):
        return _request(
            self.server,
            payload=message,
            token=self.token,
            session=self.session,
            headers={"MCP-Protocol-Version": "2025-06-18"},
        )

    def rpc(self, method: str, params: dict | None = None):
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            message["params"] = params
        return self.post(message)

    def tool(self, name: str, arguments: dict) -> tuple[bool, dict]:
        status, _h, body = self.rpc("tools/call", {"name": name, "arguments": arguments})
        assert status == 200, body
        return body["result"]["isError"], body["result"]["structuredContent"]

    def tool_names(self) -> set[str]:
        status, _h, body = self.rpc("tools/list")
        assert status == 200, body
        return {t["name"] for t in body["result"]["tools"]}


# ─── Two independent clients ─────────────────────────────────────────────────


def test_two_clients_share_one_backend_with_their_own_rights(server):
    reader = Client(server, READER_TOKEN)
    worker = Client(server, WORKER_TOKEN)
    reader.initialize()
    worker.initialize()
    assert reader.session and worker.session and reader.session != worker.session

    assert reader.tool_names() == READ_ONLY_TOOLS
    assert worker.tool_names() == READ_ONLY_TOOLS | {"cartable_receipt", "cartable_status"}

    is_error, payload = worker.tool(
        "cartable_receipt",
        {"card_id": "0001", "role": "worker", "who": "http test worker", "did": "edit"},
    )
    assert is_error is False, payload

    # The other client sees the write at once: one process, one disk.
    is_error, shown = reader.tool("cartable_show", {"card_id": "0001"})
    assert is_error is False
    assert shown["receipt_count"] == 1

    is_error, refused = reader.tool(
        "cartable_receipt", {"card_id": "0001", "role": "worker", "who": "reader"}
    )
    assert is_error is True
    assert refused["error"] == "mutation_disabled"


def test_session_is_bound_to_the_profile_that_opened_it(server):
    worker = Client(server, WORKER_TOKEN)
    worker.initialize()
    status, _h, _b = _request(
        server,
        payload={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        token=READER_TOKEN,
        session=worker.session,
    )
    assert status == 404
    status, _h, _b = _request(server, "DELETE", token=READER_TOKEN, session=worker.session)
    assert status == 404
    assert worker.tool_names()  # still alive for its owner


def test_disconnect_and_reconnect(server):
    client = Client(server, READER_TOKEN)
    client.initialize()
    # Every request above used a fresh TCP connection: the session outlives it.
    assert client.tool_names() == READ_ONLY_TOOLS

    status, _h, body = _request(server, "DELETE", token=READER_TOKEN, session=client.session)
    assert status == 204 and body is None
    status, _h, body = client.rpc("tools/list")
    assert status == 404
    status, _h, _b = _request(server, "DELETE", token=READER_TOKEN, session=client.session)
    assert status == 404

    old = client.session
    client.initialize()
    assert client.session != old
    assert client.tool_names() == READ_ONLY_TOOLS

    # Requests other than initialize need a session.
    client.session = None
    status, _h, _b = client.rpc("tools/list")
    assert status == 400


def test_idle_sessions_expire(start_server, project):
    open_card(project)
    srv = start_server(session_ttl=1.0)
    client = Client(srv, READER_TOKEN)
    client.initialize()
    threading.Event().wait(1.5)
    status, _h, _b = client.rpc("tools/list")
    assert status == 404


# ─── Authentication, Host, Origin ────────────────────────────────────────────


def test_authentication_is_required(server):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    status, headers, body = _request(server, payload=init)
    assert status == 401
    assert headers["www-authenticate"].startswith("Bearer")
    assert body == {"error": "unauthorized"}

    for header in (f"Bearer {READER_TOKEN}x", f"Basic {READER_TOKEN}", "Bearer", READER_TOKEN):
        status, _h, _b = _request(server, payload=init, headers={"Authorization": header})
        assert status == 401, header

    status, _h, _b = _request(server, "GET")
    assert status == 401
    status, headers, _b = _request(server, "GET", token=READER_TOKEN)
    assert status == 405
    assert "POST" in headers["allow"]

    status, _h, _b = _request(server, payload=init, token=READER_TOKEN, path="/other")
    assert status == 404


def test_host_header_is_validated(server):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    status, _h, body = _request(
        server, payload=init, token=READER_TOKEN, headers={"Host": f"evil.example:{server.port}"}
    )
    assert status == 403 and body == {"error": "host not allowed"}
    status, _h, _b = _request(
        server, payload=init, token=READER_TOKEN, headers={"Host": f"localhost:{server.port}"}
    )
    assert status == 200


def test_extra_allowed_host_for_a_tls_terminator(start_server, project):
    srv = start_server(allowed_hosts=["cartable.example.internal"])
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    status, _h, _b = _request(
        srv, payload=init, token=READER_TOKEN, headers={"Host": "cartable.example.internal"}
    )
    assert status == 200


def test_the_bound_address_is_always_an_allowed_host():
    names = ["127.0.0.1:1", "localhost:1", "[::1]:1"]
    assert mcp_http.default_allowed_hosts("127.0.0.2", 1) == ["127.0.0.2:1", *names]
    assert set(mcp_http.default_allowed_hosts("::1", 1)) == set(names)
    assert mcp_http.default_allowed_hosts("192.0.2.1", 1) == ["192.0.2.1:1"]


def test_origin_header_is_validated(server):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    status, _h, body = _request(
        server, payload=init, token=READER_TOKEN, headers={"Origin": "http://evil.example"}
    )
    assert status == 403 and body == {"error": "origin not allowed"}
    status, _h, _b = _request(server, payload=init, token=READER_TOKEN, headers={"Origin": TRUSTED_ORIGIN})
    assert status == 200
    # The origin check runs before authentication.
    status, _h, _b = _request(server, payload=init, headers={"Origin": "http://evil.example"})
    assert status == 403


# ─── Shared MCP rules over HTTP ──────────────────────────────────────────────


def test_root_roles_and_remote_paths_are_bounded(server, tmp_path):
    worker = Client(server, WORKER_TOKEN)
    worker.initialize()

    is_error, payload = worker.tool("cartable_list", {"root": str(tmp_path / "elsewhere")})
    assert is_error and payload["error"] == "root_pinned"

    is_error, payload = worker.tool(
        "cartable_receipt", {"card_id": "0001", "role": "verifier", "who": "w"}
    )
    assert is_error and payload["error"] == "role_not_allowed"

    is_error, payload = worker.tool("cartable_receipt", {"card_id": "0001", "role": "human", "who": "w"})
    assert is_error and payload["error"] == "forbidden_role"

    is_error, payload = worker.tool("cartable_open", {"title": "Sneaky"})
    assert is_error and payload["error"] == "role_not_allowed"

    is_error, payload = worker.tool("cartable_grant", {"card_id": "0001"})
    assert is_error and payload["error"] == "unknown_tool"

    is_error, payload = worker.tool(
        "cartable_verify_grants", {"allowed_signers": str(tmp_path / "signers")}
    )
    assert is_error and payload["error"] == "client_path_refused"

    is_error, payload = worker.tool("cartable_verify_grants", {"base": "--output=/tmp/x"})
    assert is_error and payload["error"] == "invalid_input"


# ─── Limits ──────────────────────────────────────────────────────────────────


def test_request_shape_and_size_limits(start_server, project):
    srv = start_server(max_body=256)
    client = Client(srv, READER_TOKEN)
    client.initialize()

    big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"pad": "x" * 400}})
    status, _h, _b = _request(srv, raw=big.encode(), token=READER_TOKEN, session=client.session)
    assert status == 413

    status, _h, _b = _request(
        srv,
        raw=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
        token=READER_TOKEN,
        session=client.session,
        headers={"Content-Type": "text/plain"},
    )
    assert status == 415

    status, _h, body = _request(srv, raw=b"{not json", token=READER_TOKEN, session=client.session)
    assert status == 400 and body["error"]["code"] == -32700

    status, _h, body = _request(
        srv,
        payload=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
        token=READER_TOKEN,
        session=client.session,
    )
    assert status == 400 and body["error"]["code"] == -32600

    status, _h, _b = _request(
        srv,
        payload={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        token=READER_TOKEN,
        session=client.session,
        headers={"MCP-Protocol-Version": "1999-01-01"},
    )
    assert status == 400

    status, _h, _b = _request(
        srv,
        payload={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        token=READER_TOKEN,
        session=client.session,
        headers={"Accept": "text/html"},
    )
    assert status == 406

    status, _h, body = client.rpc("ping")
    assert status == 200 and body["result"] == {}


def test_concurrency_limit(start_server, project):
    srv = start_server(max_concurrency=2)
    first = Client(srv, READER_TOKEN)
    first.initialize()

    for _ in range(2):
        srv.state.slots.acquire()
    try:
        status, headers, _b = first.rpc("ping")
        assert status == 503
        assert headers["retry-after"] == "1"
    finally:
        for _ in range(2):
            srv.state.slots.release()
    assert first.rpc("ping")[0] == 200


def test_connections_are_bounded_before_any_byte_is_read(start_server, project):
    srv = start_server(max_connections=2)
    idle = [socket.create_connection(("127.0.0.1", srv.port), timeout=5) for _ in range(2)]
    try:
        threading.Event().wait(0.3)
        with pytest.raises((OSError, http.client.HTTPException)):
            _request(srv, "GET", token=READER_TOKEN)
    finally:
        for sock in idle:
            sock.close()
    threading.Event().wait(0.3)
    assert _request(srv, "GET", token=READER_TOKEN)[0] == 405


def test_delete_checks_expiry_and_protocol_version(start_server, project):
    srv = start_server(session_ttl=0.5)
    client = Client(srv, READER_TOKEN)
    client.initialize()
    status, _h, _b = _request(
        srv,
        "DELETE",
        token=READER_TOKEN,
        session=client.session,
        headers={"MCP-Protocol-Version": "1999-01-01"},
    )
    assert status == 400
    threading.Event().wait(0.8)
    assert _request(srv, "DELETE", token=READER_TOKEN, session=client.session)[0] == 404


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "PUT", "HEAD"])
@pytest.mark.parametrize("path", ["/mcp", "/other"])
@pytest.mark.parametrize("extra", [{}, {"MCP-Protocol-Version": "1"}, {"Accept": "text/html"}])
def test_a_body_never_leaks_into_the_next_request(server, method, path, extra):
    client = Client(server, READER_TOKEN)
    client.initialize()
    headers = {"Authorization": f"Bearer {READER_TOKEN}", "Content-Type": "application/json"}
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request(
            method, path, b"{}", {**headers, "Mcp-Session-Id": client.session, **extra}
        )
        first = conn.getresponse()
        first.read()
        if first.will_close:
            return
        conn.request("POST", "/mcp", b'{"jsonrpc":"2.0","id":1,"method":"initialize"}', headers)
        assert conn.getresponse().status == 200
    finally:
        conn.close()


def test_delete_body_obeys_the_limits_before_closing_the_session(start_server, project):
    server = start_server(max_body=128)
    client = Client(server, READER_TOKEN)
    client.initialize()
    base = {"Authorization": f"Bearer {READER_TOKEN}", "Mcp-Session-Id": client.session}
    for headers, body, expected in (
        ({}, b"x" * 129, 413),
        ({"Transfer-Encoding": "chunked"}, b"0\r\n\r\n", 411),
        ({"Content-Length": "abc"}, b"", 400),
    ):
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        try:
            conn.request("DELETE", "/mcp", body, {**base, **headers})
            assert conn.getresponse().status == expected
        finally:
            conn.close()
    assert server.state.session_count() == 1
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request("DELETE", "/mcp", headers=base)
        assert conn.getresponse().status == 204
    finally:
        conn.close()
    assert server.state.session_count() == 0


@pytest.mark.parametrize("where", ["card", "cards", "cartable", "dangling", "memory"])
def test_links_that_leave_the_root_are_refused(tmp_path, where):
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    for folder in (inside, outside):
        folder.mkdir()
        assert invoke(["--root", str(folder), "init"])[0] == 0
    secret = open_card(outside, title="Secret plan")
    base = inside / "cartable"
    if where == "card":
        (base / "cards" / "0001-link.md").symlink_to(secret)
    elif where == "dangling":
        (base / "cards" / "_template.md").unlink()
        (base / "cards" / "_template.md").symlink_to(outside / "planted.md")
    elif where == "memory":
        (base / "memory" / "decisions.md").unlink()
        (base / "memory" / "decisions.md").symlink_to(outside / "planted.md")
    else:
        target = base if where == "cartable" else base / "cards"
        shutil.rmtree(target)
        target.symlink_to(outside / target.relative_to(inside))
    config = mcp_http.make_profile(
        name="orch", token_sha256="0" * 64, root=str(inside), allow_mutations=True
    ).config
    for tool, arguments in (
        ("cartable_show", {"card_id": "0001", "include_body": True}),
        ("cartable_list", {}),
        ("cartable_init", {}),
        ("cartable_open", {"title": "x"}),
    ):
        with pytest.raises(core.ToolError) as refused:
            core.run_tool(tool, arguments, config)
        assert "link_outside_root" in repr(refused.value.__dict__)
        assert "Secret plan" not in str(refused.value) and str(outside) not in str(refused.value)
    assert not (outside / "planted.md").exists()


def test_links_inside_the_root_still_work(project):
    card = open_card(project)
    moved = project / "elsewhere.md"
    card.rename(moved)
    card.symlink_to(moved)
    config = mcp_http.make_profile(name="reader", token_sha256="0" * 64, root=str(project)).config
    assert core.run_tool("cartable_show", {"card_id": "0001"}, config)["id"] == "0001"


def test_full_session_table_evicts_instead_of_locking_clients_out(start_server, project):
    srv = start_server(max_sessions=3)
    worker = Client(srv, WORKER_TOKEN)
    worker.initialize()
    readers = [Client(srv, READER_TOKEN) for _ in range(5)]
    for reader in readers:
        reader.initialize()

    # Sessions left open by one profile never lock out a newcomer or the other profile.
    assert srv.state.session_count() == 3
    assert [r.rpc("ping")[0] for r in readers] == [404, 404, 404, 200, 200]
    assert worker.rpc("ping")[0] == 200


@pytest.mark.parametrize("length", ["\u00b2", "9" * 5000, "-1", "1_0", ""])
def test_malformed_content_length_is_refused_cleanly(start_server, project, length, capfd):
    srv = start_server()
    for token, expected in ((READER_TOKEN, b" 400 "), ("x" * 40, b" 401 ")):
        with socket.create_connection(("127.0.0.1", srv.port), timeout=10) as sock:
            sock.sendall(
                (
                    f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n"
                    f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {length}\r\n\r\n"
                ).encode("latin-1")
            )
            status_line = sock.makefile("rb").readline()
        assert expected in status_line
    assert "Traceback" not in capfd.readouterr().err


@pytest.mark.parametrize("raw", [b"[" * 200_000, b'{"id":' + b"9" * 5000 + b"}", b"\xff"])
def test_unparseable_json_is_a_400(start_server, project, raw):
    srv = start_server()
    client = Client(srv, READER_TOKEN)
    client.initialize()
    status, _h, body = _request(srv, raw=raw, token=READER_TOKEN, session=client.session)
    assert status == 400 and body["error"]["code"] in (-32700, -32600)
    assert client.rpc("ping")[0] == 200


def test_concurrent_writes_from_two_clients_are_serialised(server):
    clients = [Client(server, WORKER_TOKEN), Client(server, WORKER_TOKEN)]
    for c in clients:
        c.initialize()

    def write(i: int) -> bool:
        client = clients[i % 2]
        is_error, _payload = client.tool(
            "cartable_receipt",
            {"card_id": "0001", "role": "worker", "who": f"writer {i}", "did": f"step {i}"},
        )
        return is_error

    with ThreadPoolExecutor(max_workers=6) as pool:
        errors = list(pool.map(write, range(24)))
    assert errors == [False] * 24

    reader = Client(server, READER_TOKEN)
    reader.initialize()
    is_error, shown = reader.tool("cartable_show", {"card_id": "0001", "include_body": True})
    assert is_error is False
    assert shown["receipt_count"] == 24
    for i in range(24):
        assert f"writer {i}" in shown["body"]


def test_logs_never_contain_tokens(start_server, project):
    open_card(project)
    log = io.StringIO()
    srv = start_server(log_stream=log)
    client = Client(srv, WORKER_TOKEN)
    client.initialize()
    client.tool("cartable_list", {})
    _request(srv, payload={"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=READER_TOKEN + "bad")
    text = log.getvalue()
    assert "profile=worker" in text
    assert "POST /mcp" in text
    for secret in (WORKER_TOKEN, READER_TOKEN, "Bearer", "Authorization", client.session):
        assert secret not in text


# ─── Configuration ───────────────────────────────────────────────────────────


def test_startup_configuration_fails_closed(tmp_path, project):
    with pytest.raises(mcp_http.ConfigError, match="loopback"):
        mcp_http.build_server(profiles=_profiles(project), host="0.0.0.0", port=0)
    with pytest.raises(mcp_http.ConfigError):
        mcp_http.build_server(profiles=_profiles(project), host="example.com", port=0)
    with pytest.raises(mcp_http.ConfigError, match="profile"):
        mcp_http.build_server(profiles=[], port=0)
    with pytest.raises(mcp_http.ConfigError, match="root"):
        mcp_http.make_profile(name="x", token_sha256=mcp_http.hash_token(READER_TOKEN), root="")

    other = tmp_path / "other"
    other.mkdir()
    mixed = [
        _profiles(project)[0],
        mcp_http.make_profile(name="w", token_sha256=mcp_http.hash_token(WORKER_TOKEN), root=str(other)),
    ]
    with pytest.raises(mcp_http.ConfigError, match="one fixed root"):
        mcp_http.build_server(profiles=mixed, port=0)


def _write_profiles(path: Path, profiles: list[dict]) -> str:
    path.write_text(json.dumps({"profiles": profiles}), encoding="utf-8")
    return str(path)


def test_profiles_are_capped_by_server_flags(tmp_path, project):
    digest_r = mcp_http.hash_token(READER_TOKEN)
    digest_w = mcp_http.hash_token(WORKER_TOKEN)
    roles = frozenset({"worker", "verifier"})

    good = mcp_http.load_profiles(
        _write_profiles(
            tmp_path / "ok.json",
            [
                {"name": "reader", "token_sha256": digest_r},
                {"name": "worker", "token_sha256": digest_w, "allow_mutations": True, "allowed_roles": ["worker"]},
            ],
        ),
        root=str(project),
        server_allow_mutations=True,
        server_roles=roles,
    )
    assert [p.describe() for p in good] == ["reader[read-only]", "worker[mutations; roles=worker]"]
    assert good[0].config.allow_mutations is False

    cases = {
        "without --allow-mutations": ([{"name": "w", "token_sha256": digest_w, "allow_mutations": True}], False),
        "not enabled": ([{"name": "w", "token_sha256": digest_w, "allowed_roles": ["orchestrator"]}], True),
        "reuses": ([{"name": "a", "token_sha256": digest_r}, {"name": "b", "token_sha256": digest_r}], True),
        "duplicate profile name": ([{"name": "a", "token_sha256": digest_r}, {"name": "a", "token_sha256": digest_w}], True),
        "unknown key": ([{"name": "a", "token_sha256": digest_r, "token": READER_TOKEN}], True),
        "64 lowercase hex": ([{"name": "a", "token_sha256": "abc"}], True),
        "invalid profile name": ([{"name": "Bad Name", "token_sha256": digest_r}], True),
    }
    for expected, (profiles, allow) in cases.items():
        with pytest.raises(mcp_http.ConfigError, match=expected):
            mcp_http.load_profiles(
                _write_profiles(tmp_path / "bad.json", profiles),
                root=str(project),
                server_allow_mutations=allow,
                server_roles=roles,
            )


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_token_file_must_be_private_and_long(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text(READER_TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o644)
    with pytest.raises(mcp_http.ConfigError, match="chmod 600") as excinfo:
        mcp_http.read_token_file(str(token_file))
    assert READER_TOKEN not in str(excinfo.value)
    token_file.chmod(0o600)
    assert mcp_http.read_token_file(str(token_file)) == READER_TOKEN
    token_file.write_text("short\n", encoding="utf-8")
    with pytest.raises(mcp_http.ConfigError, match="at least"):
        mcp_http.read_token_file(str(token_file))
    # An HTTP header cannot carry this token: refuse it at startup, not on the first call.
    token_file.write_text("\u0142" * 40 + "\n", encoding="utf-8")
    with pytest.raises(mcp_http.ConfigError, match="ASCII"):
        mcp_http.read_token_file(str(token_file))


# ─── stdio bridge ────────────────────────────────────────────────────────────


def test_proxy_bridges_stdio_and_recovers_a_lost_session(server):
    bridge = mcp_proxy.HttpBridge(server.url, WORKER_TOKEN, timeout=10)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cartable_list", "arguments": {}}},
    ]
    stdout = io.StringIO()
    stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\nnot json\n")

    # Drop every session after the tools/list call to force a reconnect.
    original = bridge.forward

    def forward(message):
        reply = original(message)
        if message.get("id") == 2:
            with server.state.sessions_lock:
                server.state.sessions.clear()
        return reply

    bridge.forward = forward
    assert mcp_proxy.run(bridge, stdin=stdin, stdout=stdout) == 0
    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [line.get("id") for line in lines] == [1, 2, 3, None]
    assert lines[0]["result"]["serverInfo"]["name"] == "cartable-mcp"
    assert {t["name"] for t in lines[1]["result"]["tools"]} >= {"cartable_receipt"}
    assert lines[2]["result"]["structuredContent"]["count"] == 1
    assert lines[3]["error"]["code"] == -32700
    # EOF closes the server-side session.
    assert server.state.session_count() == 0


def test_proxy_reports_auth_failure_and_refuses_unsafe_urls(server):
    bridge = mcp_proxy.HttpBridge(server.url, READER_TOKEN + "nope", timeout=10)
    reply = bridge.forward({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}})
    assert reply["id"] == 7
    assert "401" in reply["error"]["message"]
    assert READER_TOKEN not in json.dumps(reply)

    for url in (
        "http://192.0.2.10:8765/mcp",
        "ftp://127.0.0.1/mcp",
        f"http://user:pw@127.0.0.1:{server.port}/mcp",
    ):
        with pytest.raises(mcp_http.ConfigError):
            mcp_proxy.HttpBridge(url, READER_TOKEN)
    with pytest.raises(mcp_http.ConfigError):
        mcp_proxy.HttpBridge(server.url, "short")
    # https to a remote host is accepted at construction (certificates verified at use).
    mcp_proxy.HttpBridge("https://cartable.example.internal/mcp", READER_TOKEN)


def test_proxy_upstream_down_is_a_jsonrpc_error(start_server, project):
    srv = start_server()
    url = srv.url
    srv.shutdown()
    srv.server_close()
    bridge = mcp_proxy.HttpBridge(url, READER_TOKEN, timeout=5)
    reply = bridge.forward({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert reply["error"]["code"] == -32000
    assert bridge.forward({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


# ─── Real process ────────────────────────────────────────────────────────────


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        env.pop(key, None)
    return env


@pytest.mark.skipif(os.name != "posix", reason="POSIX token file permissions")
def test_cli_process_serves_two_clients_and_keeps_token_out_of_output(tmp_path, project):
    open_card(project)
    token_file = tmp_path / "token"
    token_file.write_text(WORKER_TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    argv = [
        sys.executable,
        "-m",
        "cartable_cli.mcp_http",
        "--root",
        str(project),
        "--token-file",
        str(token_file),
        "--port",
        "0",
        "--allow-mutations",
        "--allowed-roles",
        "worker",
    ]
    proc = subprocess.Popen(argv, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=_env())
    try:
        first = proc.stderr.readline()
        match = re.search(r"listening on (http://127\.0\.0\.1:(\d+)/mcp)", first)
        assert match, first
        port = int(match.group(2))
        assert "default[mutations; roles=worker]" in first

        class _Srv:
            pass

        srv = _Srv()
        srv.port = port
        a, b = Client(srv, WORKER_TOKEN), Client(srv, WORKER_TOKEN)
        a.initialize()
        b.initialize()
        assert a.session != b.session
        assert a.tool("cartable_receipt", {"card_id": "0001", "role": "worker", "who": "a"})[0] is False
        is_error, shown = b.tool("cartable_show", {"card_id": "0001"})
        assert is_error is False and shown["receipt_count"] == 1
        assert _request(srv, payload={"jsonrpc": "2.0", "id": 1, "method": "ping"})[0] == 401
    finally:
        proc.terminate()
        out, err = proc.communicate(timeout=10)
    assert WORKER_TOKEN not in first + out + err
    assert WORKER_TOKEN not in " ".join(argv)


def test_cli_refuses_to_start_without_auth_or_root(tmp_path, project):
    base = [sys.executable, "-m", "cartable_cli.mcp_http", "--port", "0"]
    no_auth = subprocess.run(
        base + ["--root", str(project)], capture_output=True, text=True, env=_env(), timeout=30
    )
    assert no_auth.returncode == 2
    assert "authentication is required" in no_auth.stderr

    token_file = tmp_path / "token"
    token_file.write_text(READER_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    no_root = subprocess.run(
        base + ["--token-file", str(token_file)], capture_output=True, text=True, env=_env(), timeout=30
    )
    assert no_root.returncode == 2
    assert "--root is required" in no_root.stderr

    remote = subprocess.run(
        base + ["--root", str(project), "--token-file", str(token_file), "--host", "0.0.0.0"],
        capture_output=True,
        text=True,
        env=_env(),
        timeout=30,
    )
    assert remote.returncode == 2
    assert "loopback" in remote.stderr
    assert READER_TOKEN not in no_auth.stderr + no_root.stderr + remote.stderr

    hashed = subprocess.run(
        [sys.executable, "-m", "cartable_cli.mcp_http", "--hash-token"],
        input=READER_TOKEN + "\n",
        capture_output=True,
        text=True,
        env=_env(),
        timeout=30,
    )
    assert hashed.returncode == 0
    assert hashed.stdout.strip() == mcp_http.hash_token(READER_TOKEN)


def test_stdio_server_module_does_not_load_the_http_stack():
    code = (
        "import sys; import cartable_cli.mcp_server, cartable_cli.cli; "
        "print('http.server' in sys.modules, 'cartable_cli.mcp_http' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=_env(), timeout=30, check=True
    )
    assert out.stdout.split() == ["False", "False"]
