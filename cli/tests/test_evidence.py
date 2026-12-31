"""Evidence decision: chronology, pins, delivery, and read-only guidance."""

from __future__ import annotations

import json
from pathlib import Path

from cartable_cli.cards import contract_digest, load_document
from cartable_cli.frontmatter import Document
from cartable_cli import mcp_server as mcp

from conftest import REPO, invoke, open_card

_STATE_OK = "implemented=yes,verified=no,published=n/a,deployed=n/a"
_STATE_YES = "implemented=yes,verified=yes,published=n/a,deployed=n/a"
_STATE_FAIL = "implemented=yes,verified=failed,published=n/a,deployed=n/a"
_STATE_UNKNOWN = "implemented=yes,verified=unknown,published=n/a,deployed=n/a"
_KEYS = ["id", "status", "reason", "owner_role", "next", "limitations", "evidence"]


def _prepare(project: Path, monkeypatch, *, day: str = "2026-12-01") -> Path:
    monkeypatch.setattr("cartable_cli.cli.today", lambda: day)
    path = open_card(project, outcome="The sixth attempt returns 429.")
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--scope",
            "In:\n- login\n\nOut:\n- other routes",
            "--acceptance",
            "- [x] Sixth attempt returns 429.",
            "--memory",
            "not needed: example",
        ]
    )
    assert code == 0, err
    return path


def _receipt(project: Path, *extra: str) -> None:
    code, _out, err = invoke(["--root", str(project), "receipt", "0001", *extra])
    assert code == 0, err


def _worker(project: Path, result: str, *, base: str = "commit:1111111") -> None:
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--base",
        base,
        "--result",
        result,
        "--state",
        _STATE_OK,
    )


def _verifier(project: Path, base: str, state: str = _STATE_YES, *, pin: bool = False) -> None:
    extra = ["--role", "verifier", "--who", "Harness C", "--base", base, "--state", state]
    if pin:
        extra.append("--pin-contract")
    _receipt(project, *extra)


def _guidance(project: Path, *extra: str) -> dict:
    code, out, err = invoke(["--root", str(project), "explain", "0001", "--json", *extra])
    assert code == 0, err
    payload = json.loads(out)
    code_next, out_next, err_next = invoke(
        ["--root", str(project), "next", "0001", "--json", *extra]
    )
    assert code_next == 0, err_next
    assert json.loads(out_next) == payload
    assert list(payload.keys()) == _KEYS
    return payload


def _mark(project: Path, state: str) -> None:
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", state, "--as", "orchestrator"]
    )
    assert code == 0, err


def test_repository_card_stays_valid_and_guidance_hides_prose():
    before = (REPO / "cartable" / "cards" / "0001-rate-limit-login.md").read_bytes()
    code, out, err = invoke(["--root", str(REPO), "check", "0001"])
    assert code == 0, out + err
    assert out == ""
    payload = _guidance(REPO)
    assert payload["status"] == "done"
    assert payload["reason"] == "done"
    assert payload["owner_role"] == "orchestrator"
    assert payload["next"] == "No action."
    assert payload["limitations"] == [
        "contract_unbound",
        "delivery_unbound",
        "legacy_chronology",
    ]
    assert "candidate_unbound" not in payload["limitations"]
    assert payload["evidence"][0]["candidate"] == "8c41d07"
    assert payload["evidence"][1]["candidate"] == "8c41d07"
    assert payload["evidence"][1]["verified"] == "yes"
    assert len(payload["evidence"]) == 2
    blob = json.dumps(payload)
    for hidden in ("Harness", "POST /login", "Who:", "Outcome", "Scope", "Acceptance"):
        assert hidden not in blob
    assert (REPO / "cartable" / "cards" / "0001-rate-limit-login.md").read_bytes() == before


