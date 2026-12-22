"""Who closes the card, and a Rollback a reader can see."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cartable_cli import mcp_server as mcp

from conftest import invoke, open_card

DONE_WORK = "implemented=yes,verified=no,published=n/a,deployed=n/a"
ACCEPTED = "implemented=yes,verified=yes,published=n/a,deployed=n/a"


def _run(project: Path, *argv: str) -> tuple[int, str, str]:
    return invoke(["--root", str(project), *argv])


def _receipt(project: Path, role: str, who: str, session: str = "", did: str = "Work.") -> None:
    state = DONE_WORK if role == "worker" else ACCEPTED
    argv = ["receipt", "0001", "--role", role, "--who", who, "--did", did, "--state", state]
    code, _out, err = _run(project, *argv, *(["--session", session] if session else []))
    assert code == 0, err


def _card(project: Path, worker: tuple[str, str], closer: tuple[str, str] | None) -> Path:
    path = open_card(project, outcome="The login is limited.")
    code, _out, err = _run(
        project, "update", "0001", "--scope", "In:\n- login", "--acceptance", "- [x] checked",
        "--memory", "not needed: test",
    )
    assert code == 0, err
    _receipt(project, "worker", *worker)
    _receipt(project, "verifier", "Harness C, model Z", "session-check")
    if closer is not None:
        _receipt(project, "orchestrator", *closer)
    assert _run(project, "status", "0001", "in_progress", "--as", "orchestrator")[0] == 0
    return path


def _close(project: Path, *extra: str) -> tuple[int, str, str]:
    return _run(project, "status", "0001", "done", "--as", "orchestrator", *extra)


A, B = "Harness A, model X", "Harness B, model Y"


def test_the_session_that_did_the_work_closes_with_a_warning(project: Path):
    path = _card(project, (A, "Thread-1"), (A, "thread-1"))
    code, out, err = _close(project)
    assert (code, out) == (0, "0001 done\n")
    assert err.startswith("warning: ") and "shares session 'thread-1'" in err

    # check says it again, on the status line, without failing CI.
    code, out, err = _run(project, "check")
    assert (code, out) == (0, "")
    lines = path.read_text(encoding="utf-8").split("\n")
    line = next(n for n, text in enumerate(lines, 1) if text.startswith("status: done"))
    assert err.startswith("warning: ") and f"{path.name}:{line}: done card: orchestrator receipt" in err


def test_strict_session_refuses_the_session_that_did_the_work(project: Path):
    path = _card(project, (A, "thread-1"), (B, "thread-1"))
    before = path.read_text(encoding="utf-8")
    code, _out, err = _close(project, "--strict-session")
    assert code != 0 and "refusing done: orchestrator receipt shares session 'thread-1'" in err
    assert path.read_text(encoding="utf-8") == before

    code, out, _err = _run(project, "next", "0001", "--strict-session", "--json")
    step = json.loads(out)
    assert (step["reason"], step["owner_role"]) == ("session_not_independent", "orchestrator")
    assert "another session" in step["next"] and "verifier" not in step["next"].lower()

    # Another session accepts the card: nothing left to say.
    _receipt(project, "orchestrator", A, "thread-2")
    assert _close(project, "--strict-session") == (0, "0001 done\n", "")
    assert _run(project, "check", "--strict-session") == (0, "", "")


def test_strict_check_fails_a_card_already_closed_that_way(project: Path):
    _card(project, (A, "thread-1"), (A, "thread-1"))
    assert _close(project)[0] == 0
    code, out, err = _run(project, "check", "--strict-session")
    assert code == 1 and "done card: orchestrator receipt shares session" in out and err == ""


@pytest.mark.parametrize(
    "worker, closer, warned",
    [
        ((A, "thread-1"), (A, "thread-2"), False),  # one model, two sessions
        ((A, ""), (A, ""), True),
        ((A, "thread-1"), (A.upper(), ""), True),
        ((A, ""), (B, ""), False),
        ((A, "thread-1"), None, False),  # nobody said who closes
    ],
)
def test_the_same_who_warns_only_without_both_sessions(project, worker, closer, warned):
    _card(project, worker, closer)
    code, _out, err = _close(project)
    assert code == 0
    assert ("have the same Who" in err) is warned and bool(err) is warned
    # It proves nothing, so check does not repeat it on every old card.
    assert _run(project, "check") == (0, "", "")


def test_claims_and_earlier_receipts_are_not_the_closing_receipt(project: Path):
    path = open_card(project, outcome="The login is limited.")
    _run(project, "update", "0001", "--scope", "In:\n- login", "--acceptance", "- [x] checked",
         "--memory", "not needed: test")
    _receipt(project, "orchestrator", A, "thread-1", did="Wrote the plan.")
    _receipt(project, "worker", "alice", "thread-1")
    _receipt(project, "verifier", B, "thread-9")
    _run(project, "status", "0001", "ready", "--as", "orchestrator")
    assert _run(project, "claim", "0001", "--owner", "alice")[0] == 0
    assert "claimed by alice" in path.read_text(encoding="utf-8")
    assert _close(project) == (0, "0001 done\n", "")


@pytest.mark.parametrize(
    "released", ["released by CI; verified production and closed the card.", f"released by {A}"]
)
def test_a_closing_receipt_that_reads_like_a_release_still_counts(project: Path, released: str):
    _card(project, (A, "thread-1"), None)
    _receipt(project, "orchestrator", A, "thread-1", did=released)
    code, out, _err = _run(project, "next", "0001", "--strict-session", "--json")
    assert code == 0 and json.loads(out)["reason"] == "session_not_independent"
    code, _out, err = _close(project, "--strict-session")
    assert code != 0 and "shares session 'thread-1'" in err
    # Another session closing with the same words settles it.
    _receipt(project, "orchestrator", B, "thread-2", did=released)
    assert _close(project, "--strict-session") == (0, "0001 done\n", "")


def test_a_closing_receipt_with_checks_is_not_an_ownership_receipt(project: Path):
    _card(project, (A, "thread-1"), None)
    argv = ("receipt", "0001", "--role", "orchestrator", "--who", A, "--did", f"released by {A}")
    assert _run(project, *argv, "--checks", "smoke test passed")[0] == 0
    code, _out, err = _close(project)
    assert code == 0 and "warning:" in err


def test_the_mcp_server_gives_the_same_warning(project: Path):
    _card(project, (A, "thread-1"), (A, "thread-1"))
    config = mcp.ServerConfig(root=str(project), allow_mutations=True)

    def call(name: str, **arguments: object) -> tuple[bool, dict]:
        reply = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments}},
            config,
        )
        return reply["result"]["isError"], reply["result"]["structuredContent"]

    close = {"card_id": "0001", "state": "done", "as_role": "orchestrator"}
    failed, payload = call("cartable_status", **close, strict_session=True)
    assert failed and "shares session 'thread-1'" in payload["message"]
    failed, payload = call("cartable_status", **close)
    assert not failed and payload["status"] == "done"
    assert "shares session 'thread-1'" in payload["warning"]
    failed, payload = call("cartable_check")
    assert not failed and payload["ok"] is True and payload["finding_count"] == 0
    assert "shares session 'thread-1'" in payload["warnings"][0]["message"]
    failed, payload = call("cartable_check", strict_session=True)
    assert not failed and payload["ok"] is False and "warnings" not in payload


def _with_rollback(path: Path, section: str) -> str:
    text = path.read_text(encoding="utf-8")
    start, end = text.index("## Rollback"), text.index("## Decisions")
    text = text[:start] + section + "\n\n" + text[end:]
    path.write_text(text, encoding="utf-8")
    return text


HIDDEN = "<!--\n## Rollback\n\nRestore the backup.\n-->"


def test_a_rollback_with_its_heading_in_a_comment_does_not_allow_a_deploy(project: Path):
    path = open_card(project)
    text = _with_rollback(path, HIDDEN)
    for value in ("deploy=true", "deploy=abc1234"):
        code, _out, err = _run(project, "grant", "0001", value)
        assert code != 0 and "the Rollback heading is inside an HTML comment" in err
    assert path.read_text(encoding="utf-8") == text
    # Taking the grant away, and the other grants, never need a Rollback.
    assert _run(project, "grant", "0001", "deploy=false")[0] == 0
    assert _run(project, "grant", "0001", "push=true")[0] == 0

    # Same rule when the permission was edited by hand.
    text = path.read_text(encoding="utf-8").replace("deploy: false", "deploy: true")
    path.write_text(text, encoding="utf-8")
    code, out, _err = _run(project, "check")
    line = text.split("\n").index("## Rollback") + 1
    assert code == 1
    assert f"{path.name}:{line}: deploy is granted but the Rollback heading is inside an HTML comment" in out


def test_a_visible_rollback_whose_heading_has_a_note_still_allows_a_deploy(project: Path):
    path = open_card(project)
    old = "<!--\n## Rollback\n\nOld plan.\n-->\n\nMarkers look like `<!--`."
    _with_rollback(path, f"{old}\n\n## Rollback <!-- note -->\n\nRestore the backup.")
    assert _run(project, "grant", "0001", "deploy=true")[0] == 0
    assert _run(project, "check") == (0, "", "")


def test_a_visible_rollback_next_to_a_commented_one_still_allows_a_deploy(project: Path):
    path = open_card(project)
    _with_rollback(path, HIDDEN + "\n\n## Rollback\n\nRedeploy the previous release.")
    assert _run(project, "grant", "0001", "deploy=true")[0] == 0
    assert _run(project, "check") == (0, "", "")


@pytest.mark.parametrize("heading", ["## Rollback ##", "  ## Rollback", "## Rollback <!-- how -->"])
def test_a_visible_rollback_counts_however_its_heading_is_written(project: Path, heading: str):
    path = open_card(project)
    _with_rollback(path, f"{HIDDEN}\n\n{heading}\n\nRedeploy the previous release.")
    assert _run(project, "grant", "0001", "deploy=true")[0] == 0


@pytest.mark.parametrize(
    "before",
    [
        "The template uses `<!--` markers.",
        "A paragraph with a marker <!-- in it",
        "```html\n<!--\n```",
        "~~~~\n~~~\n<!--\n~~~~",
        "    <!-- indented code",
        "<!-- one line --> text",
        "<!--\nseveral\nlines\n-->",
        "- ```html\n  <!--\n  ```",
        "- item\n\n  <!-- a list item ends with the next heading",
        "- item\nthat goes on\n  <!--",
        "1. - ~~~\n     <!--",
        "* \n  <!--",
        "text\n\n    code\n-\n  <!--",
        "- ```sh\n  run\n  ```\nNotes:\n\n  ```html\n<!--\n  ```",
        "<!--\n## Rollback\n\nOld plan.\n-->\n\nThe template uses `<!--` markers.",
        "1. step\n\n| a | b |\n| - | - |\n2. ```html\n   <!-- old template\n   ```",
        "a | b\n--- | ---\n1 | 2\n    <!-- code\ntext\n2. ```\n   ```",
        "- \n    \n  <!--",
        "- step.[^1]\n[^1]: a note\n\n    <!--",
        "- 1. [ ] \ntext\n  <!--",
    ],
)
def test_a_marker_that_hides_nothing_does_not_cost_the_rollback(project: Path, before: str):
    path = open_card(project)
    note = "Restore the backup.\n\n<!-- How to undo a deploy. -->"
    _with_rollback(path, f"{before}\n\n## Rollback\n\n{note}")
    assert _run(project, "grant", "0001", "deploy=true")[0] == 0
    assert _run(project, "check") == (0, "", "")


@pytest.mark.parametrize(
    "before",
    [
        "<!--",
        "```\n```\n<!-- note",
        "<!-- `-->\n  <!-- again",
        "- ```sh\n  run\n  ```\n\n<!--",
        "- item\n<!--",
        "- ```\n<!--",
        "* * *\n  <!--",
        "-\n\n  <!--",
        "text\n1)\n  <!--",
        "- ```sh\n  run\n  ```\nNotes:\n\n  <!--",
        "> <!--\n\n<!--",
        "\uff11. not a list\n   <!--",
        "- [ ] \n\n  <!--",
        "- Save a snapshot.[^1]\n[^1]: Keep it for a day.\n\n  <!-- superseded",
        "text\n      ---\n2. more\n   <!--",
        "a | b\n--- |\n--- | ---\n2. text\n\n   <!--",
        "1. step\n\n| a | b |\n| - | - |\n2. ```sh\n   systemctl restart app\n   ```\n\n<!--",
    ],
)
def test_a_comment_left_open_hides_the_rollback(project: Path, before: str):
    path = open_card(project)
    text = _with_rollback(path, f"{before}\n\n## Rollback\n\nRestore the backup.")
    head, tail = text.split("Restore the backup.")
    path.write_text(head + "Restore the backup." + tail.replace("<!--", "").replace("-->", ""), encoding="utf-8")
    code, _out, err = _run(project, "grant", "0001", "deploy=true")
    assert code != 0 and "the Rollback heading is inside an HTML comment" in err
    assert "deploy: false" in path.read_text(encoding="utf-8")
