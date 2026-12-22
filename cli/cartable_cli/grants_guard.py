"""Cryptographic verification of human permission grants, human receipts, and approvers.

Plain Markdown files in a repository protect against ambiguity and accidental
scope creep, not against an agent with write access to the working tree. This
module closes that gap at level 0 by checking that every commit (and working
tree change) that:

- introduces or alters a granted permission (`permissions.<grant>`),
- re-introduces a previously revoked grant on a merge commit,
- appends or restores a `### Receipt — human` block,
- modifies `## Outcome`, `## Scope`, or (when `deploy` is granted) `## Rollback`
  while a permission grant is active on the card,
- modifies `cartable/approvers.md` (when checking the full cartable), or
- leaves HEAD or the working tree with unparseable card frontmatter (for
  example, duplicate YAML keys or unsupported key syntax)

is cryptographically signed by a trusted key (SSH ``allowed_signers`` or GPG).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from cartable_cli.cards import (
    GRANTS,
    is_granted,
    iter_card_paths,
    iter_receipts,
    matching_cards,
    parse_approvers_text,
    resolve_layout,
    protected_text,
)
from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import Document


@dataclass(frozen=True)
class CardGrantState:
    """Observable permission grants, human receipts, and contract bounds in one card snapshot."""

    grants: dict[str, object]
    human_receipts: tuple[str, ...]
    outcome: str = ""
    scope: str = ""
    rollback: str = ""
    parse_error: str | None = None


@dataclass(frozen=True)
class GrantViolation:
    path: str
    commit: str  # commit SHA, or "WORKTREE"
    reason: str

    def format(self) -> str:
        return f"{self.path} ({self.commit}): {self.reason}"


@dataclass(frozen=True)
class VerifiedGrantEvent:
    path: str
    commit: str
    signer: str
    changes: tuple[str, ...]


@dataclass(frozen=True)
class VerifyReport:
    verified: list[VerifiedGrantEvent]
    violations: list[GrantViolation]

    @property
    def ok(self) -> bool:
        return len(self.violations) == 0


def _git(repo_root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        text=True,
        capture_output=True,
    )
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise CartableError(f"git {' '.join(args)} failed: {msg}")
    return proc


def _git_root(project: Path) -> Path:
    proc = _git(project, "rev-parse", "--show-toplevel", check=False)
    if proc.returncode != 0:
        raise CartableError(f"not a git repository: {project}")
    return Path(proc.stdout.strip()).resolve()


def _is_shallow(repo_root: Path) -> bool:
    proc = _git(repo_root, "rev-parse", "--is-shallow-repository", check=False)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _section_norm(doc: Document, name: str) -> str:
    found = protected_text(doc, name)
    return "" if found is None else found[0].strip()


def extract_grant_state(text: str | None) -> CardGrantState:
    """Parse granted permissions, human receipt blocks, and protected contract sections."""
    if text is None:
        return CardGrantState(grants={}, human_receipts=())
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        doc = Document.parse(normalised)
    except CartableError as exc:
        return CardGrantState(grants={}, human_receipts=(), parse_error=str(exc))

    grants: dict[str, object] = {}
    for name in GRANTS:
        value = doc.value(name, "permissions", default=False)
        if is_granted(value):
            grants[name] = value

    human_blocks: list[str] = []
    for receipt in iter_receipts(normalised):
        if receipt.role != "human":
            continue
        lines = doc.lines[receipt.start : receipt.end]
        while lines and lines[-1] == "":
            lines = lines[:-1]
        human_blocks.append("\n".join(lines))

    return CardGrantState(
        grants=grants,
        human_receipts=tuple(human_blocks),
        outcome=_section_norm(doc, "Outcome"),
        scope=_section_norm(doc, "Scope"),
        rollback=_section_norm(doc, "Rollback"),
    )


def _merge_bases(repo_root: Path, parent_shas: list[str]) -> list[str]:
    if len(parent_shas) < 2:
        return []
    if len(parent_shas) == 2:
        proc = _git(repo_root, "merge-base", "--all", parent_shas[0], parent_shas[1], check=False)
    else:
        proc = _git(repo_root, "merge-base", "--octopus", *parent_shas, check=False)
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _historical_paths(repo_root: Path, rel_posix: str) -> list[str]:
    """Return ``rel_posix`` plus any earlier paths from git renames."""
    proc = _git(
        repo_root,
        "log",
        "--follow",
        "--name-only",
        "--format=",
        "--",
        rel_posix,
        check=False,
    )
    paths: list[str] = [rel_posix]
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            candidate = line.strip()
            if candidate and candidate not in paths:
                paths.append(candidate)
    return paths


def _renamed_from(repo_root: Path, parent: str, commit: str, new_path: str) -> str | None:
    """If ``new_path`` was renamed from another path between ``parent`` and ``commit``, return it."""
    proc = _git(
        repo_root,
        "diff-tree",
        "-r",
        "-M",
        "--name-status",
        "--no-commit-id",
        parent,
        commit,
        check=False,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R") and parts[2] == new_path:
            return parts[1]
    return None


def _read_blob_any(repo_root: Path, rev: str, candidates: list[str]) -> tuple[str | None, str | None]:
    """Return ``(path, blob_text)`` for the first candidate path present in ``rev``."""
    for candidate in candidates:
        blob = _read_blob(repo_root, rev, candidate)
        if blob is not None:
            return candidate, blob
    return None, None


def _nearest_valid_state(
    repo_root: Path,
    start_rev: str,
    candidate_paths: list[str],
    initial_blob: str | None,
) -> CardGrantState:
    """Resolve a parent's grant state, stepping past unparseable typo commits."""
    state = extract_grant_state(initial_blob)
    if state.parse_error is None:
        return state
    # Walk back along first-parent history to find the last parseable state.
    log = _git(
        repo_root,
        "rev-list",
        "--first-parent",
        f"{start_rev}^",
        "--",
        *candidate_paths,
        check=False,
    )
    if log.returncode != 0:
        return CardGrantState(grants={}, human_receipts=())
    for ancestor in log.stdout.splitlines():
        ancestor = ancestor.strip()
        if not ancestor:
            continue
        _, blob = _read_blob_any(repo_root, ancestor, candidate_paths)
        anc_state = extract_grant_state(blob)
        if anc_state.parse_error is None:
            return anc_state
    return CardGrantState(grants={}, human_receipts=())