def test_retry_budget_counts_refusals_until_a_human_receipt(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    root = ["--root", str(project)]
    code, _, err = invoke([*root, "update", "0001", "--budget", "PRIVATE_BUDGET two retries"])
    assert code == 0, err
    for candidate in ("commit:abc1234", "commit:def5678"):
        _worker(project, candidate)
        _verifier(project, candidate, _STATE_UNKNOWN)
        _verifier(project, candidate, _STATE_FAIL)
    before = path.read_bytes()
    payload = _guidance(project)
    note = "Verifier refusals since last human receipt: 2"
    assert payload["reason"] == "qa_rejected"
    assert note in payload["next"] and "budget" in payload["next"]
    line = load_document(path).scalar("budget").line + 1
    for flags in ([], ["--strict-session"]):
        code, out, err = invoke([*root, "check", "0001", *flags])
        assert code == 0 and not out
        assert err.startswith("warning: ") and f":{line}: {note}" in err
        assert "PRIVATE_BUDGET" not in err + json.dumps(payload)
    assert path.read_bytes() == before

    _receipt(project, "--role", "human", "--who", "human", "--did", "Reviewed the work")
    assert invoke([*root, "check", "0001"]) == (0, "", "")
    assert "refusals" not in _guidance(project)["next"]
    _verifier(project, "commit:def5678", _STATE_FAIL)
    assert "Verifier refusals since last human receipt: 1" in _guidance(project)["next"]
    _verifier(project, "commit:def5678")
    assert invoke([*root, "check", "0001"]) == (0, "", "")
    assert _guidance(project)["reason"] == "eligible"


def test_retry_budget_mcp_warning_is_advisory_and_only_counts_verifiers(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "review")
    code, _, err = invoke(["--root", str(project), "update", "0001", "--budget", "PRIVATE_BUDGET"])
    assert code == 0, err
    _receipt(project, "--role", "worker", "--who", "Harness B", "--state", _STATE_FAIL)
    _verifier(project, "commit:def5678", _STATE_FAIL)
    before = path.read_bytes()
    cfg = mcp.ServerConfig(root=str(project), allow_mutations=False)

    def call(name: str) -> dict:
        reply = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": {"card_id": "0001"}}},
            cfg,
        )
        assert not reply["result"]["isError"]
        return reply["result"]["structuredContent"]

    check = call("cartable_check")
    assert check["ok"] and check["finding_count"] == 0
    warning = check["warnings"][0]["message"]
    assert "Verifier refusals since last human receipt: 1" in warning
    assert "PRIVATE_BUDGET" not in warning
    assert warning in call("cartable_next")["next"]
    assert path.read_bytes() == before


def test_refusal_new_worker_and_later_fail_stay_blocked(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234", _STATE_FAIL)
    refused = _guidance(project)
    assert refused["reason"] == "qa_rejected"
    assert refused["owner_role"] == "worker"
    assert "budget" not in refused["next"]
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "verified=failed" in err
    assert "status: in_progress" in path.read_text(encoding="utf-8")

    _verifier(project, "commit:abc1234", _STATE_YES)
    _worker(project, "commit:def5678")
    blocked = _guidance(project)
    assert blocked["reason"] == "qa_missing"
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "no verifier receipt with verified=yes after the last worker receipt" in err

    _verifier(project, "commit:def5678", _STATE_YES)
    _verifier(project, "commit:def5678", _STATE_FAIL)
    revoked = _guidance(project)
    assert revoked["reason"] == "qa_rejected"
    assert revoked["reason"] != "done"
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "verified=failed" in err


def test_unequal_explicit_candidates_block_in_legacy_and_strict(project: Path, monkeypatch):
    _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:bbbbbbb")
    _verifier(project, "commit:aaaaaaa")
    assert _guidance(project)["reason"] == "evidence_stale"
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "does not match" in err

    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--evidence", "strict"]
    )
    assert code == 0, err
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "commit:ccccccc",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "commit:ddddddd", pin=True)
    stale = _guidance(project)
    assert stale["reason"] == "evidence_stale"
    assert stale["evidence"][0]["candidate"] == "ccccccc"
    assert stale["evidence"][1]["candidate"] == "ddddddd"


