"""Tests for `cartable stats` (field-report counts, privacy invariant, and worker scorecards)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import REPO, invoke, open_card


def _add_receipt(
    project: Path,
    card_id: str,
    *,
    role: str,
    who: str,
    day: str,
    state: str | None = None,
    did: str = "did work",
    monkeypatch,
) -> None:
    monkeypatch.setattr("cartable_cli.cli.today", lambda: day)
    argv = [
        "--root",
        str(project),
        "receipt",
        card_id,
        "--role",
        role,
        "--who",
        who,
        "--did",
        did,
    ]
    if state is not None:
        argv.extend(["--state", state])
    code, _out, err = invoke(argv)
    assert code == 0, err


def test_stats_counts_quartiles_privacy_and_scorecard(project: Path, monkeypatch):
    # Card 0001: refused once, worker switches from Model Alpha -> Model Beta, done in 4 days.
    open_card(project, title="Secret Alpha Feature", outcome="Secret outcome text")
    invoke(
        [
            "--root",
            str(project),
            "update",
            "0001",
            "--scope",
            "In:\n- alpha",
            "--acceptance",
            "- [x] passes",
            "--memory",
            "written: ../memory/decisions.md",
        ]
    )
    _add_receipt(project, "0001", role="planner", who="Planner X", day="2026-11-01", monkeypatch=monkeypatch)
    _add_receipt(
        project,
        "0001",
        role="worker",
        who="Model Alpha",
        day="2026-11-01",
        state="implemented=yes,verified=no,published=n/a,deployed=n/a",
        did="SECRET_PROSE_TOKEN_1",
        monkeypatch=monkeypatch,
    )
    _add_receipt(
        project,
        "0001",
        role="verifier",
        who="Verifier Z",
        day="2026-11-02",
        state="implemented=yes,verified=failed,published=n/a,deployed=n/a",
        did="SECRET_REFUSAL_DETAIL",
        monkeypatch=monkeypatch,
    )
    _add_receipt(
        project,
        "0001",
        role="worker",
        who="Model Beta",
        day="2026-11-03",
        state="implemented=yes,verified=no,published=n/a,deployed=n/a",
        monkeypatch=monkeypatch,
    )
    _add_receipt(
        project,
        "0001",
        role="verifier",
        who="Verifier Z",
        day="2026-11-04",
        state="implemented=yes,verified=yes,published=n/a,deployed=n/a",
        monkeypatch=monkeypatch,
    )
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-05")
    code, _, err = invoke(["--root", str(project), "grant", "0001", "merge=8c41d07"])
    assert code == 0, err
    code, _, err = invoke(["--root", str(project), "status", "0001", "done", "--as", "orchestrator"])
    assert code == 0, err

    # Card 0002: first-pass accepted by Model Beta, done in 0 days (same day), boolean grant.
    open_card(project, title="Quick Fix Beta", outcome="Clean fix")
    invoke(
        [
            "--root",
            str(project),
            "update",
            "0002",
            "--scope",
            "In:\n- beta",
            "--acceptance",
            "- [x] passes",
            "--memory",
            "not needed: minor fix",
        ]
    )
    _add_receipt(
        project,
        "0002",
        role="worker",
        who="Model Beta",
        day="2026-11-10",
        state="implemented=yes,verified=no,published=n/a,deployed=n/a",
        monkeypatch=monkeypatch,
    )
    _add_receipt(
        project,
        "0002",
        role="verifier",
        who="Verifier Z",
        day="2026-11-10",
        state="implemented=yes,verified=yes,published=n/a,deployed=n/a",
        monkeypatch=monkeypatch,
    )
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-10")
    code, _, err = invoke(["--root", str(project), "grant", "0002", "implement=true"])
    assert code == 0, err
    code, _, err = invoke(["--root", str(project), "status", "0002", "done", "--as", "orchestrator"])
    assert code == 0, err

    # Card 0003: still in draft, no receipts.
    open_card(project, title="Draft Gamma", outcome="TBD")

    # 1. Human-readable table output + strict privacy invariant.
    code, table_out, err = invoke(["--root", str(project), "stats"])
    assert code == 0, err
    assert "Period: 2026-11-01 .. 2026-11-10" in table_out
    assert "Cards total" in table_out
    for forbidden in (
        "Secret Alpha Feature",
        "SECRET_PROSE_TOKEN_1",
        "SECRET_REFUSAL_DETAIL",
        "Model Alpha",
        "Model Beta",
        "Verifier Z",
        "Draft Gamma",
    ):
        assert forbidden not in table_out

    # 2. Default JSON output: exact counts + strict privacy invariant.
    code, json_out, err = invoke(["--root", str(project), "stats", "--json"])
    assert code == 0, err
    for forbidden in (
        "Secret Alpha Feature",
        "SECRET_PROSE_TOKEN_1",
        "Model Alpha",
        "Model Beta",
        "Verifier Z",
    ):
        assert forbidden not in json_out

    data = json.loads(json_out)
    assert data["period"] == ["2026-11-01", "2026-11-10"]
    assert data["cards_total"] == 3
    assert data["cards_done"] == 2
    assert data["cards_by_status"]["draft"] == 1
    assert data["cards_by_status"]["done"] == 2
    assert data["cards_with_planner"] == 1
    assert data["cards_dispatched_to_worker"] == 2
    assert data["worker_runs"] == 3
    assert data["cards_independently_verified"] == 2
    assert data["cards_refused_at_least_once"] == 1
    assert data["refusal_rate"] == 0.5
    assert data["cards_refused_then_done"] == 1
    assert data["cards_done_without_verifier"] == 0
    assert data["evidence_accepted"] == 2
    assert data["worker_changes"] == 1
    assert data["worker_changes_after_refusal"] == 1
    assert data["grant_lines"] == 2
    assert data["grant_lines_bound_to_commit"] == 1
    assert data["active_grants"] == 2
    assert data["active_grants_bound_to_commit"] == 1
    assert data["cards_with_memory_entry"] == 1
    assert data["cards_with_memory_not_needed"] == 1
    assert data["days_first_receipt_to_done"] == {
        "count": 2,
        "median": 2.0,
        "p25": 1.0,
        "p75": 3.0,
    }
    assert "by_worker" not in data

    # 3. --by-worker scorecard.
    code, worker_json, err = invoke(["--root", str(project), "stats", "--json", "--by-worker"])
    assert code == 0, err
    wdata = json.loads(worker_json)
    assert wdata["by_worker"]["Model Alpha"] == {
        "runs": 1,
        "cards": 1,
        "verified_pass": 0,
        "verified_fail": 1,
        "first_pass_checked": 1,
        "first_pass_accepted": 0,
        "first_pass_acceptance_rate": 0.0,
    }
    assert wdata["by_worker"]["Model Beta"] == {
        "runs": 2,
        "cards": 2,
        "verified_pass": 2,
        "verified_fail": 0,
        "first_pass_checked": 1,
        "first_pass_accepted": 1,
        "first_pass_acceptance_rate": 1.0,
    }


def test_stats_on_repository_example_card():
    code, out, err = invoke(["--root", str(REPO), "stats", "--json", "--by-worker"])
    assert code == 0, err
    data = json.loads(out)
    assert data["cards_total"] == 1
    assert data["cards_done"] == 1
    assert data["cards_independently_verified"] == 1
    assert data["cards_done_without_verifier"] == 0
    assert data["evidence_accepted"] == 1
    assert data["cards_refused_at_least_once"] == 1
    assert data["cards_refused_then_done"] == 1
    # Observational suffix '(observed in the run log)' is normalized away.
    assert data["worker_changes"] == 0
    assert data["worker_changes_after_refusal"] == 0
    assert list(data["by_worker"].keys()) == ["Harness B, model Y"]
    assert data["by_worker"]["Harness B, model Y"] == {
        "runs": 2,
        "cards": 1,
        "verified_pass": 1,
        "verified_fail": 1,
        "first_pass_checked": 1,
        "first_pass_accepted": 0,
        "first_pass_acceptance_rate": 0.0,
    }
    # Legacy `- Grants `merge` for commit 8c41d07.` is counted too.
    assert data["grant_lines"] == 1
    assert data["grant_lines_bound_to_commit"] == 1
    assert data["active_grants"] == 3
    assert data["active_grants_bound_to_commit"] == 1


def test_stats_does_not_miscredit_first_pass_and_names_broken_card(project: Path, monkeypatch):
    # Worker A runs, then Worker B runs BEFORE any verifier -> verifier pass must NOT credit Worker A's first_pass.
    open_card(project, title="Two workers before verify", outcome="Ok")
    _add_receipt(
        project, "0001", role="worker", who="Worker A", day="2026-12-01",
        state="implemented=yes,verified=no,published=n/a,deployed=n/a", monkeypatch=monkeypatch,
    )
    _add_receipt(
        project, "0001", role="worker", who="Worker B", day="2026-12-01",
        state="implemented=yes,verified=no,published=n/a,deployed=n/a", monkeypatch=monkeypatch,
    )
    _add_receipt(
        project, "0001", role="verifier", who="Verifier Z", day="2026-12-01",
        state="implemented=yes,verified=yes,published=n/a,deployed=n/a", monkeypatch=monkeypatch,
    )
    code, out, err = invoke(["--root", str(project), "stats", "--json", "--by-worker"])
    assert code == 0, err
    data = json.loads(out)
    assert data["by_worker"]["Worker A"]["first_pass_checked"] == 0
    assert data["by_worker"]["Worker B"]["verified_pass"] == 1

    # Broken card identifies its card id without leaking its slugified title.
    bad = project / "cartable" / "cards" / "0099-secret-slug-title.md"
    bad.write_text("no frontmatter here\n", encoding="utf-8")
    code, _out, err = invoke(["--root", str(project), "stats"])
    assert code != 0
    assert "card 0099" in err
    assert "secret-slug-title" not in err

    # Non-UTF-8 card also omits the filename slug from stats errors.
    bad.write_bytes(b"\xff\xfe\x00invalid")
    code, _out, err = invoke(["--root", str(project), "stats"])
    assert code != 0
    assert "card 0099" in err
    assert "secret-slug-title" not in err
