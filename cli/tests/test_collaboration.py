"""Prefixes, claim/release, approvers, and two clones sharing one cartable."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from cartable_cli.cards import card_id_from_name, load_document

from conftest import invoke, open_card


def _open(root: Path, title: str, prefix: str | None = None) -> Path:
    argv = ["--root", str(root), "open", "--title", title]
    if prefix is not None:
        argv.extend(["--prefix", prefix])
    code, out, err = invoke(argv)
    assert code == 0, err
    path = Path(out.strip())
    assert path.is_file(), out
    return path


def _cards(root: Path) -> Path:
    return root / "cartable" / "cards"


def _write_card(root: Path, name: str, card_id: str) -> Path:
    template = (_cards(root) / "_template.md").read_text(encoding="utf-8")
    text = template.replace('id: "0000"', f'id: "{card_id}"', 1)
    path = _cards(root) / name
    path.write_text(text, encoding="utf-8")
    return path


def test_init_does_not_create_approvers(project: Path):
    assert not (project / "cartable" / "approvers.md").exists()


def test_prefix_numbers_are_independent(project: Path, monkeypatch):
    monkeypatch.delenv("CARTABLE_ID_PREFIX", raising=False)
    alpha = _open(project, "Alpha task", "a")
    alpha_next = _open(project, "Alpha follow up", "a")
    beta = _open(project, "Beta task", "b")
    plain = _open(project, "Plain task")
    plain_next = _open(project, "Plain follow up")
    wide = _open(project, "Wide prefix", "abcdefgh")

    assert alpha.name == "a-0001-alpha-task.md"
    assert alpha_next.name == "a-0002-alpha-follow-up.md"
    assert beta.name == "b-0001-beta-task.md"
    assert plain.name == "0001-plain-task.md"
    assert plain_next.name == "0002-plain-follow-up.md"
    assert wide.name == "abcdefgh-0001-wide-prefix.md"
    assert 'id: "a-0001"' in alpha.read_text(encoding="utf-8")
    assert 'id: "0001"' in plain.read_text(encoding="utf-8")
    assert card_id_from_name(alpha.name) == "a-0001"
    assert card_id_from_name(plain.name) == "0001"


@pytest.mark.parametrize(
    "prefix",
    ["", "A", "1a", "a_b", "ab-c", "a.b", "abcdefghi"],
)
def test_invalid_prefix_is_refused(project: Path, monkeypatch, prefix: str):
    monkeypatch.delenv("CARTABLE_ID_PREFIX", raising=False)
    code, _out, err = invoke(
        ["--root", str(project), "open", "--prefix", prefix, "--title", "Nope"]
    )
    assert code != 0
    assert "prefix" in err.lower()
    names = sorted(path.name for path in _cards(project).glob("*.md"))
    assert names == ["_template.md"]


def test_prefix_env_and_flag_override(project: Path, monkeypatch):
    monkeypatch.setenv("CARTABLE_ID_PREFIX", "b")
    from_env = _open(project, "From env")
    assert from_env.name.startswith("b-0001-")

    overridden = _open(project, "From flag", "a")
    assert overridden.name.startswith("a-0001-")

    monkeypatch.setenv("CARTABLE_ID_PREFIX", "NOT A PREFIX")
    still_flag = _open(project, "Flag wins", "a")
    assert still_flag.name.startswith("a-0002-")

    code, _out, err = invoke(
        ["--root", str(project), "open", "--title", "Env is invalid"]
    )
    assert code != 0
    assert "prefix" in err.lower()


def test_prefixed_lookup_does_not_confuse_plain_ids(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-14")
    _write_card(project, "0042-plain.md", "0042")
    _write_card(project, "a-0042-other.md", "a-0042")

    code, out, err = invoke(["--root", str(project), "show", "0042"])
    assert code == 0, err
    assert "id: 0042\n" in out
    assert "title: plain" in out
    assert "id: a-0042" not in out

    code, out, err = invoke(["--root", str(project), "show", "a-0042"])
    assert code == 0, err
    assert "id: a-0042\n" in out
    assert "title: other" in out
    assert "id: 0042\n" not in out

    code, _out, err = invoke(["--root", str(project), "show", "a"])
    assert code != 0
    assert "not found" in err

    code, out, err = invoke(["--root", str(project), "check"])
    assert code == 0, out + err
    code, out, err = invoke(["--root", str(project), "check", "0042"])
    assert code == 0, out + err
    code, out, err = invoke(["--root", str(project), "check", "a-0042"])
    assert code == 0, out + err

    code, _out, err = invoke(
        [
            "--root",
            str(project),
            "receipt",
            "a-0042",
            "--role",
            "worker",
            "--who",
            "Harness B",
            "--did",
            "Noted the prefixed card.",
        ]
    )
    assert code == 0, err
    code, _out, err = invoke(
        ["--root", str(project), "grant", "a-0042", "implement=true"]
    )
    assert code == 0, err
    code, _out, err = invoke(
        ["--root", str(project), "status", "a-0042", "ready", "--as", "orchestrator"]
    )
    assert code == 0, err

    code, out, err = invoke(["--root", str(project), "show", "0042"])
    assert code == 0, err
    assert "status: draft" in out
    code, out, err = invoke(["--root", str(project), "show", "a-0042"])
    assert code == 0, err
    assert "status: ready" in out
    prefixed = next(_cards(project).glob("a-0042-*.md"))
    text = prefixed.read_text(encoding="utf-8")
    assert "Noted the prefixed card." in text
    assert "implement: true" in text
    plain = next(_cards(project).glob("0042-*.md"))
    assert "implement: true" not in plain.read_text(encoding="utf-8")


def test_check_reports_duplicate_ids(project: Path):
    _write_card(project, "0042-alpha.md", "0042")
    _write_card(project, "0042-beta.md", "0042")
    _write_card(project, "a-0042-other.md", "a-0042")
    code, out, err = invoke(["--root", str(project), "check"])
    assert code != 0
    assert err == ""
    assert "duplicate card id '0042'" in out
    assert "0042-alpha.md" in out
    assert "0042-beta.md" in out
    assert "duplicate card id 'a-0042'" not in out


def test_claim_and_release(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-14")
    path = open_card(project, title="Shared task")
    before = path.read_bytes()
    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice"]
    )
    assert code != 0
    assert "draft" in err
    assert path.read_bytes() == before

    text = "".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines(True)
        if not line.startswith("owner:")
    )
    path.write_text(text, encoding="utf-8")
    assert "owner:" not in path.read_text(encoding="utf-8")
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "ready", "--as", "orchestrator"]
    )
    assert code == 0, err

    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice"]
    )
    assert code == 0, err
    text = path.read_text(encoding="utf-8")
    assert 'owner: "alice"' in text
    assert "status: in_progress" in text
    assert "### Receipt — orchestrator — 2026-11-14" in text
    assert "claimed by alice" in text
    claimed = path.read_bytes()

    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice"]
    )
    assert code == 0, err
    assert path.read_bytes() == claimed

    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "bob"]
    )
    assert code != 0
    assert "owned by alice" in err
    assert path.read_bytes() == claimed

    code, _out, err = invoke(
        ["--root", str(project), "release", "0001", "--owner", "bob"]
    )
    assert code != 0
    assert "owned by alice" in err
    assert path.read_bytes() == claimed

    code, _out, err = invoke(
        ["--root", str(project), "release", "0001", "--owner", "alice"]
    )
    assert code == 0, err
    doc = load_document(path)
    assert doc.value("owner") == ""
    assert doc.value("status") == "in_progress"
    assert "released by alice" in path.read_text(encoding="utf-8")

    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "bob"]
    )
    assert code == 0, err
    doc = load_document(path)
    assert doc.value("owner") == "bob"
    assert doc.value("status") == "in_progress"


def test_claim_refuses_done(project: Path):
    path = open_card(project, title="Finished task")
    doc = load_document(path)
    doc.set_scalar("status", "done")
    from cartable_cli.cards import save_document

    save_document(doc, path)
    before = path.read_bytes()
    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice"]
    )
    assert code != 0
    assert "done" in err
    assert path.read_bytes() == before


def test_claim_on_blocked_keeps_status(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-14")
    path = open_card(project, title="Blocked task")
    code, _out, err = invoke(
        ["--root", str(project), "status", "0001", "blocked", "--as", "worker"]
    )
    assert code == 0, err
    code, _out, err = invoke(
        ["--root", str(project), "claim", "0001", "--owner", "alice"]
    )
    assert code == 0, err
    doc = load_document(path)
    assert doc.value("status") == "blocked"
    assert doc.value("owner") == "alice"
    assert "claimed by alice" in path.read_text(encoding="utf-8")


def test_approvers_gate_grants_and_check(project: Path, monkeypatch):
    monkeypatch.setattr("cartable_cli.cli.today", lambda: "2026-11-14")
    path = open_card(project, title="Grant task")
    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "implement=true"]
    )
    assert code == 0, err
    assert "- Who: human" in path.read_text(encoding="utf-8")

    before = path.read_bytes()
    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "push=true", "--by", "alice"]
    )
    assert code != 0
    assert "approvers.md" in err
    assert path.read_bytes() == before

    (project / "cartable" / "approvers.md").write_text(
        "# Approvers\n\ncarol is not a list item.\n\n- alice\n- bob\n",
        encoding="utf-8",
    )
    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "push=true"]
    )
    assert code != 0
    assert "--by" in err
    assert path.read_bytes() == before

    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "push=true", "--by", "carol"]
    )
    assert code != 0
    assert "carol" in err
    assert path.read_bytes() == before

    code, _out, err = invoke(
        ["--root", str(project), "grant", "0001", "push=true", "--by", "alice"]
    )
    assert code == 0, err
    text = path.read_text(encoding="utf-8")
    assert "- Who: alice" in text
    assert "Grants `push` = true." in text

    code, out, err = invoke(["--root", str(project), "check"])
    assert code == 0, out + err

    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n### Receipt — human — 2026-11-14\n"
        + "- Who: mallory\n"
        + "- Did: Grants `merge` = false.\n",
        encoding="utf-8",
    )
    code, out, err = invoke(["--root", str(project), "check"])
    assert code == 0, out + err

    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n### Receipt — human — 2026-11-14\n"
        + "- Who: mallory\n"
        + "- Did: Grants `merge` for commit 8c41d07.\n",
        encoding="utf-8",
    )
    code, out, err = invoke(["--root", str(project), "check"])
    assert code != 0
    assert err == ""
    assert "mallory" in out
    assert "not an approver" in out


def _git(repo: Path, hooks: Path, *args: str, check: bool = True):
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_MERGE_AUTOEDIT"] = "no"
    command = [
        "git",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "tag.gpgsign=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        "core.editor=true",
        "-c",
        f"core.hooksPath={hooks}",
        "-c",
        "init.defaultBranch=main",
        "-c",
        "pull.rebase=false",
        "-c",
        "pull.ff=false",
        *args,
    ]
    return subprocess.run(
        command,
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
        env=env,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_two_clones_prefixes_then_claim(tmp_path: Path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, hooks, "init", "-b", "main")
    (seed / "README.md").write_text("Example project.\n", encoding="utf-8")
    code, _out, err = invoke(["--root", str(seed), "init"])
    assert code == 0, err
    _git(seed, hooks, "add", "README.md", "cartable")
    _git(seed, hooks, "commit", "-m", "Initial cartable")

    bare = tmp_path / "origin.git"
    alice = tmp_path / "alice"
    bob = tmp_path / "bob"
    _git(tmp_path, hooks, "clone", "--bare", str(seed), str(bare))
    _git(tmp_path, hooks, "clone", str(bare), str(alice))
    _git(tmp_path, hooks, "clone", str(bare), str(bob))

    alice_card = _open(alice, "Alpha task", "a")
    _git(alice, hooks, "add", "cartable")
    _git(alice, hooks, "commit", "-m", "Open a-0001")
    _git(alice, hooks, "push")

    bob_card = _open(bob, "Beta task", "b")
    _git(bob, hooks, "add", "cartable")
    _git(bob, hooks, "commit", "-m", "Open b-0001")
    merged = _git(bob, hooks, "pull", "--no-edit", check=False)
    assert merged.returncode == 0, merged.stderr
    _git(bob, hooks, "push")
    _git(alice, hooks, "pull", "--no-edit")

    assert alice_card.name.startswith("a-0001-")
    assert bob_card.name.startswith("b-0001-")
    assert any(alice.glob("cartable/cards/a-0001-*.md"))
    assert any(alice.glob("cartable/cards/b-0001-*.md"))
    assert any(bob.glob("cartable/cards/a-0001-*.md"))
    assert any(bob.glob("cartable/cards/b-0001-*.md"))
    code, out, err = invoke(["--root", str(alice), "check"])
    assert code == 0, out + err
    code, out, err = invoke(["--root", str(bob), "check"])
    assert code == 0, out + err

    shared = _open(alice, "Shared task")
    shared_id = card_id_from_name(shared.name)
    assert shared_id == "0001"
    code, _out, err = invoke(
        ["--root", str(alice), "status", shared_id, "ready", "--as", "orchestrator"]
    )
    assert code == 0, err
    _git(alice, hooks, "add", "cartable")
    _git(alice, hooks, "commit", "-m", "Open shared card")
    _git(alice, hooks, "push")
    _git(bob, hooks, "pull", "--no-edit")

    code, _out, err = invoke(
        ["--root", str(alice), "claim", shared_id, "--owner", "alice"]
    )
    assert code == 0, err
    _git(alice, hooks, "add", "cartable")
    _git(alice, hooks, "commit", "-m", "Alice claims the shared card")
    _git(alice, hooks, "push")

    code, _out, err = invoke(
        ["--root", str(bob), "claim", shared_id, "--owner", "bob"]
    )
    assert code == 0, err
    _git(bob, hooks, "add", "cartable")
    _git(bob, hooks, "commit", "-m", "Bob claims the shared card")
    rejected = _git(bob, hooks, "push", check=False)
    assert rejected.returncode != 0, rejected.stdout + rejected.stderr

    _git(bob, hooks, "fetch", "origin")
    _git(bob, hooks, "reset", "--hard", "origin/main")
    code, _out, err = invoke(
        ["--root", str(bob), "claim", shared_id, "--owner", "bob"]
    )
    assert code != 0
    assert "alice" in err
    owned = load_document(next(bob.glob("cartable/cards/0001-*.md")))
    assert owned.value("owner") == "alice"