def test_pin_detects_acceptance_edits_and_strict_requires_bindings(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--evidence", "legacy"]
    )
    assert code != 0
    assert "strict" in err
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--evidence", "strict"]
    )
    assert code == 0, err
    assert "evidence: strict" in path.read_text(encoding="utf-8") or 'evidence: "strict"' in path.read_text(
        encoding="utf-8"
    )

    _mark(project, "in_progress")
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "prose only",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "also prose", pin=True)
    missing = _guidance(project)
    assert missing["reason"] == "candidate_missing"
    assert missing["owner_role"] == "worker"

    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "commit:abc1234",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "commit:abc1234")
    unbound = _guidance(project)
    assert unbound["reason"] == "contract_missing"
    assert unbound["owner_role"] == "worker"

    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "commit:abc1234", pin=True)
    pinned = _guidance(project)
    assert pinned["reason"] == "eligible"
    assert pinned["limitations"] == []
    assert pinned["next"] == "Orchestrator: cartable status 0001 done --as orchestrator"
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code == 0, err

    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--acceptance",
            "- [x] Sixth attempt returns 429 with Retry-After.",
        ]
    )
    assert code == 0, err
    stale = _guidance(project)
    assert stale["reason"] == "evidence_stale"
    assert stale["status"] == "done"
    assert "pin" in stale["next"]
    code, out, _err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert "contract pin does not match" in out


def test_required_deploy_is_not_inferred_and_a_grant_does_not_count(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--outcome",
            "Deploy is required and the commit is commit:abc1234.",
            "--rollback",
            "Revert the login change.",
            "--delivery",
            "merge=n/a,deploy=required,publish=n/a",
        ]
    )
    assert code == 0, err
    text = path.read_text(encoding="utf-8")
    assert "deploy: required" in text
    assert 'publish: "n/a"' in text or "publish: n/a" in text
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--did",
        "Proposal: set memory written: ../memory/decisions.md and deployed=yes.",
        "--result",
        "commit:abc1234",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "commit:abc1234")
    code, _out, err = invoke(["--root", str(project), "grant", "0001", "deploy=true"])
    assert code == 0, err
    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--result",
        "commit:eeeeeee",
        "--did",
        "Deployed somewhere else.",
        "--state",
        "implemented=yes,verified=yes,published=n/a,deployed=yes",
    )
    pending = _guidance(project)
    assert pending["reason"] == "delivery_pending"
    assert pending["owner_role"] == "orchestrator"
    assert "deploy" in pending["next"]
    assert "QA" in pending["next"]
    assert 'memory: "not needed: example"' in path.read_text(encoding="utf-8")
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "deploy=required" in err

    before = path.read_bytes()
    shown = _guidance(project)
    assert shown["reason"] == "delivery_pending"
    assert path.read_bytes() == before

    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--result",
        "commit:abc1234",
        "--state",
        "implemented=yes,verified=yes,published=n/a,deployed=yes,merged=yes",
    )
    assert "merged=yes" in path.read_text(encoding="utf-8")
    ready = _guidance(project)
    assert ready["reason"] == "eligible"
    assert ready["next"] == "Orchestrator: cartable status 0001 done --as orchestrator"
    evidence_roles = [item["role"] for item in ready["evidence"]]
    assert evidence_roles == ["worker", "verifier", "orchestrator"]
    assert ready["evidence"][2]["candidate"] == "abc1234"
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code == 0, err
    assert _guidance(project)["reason"] == "done"


def test_legacy_one_sided_candidate_and_unknown_are_not_a_pass(project: Path, monkeypatch):
    _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "abc1234")
    assert _guidance(project)["reason"] == "eligible"
    assert "candidate_unbound" in _guidance(project)["limitations"]

    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234", _STATE_UNKNOWN)
    unknown = _guidance(project)
    assert unknown["reason"] == "qa_missing"
    assert "unknown" in unknown["next"].lower()
    assert "not a failure" in unknown["next"]
    _verifier(project, "commit:abc1234", _STATE_FAIL)
    assert _guidance(project)["reason"] == "qa_rejected"


def test_prose_commit_and_bad_evidence_value_do_not_silently_pass(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "review")
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "branch ready",
        "--did",
        "Landed commit:abc1234 in the notes.",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "see the diff")
    prose = _guidance(project)
    assert prose["reason"] == "eligible"
    assert prose["evidence"][0]["candidate"] is None
    assert "candidate_unbound" in prose["limitations"]

    doc = load_document(path)
    doc.insert_top_level("evidence", "legacy", after="status")
    path.write_text(doc.text(), encoding="utf-8")
    code, out, _err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert "evidence must be absent or strict" in out