def _introduced_changes(
    current: CardGrantState,
    parents: list[CardGrantState],
    merge_bases: list[CardGrantState] | None = None,
) -> list[str]:
    """Return descriptions of any protected change requiring a human signature."""
    if current.parse_error is not None:
        return []

    changes: list[str] = []
    if len(parents) <= 1:
        parent = parents[0] if parents else CardGrantState(grants={}, human_receipts=())
        for name, value in sorted(current.grants.items()):
            if parent.grants.get(name) != value:
                changes.append(f"grant {name}={value}")

        for block in sorted(set(current.human_receipts)):
            cur_count = current.human_receipts.count(block)
            if cur_count > parent.human_receipts.count(block):
                first_line = block.splitlines()[0] if block else "### Receipt — human"
                changes.append(f"human receipt ({first_line})")

        if current.grants and parent.grants:
            if current.outcome != parent.outcome:
                changes.append("modified Outcome while grant is active")
            if current.scope != parent.scope:
                changes.append("modified Scope while grant is active")
            if "deploy" in current.grants and current.rollback != parent.rollback:
                changes.append("modified Rollback while deploy grant is active")
        return changes

    # Merge commit (2+ parents): defend against evil merges AND revocation replay.
    mb_list = merge_bases or []
    for name, value in sorted(current.grants.items()):
        if not any(p.grants.get(name) == value for p in parents):
            changes.append(f"grant {name}={value}")
        elif not all(p.grants.get(name) == value for p in parents):
            if any(mb.grants.get(name) == value for mb in mb_list):
                changes.append(f"re-introduced revoked grant {name}={value}")

    for block in sorted(set(current.human_receipts)):
        cur_count = current.human_receipts.count(block)
        max_parent = max(p.human_receipts.count(block) for p in parents)
        min_parent = min(p.human_receipts.count(block) for p in parents)
        first_line = block.splitlines()[0] if block else "### Receipt — human"
        if cur_count > max_parent:
            changes.append(f"human receipt ({first_line})")
        elif cur_count > min_parent and any(
            mb.human_receipts.count(block) >= cur_count for mb in mb_list
        ):
            changes.append(f"re-introduced removed human receipt ({first_line})")

    if current.grants:
        if current.outcome not in {p.outcome for p in parents}:
            changes.append("modified Outcome while grant is active")
        if current.scope not in {p.scope for p in parents}:
            changes.append("modified Scope while grant is active")
        if "deploy" in current.grants and current.rollback not in {p.rollback for p in parents}:
            changes.append("modified Rollback while deploy grant is active")

    return changes


