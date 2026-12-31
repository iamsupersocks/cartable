"""Checks report worker delivery without earlier independent verification."""

from pathlib import Path

import pytest

from cartable_cli import mcp_server as mcp
from conftest import invoke, open_card


def _receipt(project: Path, role: str, *, session: str = "", base: str = "",
             result: str = "", state: str) -> None:
    args = ["--root", str(project), "receipt", "0001", "--role", role,
            "--who", role, "--session", session, "--base", base,
            "--result", result, "--state", state]
    code, _, err = invoke(args)
    assert code == 0, err


@pytest.mark.parametrize("effect", ["published", "deployed"])
@pytest.mark.parametrize("verification", ["none", "late", "different", "same-session",
                                            "no-session", "unknown-result", "refused", "verified"])
def test_check_warns_about_unverified_worker_effect(project, effect, verification):
    path = open_card(project, outcome="Publish the corrected artifact.")
    assert invoke(["--root", str(project), "update", "0001", "--scope", "In:\n- publication",
                   "--acceptance", "- [x] corrected"])[0] == 0
    assert invoke(["--root", str(project), "status", "0001", "in_progress",
                   "--as", "orchestrator"])[0] == 0
    candidate = "commit:1111111"
    _receipt(project, "worker", session="builder", result=candidate,
             state="implemented=yes")
    if verification not in {"none", "late"}:
        _receipt(project, "verifier",
                 session={"same-session": "BUILDER", "no-session": ""}.get(verification, "reviewer"),
                 base="commit:2222222" if verification == "different" else candidate,
                 state="verified=yes")
    if verification == "refused":
        _receipt(project, "verifier", session="reviewer", base=candidate,
                 state="verified=failed")
    _receipt(project, "worker", session="builder",
             result="" if verification == "unknown-result" else candidate,
             state=f"{effect}=yes")
    if verification == "late":
        _receipt(project, "verifier", session="reviewer", base=candidate,
                 state="verified=yes")
    before = path.read_bytes()
    expected = verification != "verified"
    for strict_args in ([], ["--strict-session"]):
        code, out, err = invoke(["--root", str(project), "check", *strict_args])
        assert (code, out) == (0, "")
        assert (f"{effect}=yes without earlier independent verification" in err) is expected
        reply = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "cartable_check", "arguments": {"strict_session": bool(strict_args)}}},
            mcp.ServerConfig(root=str(project)),
        )
        payload = reply["result"]["structuredContent"]
        assert payload["ok"] and payload["finding_count"] == 0
        assert bool(payload.get("warnings")) is expected
        if expected:
            warning, = payload["warnings"]
            assert f"{effect}=yes without earlier independent verification" in warning["message"]
            assert f"{effect}=yes" in path.read_text().splitlines()[warning["line"] - 1]
    assert path.read_bytes() == before


def test_a_worker_not_reporting_an_effect_has_no_warning(project):
    open_card(project)
    _receipt(project, "worker", session="builder", result="commit:1111111",
             state="published=no,deployed=unknown")
    assert invoke(["--root", str(project), "check"]) == (0, "", "")