def test_contract_digest_ignores_trailing_space_and_comments():
    left = Document.parse(
        "---\nstatus: draft\npermissions:\n  implement: false\n---\n"
        "## Scope\n\nlogin   \n\n## Acceptance\n\n- [x] ok <!-- hidden -->\n"
    )
    right = Document.parse(
        "---\nstatus: draft\npermissions:\n  implement: false\n---\n"
        "## Scope\n\nlogin\n\n## Acceptance\n\n- [x] ok <!-- other -->\n"
    )
    changed = Document.parse(
        "---\nstatus: draft\npermissions:\n  implement: false\n---\n"
        "## Scope\n\nlogin\n\n## Acceptance\n\n- [x] no\n"
    )
    assert contract_digest(left) == contract_digest(right)
    assert contract_digest(left) != contract_digest(changed)
    assert len(contract_digest(left)) == 64


def test_draft_wins_and_merged_is_optional(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234", _STATE_FAIL)
    assert _guidance(project)["reason"] == "draft"
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--state",
        _STATE_OK,
    )
    text = path.read_text(encoding="utf-8")
    assert "merged=" not in text.split("### Receipt")[-1]
    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--state",
        "implemented=yes,verified=yes,published=n/a,deployed=n/a,merged=yes",
    )
    assert "merged=yes" in path.read_text(encoding="utf-8")
    assert "implemented=yes verified=yes published=n/a deployed=n/a merged=yes" in path.read_text(
        encoding="utf-8"
    )


def test_last_verifier_verdict_wins_the_worker_window(project: Path, monkeypatch):
    _prepare(project, monkeypatch)
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234", _STATE_YES)
    _verifier(project, "commit:abc1234", _STATE_FAIL)
    code, out, err = invoke(
        ["--root", str(project), "stats", "--json", "--by-worker"]
    )
    assert code == 0, err
    data = json.loads(out)
    score = data["by_worker"]["Harness B"]
    assert score["verified_pass"] == 0
    assert score["verified_fail"] == 1
    assert score["first_pass_accepted"] == 0
    assert data["evidence_accepted"] == 0


def test_mcp_guidance_matches_and_does_not_write(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    doc = load_document(path)
    doc.set_scalar("owner", "PRIVATE_OWNER_TOKEN")
    path.write_text(doc.text(), encoding="utf-8")
    before = path.read_bytes()
    cfg = mcp.ServerConfig(root=str(project), allow_mutations=False)
    reply = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "cartable_explain", "arguments": {"card_id": "0001"}},
        },
        cfg,
    )
    assert reply is not None
    payload = reply["result"]["structuredContent"]
    assert payload["reason"] == "eligible"
    assert list(payload.keys()) == _KEYS
    blob = json.dumps(payload)
    assert "PRIVATE_OWNER_TOKEN" not in blob
    assert "login" not in blob
    assert str(path) not in blob
    same = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "cartable_next", "arguments": {"card_id": "0001"}},
        },
        cfg,
    )
    assert same is not None
    assert same["result"]["structuredContent"] == payload
    assert path.read_bytes() == before


def test_strict_keeps_result_and_base_on_different_sides(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    code, _out, err = invoke(["--root", str(project), "update", "0001", "--evidence", "strict"])
    assert code == 0, err
    _mark(project, "in_progress")
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--base",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _receipt(
        project,
        "--role",
        "verifier",
        "--who",
        "Harness C",
        "--base",
        "commit:abc1234",
        "--result",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_YES,
    )
    missing = _guidance(project)
    assert missing["reason"] == "candidate_missing"
    assert missing["owner_role"] == "worker"
    assert missing["evidence"][0]["candidate"] is None
    assert missing["evidence"][1]["candidate"] == "abc1234"

    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--result",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _receipt(
        project,
        "--role",
        "verifier",
        "--who",
        "Harness C",
        "--base",
        "commit:ddddddd",
        "--result",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_YES,
    )
    stale = _guidance(project)
    assert stale["reason"] == "evidence_stale"
    assert stale["evidence"][0]["candidate"] == "abc1234"
    assert stale["evidence"][1]["candidate"] == "ddddddd"
    assert "does not match" in stale["next"]
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--delivery", "deploy=required"]
    )
    assert code == 0, err
    _receipt(
        project,
        "--role",
        "verifier",
        "--who",
        "Harness C",
        "--base",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_YES,
    )
    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--base",
        "commit:abc1234",
        "--state",
        "implemented=yes,verified=yes,published=n/a,deployed=yes",
    )
    pending = _guidance(project)
    assert pending["reason"] == "delivery_pending"
    assert "deploy" in pending["next"]
    assert path.read_text(encoding="utf-8").count("Result: commit:abc1234") >= 1


