"""Lint cards. Findings are ``path:line: message`` and a non-zero exit."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cartable_cli.cards import (
    STATES,
    card_id_from_name,
    comment_integrity_problems,
    decide_evidence,
    duplicate_section_problems,
    grant_value_ok,
    has_content,
    is_granted,
    is_positive_grant,
    iter_receipts,
    parse_candidate,
    records_grant,
    load_document,
    memory_ok,
    rollback_problem,
    section_info,
    self_closing_problem,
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


def _schema_line(doc: Document, problem: str) -> int:
    key = "delivery" if problem.startswith("delivery") else "evidence"
    item = doc.scalar(key)
    if item is None:
        return 1
    return item.line + 1


def done_problems(text: str, *, strict_session: bool = False) -> list[str]:
    doc = Document.parse(text)
    receipts = iter_receipts(text)
    decision = decide_evidence(doc, receipts, strict_session=strict_session)
    problems = list(decision.problems)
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
    path: Path,
    text: str,
    approvers: set[str] | None = None,
    *,
    strict_session: bool = False,
) -> list[Finding]:
    try:
        doc = Document.parse(text)
    except CartableError as exc:
        msg = str(exc)
        line = 1
        if "(line " in msg and msg.endswith(")"):
            try:
                line = int(msg.rsplit("(line ", 1)[1][:-1])
            except ValueError:
                line = 1
        return [Finding(path, line, msg)]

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
                    "status is not a valid state",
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

    for c_line, c_msg in comment_integrity_problems(text):
        findings.append(Finding(path, c_line, c_msg))

    for section_line, section_message in duplicate_section_problems(text):
        findings.append(Finding(path, section_line, section_message))

    receipts = iter_receipts(text)
    for receipt in receipts:
        line = (receipt.state_line if receipt.state_line is not None else receipt.start) + 1
        for error in receipt.state_errors:
            findings.append(Finding(path, line, error))
        for binding_line, binding_message in receipt.binding_errors:
            findings.append(Finding(path, binding_line + 1, binding_message))
        # Without cartable/approvers.md, Who stays free text, as before.
        if approvers is None or receipt.role != "human":
            continue
        # Only a Did line counts. Card 0001's historical "- Grants ..." line
        # has no Did, and a grant of `= false` is not an approval.
        if not any(is_positive_grant(did) for did in receipt.dids):
            continue
        who = receipt.who.strip()
        if who == "human" or who in approvers:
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
        rollback = rollback_problem(doc)
        if rollback is not None:
            findings.append(
                Finding(path, rollback[0] + 1, f"deploy is granted but {rollback[1]}")
            )

    decision = decide_evidence(doc, receipts, strict_session=strict_session)
    if status == "done":
        line = status_field.line + 1 if status_field is not None else 1
        already_reported = {error for receipt in receipts for error in receipt.state_errors}
        already_reported.update(
            binding_message
            for receipt in receipts
            for _binding_line, binding_message in receipt.binding_errors
        )
        already_reported.update(
            section_message
            for _section_line, section_message in duplicate_section_problems(text)
        )
        already_reported.update(
            message for _comment_line, message in comment_integrity_problems(text)
        )
        for problem in decision.problems:
            if problem in already_reported:
                continue
            findings.append(Finding(path, line, f"done card: {problem}"))
        if not memory_ok(doc.value("memory", default="")):
            memory = doc.scalar("memory")
            mem_line = memory.line + 1 if memory is not None else 1
            findings.append(
                Finding(
                    path,
                    mem_line,
                    'done card: memory must be "written: …" or "not needed: …"',
                )
            )
    else:
        for problem in decision.schema_problems:
            findings.append(Finding(path, _schema_line(doc, problem), problem))
    return findings


def closing_notes(path: Path, text: str) -> list[Finding]:
    """Done cards closed by the session that did the work. A warning, not an error."""
    try:
        doc = Document.parse(text)
    except CartableError:
        return []
    status = doc.scalar("status")
    if status is None or status.is_map or str(status.value) != "done":
        return []
    problem = self_closing_problem(iter_receipts(text))
    if problem is None:
        return []
    return [Finding(path, status.line + 1, f"done card: {problem}")]


def publication_notes(path: Path, text: str) -> list[Finding]:
    """Worker delivery needs an earlier, independent verdict on its exact result.

    This is visibility into receipts, not proof of an external effect or a new
    permission gate. A later verifier cannot retrospectively clear a warning.
    """
    receipts = iter_receipts(text)
    notes: list[Finding] = []
    for index, receipt in enumerate(receipts):
        if receipt.role != "worker" or records_grant(receipt):
            continue
        effects = [key for key in ("published", "deployed") if receipt.state.get(key) == "yes"]
        if not effects:
            continue
        candidate = parse_candidate(receipt.result)
        worker_session = receipt.session.casefold()
        accepted = False
        if candidate is not None and not receipt.binding_errors and worker_session:
            for previous in reversed(receipts[:index]):
                if previous.role != "verifier" or records_grant(previous):
                    continue
                if parse_candidate(previous.base) != candidate:
                    continue
                if previous.state.get("verified") not in {"yes", "failed"}:
                    continue
                verifier_session = previous.session.casefold()
                accepted = (
                    previous.state.get("verified") == "yes"
                    and not previous.state_errors
                    and not previous.binding_errors
                    and verifier_session not in {"", "same", "self", worker_session}
                )
                break
        if not accepted:
            line = (receipt.state_line if receipt.state_line is not None else receipt.start) + 1
            for effect in effects:
                notes.append(Finding(path, line, f"worker receipt has {effect}=yes without earlier independent verification of its Result"))
    return notes
