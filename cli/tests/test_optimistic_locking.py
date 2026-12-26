"""Optimistic locking (--expect-revision / expect_revision) across all card writers."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from cartable_cli import mcp_http
from cartable_cli import mcp_server as mcp
from cartable_cli.cards import iter_receipts, load_document
from cartable_cli.receipts import (
    REFUSED_EXIT,
    ReceiptRefused,
    card_revision,
    init_cartable,
    mutate_card,
    revision_of,
)

from conftest import invoke, open_card

_CLI_ROOT = Path(__file__).resolve().parents[1]
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _show_revision(root: Path, card_id: str) -> str:
    code, out, err = invoke(["--root", str(root), "show", card_id])
    assert code == 0, err
    match = re.search(r"^revision:\s+([0-9a-f]{64})$", out, re.MULTILINE)
    assert match is not None, f"missing revision line in show output:\n{out}"
    return match.group(1)


def _call_mcp(name: str, arguments: dict, config: mcp.ServerConfig) -> tuple[bool, dict]:
    reply = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        config,
    )
    assert reply is not None
    result = reply["result"]
    return result["isError"], result["structuredContent"]


def test_cli_two_agents_stale_write_refused_then_accepted_after_reread(project: Path):
    """Agent 1 edits from R1; Agent 2's stale write from R1 is refused without data loss,
    then succeeds once Agent 2 re-reads R2."""
    path = open_card(project, title="Shared card", outcome="Initial outcome.")

    r1_agent1 = _show_revision(project, "0001")
    r1_agent2 = _show_revision(project, "0001")
    assert r1_agent1 == r1_agent2 == card_revision(path)

    # Agent 1 updates Scope using R1 -> succeeds.
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--scope",
            "In:\n- Agent 1 login guard\n\nOut:\n- Password reset",
            "--expect-revision",
            r1_agent1,
        ]
    )
    assert code == 0, err
    after_agent1 = path.read_bytes()
    r2 = _show_revision(project, "0001")
    assert r2 != r1_agent1
    assert "Agent 1 login guard" in path.read_text(encoding="utf-8")

    # Agent 2 tries to write from stale R1 -> refused cleanly with exit code 3.
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--scope",
            "In:\n- Agent 2 overwrite\n\nOut:\n- Nothing",
            "--expect-revision",
            r1_agent2,
        ]
    )
    assert code == REFUSED_EXIT
    assert "changed" in err.lower()
    assert "read the card again" in err.lower()
    assert r1_agent2[:12] in err
    assert r2[:12] in err
    assert path.read_bytes() == after_agent1

    # Agent 2 re-reads R2, merges its change, and retries -> accepted.
    reread_r2 = _show_revision(project, "0001")
    assert reread_r2 == r2
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--scope",
            "In:\n- Agent 1 login guard\n- Agent 2 rate counter\n\nOut:\n- Password reset",
            "--expect-revision",
            reread_r2,
        ]
    )
    assert code == 0, err
    final_text = path.read_text(encoding="utf-8")
    assert "Agent 1 login guard" in final_text
    assert "Agent 2 rate counter" in final_text
    assert _show_revision(project, "0001") != r2


def test_cli_all_mutating_commands_enforce_expect_revision(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-12-26")
    path = open_card(project, title="Every writer", outcome="Check all commands.")
    r1 = _show_revision(project, "0001")

    # Advance card to R2 so R1 is stale.
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "status",
            "0001",
            "ready",
            "--as",
            "orchestrator",
            "--expect-revision",
            r1,
        ]
    )
    assert code == 0, err
    r2 = _show_revision(project, "0001")
    assert r2 != r1
    snap_r2 = path.read_bytes()

    # Stale R1 is refused on update, receipt, grant, status, and claim.
    for argv in (
        ["update", "0001", "--repo", "acme/app", "--expect-revision", r1],
        ["receipt", "0001", "--role", "worker", "--who", "Agent B", "--did", "Edit", "--expect-revision", r1],
        ["grant", "0001", "implement=true", "--expect-revision", r1],
        ["status", "0001", "blocked", "--as", "worker", "--expect-revision", r1],
        ["claim", "0001", "--owner", "alice", "--expect-revision", r1],
    ):
        code, _out, err = invoke(["--root", str(project), *argv])
        assert code == REFUSED_EXIT, f"{argv}: expected exit {REFUSED_EXIT}, got {code} / {err}"
        assert "changed" in err.lower()
        assert path.read_bytes() == snap_r2

    # Claim succeeds with fresh R2.
    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice", "--expect-revision", r2]
    )
    assert code == 0, err
    r3 = _show_revision(project, "0001")
    snap_r3 = path.read_bytes()

    # Stale R2 is refused on release (and on an idempotent same-owner claim).
    code, _out, err = invoke(
        ["--root", str(project), "release", "0001", "--owner", "alice", "--expect-revision", r2]
    )
    assert code == REFUSED_EXIT
    assert path.read_bytes() == snap_r3

    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice", "--expect-revision", r2]
    )
    assert code == REFUSED_EXIT
    assert path.read_bytes() == snap_r3

    # Release succeeds with fresh R3.
    code, _out, err = invoke(
        ["--root", str(project), "release", "0001", "--owner", "alice", "--expect-revision", r3]
    )
    assert code == 0, err
    r4 = _show_revision(project, "0001")

    # Grant succeeds with fresh R4.
    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "implement=true", "--expect-revision", r4]
    )
    assert code == 0, err


@pytest.mark.parametrize("bad_rev", ["", "short", "A" * 64, "z" * 64, "0" * 63, "0" * 65])
def test_invalid_expect_revision_rejected_without_touching_card(project: Path, bad_rev: str):
    path = open_card(project, title="Bad revision")
    before = path.read_bytes()
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--repo", "acme/x", "--expect-revision", bad_rev]
    )
    assert code == 1
    assert "expected revision" in err.lower()
    assert path.read_bytes() == before


def test_external_manual_edit_invalidates_revision(project: Path):
    path = open_card(project, title="Hand edited", outcome="Original.")
    r1 = _show_revision(project, "0001")
    edited = path.read_text(encoding="utf-8").replace("Original.", "Edited by human.")
    path.write_text(edited, encoding="utf-8")

    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--outcome", "Agent overwrite", "--expect-revision", r1]
    )
    assert code == REFUSED_EXIT
    text = path.read_text(encoding="utf-8")
    assert "Edited by human." in text
    assert "Agent overwrite" not in text


def test_mcp_concurrent_agents_revision_stale_and_retry(project: Path):
    cfg = mcp.ServerConfig(root=str(project), allow_mutations=True)

    is_err, opened = _call_mcp("cartable_open", {"title": "MCP concurrent", "outcome": "Base."}, cfg)
    assert not is_err
    r1 = opened["revision"]
    assert _SHA256_RE.match(r1)

    is_err, listed = _call_mcp("cartable_list", {}, cfg)
    assert not is_err
    assert listed["cards"][0]["revision"] == r1

    is_err, shown = _call_mcp("cartable_show", {"card_id": "0001"}, cfg)
    assert not is_err
    assert shown["revision"] == r1

    # Agent 1 writes from R1 -> succeeds and returns R2.
    is_err, upd1 = _call_mcp(
        "cartable_update",
        {"card_id": "0001", "expect_revision": r1, "scope": "In:\n- Agent 1 change\n\nOut:\n- None"},
        cfg,
    )
    assert not is_err
    r2 = upd1["revision"]
    assert r2 != r1

    # Agent 2 tries every existing-card mutating tool with stale R1 -> revision_stale.
    for tool_name, args in (
        ("cartable_update", {"card_id": "0001", "expect_revision": r1, "scope": "In:\n- Agent 2 overwrite"}),
        ("cartable_receipt", {"card_id": "0001", "expect_revision": r1, "role": "worker", "who": "Agent 2", "did": "Stale"}),
        ("cartable_status", {"card_id": "0001", "expect_revision": r1, "state": "ready", "as_role": "orchestrator"}),
        ("cartable_claim", {"card_id": "0001", "expect_revision": r1, "owner": "bob"}),
        ("cartable_release", {"card_id": "0001", "expect_revision": r1, "owner": "bob"}),
    ):
        is_err, err_payload = _call_mcp(tool_name, args, cfg)
        assert is_err, f"{tool_name} should fail on stale expect_revision"
        assert err_payload["error"] == "revision_stale"
        assert "read the card again" in err_payload["message"].lower()
        assert err_payload["details"] == {
            "expected_revision": r1,
            "current_revision": r2,
        }

    # Agent 1's scope is intact on disk.
    is_err, reread = _call_mcp("cartable_show", {"card_id": "0001", "include_body": True}, cfg)
    assert not is_err
    assert reread["revision"] == r2
    assert "Agent 1 change" in reread["body"]
    assert "Agent 2 overwrite" not in reread["body"]

    # Agent 2 retries with fresh R2 -> succeeds and returns R3.
    is_err, upd2 = _call_mcp(
        "cartable_update",
        {
            "card_id": "0001",
            "expect_revision": reread["revision"],
            "decision": "Keep Agent 1 change and add Agent 2 note.",
        },
        cfg,
    )
    assert not is_err
    r3 = upd2["revision"]
    assert r3 != r2

    # Claim -> idempotent claim -> release all return accurate revisions.
    is_err, st = _call_mcp(
        "cartable_status",
        {"card_id": "0001", "expect_revision": r3, "state": "ready", "as_role": "orchestrator"},
        cfg,
    )
    assert not is_err
    assert st["revision"] != r3

    is_err, c1 = _call_mcp(
        "cartable_claim",
        {"card_id": "0001", "expect_revision": st["revision"], "owner": "alice"},
        cfg,
    )
    assert not is_err and c1["changed"] is True

    is_err, c2 = _call_mcp(
        "cartable_claim",
        {"card_id": "0001", "expect_revision": c1["revision"], "owner": "alice"},
        cfg,
    )
    assert not is_err and c2["changed"] is False and c2["revision"] == c1["revision"]

    is_err, rel = _call_mcp(
        "cartable_release",
        {"card_id": "0001", "expect_revision": c2["revision"], "owner": "alice"},
        cfg,
    )
    assert not is_err and rel["revision"] != c2["revision"]


def test_mcp_require_expect_revision_mode_and_http_flag(project: Path):
    strict_cfg = mcp.ServerConfig(
        root=str(project), allow_mutations=True, require_expect_revision=True
    )
    default_cfg = mcp.ServerConfig(
        root=str(project), allow_mutations=True, require_expect_revision=False
    )

    strict_tools = {t["name"]: t for t in mcp.list_tools(strict_cfg)}
    default_tools = {t["name"]: t for t in mcp.list_tools(default_cfg)}

    for name in (
        "cartable_update",
        "cartable_receipt",
        "cartable_status",
        "cartable_claim",
        "cartable_release",
    ):
        assert "expect_revision" in strict_tools[name]["inputSchema"]["required"]
        assert "expect_revision" not in default_tools[name]["inputSchema"]["required"]
    assert "expect_revision" not in strict_tools["cartable_open"]["inputSchema"]["required"]

    is_err, opened = _call_mcp("cartable_open", {"title": "Strict MCP"}, strict_cfg)
    assert not is_err
    r1 = opened["revision"]

    # Missing expect_revision fails closed across all 5 existing-card mutating tools.
    for tool_name, args in (
        ("cartable_update", {"card_id": "0001", "repo": "acme/a"}),
        ("cartable_receipt", {"card_id": "0001", "role": "worker", "who": "Agent A", "did": "x"}),
        ("cartable_status", {"card_id": "0001", "state": "ready", "as_role": "orchestrator"}),
        ("cartable_claim", {"card_id": "0001", "owner": "alice"}),
        ("cartable_release", {"card_id": "0001", "owner": "alice"}),
    ):
        is_err, payload = _call_mcp(tool_name, args, strict_cfg)
        assert is_err, f"{tool_name} must refuse missing expect_revision"
        assert payload["error"] == "expect_revision_required"

    # Explicit None also fails closed; non-string or malformed fails with invalid_input.
    is_err, payload = _call_mcp(
        "cartable_update", {"card_id": "0001", "expect_revision": None, "repo": "acme/a"}, strict_cfg
    )
    assert is_err and payload["error"] == "expect_revision_required"

    is_err, payload = _call_mcp(
        "cartable_update", {"card_id": "0001", "expect_revision": 12345, "repo": "acme/a"}, strict_cfg
    )
    assert is_err and payload["error"] == "invalid_input"

    # Fresh expect_revision succeeds.
    is_err, updated = _call_mcp(
        "cartable_update", {"card_id": "0001", "expect_revision": r1, "repo": "acme/a"}, strict_cfg
    )
    assert not is_err and updated["revision"] != r1

    # HTTP profile builder, load_profiles, and profiles_from_args forward require_expect_revision.
    profile = mcp_http.make_profile(
        name="orch",
        token_sha256="a" * 64,
        root=str(project),
        allow_mutations=True,
        require_expect_revision=True,
    )
    assert profile.config.require_expect_revision is True

    token_file = project / "token.txt"
    token_file.write_text("x" * 40 + "\n", encoding="utf-8")
    os.chmod(token_file, 0o600)
    http_args = mcp_http.build_parser().parse_args(
        [
            "--root",
            str(project),
            "--token-file",
            str(token_file),
            "--allow-mutations",
            "--require-expect-revision",
        ]
    )
    loaded_from_token = mcp_http.profiles_from_args(http_args)
    assert loaded_from_token[0].config.require_expect_revision is True

    profiles_file = project / "profiles.json"
    profiles_file.write_text(
        json.dumps(
            {
                "profiles": [
                    {
                        "name": "orch",
                        "token_sha256": mcp_http.hash_token("y" * 40),
                        "allow_mutations": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded_from_file = mcp_http.load_profiles(
        str(profiles_file),
        root=str(project),
        server_allow_mutations=True,
        server_roles=frozenset(mcp.AGENT_ROLES),
        require_expect_revision=True,
    )
    assert loaded_from_file[0].config.require_expect_revision is True

    # Keyed receipt replay still succeeds under require_expect_revision=True even after card moves on.
    is_err, r_first = _call_mcp(
        "cartable_receipt",
        {
            "card_id": "0001",
            "expect_revision": updated["revision"],
            "idempotency_key": "strict-replay-key-1",
            "role": "worker",
            "who": "Worker A",
            "did": "First write",
        },
        strict_cfg,
    )
    assert not is_err and r_first["outcome"] == "written"

    is_err, moved = _call_mcp(
        "cartable_update",
        {"card_id": "0001", "expect_revision": r_first["revision"], "repo": "acme/b"},
        strict_cfg,
    )
    assert not is_err

    is_err, r_replay = _call_mcp(
        "cartable_receipt",
        {
            "card_id": "0001",
            "expect_revision": updated["revision"],
            "idempotency_key": "strict-replay-key-1",
            "role": "worker",
            "who": "Worker A",
            "did": "First write",
        },
        strict_cfg,
    )
    assert not is_err and r_replay["outcome"] == "replayed"


def test_mutate_card_refuses_expect_revision_without_posix_locks(project: Path, monkeypatch):
    from cartable_cli import receipts as receipts_module
    from cartable_cli.errors import CartableError

    path = open_card(project, title="No fcntl")
    r1 = card_revision(path)
    monkeypatch.setattr(receipts_module, "fcntl", None)

    with pytest.raises(CartableError, match="POSIX file locks"):
        mutate_card(
            path,
            lambda doc: doc.set_scalar("repo", "acme/blocked"),
            action="update",
            expect_revision=r1,
        )
    assert load_document(path).value("repo") == ""

    # Unguarded writes still proceed when fcntl is absent, matching PR #54.
    mutate_card(
        path,
        lambda doc: doc.set_scalar("repo", "acme/allowed"),
        action="update",
        expect_revision=None,
    )
    assert load_document(path).value("repo") == "acme/allowed"


def test_mcp_stdio_require_expect_revision_flag(tmp_path: Path):
    env = dict(os.environ, PYTHONPATH=str(_CLI_ROOT))
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cartable_init", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cartable_open", "arguments": {"title": "Strict stdio"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cartable_update", "arguments": {"card_id": "0001", "repo": "acme/x"}}},
    ]
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "cartable_cli.mcp_server",
            "--root",
            str(tmp_path),
            "--allow-mutations",
            "--require-expect-revision",
        ],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
        check=True,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert replies[1]["result"]["isError"] is False
    assert _SHA256_RE.match(replies[1]["result"]["structuredContent"]["revision"])
    assert replies[2]["result"]["isError"] is True
    assert replies[2]["result"]["structuredContent"]["error"] == "expect_revision_required"


def test_threaded_concurrent_expect_revision_allows_exactly_one_winner(project: Path):
    path = open_card(project, title="Threaded race", outcome="Initial.")
    r1 = card_revision(path)
    workers = 8
    barrier = threading.Barrier(workers)
    winners: list[int] = []
    stale: list[int] = []
    errors: list[Exception] = []
    results_lock = threading.Lock()

    def attempt(idx: int) -> None:
        try:
            barrier.wait(timeout=10)
            mutate_card(
                path,
                lambda doc: doc.set_scalar("repo", f"acme/agent-{idx}"),
                action="update",
                expect_revision=r1,
            )
            with results_lock:
                winners.append(idx)
        except ReceiptRefused as exc:
            assert exc.reason == "revision_stale"
            with results_lock:
                stale.append(idx)
        except Exception as exc:  # pragma: no cover - unexpected failure
            with results_lock:
                errors.append(exc)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors
    assert len(winners) == 1
    assert len(stale) == workers - 1
    assert load_document(path).value("repo") == f"acme/agent-{winners[0]}"
    entries = sorted(p.name for p in (project / "cartable" / "cards").iterdir())
    assert entries == ["0001-threaded-race.md", "_template.md"]


def test_multiprocess_contention_and_concurrent_writes(project: Path):
    """Real OS-process contention: holder blocks waiter across different TMPDIRs,
    concurrent receipts lose nothing, and concurrent opens get unique sequential IDs."""
    path = open_card(project, title="Process race", outcome="Initial.")
    r1 = _show_revision(project, "0001")
    env = dict(os.environ, PYTHONPATH=str(_CLI_ROOT))

    # 1. Holder acquires card_lock and sleeps briefly while waiter runs with a different TMPDIR.
    ready_flag = project / "locked.flag"
    release_flag = project / "release.flag"
    tmp_a = project / "tmp_a"
    tmp_b = project / "tmp_b"
    tmp_a.mkdir()
    tmp_b.mkdir()
    holder_code = (
        "import time, sys\n"
        "from pathlib import Path\n"
        "from cartable_cli.receipts import mutate_card\n"
        "card, ready, release, r1 = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]\n"
        "def mut(doc):\n"
        "    ready.write_text('locked')\n"
        "    deadline = time.monotonic() + 10\n"
        "    while not release.exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n"
        "    doc.set_scalar('repo', 'acme/holder')\n"
        "mutate_card(card, mut, action='update', expect_revision=r1)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(path), str(ready_flag), str(release_flag), r1],
        env=dict(env, TMPDIR=str(tmp_a)),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    waiter: subprocess.Popen[str] | None = None
    try:
        deadline = time.monotonic() + 10
        while not ready_flag.exists() and time.monotonic() < deadline:
            assert holder.poll() is None, holder.communicate()[1]
            time.sleep(0.02)
        assert ready_flag.exists(), "holder did not acquire lock in time"

        waiter = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cartable_cli",
                "--root",
                str(project),
                "update",
                "0001",
                "--repo",
                "acme/waiter",
                "--expect-revision",
                r1,
            ],
            env=dict(env, TMPDIR=str(tmp_b)),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.15)
        assert waiter.poll() is None, "waiter bypassed card_lock!"

        release_flag.write_text("go", encoding="utf-8")
        _h_out, h_err = holder.communicate(timeout=15)
        _w_out, w_err = waiter.communicate(timeout=15)
        assert holder.returncode == 0, h_err
        assert waiter.returncode == REFUSED_EXIT, w_err
        assert "changed" in w_err.lower()
        assert load_document(path).value("repo") == "acme/holder"
    finally:
        release_flag.write_text("go", encoding="utf-8")
        for proc in (holder, waiter):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.communicate()

    # 2. Five processes concurrently append receipts -> zero lost receipts.
    receipt_procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cartable_cli",
                "--root",
                str(project),
                "receipt",
                "0001",
                "--role",
                "worker",
                "--who",
                f"Worker-{idx}",
                "--did",
                f"Concurrent receipt {idx}",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for idx in range(5)
    ]
    for p in receipt_procs:
        _out, err = p.communicate(timeout=20)
        assert p.returncode == 0, err
    receipts = iter_receipts(path.read_text(encoding="utf-8"))
    assert len(receipts) == 5
    assert {r.who for r in receipts} == {f"Worker-{idx}" for idx in range(5)}

    # 3. Four processes concurrently open new cards -> unique sequential IDs.
    open_procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cartable_cli",
                "--root",
                str(project),
                "open",
                "--title",
                f"Concurrent open {idx}",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for idx in range(4)
    ]
    for p in open_procs:
        _out, err = p.communicate(timeout=20)
        assert p.returncode == 0, err

    code, out, err = invoke(["--root", str(project), "check"])
    assert code == 0, out + err
    entries = sorted(p.name for p in (project / "cartable" / "cards").iterdir())
    assert len(entries) == 6
    assert not any(name.endswith(".tmp") or name.endswith(".lock") for name in entries)


@pytest.mark.skipif(os.name != "posix", reason="POSIX umask and permissions")
def test_write_text_respects_umask_and_preserves_existing_mode(project: Path):
    script = (
        "import os, sys\n"
        "from cartable_cli.cli import main\n"
        "os.umask(0o077)\n"
        "raise SystemExit(main(['--root', sys.argv[1], 'open', '--title', 'Private card']))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(project)],
        env=dict(os.environ, PYTHONPATH=str(_CLI_ROOT)),
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    created = Path(proc.stdout.strip())
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    os.chmod(created, 0o640)
    code, _out, err = invoke(["--root", str(project), "update", "0001", "--repo", "acme/priv"])
    assert code == 0, err
    assert stat.S_IMODE(created.stat().st_mode) == 0o640


def test_concurrent_init_is_atomic(tmp_path: Path):
    cartable = tmp_path / "cartable"
    barrier = threading.Barrier(6)
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=10)
        res = init_cartable(cartable)
        with lock:
            results.append(res)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(results) == 6
    assert sum(1 for t_st, _ in results if t_st == "created") == 1
    assert sum(1 for _, d_st in results if d_st == "created") == 1
    assert revision_of((cartable / "cards" / "_template.md").read_text(encoding="utf-8"))