def test_malformed_commit_token_is_not_a_shorter_sha(project: Path, monkeypatch):
    _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:aaaaaaaZ")
    _verifier(project, "commit:aaaaaaa")
    stale = _guidance(project)
    assert stale["reason"] == "evidence_stale"
    assert stale["evidence"][0]["candidate"] is None
    assert "malformed" in stale["next"]
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "malformed" in err


def test_empty_evidence_value_is_invalid(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    doc = load_document(path)
    doc.insert_top_level("evidence", "", after="status")
    path.write_text(doc.text(), encoding="utf-8")
    code, out, _err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert "evidence must be absent or strict" in out
    assert _guidance(project)["reason"] == "draft"
    _mark(project, "in_progress")
    payload = _guidance(project)
    assert payload["reason"] == "evidence_stale"
    assert payload["owner_role"] == "orchestrator"
    assert "absent or strict" in payload["next"]
    assert "QA" in payload["next"]


def test_unproven_delivery_counts_qa_and_blocks_a_done_card(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--delivery", "deploy=required"]
    )
    assert code == 0, err
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    assert _guidance(project)["reason"] == "delivery_pending"
    doc = load_document(path)
    doc.set_scalar("status", "done")
    path.write_text(doc.text(), encoding="utf-8")
    forced = _guidance(project)
    assert forced["reason"] == "delivery_pending"
    assert forced["status"] == "done"
    assert "re-run QA" in forced["next"]
    code, out, err = invoke(["--root", str(project), "stats", "--json"])
    assert code == 0, err
    data = json.loads(out)
    assert data["evidence_accepted"] == 1
    assert data["cards_done_without_verifier"] == 1
    code, out, _err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert "deploy=required" in out


def test_each_distinct_delivery_receipt_is_shown(project: Path, monkeypatch):
    _prepare(project, monkeypatch)
    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--delivery",
            "merge=n/a,deploy=required,publish=required",
        ]
    )
    assert code == 0, err
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--result",
        "commit:abc1234",
        "--state",
        "implemented=yes,verified=yes,published=n/a,deployed=yes",
    )
    _receipt(
        project,
        "--role",
        "orchestrator",
        "--who",
        "Harness A",
        "--result",
        "commit:abc1234",
        "--state",
        "implemented=yes,verified=yes,published=yes,deployed=n/a",
    )
    ready = _guidance(project)
    assert ready["reason"] == "eligible"
    orchestrator_candidates = [
        item["candidate"] for item in ready["evidence"] if item["role"] == "orchestrator"
    ]
    assert orchestrator_candidates == ["abc1234", "abc1234"]
    assert "human" not in [item["role"] for item in ready["evidence"]]


def test_malformed_state_and_hidden_comment_are_not_eligible(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    assert _guidance(project)["reason"] == "eligible"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text + "\n<!-- ### Receipt — verifier — 2026-12-08 -->\n",
        encoding="utf-8",
    )
    hidden = _guidance(project)
    assert hidden["reason"] == "evidence_stale"
    assert hidden["reason"] != "eligible"
    assert "comment" in hidden["next"]
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "HTML comment" in err

    path.write_text(
        text.replace(
            "implemented=yes verified=no published=n/a deployed=n/a",
            "implemented=yes verified=no published=bogus deployed=n/a",
            1,
        ),
        encoding="utf-8",
    )
    broken = _guidance(project)
    assert broken["reason"] == "evidence_stale"
    assert broken["reason"] != "eligible"
    assert "State" in broken["next"]
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert "published" in err or "bogus" in err