def _approvers_changes(
    current: frozenset[str] | None,
    parents: list[frozenset[str] | None],
    merge_bases: list[frozenset[str] | None] | None = None,
) -> list[str]:
    """Return descriptions of any change to ``cartable/approvers.md`` requiring a signature."""
    if len(parents) <= 1:
        parent = parents[0] if parents else None
        if current == parent:
            return []
        if parent is None and current is not None:
            return ["created approvers.md"]
        if parent is not None and current is None:
            return ["deleted approvers.md"]
        return ["modified approvers.md"]

    mb_list = merge_bases or []
    if current not in parents:
        return ["modified approvers.md in merge"]
    if len(set(parents)) > 1 and current in mb_list:
        return ["reverted approvers.md change in merge"]
    return []


def _read_blob(repo_root: Path, rev: str, rel_posix: str) -> str | None:
    proc = _git(repo_root, "show", f"{rev}:{rel_posix}", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def _verify_commit_signature(
    repo_root: Path,
    commit: str,
    allowed_signers: Path | None,
) -> tuple[bool, str, str]:
    """Return ``(ok, signer_identity, detail)`` using ``git verify-commit``."""
    cfg_args: list[str] = []
    if allowed_signers is not None:
        cfg_args = ["-c", f"gpg.ssh.allowedSignersFile={allowed_signers}"]

    verify = _git(repo_root, *cfg_args, "verify-commit", commit, check=False)
    meta = _git(
        repo_root,
        *cfg_args,
        "log",
        "-1",
        "--format=%G?%x09%GS",
        commit,
        check=False,
    )
    code = ""
    signer = ""
    if meta.returncode == 0 and meta.stdout:
        parts = meta.stdout.rstrip("\r\n").split("\t", 1)
        code = parts[0].strip()
        signer = parts[1].strip() if len(parts) > 1 else ""

    if verify.returncode == 0 and code == "G":
        return True, signer or "verified", ""

    detail = (verify.stderr or verify.stdout).strip().splitlines()
    summary = detail[0] if detail else f"signature status={code or 'unknown'}"
    if code == "N":
        return False, "", "commit is unsigned"
    if code == "U":
        return False, signer, f"signature valid for {signer or 'key'} but not trusted ({summary})"
    return False, signer, f"signature rejected (status={code or 'none'}): {summary}"


def _verify_approvers_file(
    repo_root: Path,
    cartable: Path,
    rev_range: str,
    has_head: bool,
    signers_path: Path | None,
    verified: list[VerifiedGrantEvent],
    violations: list[GrantViolation],
) -> None:
    approvers_path = cartable / "approvers.md"
    try:
        rel_posix = approvers_path.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return

    if has_head:
        log = _git(
            repo_root,
            "rev-list",
            "--full-history",
            "--reverse",
            rev_range,
            "--",
            rel_posix,
            check=False,
        )
        commits = [line.strip() for line in log.stdout.splitlines() if line.strip()]
        for commit in commits:
            cur = parse_approvers_text(_read_blob(repo_root, commit, rel_posix))
            parents_raw = _git(
                repo_root, "rev-list", "--parents", "-n", "1", commit
            ).stdout.strip().split()
            parent_shas = parents_raw[1:]
            parent_states = [
                parse_approvers_text(_read_blob(repo_root, p, rel_posix))
                for p in parent_shas
            ]
            mb_states = [
                parse_approvers_text(_read_blob(repo_root, mb, rel_posix))
                for mb in _merge_bases(repo_root, parent_shas)
            ]
            changes = _approvers_changes(cur, parent_states, mb_states)
            if not changes:
                continue
            ok, signer, reason = _verify_commit_signature(repo_root, commit, signers_path)
            if ok:
                verified.append(
                    VerifiedGrantEvent(
                        path=rel_posix,
                        commit=commit[:12],
                        signer=signer,
                        changes=tuple(changes),
                    )
                )
            else:
                violations.append(
                    GrantViolation(
                        path=rel_posix,
                        commit=commit[:12],
                        reason=f"{', '.join(changes)} — {reason}",
                    )
                )

    disk_text = approvers_path.read_text(encoding="utf-8") if approvers_path.is_file() else None
    disk_approvers = parse_approvers_text(disk_text)
    head_approvers = (
        parse_approvers_text(_read_blob(repo_root, "HEAD", rel_posix))
        if has_head
        else None
    )
    dirty_changes = _approvers_changes(disk_approvers, [head_approvers])
    if dirty_changes:
        violations.append(
            GrantViolation(
                path=rel_posix,
                commit="WORKTREE",
                reason=(
                    f"{', '.join(dirty_changes)} — uncommitted change in working tree "
                    "(must be in a signed commit)"
                ),
            )
        )


def verify_grants(
    *,
    root: str | None = None,
    card_id: str | None = None,
    base: str | None = None,
    allowed_signers: str | None = None,
    allow_in_repo_signers: bool = False,
    layout: tuple[Path, Path] | None = None,
) -> VerifyReport:
    """Verify cryptographic signatures on all commits introducing grants or human receipts.

    ``layout`` is an already resolved project root and board directory. It wins
    over ``root``, which could resolve to another board of the same project.
    """
    project, cartable = layout if layout is not None else resolve_layout(root)
    repo_root = _git_root(project)
    cards_dir = cartable / "cards"
    if not cards_dir.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")

    if _is_shallow(repo_root):
        raise CartableError(
            "shallow git clone detected; verify-grants requires full history "
            "(for example, fetch-depth: 0 in actions/checkout)"
        )

    signers_path: Path | None = None
    if allowed_signers is not None:
        signers_path = Path(allowed_signers).expanduser().resolve()
        if not signers_path.is_file():
            raise CartableError(f"allowed-signers file not found: {signers_path}")
        if not allow_in_repo_signers:
            try:
                signers_path.relative_to(repo_root)
            except ValueError:
                pass
            else:
                raise CartableError(
                    "refusing --allowed-signers inside the repository "
                    "(an agent with write access could add its own key); "
                    "keep the file outside the repo or pass --allow-in-repo-signers"
                )

    paths = matching_cards(cartable, card_id) if card_id else iter_card_paths(cards_dir)

    has_head = _git(repo_root, "rev-parse", "--verify", "HEAD", check=False).returncode == 0
    rev_range = f"{base}..HEAD" if base else "HEAD"
    if base:
        check_base = _git(repo_root, "rev-parse", "--verify", base, check=False)
        if check_base.returncode != 0:
            raise CartableError(f"unknown base ref: {base}")

    verified: list[VerifiedGrantEvent] = []
    violations: list[GrantViolation] = []

    for path in paths:
        try:
            rel_posix = path.resolve().relative_to(repo_root).as_posix()
        except ValueError as exc:
            raise CartableError(f"card is outside git repository: {path}") from exc

        # 1. Check git history commits touching this card (including prior renamed paths).
        if has_head:
            all_paths = _historical_paths(repo_root, rel_posix)
            log = _git(
                repo_root,
                "rev-list",
                "--full-history",
                "--reverse",
                rev_range,
                "--",
                *all_paths,
                check=False,
            )
            commits = [line.strip() for line in log.stdout.splitlines() if line.strip()]
            for commit in commits:
                cur_path, cur_blob = _read_blob_any(repo_root, commit, all_paths)
                cur_state = extract_grant_state(cur_blob)
                parents_raw = _git(
                    repo_root, "rev-list", "--parents", "-n", "1", commit
                ).stdout.strip().split()
                parent_shas = parents_raw[1:]
                parent_states: list[CardGrantState] = []
                for p in parent_shas:
                    p_blob: str | None = None
                    if cur_path is not None:
                        p_blob = _read_blob(repo_root, p, cur_path)
                        if p_blob is None:
                            old_path = _renamed_from(repo_root, p, commit, cur_path)
                            if old_path is not None:
                                p_blob = _read_blob(repo_root, p, old_path)
                    else:
                        _, p_blob = _read_blob_any(repo_root, p, all_paths)
                    parent_states.append(
                        _nearest_valid_state(repo_root, p, all_paths, p_blob)
                    )

                mb_states = [
                    _nearest_valid_state(
                        repo_root, mb, all_paths, _read_blob_any(repo_root, mb, all_paths)[1]
                    )
                    for mb in _merge_bases(repo_root, parent_shas)
                ]
                changes = _introduced_changes(cur_state, parent_states, mb_states)
                if not changes:
                    continue
                ok, signer, reason = _verify_commit_signature(
                    repo_root, commit, signers_path
                )
                shown_path = cur_path or rel_posix
                if ok:
                    verified.append(
                        VerifiedGrantEvent(
                            path=shown_path,
                            commit=commit[:12],
                            signer=signer,
                            changes=tuple(changes),
                        )
                    )
                else:
                    violations.append(
                        GrantViolation(
                            path=shown_path,
                            commit=commit[:12],
                            reason=f"{', '.join(changes)} — {reason}",
                        )
                    )

            # Fail closed if HEAD itself has unparseable card frontmatter.
            head_state = extract_grant_state(_read_blob(repo_root, "HEAD", rel_posix))
            if head_state.parse_error is not None:
                violations.append(
                    GrantViolation(
                        path=rel_posix,
                        commit="HEAD",
                        reason=f"invalid frontmatter: {head_state.parse_error}",
                    )
                )
        else:
            head_state = CardGrantState(grants={}, human_receipts=())

        # 2. Fail closed on uncommitted protected edits or broken frontmatter in the working tree.
        disk_text = path.read_text(encoding="utf-8")
        disk_state = extract_grant_state(disk_text)
        if disk_state.parse_error is not None:
            violations.append(
                GrantViolation(
                    path=rel_posix,
                    commit="WORKTREE",
                    reason=f"invalid frontmatter: {disk_state.parse_error}",
                )
            )
            continue
        dirty_changes = _introduced_changes(disk_state, [head_state])
        if dirty_changes:
            violations.append(
                GrantViolation(
                    path=rel_posix,
                    commit="WORKTREE",
                    reason=(
                        f"{', '.join(dirty_changes)} — uncommitted change in working tree "
                        "(must be in a signed commit)"
                    ),
                )
            )

    # 3. Protect cartable/approvers.md on full-cartable checks.
    if card_id is None:
        _verify_approvers_file(
            repo_root,
            cartable,
            rev_range,
            has_head,
            signers_path,
            verified,
            violations,
        )

    return VerifyReport(verified=verified, violations=violations)
