"""Idempotent receipts, revision preconditions, key lookup, and the closed export."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cartable_cli import cli as cli_module
from cartable_cli import mcp_server as mcp
from cartable_cli import receipts as receipts_module
from cartable_cli.cards import iter_receipts

from conftest import invoke, open_card

KEY = "lane-a:card-0001:worker:attempt-1"
CLI_ROOT = Path(__file__).resolve().parents[1]


def _receipt_argv(root: Path, *extra: str, card: str = "0001", role: str = "worker") -> list[str]:
    return [
        "--root",
        str(root),
        "receipt",
        card,
        "--role",
        role,
        "--who",
        "Harness A, model X",
        "--session",
        "session-a",
        "--base",
        "commit:1111111",
        "--result",
        "commit:2222222",
        "--did",
        "Added the limiter.",
        "--checks",
        "pytest -> 12 passed",
        "--state",
        "implemented=yes,verified=no",
        *extra,
    ]


def _mcp_args(**overrides: object) -> dict:
    args: dict = {
        "card_id": "0001",
        "role": "worker",
        "who": "Harness A,   model X",
        "session": "session-a",
        "base": "commit:1111111",
        "result": "commit:2222222",
        "did": "Added the limiter.",
        "checks": "pytest -> 12 passed",
        "state": {"verified": "no", "implemented": "yes"},
    }
    args.update(overrides)
    return args


def _cli_json(argv: list[str]) -> tuple[int, dict, str]:
    code, out, err = invoke([*argv, "--json"])
    return code, json.loads(out), err


def _rw(root: Path, **kwargs: object) -> mcp.ServerConfig:
    return mcp.ServerConfig(root=str(root), allow_mutations=True, **kwargs)


def _call(name: str, arguments: dict, config: mcp.ServerConfig) -> tuple[bool, dict]:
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
    return reply["result"]["isError"], reply["result"]["structuredContent"]


def _keyed_count(path: Path) -> int:
    return path.read_text(encoding="utf-8").count("- Idempotency: ")


def _receipt_count(path: Path) -> int:
    return len(iter_receipts(path.read_text(encoding="utf-8")))


def test_cli_identical_retry_replays_without_writing_even_on_a_new_day(project: Path, monkeypatch):
    card = open_card(project)
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-12-01")
    code, first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert first["outcome"] == "written"
    assert "### Receipt \u2014 worker \u2014 2026-12-01" in first["receipt"]
    before = card.read_bytes()

    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-12-02")
    code, second, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert second["outcome"] == "replayed"
    assert second["receipt"] == first["receipt"]
    assert second["revision"] == first["revision"]
    assert card.read_bytes() == before
    assert _receipt_count(card) == 1
    assert "2026-12-02" not in card.read_text(encoding="utf-8")


def test_cli_without_json_still_prints_only_the_path(project: Path):
    card = open_card(project)
    code, out, err = invoke(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert out.strip().endswith(card.name)
    code, out, err = invoke(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert out.strip().endswith(card.name)
    assert _receipt_count(card) == 1


def test_same_key_with_different_content_is_a_conflict_without_effect(project: Path):
    card = open_card(project)
    code, _first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    before = card.read_bytes()

    changed = _receipt_argv(project, "--idempotency-key", KEY)
    changed[changed.index("implemented=yes,verified=no")] = "implemented=yes,verified=yes"
    code, payload, err = _cli_json(changed)
    assert code == receipts_module.REFUSED_EXIT
    assert payload["error"] == "idempotency_conflict"
    assert "nothing was written" in err
    assert card.read_bytes() == before

    code, payload, _err = _cli_json(
        _receipt_argv(project, "--idempotency-key", KEY, role="verifier")
    )
    assert code == receipts_module.REFUSED_EXIT
    assert payload["error"] == "idempotency_conflict"

    is_err, payload = _call(
        "cartable_receipt", _mcp_args(idempotency_key=KEY, did="Something else."), _rw(project)
    )
    assert is_err
    assert payload["error"] == "idempotency_conflict"
    assert card.read_bytes() == before


def test_cross_surface_replay_cli_then_mcp(project: Path):
    card = open_card(project)
    code, first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    before = card.read_bytes()
    is_err, payload = _call("cartable_receipt", _mcp_args(idempotency_key=KEY), _rw(project))
    assert not is_err, payload
    assert payload["outcome"] == "replayed"
    assert payload["receipt"] == first["receipt"]
    assert payload["revision"] == first["revision"]
    assert card.read_bytes() == before


def test_cross_surface_replay_mcp_then_cli(project: Path):
    card = open_card(project)
    is_err, first = _call("cartable_receipt", _mcp_args(idempotency_key=KEY), _rw(project))
    assert not is_err, first
    assert first["outcome"] == "written"
    before = card.read_bytes()
    code, second, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert second["outcome"] == "replayed"
    assert second["receipt"] == first["receipt"]
    assert card.read_bytes() == before


def test_replay_wins_over_an_advanced_revision_but_new_writes_are_stale(project: Path):
    card = open_card(project)
    is_err, shown = _call("cartable_show", {"card_id": "0001"}, _rw(project))
    assert not is_err
    read_revision = shown["revision"]

    code, first, err = _cli_json(
        _receipt_argv(project, "--idempotency-key", KEY, "--expect-revision", read_revision)
    )
    assert code == 0, err
    assert first["outcome"] == "written"

    code, _out, err = invoke(
        ["--root", str(project), "receipt", "0001", "--role", "planner", "--who", "Planner P"]
    )
    assert code == 0, err
    advanced = card.read_bytes()

    code, replay, err = _cli_json(
        _receipt_argv(project, "--idempotency-key", KEY, "--expect-revision", read_revision)
    )
    assert code == 0, err
    assert replay["outcome"] == "replayed"
    assert card.read_bytes() == advanced

    code, stale, err = _cli_json(
        _receipt_argv(
            project, "--idempotency-key", "lane-a:card-0001:worker:attempt-2",
            "--expect-revision", read_revision,
        )
    )
    assert code == receipts_module.REFUSED_EXIT
    assert stale["error"] == "revision_stale"
    assert card.read_bytes() == advanced

    is_err, payload = _call(
        "cartable_receipt", _mcp_args(expect_revision=read_revision), _rw(project)
    )
    assert is_err
    assert payload["error"] == "revision_stale"
    assert card.read_bytes() == advanced


def test_show_revision_matches_across_surfaces_and_unlocks_a_write(project: Path):
    card = open_card(project)
    code, out, err = invoke(["--root", str(project), "show", "0001"])
    assert code == 0, err
    cli_revision = next(
        line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("revision: ")
    )
    is_err, shown = _call("cartable_show", {"card_id": "0001"}, mcp.ServerConfig(root=str(project)))
    assert not is_err
    assert shown["revision"] == cli_revision
    code, written, err = _cli_json(_receipt_argv(project, "--expect-revision", cli_revision))
    assert code == 0, err
    assert written["outcome"] == "written"
    assert written["revision"] != cli_revision
    assert "- Idempotency:" not in card.read_text(encoding="utf-8")


def test_lookup_is_read_only_and_reports_recorded_receipts(project: Path):
    card = open_card(project)
    ro = mcp.ServerConfig(root=str(project))
    listing_before = sorted(p.name for p in card.parent.iterdir())
    is_err, absent = _call(
        "cartable_receipt_lookup", {"card_id": "0001", "idempotency_key": KEY}, ro
    )
    assert not is_err, absent
    assert absent["status"] == "not_recorded"
    assert "receipt" not in absent

    code, first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    before = card.read_bytes()

    is_err, found = _call(
        "cartable_receipt_lookup", {"card_id": "0001", "idempotency_key": KEY}, ro
    )
    assert not is_err
    assert found["status"] == "recorded"
    assert found["role"] == "worker"
    assert found["receipt"] == first["receipt"]
    assert found["revision"] == first["revision"]

    code, cli_found, err = _cli_json(
        ["--root", str(project), "receipt-lookup", "0001", "--idempotency-key", KEY]
    )
    assert code == 0, err
    assert cli_found["status"] == "recorded"
    assert cli_found["receipt"] == found["receipt"]

    code, out, err = invoke(
        ["--root", str(project), "receipt-lookup", "0001", "--idempotency-key", "other-key"]
    )
    assert code == 0, err
    assert "status: not_recorded" in out
    assert card.read_bytes() == before
    assert sorted(p.name for p in card.parent.iterdir()) == listing_before


def _append(card: Path, extra: str) -> None:
    card.write_text(card.read_text(encoding="utf-8") + extra, encoding="utf-8")


@pytest.mark.parametrize(
    "damage",
    ["duplicate", "malformed", "misplaced", "two_lines", "second_section", "open_comment", "hidden"],
)
def test_ambiguous_records_are_uncertain_and_block_keyed_writes(project: Path, damage: str):
    card = open_card(project)
    code, first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    text = card.read_text(encoding="utf-8")
    marker = next(line for line in text.splitlines() if line.startswith("- Idempotency: "))
    if damage == "duplicate":
        _append(card, "\n" + first["receipt"] + "\n")
    elif damage == "malformed":
        _append(card, "\n### Receipt \u2014 worker \u2014 2026-12-03\n- Who: x\n- Idempotency: key=zz\n")
    elif damage == "misplaced":
        card.write_text(text.replace("## Context\n", "## Context\n\n" + marker + "\n", 1), encoding="utf-8")
    elif damage == "two_lines":
        card.write_text(text.replace(marker, marker + "\n" + marker, 1), encoding="utf-8")
    elif damage == "second_section":
        _append(card, "\n## Receipts\n\n" + first["receipt"] + "\n")
    elif damage == "hidden":
        card.write_text(text.replace(marker, "<!-- " + marker + " -->", 1), encoding="utf-8")
    else:
        _append(card, "\n<!-- unterminated\n")
    before = card.read_bytes()

    code, out, err = invoke(
        ["--root", str(project), "receipt-lookup", "0001", "--idempotency-key", KEY]
    )
    assert code == receipts_module.REFUSED_EXIT
    assert "status: uncertain" in out
    assert "status: recorded" not in out

    is_err, fresh = _call(
        "cartable_receipt_lookup", {"card_id": "0001", "idempotency_key": "fresh-key"},
        mcp.ServerConfig(root=str(project)),
    )
    assert not is_err, fresh
    assert fresh["status"] == "uncertain"

    code, payload, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == receipts_module.REFUSED_EXIT
    assert payload["error"] == "idempotency_uncertain"
    assert card.read_bytes() == before

    is_err, payload = _call("cartable_receipt", _mcp_args(idempotency_key="fresh-key"), _rw(project))
    assert is_err
    assert payload["error"] == "idempotency_uncertain"
    assert card.read_bytes() == before


@pytest.mark.parametrize(
    "edit",
    [
        ("- State: implemented=yes", "- State: implemented=failed"),
        ("- Did: Added the limiter.", "- Did: Added the limiter twice."),
        ("- Checks: pytest -> 12 passed", "- Checks: pytest -> 12 passed\n- Note: extra line"),
    ],
)
def test_edited_keyed_receipt_is_uncertain_and_never_replayed(project: Path, edit: tuple[str, str]):
    card = open_card(project)
    code, _first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    text = card.read_text(encoding="utf-8")
    old, new = edit
    assert text.count(old) == 1
    card.write_text(text.replace(old, new, 1), encoding="utf-8")
    before = card.read_bytes()

    code, out, _err = invoke(
        ["--root", str(project), "receipt-lookup", "0001", "--idempotency-key", KEY]
    )
    assert code == receipts_module.REFUSED_EXIT
    assert "status: uncertain" in out

    code, payload, _err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == receipts_module.REFUSED_EXIT
    assert payload["error"] == "idempotency_uncertain"
    is_err, payload = _call("cartable_receipt", _mcp_args(idempotency_key=KEY), _rw(project))
    assert is_err
    assert payload["error"] == "idempotency_uncertain"
    assert card.read_bytes() == before


def test_crlf_card_keeps_its_revision_and_still_replays(project: Path):
    card = open_card(project)
    code, first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    card.write_bytes(card.read_bytes().replace(b"\n", b"\r\n"))
    before = card.read_bytes()

    code, replay, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert replay["outcome"] == "replayed"
    assert replay["receipt"] == first["receipt"]
    assert replay["revision"] == first["revision"]
    assert card.read_bytes() == before

    code, written, err = _cli_json(
        _receipt_argv(project, "--expect-revision", first["revision"], "--idempotency-key", "other-key")
    )
    assert code == 0, err
    assert written["outcome"] == "written"


def test_unknown_write_outcome_is_not_success_and_retry_is_safe(project: Path, monkeypatch):
    card = open_card(project)
    before = card.read_bytes()

    def broken(_path, _text):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(receipts_module, "write_text", broken)
    code, payload, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == receipts_module.REFUSED_EXIT
    assert payload["error"] == "outcome_unknown"
    assert "not a success" in err
    is_err, payload = _call("cartable_receipt", _mcp_args(idempotency_key=KEY), _rw(project))
    assert is_err
    assert payload["error"] == "outcome_unknown"
    assert card.read_bytes() == before
    monkeypatch.undo()

    is_err, found = _call(
        "cartable_receipt_lookup", {"card_id": "0001", "idempotency_key": KEY},
        mcp.ServerConfig(root=str(project)),
    )
    assert not is_err
    assert found["status"] == "not_recorded"
    code, written, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    assert written["outcome"] == "written"
    assert _keyed_count(card) == 1


def test_concurrent_clients_with_one_key_write_one_receipt(project: Path):
    card = open_card(project)
    config = _rw(project)
    workers = 8
    barrier = threading.Barrier(workers)
    outcomes: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()

    def run() -> None:
        barrier.wait()
        try:
            result = mcp.run_tool("cartable_receipt", _mcp_args(idempotency_key=KEY), config)
        except mcp.ToolError as exc:
            with lock:
                errors.append(exc.code)
            return
        with lock:
            outcomes.append(result["outcome"])

    threads = [threading.Thread(target=run) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert errors == []
    assert sorted(outcomes) == ["replayed"] * (workers - 1) + ["written"]
    assert _receipt_count(card) == 1
    assert _keyed_count(card) == 1


def test_concurrent_clients_with_distinct_keys_lose_no_receipt(project: Path):
    card = open_card(project)
    config = _rw(project)
    workers = 8
    barrier = threading.Barrier(workers)
    failures: list[str] = []

    def run(index: int) -> None:
        barrier.wait()
        try:
            mcp.run_tool(
                "cartable_receipt",
                _mcp_args(idempotency_key=f"lane-{index}", did=f"Step {index}."),
                config,
            )
        except mcp.ToolError as exc:
            failures.append(exc.code)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert failures == []
    assert _receipt_count(card) == workers
    assert _keyed_count(card) == workers


def _spawn(root: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(CLI_ROOT)
    return subprocess.Popen(
        [sys.executable, "-m", "cartable_cli", *_receipt_argv(root, "--idempotency-key", KEY, "--json")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def test_separate_processes_replay_after_restart_and_under_concurrency(project: Path):
    card = open_card(project)
    procs = [_spawn(project) for _ in range(4)]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        results.append(json.loads(out)["outcome"])
    assert sorted(results) == ["replayed", "replayed", "replayed", "written"]
    assert _receipt_count(card) == 1

    later = _spawn(project)
    out, err = later.communicate(timeout=60)
    assert later.returncode == 0, err
    assert json.loads(out)["outcome"] == "replayed"
    assert _receipt_count(card) == 1


def test_mcp_rights_and_filtering_hold_for_keyed_requests(project: Path):
    card = open_card(project)
    before = card.read_bytes()
    is_err, payload = _call(
        "cartable_receipt", _mcp_args(idempotency_key=KEY), mcp.ServerConfig(root=str(project))
    )
    assert is_err and payload["error"] == "mutation_disabled"

    worker_only = _rw(project, allowed_roles=frozenset({"worker"}))
    is_err, payload = _call(
        "cartable_receipt", _mcp_args(idempotency_key=KEY, role="verifier"), worker_only
    )
    assert is_err and payload["error"] == "role_not_allowed"
    is_err, payload = _call(
        "cartable_receipt", _mcp_args(idempotency_key=KEY, role="human"), _rw(project)
    )
    assert is_err and payload["error"] == "forbidden_role"
    assert card.read_bytes() == before

    for bad in (7, "", " spaced key", "x" * 129, "line\nbreak"):
        is_err, payload = _call("cartable_receipt", _mcp_args(idempotency_key=bad), _rw(project))
        assert is_err and payload["error"] == "invalid_input", bad
    for bad in (7, "abc", "A" * 64):
        is_err, payload = _call("cartable_receipt", _mcp_args(expect_revision=bad), _rw(project))
        assert is_err and payload["error"] == "invalid_input", bad
    is_err, payload = _call("cartable_receipt_lookup", {"card_id": "0001"}, _rw(project))
    assert is_err and payload["error"] == "invalid_input"
    assert card.read_bytes() == before

    code, _out, err = invoke(_receipt_argv(project, "--idempotency-key", "bad key"))
    assert code == 1
    assert "idempotency key" in err
    code, _out, err = invoke(_receipt_argv(project, "--expect-revision", "nothex"))
    assert code == 1
    assert "expected revision" in err
    assert card.read_bytes() == before

    ro_tools = {tool["name"] for tool in mcp.list_tools(mcp.ServerConfig())}
    assert "cartable_receipt_lookup" in ro_tools
    assert "cartable_receipt_export" in ro_tools
    assert "cartable_receipt" not in ro_tools
    assert "cartable_grant" not in {tool["name"] for tool in mcp.list_tools()}


def test_keys_are_scoped_per_card_and_never_stored_raw(project: Path):
    first = open_card(project, title="First card")
    second = open_card(project, title="Second card")
    code, _a, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY, card="0001"))
    assert code == 0, err
    code, b, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY, card="0002"))
    assert code == 0, err
    assert b["outcome"] == "written"
    for card in (first, second):
        text = card.read_text(encoding="utf-8")
        assert KEY not in text
        assert _keyed_count(card) == 1


def test_receipts_without_options_keep_the_old_behaviour(project: Path):
    card = open_card(project)
    code, out, err = invoke(_receipt_argv(project))
    assert code == 0, err
    assert out.strip().endswith(card.name)
    code, out, err = invoke(_receipt_argv(project))
    assert code == 0, err
    assert _receipt_count(card) == 2
    assert "- Idempotency:" not in card.read_text(encoding="utf-8")

    is_err, payload = _call("cartable_receipt", _mcp_args(), _rw(project))
    assert not is_err
    assert {"card_id", "role", "path", "receipt"} <= set(payload)
    assert payload["outcome"] == "written"
    assert _receipt_count(card) == 3
    code, out, err = invoke(["--root", str(project), "check", "0001"])
    assert code == 0, out + err


def test_keyed_receipts_pass_check_and_evidence(project: Path):
    open_card(project)
    code, _first, err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == 0, err
    code, out, err = invoke(["--root", str(project), "check", "0001"])
    assert code == 0, out + err
    code, out, err = invoke(["--root", str(project), "explain", "0001", "--json"])
    assert code == 0, err
    assert "Idempotency" not in out
    assert KEY not in out


def test_pinned_replay_survives_a_contract_change(project: Path):
    card = open_card(project)
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--scope", "In:\n- limiter", "--acceptance", "- [ ] works"]
    )
    assert code == 0, err
    code, first, err = _cli_json(_receipt_argv(project, "--pin-contract", "--idempotency-key", KEY))
    assert code == 0, err
    code, _out, err = invoke(["--root", str(project), "update", "0001", "--acceptance", "- [ ] works well"])
    assert code == 0, err
    before = card.read_bytes()
    code, replay, err = _cli_json(_receipt_argv(project, "--pin-contract", "--idempotency-key", KEY))
    assert code == 0, err
    assert replay["outcome"] == "replayed"
    assert replay["receipt"] == first["receipt"]
    assert card.read_bytes() == before
    code, conflict, _err = _cli_json(_receipt_argv(project, "--idempotency-key", KEY))
    assert code == receipts_module.REFUSED_EXIT
    assert conflict["error"] == "idempotency_conflict"


SECRETS = (
    "Secret Title Zeta",
    "who-secret-omega",
    "session-secret-psi",
    "commit:abcdef1234567",
    "artifact:private-build-9",
    "did-secret-sigma",
    "check-secret-tau",
    "limit-secret-rho",
    "key-secret-phi",
    "leakvalue",
    "leakkey",
    "2026-12-04",
)


def _walk(value: object, keys: set[str], leaves: set[object]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(key)
            _walk(child, keys, leaves)
    elif isinstance(value, list):
        for child in value:
            _walk(child, keys, leaves)
    else:
        leaves.add(value)


def test_export_contains_only_closed_values(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-12-04")
    card = open_card(project, title="Secret Title Zeta")
    code, _out, err = invoke(
        [
            "--root", str(project), "receipt", "0001", "--role", "worker",
            "--who", "who-secret-omega", "--session", "session-secret-psi",
            "--base", "commit:abcdef1234567", "--result", "artifact:private-build-9",
            "--did", "did-secret-sigma", "--checks", "check-secret-tau",
            "--limits", "limit-secret-rho", "--state", "implemented=yes,verified=no",
            "--idempotency-key", "key-secret-phi",
        ]
    )
    assert code == 0, err
    _append(
        card,
        "\n### Receipt \u2014 verifier \u2014 2026-12-04\n"
        "- Who: who-secret-omega\n"
        "- State: verified=leakvalue leakkey=yes implemented=yes\n",
    )
    garbage = card.parent / "0002-garbage.md"
    garbage.write_bytes(b"\xff\xfe not utf-8 Secret Title Zeta")

    code, out, err = invoke(["--root", str(project), "receipt-export"])
    assert code == 0, err
    for secret in SECRETS:
        assert secret not in out, secret
    for fragment in ("0001", "0002", ".md", "garbage", "secret"):
        assert fragment not in out
    report = json.loads(out)
    keys: set[str] = set()
    leaves: set[object] = set()
    _walk(report, keys, leaves)
    allowed_keys = {
        "schema", "card_count", "receipt_count", "cards", "readable", "receipts",
        "role", "state", "state_ok", "implemented", "verified", "published", "deployed", "merged",
    }
    assert keys <= allowed_keys
    allowed_leaves = {
        receipts_module.EXPORT_SCHEMA, True, False,
        "planner", "worker", "verifier", "orchestrator", "human",
        "yes", "no", "failed", "unknown", "n/a",
    }
    assert {leaf for leaf in leaves if not isinstance(leaf, int) or isinstance(leaf, bool)} <= allowed_leaves
    assert report["card_count"] == 2
    assert report["receipt_count"] == 2
    readable = [entry for entry in report["cards"] if entry["readable"]]
    assert readable[0]["receipts"][1] == {
        "role": "verifier",
        "state": {"implemented": "yes"},
        "state_ok": False,
    }

    is_err, payload = _call("cartable_receipt_export", {}, mcp.ServerConfig(root=str(project)))
    assert not is_err
    assert payload == report
    code, out, err = invoke(["--root", str(project), "receipt-export", "0001"])
    assert code == 0, err
    single = json.loads(out)
    assert single["card_count"] == 1
    is_err, payload = _call(
        "cartable_receipt_export", {"card_id": "0001"}, mcp.ServerConfig(root=str(project))
    )
    assert not is_err
    assert payload == single


# ─── Card creation, commented headings, seal, unreadable export ──────────────


def test_concurrent_opens_from_cli_and_mcp_never_share_an_id(project: Path, monkeypatch):
    saving = threading.Event()
    original = cli_module.save_document

    def slow_save(doc, path):
        saving.set()
        threading.Event().wait(0.4)
        original(doc, path)

    monkeypatch.setattr(cli_module, "save_document", slow_save)
    outcome: list[tuple[int, str, str]] = []
    thread = threading.Thread(
        target=lambda: outcome.append(invoke(["--root", str(project), "open", "--title", "Same"]))
    )
    thread.start()
    assert saving.wait(5)
    is_error, opened = _call("cartable_open", {"title": "Same"}, _rw(project))
    assert is_error is False, opened
    is_error, written = _call(
        "cartable_receipt", _mcp_args(card_id=opened["id"], idempotency_key=KEY), _rw(project)
    )
    thread.join(5)
    assert outcome[0][0] == 0 and is_error is False, written
    assert opened["id"] == "0002"
    names = sorted(p.name for p in (project / "cartable" / "cards").glob("0*.md"))
    assert names == ["0001-same.md", "0002-same.md"]
    assert _receipt_count(project / "cartable" / "cards" / "0002-same.md") == 1


def test_commented_headings_never_receive_a_write(project: Path):
    card = open_card(project)
    text = card.read_text(encoding="utf-8")
    hidden = "<!--\n## Receipts\nold notes\n## Outcome\n-->\n\n"
    card.write_text(text.replace("## Outcome", hidden + "## Outcome", 1), encoding="utf-8")

    argv = _receipt_argv(project, "--idempotency-key", KEY)
    code, first, err = _cli_json(argv)
    assert code == 0 and first["outcome"] == "written", err
    assert _receipt_count(card) == 1
    assert _cli_json(argv)[1]["outcome"] == "replayed"

    is_error, payload = _call(
        "cartable_update", {"card_id": "0001", "outcome": "Visible outcome"}, _rw(project)
    )
    assert is_error is False, payload
    after = card.read_text(encoding="utf-8")
    assert hidden in after
    assert "Visible outcome" in after.split("-->", 1)[1]


def test_heading_that_opens_a_long_comment_is_refused_and_loses_nothing(project: Path):
    card = open_card(project)
    text = card.read_text(encoding="utf-8")
    text = text.replace("## Scope\n", "## Scope <!--\neditor note\n-->\n", 1)
    card.write_text(text, encoding="utf-8")
    before = card.read_bytes()
    for scope in ("First", "Second"):
        code, _out, err = invoke(["--root", str(project), "update", "0001", "--scope", scope])
        assert code == 1 and "cut an HTML comment in two" in err
    assert card.read_bytes() == before
    # A comment closed on the heading line is fine.
    card.write_text(text.replace("<!--\neditor note\n-->", "<!-- note -->", 1), encoding="utf-8")
    assert invoke(["--root", str(project), "update", "0001", "--scope", "First"])[0] == 0


def test_a_literal_comment_marker_never_costs_a_section(project: Path):
    card = open_card(project)
    text = card.read_text(encoding="utf-8")
    start, end = text.index("## Context"), text.index("## Rollback")
    context = "## Context\n\nThe template uses `<!--` markers.\n\n"
    rollback = text[end:].replace("## Rollback\n", "## Rollback\n\nRestore the backup.\n", 1)
    text = text[:start] + context + rollback
    card.write_text(text, encoding="utf-8")
    argv = ["--root", str(project), "update", "0001", "--context", "Read docs."]
    code, _out, err = invoke(argv)
    assert code == 1 and "edit the card by hand" in err
    assert card.read_text(encoding="utf-8") == text
    code, _out, err = invoke([*argv[:4], "--rollback", "Other."])
    assert code == 1 and "inside an HTML comment" in err


@pytest.mark.parametrize(
    "scope",
    [
        "## Scope <!--\neditor note\n-->\nUpdate docs\n",
        "<!--\n## Scope\nold\n## End\n-->\n## Scope\nUpdate docs\n",
        "## Scope\nBoth\n<!--\n## Old\n-->\nUpdate docs\n",
        "A literal `<!--` marker.\n## Scope\nUpdate docs\n",
    ],
)
def test_a_comment_never_hides_a_contract_change(project: Path, scope: str):
    """The grants guard and the pin see a Scope edit wherever a comment sits."""
    from cartable_cli.cards import try_contract_digest
    from cartable_cli.frontmatter import Document
    from cartable_cli.grants_guard import _introduced_changes, extract_grant_state

    text = open_card(project).read_text(encoding="utf-8").replace("implement: false", "implement: true")
    start, end = text.index("## Scope"), text.index("## Acceptance")
    before = text[:start] + scope + "\n" + text[end:]
    after = before.replace("Update docs", "Replace docs")
    changes = _introduced_changes(extract_grant_state(after), [extract_grant_state(before)])
    assert "modified Scope while grant is active" in changes
    pins = [try_contract_digest(Document.parse(body)) for body in (before, after)]
    assert pins[0] is not None and pins[0] != pins[1]


def test_two_readings_never_look_like_one(project: Path):
    from cartable_cli.cards import contract_digest
    from cartable_cli.frontmatter import Document

    text = open_card(project).read_text(encoding="utf-8")
    start, end = text.index("## Scope"), text.index("## Acceptance")
    split = "## Scope <!--\nnote --> one\n## Scope\ntwo\n## Old\nx\n<!-- y -->\n## Scope\n"
    pins = {
        contract_digest(Document.parse(text[:start] + scope + text[end:]))
        for scope in (split, split.replace("## Scope\ntwo", "two"))
    }
    assert len(pins) == 2


@pytest.mark.parametrize(
    "before, after",
    [
        (
            "<!--\n## Scope\nAdd tests\n## Notes\n-->\n## Scope\nEdit docs\n## Notes\n",
            "## Scope <!-- restored -->\nAdd tests\n## Notes\n"
            "<!--\n## Scope\nEdit docs\n## Notes\n-->\n",
        ),
        ("## Scope <!--\nnote --> one\n", "## Scope <!-- n -->\nnote --> one\n"),
    ],
)
def test_swapping_what_a_comment_hides_is_a_change(project: Path, before: str, after: str):
    from cartable_cli.cards import contract_digest
    from cartable_cli.frontmatter import Document
    from cartable_cli.grants_guard import _introduced_changes, extract_grant_state

    text = open_card(project).read_text(encoding="utf-8").replace("implement: false", "implement: true")
    start, end = text.index("## Scope"), text.index("## Acceptance")
    old, new = (text[:start] + scope + "\n" + text[end:] for scope in (before, after))
    changes = _introduced_changes(extract_grant_state(new), [extract_grant_state(old)])
    assert "modified Scope while grant is active" in changes
    assert contract_digest(Document.parse(old)) != contract_digest(Document.parse(new))


def test_a_commented_rollback_does_not_allow_a_deploy_grant(project: Path):
    card = open_card(project)
    text = card.read_text(encoding="utf-8")
    start, end = text.index("## Rollback"), text.index("## Decisions")
    text = text[:start] + "## Rollback <!--\nwrite this later\n-->\n\n" + text[end:]
    card.write_text(text, encoding="utf-8")
    code, _out, err = invoke(["--root", str(project), "grant", "0001", "deploy=true"])
    assert code != 0 and "Rollback" in err
    assert card.read_text(encoding="utf-8") == text


def test_a_commented_heading_after_the_section_changes_no_pin(project: Path):
    from cartable_cli.cards import contract_digest
    from cartable_cli.frontmatter import Document

    text = open_card(project).read_text(encoding="utf-8")
    pin = contract_digest(Document.parse(text))
    assert contract_digest(Document.parse(text + "\n<!--\n## Scope\nold\n-->\n")) == pin


@pytest.mark.parametrize("ending", ["\n", ""])
def test_the_shown_body_hashes_to_its_revision(project: Path, ending: str):
    card = open_card(project)
    card.write_text(card.read_text(encoding="utf-8").rstrip("\n") + ending, encoding="utf-8")
    is_error, shown = _call("cartable_show", {"card_id": "0001", "include_body": True}, _rw(project))
    assert is_error is False
    assert hashlib.sha256(shown["body"].encode("utf-8")).hexdigest() == shown["revision"]


def test_export_refuses_an_ambiguous_id(project: Path):
    open_card(project, title="First")
    second = open_card(project, title="Second")
    text = second.read_text(encoding="utf-8")
    second.write_text(text.replace("0002", "0001", 1), encoding="utf-8")
    code, out, err = invoke(["--root", str(project), "receipt-export", "0001"])
    assert code == 1 and out == "" and "ambiguous" in err
    (second.parent / "0001-damaged.md").write_bytes(b"\xff\xfe")
    code, out, err = invoke(["--root", str(project), "receipt-export", "0001"])
    assert code == 1 and out == "" and "ambiguous" in err


@pytest.mark.parametrize("damage", ["dash", "label", "moved"])
def test_a_damaged_key_line_is_never_a_free_key(project: Path, damage: str):
    card = open_card(project)
    argv = _receipt_argv(project, "--idempotency-key", KEY)
    assert _cli_json(argv)[0] == 0
    text = card.read_text(encoding="utf-8")
    line = next(row for row in text.split("\n") if row.startswith("- Idempotency:"))
    if damage == "dash":
        text = text.replace(line, line[2:])
    elif damage == "label":
        text = text.replace(line, line.replace("Idempotency", "Idempotancy"))
    else:
        text = text.replace(line + "\n", "").replace("## Context\n", "## Context\n" + line[2:] + "\n")
    card.write_text(text, encoding="utf-8")
    code, refused, _err = _cli_json(argv)
    assert code == 3 and refused["error"] == "idempotency_uncertain"
    assert _receipt_count(card) == 1


@pytest.mark.parametrize("field", ["contract", "date", "key", "request", "receipt"])
def test_one_changed_character_in_a_keyed_receipt_is_uncertain(project: Path, field: str):
    card = open_card(project)
    argv = _receipt_argv(project, "--idempotency-key", KEY, "--pin-contract")
    assert _cli_json(argv)[0] == 0
    pattern = {
        "contract": r"(- Contract: )([0-9a-f])",
        "date": r"(### Receipt — worker — 2)([0-9])",
        "key": r"( key=)([0-9a-f])",
        "request": r"( request=)([0-9a-f])",
        "receipt": r"( receipt=)([0-9a-f])",
    }[field]
    text = card.read_text(encoding="utf-8")
    start = text.rindex("### Receipt — worker — 2")
    head, block = text[:start], text[start:]
    block, count = re.subn(
        pattern, lambda m: m.group(1) + ("1" if m.group(2) != "1" else "2"), block, count=1
    )
    assert count == 1
    card.write_text(head + block, encoding="utf-8")
    before = card.read_bytes()
    code, payload, _err = _cli_json(argv)
    if field == "key":
        # Another key digest is another key: the retry is a new receipt.
        assert code == 0 and payload["outcome"] == "written"
    else:
        assert code == 3 and payload["error"] == "idempotency_uncertain"
        assert card.read_bytes() == before


def test_explicit_unknown_optional_state_replays(project: Path):
    open_card(project)
    state = {"verified": "no", "implemented": "yes"}
    _call("cartable_receipt", _mcp_args(state=state, idempotency_key=KEY), _rw(project))
    is_error, again = _call(
        "cartable_receipt",
        _mcp_args(state={**state, "merged": "unknown"}, idempotency_key=KEY),
        _rw(project),
    )
    assert is_error is False and again["outcome"] == "replayed"


def test_single_export_of_an_unreadable_card_matches_the_bulk_export(project: Path):
    card = open_card(project, title="Private name")
    card.write_bytes(card.read_bytes() + b"\xff\xfe")
    root = ["--root", str(project), "receipt-export"]
    code, out, err = invoke([*root, "0001"])
    assert code == 0 and err == ""
    assert json.loads(out) == json.loads(invoke(root)[1])
    assert json.loads(out)["cards"] == [{"readable": False, "receipts": []}]
    code, _out, _err = invoke([*root, "0099"])
    assert code == 1