def _strict_ready(project: Path, monkeypatch) -> Path:
    path = _prepare(project, monkeypatch)
    code, _out, err = invoke(
        ["--root", str(project), "update", "0001", "--evidence", "strict"]
    )
    assert code == 0, err
    _mark(project, "in_progress")
    _receipt(
        project,
        "--role",
        "worker",
        "--who",
        "Harness B",
        "--base",
        "commit:aaaaaaa",
        "--result",
        "commit:abc1234",
        "--pin-contract",
        "--state",
        _STATE_OK,
    )
    _verifier(project, "commit:abc1234", pin=True)
    ready = _guidance(project)
    assert ready["reason"] == "eligible"
    assert ready["id"] == "0001"
    assert ready["next"] == "Orchestrator: cartable status 0001 done --as orchestrator"
    code, out, err = invoke(["--root", str(project), "stats", "--json"])
    assert code == 0, err
    assert json.loads(out)["evidence_accepted"] == 1
    return path


def _assert_ambiguous(project: Path, path: Path, marker: str, detail: str) -> None:
    payload = _guidance(project)
    assert payload["reason"] == "evidence_stale"
    assert payload["reason"] not in {"eligible", "done"}
    assert detail in payload["next"]
    assert "Do not close." in payload["next"]
    assert "cartable status" not in payload["next"]
    assert payload["next"] != "No action."
    blob = json.dumps(payload)
    assert marker not in blob
    code, text_out, text_err = invoke(["--root", str(project), "next", "0001"])
    assert code == 0, text_err
    assert marker not in text_out
    assert marker not in text_err
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "done", "--as", "orchestrator"]
    )
    assert code != 0
    assert marker not in err
    code, out, _err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert detail in out
    assert marker not in out
    code, out, err = invoke(["--root", str(project), "stats", "--json"])
    assert code == 0, err
    assert json.loads(out)["evidence_accepted"] == 0
    cfg = mcp.ServerConfig(root=str(project), allow_mutations=False)
    reply = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "cartable_explain", "arguments": {"card_id": "0001"}},
        },
        cfg,
    )
    assert reply is not None
    encoded = json.dumps(reply)
    assert marker not in encoded
    body = reply["result"]["structuredContent"]
    assert body["reason"] == "evidence_stale"
    assert "cartable status" not in body["next"]
    assert list(body.keys()) == _KEYS
    doc = load_document(path)
    doc.set_scalar("status", "done")
    path.write_text(doc.text(), encoding="utf-8")
    forced = _guidance(project)
    assert forced["status"] == "done"
    assert forced["reason"] == "evidence_stale"
    assert forced["next"] != "No action."
    assert marker not in json.dumps(forced)
    code, out, err = invoke(["--root", str(project), "stats", "--json"])
    assert code == 0, err
    assert json.loads(out)["evidence_accepted"] == 0


def test_second_visible_sections_fail_closed(project: Path, monkeypatch):
    path = _strict_ready(project, monkeypatch)
    original = path.read_text(encoding="utf-8")
    path.write_text(
        original
        + "\n## Receipts\n"
        + "### Receipt — verifier — 2026-12-08\n"
        + "- Who: later\n"
        + "- Base: commit:2222222\n"
        + "- State: implemented=yes verified=failed published=n/a deployed=n/a\n"
        + "- Did: PRIVATE_RECEIPT_MARKER\n",
        encoding="utf-8",
    )
    _assert_ambiguous(project, path, "PRIVATE_RECEIPT_MARKER", "Receipts")
    assert "commit:2222222" not in json.dumps(_guidance(project))

    path.write_text(
        original + "\n## Acceptance\n- [ ] PRIVATE_CRITERION_MARKER\n",
        encoding="utf-8",
    )
    _assert_ambiguous(project, path, "PRIVATE_CRITERION_MARKER", "Acceptance")

    path.write_text(
        original + "\n## Scope\nIn:\n- PRIVATE_SCOPE_MARKER\n",
        encoding="utf-8",
    )
    _assert_ambiguous(project, path, "PRIVATE_SCOPE_MARKER", "Scope")


