"""Lint cards. Findings are ``path:line: message`` and a non-zero exit."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cartable_cli.cards import (
    STATES,
    card_id_from_name,
    grant_value_ok,
    has_content,
    is_granted,
    is_positive_grant,
    iter_receipts,
    load_document,
    memory_ok,
    section_info,
    verifier_yes_after_last_worker,
)
from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import Document


@dataclass
class Finding:
    path: Path
    line: int
    message: str

    def format(self, project: Path) -> str:
        try:
            shown = self.path.resolve().relative_to(project.resolve()).as_posix()
        except ValueError:
            shown = self.path.as_posix()
        return f"{shown}:{self.line}: {self.message}"


def done_problems(text: str) -> list[str]:
    doc = Document.parse(text)
    problems: list[str] = []
    if not verifier_yes_after_last_worker(iter_receipts(text)):
        problems.append(
            "no verifier receipt with verified=yes after the last worker receipt"
        )
    if not memory_ok(doc.value("memory", default="")):
        problems.append('memory must be "written: …" or "not needed: …"')
    return problems


def duplicate_findings(paths: list[Path]) -> list[Finding]:
    """Error when two card files carry the same id (filename or frontmatter)."""
    claimed: dict[str, list[tuple[Path, int]]] = {}
    for path in paths:
        idents: dict[str, int] = {}
        parsed = card_id_from_name(path.name)
        if parsed:
            idents[parsed] = 1
        try:
            doc = load_document(path)
        except CartableError:
            doc = None
        if doc is not None:
            front = doc.value("id", default=None)
            scalar = doc.scalar("id")
            if isinstance(front, str) and front.strip():
                line = scalar.line + 1 if scalar is not None else 1
                idents[front.strip()] = line
        for ident, line in idents.items():
            claimed.setdefault(ident, []).append((path, line))

    findings: list[Finding] = []
    for ident in sorted(claimed):
        places = claimed[ident]
        files = []
        for path, _line in places:
            if path not in files:
                files.append(path)
        if len(files) < 2:
            continue
        names = ", ".join(sorted(path.name for path in files))
        reported: set[Path] = set()
        for path, line in places:
            if path in reported:
                continue
            reported.add(path)
            findings.append(
                Finding(path, line, f"duplicate card id {ident!r}: {names}")
            )
    return findings


def check_text(
    path: Path, text: str, approvers: set[str] | None = None
) -> list[Finding]:
    try:
        doc = Document.parse(text)
    except CartableError as exc:
        return [Finding(path, 1, str(exc))]

    findings: list[Finding] = []
    status_field = doc.scalar("status")
    if status_field is None or status_field.is_map:
        findings.append(Finding(path, 1, "missing required field 'status'"))
        status = None
    else:
        status = str(status_field.value)
        if status not in STATES:
            findings.append(
                Finding(
                    path,
                    status_field.line + 1,
                    f"status {status!r} is not a valid state",
                )
            )

    permissions = doc.scalar("permissions")
    if permissions is None or not permissions.is_map:
        findings.append(Finding(path, 1, "missing required field 'permissions'"))
    else:
        for grant in ("implement", "push", "merge", "deploy", "publish"):
            child = doc.scalar(grant, "permissions")
            if child is None or child.is_map:
                continue
            if not grant_value_ok(child.value):
                findings.append(
                    Finding(
                        path,
                        child.line + 1,
                        f"permission {grant!r} has invalid value {child.value!r}",
                    )
                )

    # Draft cards still need the sections to exist. Emptiness is waived until
    # the card leaves draft; the template placeholders are not content.
    exempt = status == "draft"
    for section, structured in (
        ("Outcome", False),
        ("Scope", True),
        ("Acceptance", True),
    ):
        found = section_info(doc, section)
        if found is None:
            findings.append(Finding(path, 1, f"missing required section '{section}'"))
            continue
        line, body = found
        if not exempt and not has_content(body, structured=structured):
            findings.append(Finding(path, line + 1, f"{section.lower()} is empty"))

    receipts = iter_receipts(text)
    allowed = approvers or set()
    for receipt in receipts:
        line = (receipt.state_line if receipt.state_line is not None else receipt.start) + 1
        for error in receipt.state_errors:
            findings.append(Finding(path, line, error))
        if receipt.role != "human":
            continue
        # Only a Did line counts. Card 0001's historical "- Grants ..." line
        # has no Did, and a grant of `= false` is not an approval.
        if not any(is_positive_grant(did) for did in receipt.dids):
            continue
        who = receipt.who.strip()
        if who == "human" or who in allowed:
            continue
        who_line = (receipt.who_line if receipt.who_line is not None else receipt.start) + 1
        if not who:
            message = "grant receipt does not name an approver in Who"
        else:
            message = (
                f"grant receipt Who {who!r} is not an approver "
                "and is not the historical value 'human'"
            )
        findings.append(Finding(path, who_line, message))

    deploy = doc.value("deploy", "permissions", None)
    if is_granted(deploy):
        rollback = section_info(doc, "Rollback")
        if rollback is None or not has_content(rollback[1], structured=False):
            line = rollback[0] + 1 if rollback is not None else 1
            findings.append(
                Finding(
                    path,
                    line,
                    "deploy is granted but the Rollback section is empty",
                )
            )

    if status == "done":
        if not verifier_yes_after_last_worker(receipts):
            line = status_field.line + 1 if status_field is not None else 1
            findings.append(
                Finding(
                    path,
                    line,
                    "done card: no verifier receipt with verified=yes "
                    "after the last worker receipt",
                )
            )
        if not memory_ok(doc.value("memory", default="")):
            memory = doc.scalar("memory")
            line = memory.line + 1 if memory is not None else 1
            findings.append(
                Finding(
                    path,
                    line,
                    'done card: memory must be "written: …" or "not needed: …"',
                )
            )
    return findings