def test_duplicate_bindings_fail_closed(project: Path, monkeypatch):
    path = _strict_ready(project, monkeypatch)
    original = path.read_text(encoding="utf-8")
    worker_line = "- Base: commit:aaaaaaa   Result: commit:abc1234"
    verifier_line = "- Base: commit:abc1234   Result:"
    path.write_text(
        original.replace(verifier_line, verifier_line + "\n- Base: commit:2222222", 1),
        encoding="utf-8",
    )
    _assert_ambiguous(project, path, "commit:2222222", "Base")

    path.write_text(
        original.replace(worker_line, worker_line + "\n- Result: commit:2222222", 1),
        encoding="utf-8",
    )
    _assert_ambiguous(project, path, "commit:2222222", "Result")

    contract_at = original.find("- Contract: ")
    assert contract_at != -1
    line_end = original.find("\n", contract_at)
    duplicated = (
        original[:line_end] + "\n- Contract: " + ("b" * 64) + original[line_end:]
    )
    path.write_text(duplicated, encoding="utf-8")
    _assert_ambiguous(project, path, "b" * 64, "Contract")


def test_normal_result_forms_and_unrelated_text_stay_eligible(project: Path, monkeypatch):
    path = _strict_ready(project, monkeypatch)
    original = path.read_text(encoding="utf-8")
    worker_line = "- Base: commit:aaaaaaa   Result: commit:abc1234"
    path.write_text(
        original.replace(
            worker_line,
            "- Base: commit:aaaaaaa\n- Result: commit:abc1234",
            1,
        ),
        encoding="utf-8",
    )
    assert _guidance(project)["reason"] == "eligible"

    path.write_text(
        original.replace(worker_line, "- Result: commit:abc1234", 1),
        encoding="utf-8",
    )
    standalone = _guidance(project)
    assert standalone["reason"] == "eligible"
    assert standalone["evidence"][0]["candidate"] == "abc1234"

    path.write_text(
        original.replace(worker_line, "- Base:    Result: commit:abc1234", 1),
        encoding="utf-8",
    )
    empty_base = _guidance(project)
    assert empty_base["reason"] == "eligible"
    assert empty_base["evidence"][0]["candidate"] == "abc1234"

    path.write_text(
        original + "\n<!--\n## Acceptance\n- [ ] PRIVATE_CRITERION_MARKER\n-->\n",
        encoding="utf-8",
    )
    commented = _guidance(project)
    assert commented["reason"] == "eligible"
    assert "PRIVATE_CRITERION_MARKER" not in json.dumps(commented)

    path.write_text(
        original + "\n## Notes\nA delivery note that is not a receipt.\n",
        encoding="utf-8",
    )
    assert _guidance(project)["reason"] == "eligible"

    path.write_text(
        original.replace(
            "## Context\n",
            "## Context\n\nContract edit recorded here.\n- Contract: " + ("c" * 64) + "\n",
            1,
        ),
        encoding="utf-8",
    )
    assert _guidance(project)["reason"] == "eligible"

    path.write_text(
        original.replace(
            worker_line,
            worker_line + "\n<!--\n- Base: commit:2222222\n-->",
            1,
        ),
        encoding="utf-8",
    )
    hidden_binding = _guidance(project)
    assert hidden_binding["reason"] == "eligible"
    assert "commit:2222222" not in json.dumps(hidden_binding)


def test_guidance_redacts_unsafe_id_and_status(project: Path, monkeypatch):
    path = _prepare(project, monkeypatch)
    _mark(project, "in_progress")
    _worker(project, "commit:abc1234")
    _verifier(project, "commit:abc1234")
    ready = _guidance(project)
    assert ready["id"] == "0001"
    assert ready["status"] == "in_progress"
    assert ready["reason"] == "eligible"

    doc = load_document(path)
    doc.set_scalar("id", "42")
    path.write_text(doc.text(), encoding="utf-8")
    numeric = _guidance(project)
    assert numeric["id"] == "42"
    assert numeric["reason"] == "eligible"
    assert numeric["next"] == "Orchestrator: cartable status 42 done --as orchestrator"

    doc = load_document(path)
    doc.set_scalar("id", "a-0042")
    path.write_text(doc.text(), encoding="utf-8")
    prefixed = _guidance(project)
    assert prefixed["id"] == "a-0042"
    assert prefixed["status"] == "in_progress"
    assert prefixed["next"] == "Orchestrator: cartable status a-0042 done --as orchestrator"

    marker = "/example/private-marker/context"
    doc = load_document(path)
    doc.set_scalar("id", marker)
    path.write_text(doc.text(), encoding="utf-8")
    code, text_out, text_err = invoke(["--root", str(project), "explain", "0001"])
    code_next, next_out, next_err = invoke(["--root", str(project), "next", "0001"])
    code_json, json_out, json_err = invoke(
        ["--root", str(project), "explain", "0001", "--json"]
    )
    assert code == 0, text_err
    assert code_next == 0, next_err
    assert code_json == 0, json_err
    payload = json.loads(json_out)
    assert list(payload.keys()) == _KEYS
    assert payload["id"] == "0001"
    assert payload["status"] == "in_progress"
    assert payload["reason"] == "eligible"
    assert payload["next"] == "Orchestrator: cartable status 0001 done --as orchestrator"
    for blob in (text_out, text_err, next_out, next_err, json_out, json_err):
        assert marker not in blob
        assert "private-marker" not in blob
    cfg = mcp.ServerConfig(root=str(project), allow_mutations=False)
    for tool_name in ("cartable_explain", "cartable_next"):
        reply = mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": {"card_id": "0001"}},
            },
            cfg,
        )
        assert reply is not None
        encoded = json.dumps(reply)
        assert marker not in encoded
        assert "private-marker" not in encoded
        body = reply["result"]["structuredContent"]
        assert list(body.keys()) == _KEYS
        assert body["id"] == "0001"
        assert body["next"] == payload["next"]

    doc = load_document(path)
    doc.set_scalar("id", "0001")
    doc.set_scalar("status", marker)
    path.write_text(doc.text(), encoding="utf-8")
    code, text_out, text_err = invoke(["--root", str(project), "next", "0001"])
    code_json, json_out, json_err = invoke(
        ["--root", str(project), "explain", "0001", "--json"]
    )
    assert code == 0, text_err
    assert code_json == 0, json_err
    payload = json.loads(json_out)
    assert list(payload.keys()) == _KEYS
    assert payload["id"] == "0001"
    assert payload["status"] == ""
    assert payload["reason"] == "evidence_stale"
    assert "cartable status" not in payload["next"]
    for blob in (text_out, text_err, json_out, json_err):
        assert marker not in blob
        assert "private-marker" not in blob
    code, check_out, check_err = invoke(["--root", str(project), "check", "0001"])
    assert code != 0
    assert marker not in check_out
    assert marker not in check_err
    assert "not a valid state" in check_out
    reply = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "cartable_next", "arguments": {"card_id": "0001"}},
        },
        cfg,
    )
    assert reply is not None
    encoded = json.dumps(reply)
    assert marker not in encoded
    body = reply["result"]["structuredContent"]
    assert body["status"] == ""
    assert body["reason"] == "evidence_stale"
    assert "cartable status" not in body["next"]

    doc = load_document(path)
    doc.set_scalar("id", marker)
    doc.set_scalar("status", marker)
    path.write_text(doc.text(), encoding="utf-8")
    both = _guidance(project)
    assert both["id"] == "0001"
    assert both["status"] == ""
    assert both["reason"] == "evidence_stale"
    assert marker not in json.dumps(both)


def test_prefixed_filename_id_stays_in_guidance(project: Path, monkeypatch):
    monkeypatch.delenv("CARTABLE_ID_PREFIX", raising=False)
    code, _out, err = invoke(
        ["--root", str(project), "open", "--prefix", "a", "--title", "Alpha task"]
    )
    assert code == 0, err
    code, out, err = invoke(["--root", str(project), "explain", "a-0001", "--json"])
    assert code == 0, err
    payload = json.loads(out)
    assert list(payload.keys()) == _KEYS
    assert payload["id"] == "a-0001"
    assert payload["status"] == "draft"
    assert payload["reason"] == "draft"
