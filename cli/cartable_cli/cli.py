"""Argument parsing and the cartable commands."""

from __future__ import annotations

import argparse
import json
import os
import sys

from cartable_cli import __version__
from cartable_cli.cards import (
    GRANTS,
    ROLES,
    STATES,
    WHO_MAY_SET,
    card_id_from_name,
    closing_warning,
    decide_evidence,
    display_path,
    filename_title,
    find_card,
    grant_did,
    is_granted,
    iter_card_paths,
    iter_receipts,
    load_approvers,
    load_document,
    matching_cards,
    next_id,
    one_line,
    owner_name,
    parse_delivery_arg,
    parse_grant,
    parse_state_arg,
    read_text,
    render_receipt,
    resolve_layout,
    rollback_problem,
    save_document,
    set_owner,
    slugify,
    today,
    update_card,
    validate_prefix,
)
from cartable_cli.check import (
    Finding,
    check_text,
    closing_notes,
    done_problems,
    duplicate_findings,
    publication_notes,
)
from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import Document
from cartable_cli.grants_guard import verify_grants
from cartable_cli.receipts import (
    REFUSED_EXIT,
    ReceiptRefused,
    build_request,
    creation_lock,
    init_cartable,
    lookup_payload,
    mutate_card,
    receipt_payload,
    receipt_results,
    record_receipt,
    revision_of,
    validate_key,
    validate_revision,
)
from cartable_cli.stats import compute_stats, format_stats_table


def build_parser() -> argparse.ArgumentParser:
    # Subparsers repeat --root with SUPPRESS so `cartable --root DIR cmd`
    # is not overwritten by the subparser default. `cartable cmd --root DIR`
    # still sets it.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--root",
        default=argparse.SUPPRESS,
        help="project root that contains cartable/, or the cartable/ directory itself",
    )
    parser = argparse.ArgumentParser(
        prog="cartable",
        description=(
            "Apply the Cartable level-0 contract to Markdown cards "
            f"(cartable-cli {__version__})."
        ),
    )
    parser.add_argument(
        "--root",
        default=None,
        help="project root that contains cartable/, or the cartable/ directory itself",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser(
        "init",
        parents=[common],
        help="create cartable/cards/_template.md and cartable/memory/decisions.md",
    )
    init.set_defaults(func=cmd_init)

    open_card = sub.add_parser(
        "open",
        parents=[common],
        help="create the next card from the template",
    )
    open_card.add_argument("--title", required=True, help="card title, used in the file name")
    open_card.add_argument("--outcome", help="observable result, written into Outcome")
    open_card.add_argument(
        "--prefix",
        default=None,
        help="personal id prefix [a-z][a-z0-9]{0,7}; "
        "overrides CARTABLE_ID_PREFIX; numbers <prefix>-0001 apart from 0001",
    )
    open_card.set_defaults(func=cmd_open)

    update = sub.add_parser(
        "update",
        parents=[common],
        help="update non-permission fields and sections of a card",
    )
    update.add_argument("card_id")
    update.add_argument("--title", default=None, help="card title")
    update.add_argument("--repo", default=None, help="repository name or path")
    update.add_argument("--base", default=None, help="base branch or commit")
    update.add_argument("--budget", default=None, help="time or retry budget")
    update.add_argument(
        "--memory",
        default=None,
        help='"written: <link>" or "not needed: <reason>" (empty string clears it)',
    )
    update.add_argument("--role-orchestrator", default=None, help="roles.orchestrator")
    update.add_argument("--role-planner", default=None, help="roles.planner")
    update.add_argument("--role-worker", default=None, help="roles.worker")
    update.add_argument("--role-verifier", default=None, help="roles.verifier")
    update.add_argument("--outcome", default=None, help="replace the Outcome section")
    update.add_argument("--scope", default=None, help="replace the Scope section")
    update.add_argument("--acceptance", default=None, help="replace the Acceptance section")
    update.add_argument("--context", default=None, help="replace the Context section")
    update.add_argument("--rollback", default=None, help="replace the Rollback section")
    update.add_argument(
        "--decision",
        default=None,
        help="append a dated entry to the Decisions section",
    )
    update.add_argument(
        "--evidence",
        default=None,
        help="set evidence mode; the only accepted value is strict",
    )
    update.add_argument(
        "--delivery",
        default=None,
        help="merge|deploy|publish=required|n/a, comma-separated",
    )
    update.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show; refuse the write with exit 3 if the card changed",
    )
    update.set_defaults(func=cmd_update)

    listing = sub.add_parser("list", parents=[common], help="list card id, status, and title")
    listing.add_argument("--status", choices=STATES, help="keep cards in this state")
    listing.set_defaults(func=cmd_list)

    show = sub.add_parser("show", parents=[common], help="show frontmatter and the last receipt")
    show.add_argument("card_id")
    show.set_defaults(func=cmd_show)

    receipt = sub.add_parser(
        "receipt",
        parents=[common],
        help="append a receipt in the contract section 5 format",
    )
    receipt.add_argument("card_id")
    receipt.add_argument("--role", required=True, choices=ROLES)
    receipt.add_argument("--who", required=True, help="harness, model, or person, as observed")
    receipt.add_argument(
        "--session",
        default="",
        help="optional session or thread id to prove verification ran in a separate session",
    )
    receipt.add_argument("--base", default="", help="branch or commit the work started from")
    receipt.add_argument("--result", default="", help="commit, pull request, or artifact")
    receipt.add_argument("--did", default="", help="what changed, in one or two lines")
    receipt.add_argument("--checks", default="", help="command and result")
    receipt.add_argument(
        "--state",
        default=None,
        help="implemented=…,verified=…,published=…,deployed=… "
        "and optional merged=… "
        "(yes|no|failed|unknown|n/a; omitted historical keys default to unknown; "
        "merged is written only when provided)",
    )
    receipt.add_argument("--unknown", default="", help="what was not measured")
    receipt.add_argument("--limits", default="", help="limits and follow-ups")
    receipt.add_argument(
        "--pin-contract",
        action="store_true",
        help="write Contract as the SHA-256 of the current Scope and Acceptance",
    )
    receipt.add_argument(
        "--idempotency-key",
        default=None,
        help="optional key, stable per card; an identical retry replays the recorded "
        "receipt without writing, a different request with the same key is refused",
    )
    receipt.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show or receipt-lookup; refuse a new write if the card changed",
    )
    receipt.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="print the result object (outcome written or replayed, revision) as JSON",
    )
    receipt.set_defaults(func=cmd_receipt)

    lookup = sub.add_parser(
        "receipt-lookup",
        parents=[common],
        help="report whether an idempotency key is recorded on a card; does not write",
    )
    lookup.add_argument("card_id")
    lookup.add_argument("--idempotency-key", required=True, help="key to look up")
    lookup.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="output the lookup object as JSON",
    )
    lookup.set_defaults(func=cmd_receipt_lookup)

    export = sub.add_parser(
        "receipt-export",
        parents=[common],
        help="print shareable receipt results as JSON (closed values only); does not write",
    )
    export.add_argument("card_id", nargs="?", help="one card; default is every card")
    export.set_defaults(func=cmd_receipt_export)

    grant = sub.add_parser(
        "grant",
        parents=[common],
        help="set a permission and append a human receipt",
    )
    grant.add_argument("card_id")
    grant.add_argument(
        "grant",
        help="implement|push|merge|deploy|publish=true|false|<sha>",
    )
    grant.add_argument(
        "--by",
        default=None,
        help="approver name; required when cartable/approvers.md exists",
    )
    grant.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show; refuse the write with exit 3 if the card changed",
    )
    grant.set_defaults(func=cmd_grant)

    status = sub.add_parser("status", parents=[common], help="move a card to a contract state")
    status.add_argument("card_id")
    status.add_argument("state", choices=STATES)
    status.add_argument("--as", dest="role", required=True, choices=ROLES)
    status.add_argument(
        "--strict-session",
        action="store_true",
        help="require explicit, distinct '- Session:' ids on worker and verifier receipts for "
        "done, and refuse when the worker's session also closes",
    )
    status.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show; refuse the write with exit 3 if the card changed",
    )
    status.set_defaults(func=cmd_status)

    claim = sub.add_parser(
        "claim",
        parents=[common],
        help="record who drives a card and move ready to in_progress",
    )
    claim.add_argument("card_id")
    claim.add_argument("--owner", required=True, help="person claiming the card")
    claim.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show; refuse the write with exit 3 if the card changed",
    )
    claim.set_defaults(func=cmd_claim)

    release = sub.add_parser(
        "release",
        parents=[common],
        help="clear owner; only the current owner can release",
    )
    release.add_argument("card_id")
    release.add_argument("--owner", required=True, help="current owner")
    release.add_argument(
        "--expect-revision",
        default=None,
        help="optional revision from show; refuse the write with exit 3 if the card changed",
    )
    release.set_defaults(func=cmd_release)

    check = sub.add_parser(
        "check",
        parents=[common],
        help="lint cards; exit non-zero and print file:line on error",
    )
    check.add_argument("card_id", nargs="?", help="one card; default is every card")
    check.add_argument(
        "--strict-session",
        action="store_true",
        help="require explicit, distinct '- Session:' ids on worker and verifier receipts for "
        "done cards, and fail when the worker's session also closed",
    )
    check.set_defaults(func=cmd_check)

    guidance = argparse.ArgumentParser(add_help=False)
    guidance.add_argument("card_id")
    guidance.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="output the stable guidance object as JSON",
    )
    guidance.add_argument(
        "--strict-session",
        action="store_true",
        help="require explicit, distinct '- Session:' ids on worker and verifier receipts, "
        "and block when the worker's session also closed",
    )
    nxt = sub.add_parser(
        "next",
        parents=[common, guidance],
        help="print the next step for a card; does not run it",
    )
    nxt.set_defaults(func=cmd_guidance)
    explain = sub.add_parser(
        "explain",
        parents=[common, guidance],
        help="print why the card is in its current evidence state; does not write",
    )
    explain.set_defaults(func=cmd_guidance)

    vgrants = sub.add_parser(
        "verify-grants",
        parents=[common],
        help="verify cryptographic git signatures on commits that add grants, human receipts, or approver edits",
    )
    vgrants.add_argument("card_id", nargs="?", help="one card; default is every card")
    vgrants.add_argument(
        "--base",
        default=None,
        help="only inspect commits in <base>..HEAD (plus working tree)",
    )
    vgrants.add_argument(
        "--allowed-signers",
        default=None,
        help="SSH allowed_signers file kept outside the repository (uses GPG keyring if omitted)",
    )
    vgrants.add_argument(
        "--allow-in-repo-signers",
        action="store_true",
        help="allow --allowed-signers inside the repo (unsafe if agents can edit it)",
    )
    vgrants.set_defaults(func=cmd_verify_grants)

    stats = sub.add_parser(
        "stats",
        parents=[common],
        help="print field-report counts from cartable/cards/ (counts only by default)",
    )
    stats.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="output machine-readable JSON",
    )
    stats.add_argument(
        "--by-worker",
        action="store_true",
        help="include per-worker scorecards (first-pass acceptance and verified pass/fail counts)",
    )
    stats.set_defaults(func=cmd_stats)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return 0 if code is None else int(code)
    try:
        code = args.func(args)
    except CartableError as exc:
        print(exc, file=sys.stderr)
        return exc.code or 1
    return 0 if code is None else code


def cmd_init(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    template = cartable / "cards" / "_template.md"
    decisions = cartable / "memory" / "decisions.md"
    template_status, decisions_status = init_cartable(cartable)
    print(f"{template_status} {display_path(template)}")
    print(f"{decisions_status} {display_path(decisions)}")


def cmd_open(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    cards = cartable / "cards"
    template = cards / "_template.md"
    if not template.is_file():
        raise CartableError("missing cartable/cards/_template.md; run cartable init")
    title = one_line(args.title)
    if not title:
        raise CartableError("title must contain at least one letter or digit")
    prefix = open_prefix(args.prefix)
    with creation_lock(cards):
        card_id = next_id(cards, prefix)
        path = cards / f"{card_id}-{slugify(title)}.md"
        if path.exists():
            raise CartableError(f"card file already exists: {path.name}")
        doc = load_document(template)
        doc.set_scalar("id", card_id)
        doc.set_scalar("status", "draft")
        doc.insert_top_level("title", title, after="id")
        if args.outcome is not None:
            outcome = one_line(args.outcome)
            if not outcome:
                raise CartableError("outcome is empty")
            doc.set_section("Outcome", outcome)
        try:
            save_document(doc, path)
        except OSError as exc:
            raise CartableError(
                f"cannot write {path.name}: {exc.strerror or 'write failed'}"
            ) from exc
    print(display_path(path))


def cmd_update(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    roles: dict[str, str] = {}
    for key, attr in (
        ("orchestrator", "role_orchestrator"),
        ("planner", "role_planner"),
        ("worker", "role_worker"),
        ("verifier", "role_verifier"),
    ):
        val = getattr(args, attr)
        if val is not None:
            roles[key] = val
    delivery = None
    if args.delivery is not None:
        delivery = parse_delivery_arg(args.delivery)

    def _apply(doc: Document) -> list[str]:
        return update_card(
            doc,
            title=args.title,
            repo=args.repo,
            base=args.base,
            budget=args.budget,
            memory=args.memory,
            roles=roles or None,
            outcome=args.outcome,
            scope=args.scope,
            acceptance=args.acceptance,
            context=args.context,
            rollback=args.rollback,
            decision=args.decision,
            evidence=args.evidence,
            delivery=delivery,
            day=today(),
        )

    mutate_card(
        path,
        _apply,
        action="update",
        expect_revision=args.expect_revision,
    )
    print(display_path(path))


def cmd_list(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    cards = cartable / "cards"
    if not cards.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")
    rows: list[tuple[str, str, str]] = []
    for path in iter_card_paths(cards):
        doc = load_document(path)
        status = str(doc.value("status", default=""))
        if args.status and status != args.status:
            continue
        title = doc.value("title", default=None)
        if not isinstance(title, str) or not title.strip():
            title = filename_title(path)
        card_id = doc.value("id", default="")
        if not isinstance(card_id, str) or not card_id.strip():
            card_id = card_id_from_name(path.name) or path.stem.split("-", 1)[0]
        rows.append((str(card_id), status, one_line(title)))
    for card_id, status, title in rows:
        print(f"{card_id}\t{status}\t{title}")


def cmd_show(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    text = read_text(path)
    doc = Document.parse(text, path)
    title = doc.value("title", default=None)
    if not isinstance(title, str) or not title.strip():
        title = filename_title(path)
    print(f"id: {doc.value('id', default='')}")
    print(f"title: {title}")
    print(f"status: {doc.value('status', default='')}")
    print(f"owner: {doc.value('owner', default='')}")
    print(f"repo: {doc.value('repo', default='')}")
    print(f"base: {doc.value('base', default='')}")
    print(f"memory: {doc.value('memory', default='')}")
    print(f"revision: {revision_of(text)}")
    print("permissions:")
    for grant in GRANTS:
        print(f"  {grant}: {_display(doc.value(grant, 'permissions', default=''))}")
    print()
    receipts = iter_receipts(doc.text())
    if not receipts:
        print("last receipt: none")
        return
    last = receipts[-1]
    print("last receipt:")
    body = doc.lines[last.start : last.end]
    while body and body[-1] == "":
        body = body[:-1]
    print("\n".join(body))


def cmd_receipt(args: argparse.Namespace) -> None:
    who = one_line(args.who)
    if not who:
        raise CartableError("who is empty")
    state = parse_state_arg(args.state)
    key = validate_key(args.idempotency_key) if args.idempotency_key is not None else None
    expect = (
        validate_revision(args.expect_revision) if args.expect_revision is not None else None
    )
    request = build_request(
        role=args.role,
        who=who,
        session=args.session,
        base=args.base,
        result=args.result,
        did=args.did,
        checks=args.checks,
        state=state,
        unknown=args.unknown,
        limits=args.limits,
        pin_contract=args.pin_contract,
    )
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    try:
        written = record_receipt(
            path,
            request,
            day=today(),
            card_id=args.card_id,
            key=key,
            expect_revision=expect,
        )
    except ReceiptRefused as exc:
        if args.as_json:
            print(json.dumps(exc.to_payload(), indent=2, ensure_ascii=False))
        raise
    if args.as_json:
        print(
            json.dumps(
                receipt_payload(written, display_path(path)), indent=2, ensure_ascii=False
            )
        )
        return
    print(display_path(path))


def cmd_receipt_lookup(args: argparse.Namespace) -> int:
    key = validate_key(args.idempotency_key)
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    payload = lookup_payload(path, key, card_id=args.card_id, shown_path=display_path(path))
    if args.as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"card_id: {payload['card_id']}")
        print(f"status: {payload['status']}")
        print(f"revision: {payload['revision']}")
        if payload["status"] == "recorded":
            print(f"role: {payload['role']}")
            print(f"date: {payload['date']}")
            print("receipt:")
            print(payload["receipt"])
    return REFUSED_EXIT if payload["status"] == "uncertain" else 0


def cmd_receipt_export(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    report = receipt_results(cartable, args.card_id or None)
    print(json.dumps(report, indent=2, ensure_ascii=False))


def cmd_grant(args: argparse.Namespace) -> None:
    name, value = parse_grant(args.grant)
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    who = grant_who(cartable, args.by)

    def _apply(doc: Document) -> None:
        if name == "deploy" and is_granted(value):
            rollback = rollback_problem(doc)
            if rollback is not None:
                raise CartableError(
                    f"refusing deploy: write the Rollback section first ({rollback[1]})"
                )
        doc.set_scalar(name, value, parent="permissions")
        result = value if isinstance(value, str) else ""
        block = render_receipt(
            role="human",
            who=who,
            base="",
            result=result,
            did=grant_did(name, value),
            checks="",
            state=parse_state_arg(None),
            unknown="",
            limits="",
            day=today(),
        )
        doc.append_to_section("Receipts", block)

    mutate_card(
        path,
        _apply,
        action="grant",
        expect_revision=args.expect_revision,
    )
    print(display_path(path))


def cmd_status(args: argparse.Namespace) -> None:
    allowed = WHO_MAY_SET[args.state]
    if args.role not in allowed:
        if args.state == "done":
            raise CartableError(
                "refusing done: only the orchestrator can move a card to done "
                f"(role was {args.role})"
            )
        raise CartableError(f"role {args.role} cannot move a card to {args.state}")
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)

    def _apply(doc: Document) -> str | None:
        warning = None
        if args.state == "done":
            problems = done_problems(doc.text(), strict_session=args.strict_session)
            if problems:
                raise CartableError("refusing done: " + "; ".join(problems))
            warning = closing_warning(iter_receipts(doc.text()))
        doc.set_scalar("status", args.state)
        return warning

    _doc, _rev, warning = mutate_card(
        path,
        _apply,
        action="status",
        expect_revision=args.expect_revision,
    )
    print(f"{args.card_id} {args.state}")
    if warning is not None:
        print(f"warning: {warning}", file=sys.stderr)


def cmd_claim(args: argparse.Namespace) -> None:
    name = _person(args.owner, "owner")
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)

    def _apply(doc: Document) -> None:
        status = _status(doc)
        if status == "draft":
            raise CartableError("refusing claim: a draft card cannot be claimed")
        if status == "done":
            raise CartableError("refusing claim: a done card cannot be claimed")
        if status not in STATES:
            raise CartableError(f"refusing claim: status {status!r} cannot be claimed")
        current = owner_name(doc)
        if current and current != name:
            raise CartableError(f"refusing claim: card is owned by {current}")
        # Same owner again is a no-op, except a ready card still moves to in_progress.
        if current == name and status != "ready":
            return
        set_owner(doc, name)
        if status == "ready":
            doc.set_scalar("status", "in_progress")
        doc.append_to_section("Receipts", _owner_receipt(name, f"claimed by {name}"))

    mutate_card(
        path,
        _apply,
        action="claim",
        expect_revision=args.expect_revision,
    )
    print(display_path(path))


def cmd_release(args: argparse.Namespace) -> None:
    name = _person(args.owner, "owner")
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)

    def _apply(doc: Document) -> None:
        current = owner_name(doc)
        if not current:
            raise CartableError("refusing release: card has no owner")
        if current != name:
            raise CartableError(f"refusing release: card is owned by {current}")
        set_owner(doc, "")
        doc.append_to_section("Receipts", _owner_receipt(name, f"released by {name}"))

    mutate_card(
        path,
        _apply,
        action="release",
        expect_revision=args.expect_revision,
    )
    print(display_path(path))


def cmd_check(args: argparse.Namespace) -> int:
    project, cartable = resolve_layout(args.root)
    cards = cartable / "cards"
    approvers = load_approvers(cartable)
    allowed = set(approvers) if approvers is not None else None
    if not cards.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")
    scan = iter_card_paths(cards)
    if args.card_id:
        paths = matching_cards(cartable, args.card_id)
    else:
        paths = scan
    findings: list[Finding] = []
    notes: list[Finding] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            findings.append(Finding(path, 1, f"cannot read {path.name}: {exc}"))
            continue
        except UnicodeDecodeError:
            findings.append(Finding(path, 1, f"{path.name} is not UTF-8"))
            continue
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        findings.extend(
            check_text(path, text, approvers=allowed, strict_session=args.strict_session)
        )
        notes.extend(publication_notes(path, text))
        if not args.strict_session:
            notes.extend(closing_notes(path, text))
    selected = {path.resolve() for path in paths}
    for finding in duplicate_findings(scan):
        if finding.path.resolve() in selected:
            findings.append(finding)
    for finding in findings:
        print(finding.format(project))
    for note in notes:
        print(f"warning: {note.format(project)}", file=sys.stderr)
    return 1 if findings else 0


def cmd_verify_grants(args: argparse.Namespace) -> int:
    report = verify_grants(
        root=args.root,
        card_id=args.card_id,
        base=args.base,
        allowed_signers=args.allowed_signers,
        allow_in_repo_signers=args.allow_in_repo_signers,
    )
    for event in report.verified:
        print(
            f"ok   {event.path} ({event.commit}) signer={event.signer}: "
            + ", ".join(event.changes)
        )
    for violation in report.violations:
        print(f"FAIL {violation.format()}", file=sys.stderr)
    return 0 if report.ok else 1


def cmd_guidance(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    doc = load_document(path)
    decision = decide_evidence(
        doc, iter_receipts(doc.text()), strict_session=args.strict_session
    )
    payload = decision.guidance
    if args.as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    print(format_guidance(payload))


def format_guidance(payload: dict) -> str:
    lines = [
        f"id: {payload['id']}",
        f"status: {payload['status']}",
        f"reason: {payload['reason']}",
        f"owner_role: {payload['owner_role']}",
        f"next: {payload['next']}",
        "limitations: " + ", ".join(payload["limitations"]),
    ]
    evidence = payload["evidence"]
    if not evidence:
        lines.append("evidence: none")
        return "\n".join(lines)
    lines.append("evidence:")
    for item in evidence:
        candidate = "null" if item["candidate"] is None else item["candidate"]
        verified = "null" if item["verified"] is None else item["verified"]
        lines.append(
            f"- role: {item['role']} date: {item['date']} "
            f"candidate: {candidate} verified: {verified}"
        )
    return "\n".join(lines)


def cmd_stats(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    report = compute_stats(cartable, by_worker=args.by_worker)
    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_stats_table(report))


def open_prefix(explicit: str | None) -> str | None:
    """``--prefix`` wins over ``CARTABLE_ID_PREFIX``. Empty env means no prefix."""
    if explicit is not None:
        return validate_prefix(explicit)
    env = os.environ.get("CARTABLE_ID_PREFIX")
    if not env:
        return None
    return validate_prefix(env)


def grant_who(cartable, by: str | None) -> str:
    approvers = load_approvers(cartable)
    if approvers is None:
        if by is not None:
            raise CartableError(
                "grant --by requires cartable/approvers.md; "
                "without that file the receipt Who is human"
            )
        return "human"
    if by is None or not str(by).strip():
        raise CartableError(
            "grant requires --by <name> when cartable/approvers.md exists"
        )
    name = one_line(by)
    if not name or name not in approvers:
        raise CartableError(
            f"refusing grant: {name!r} is not listed in cartable/approvers.md"
        )
    return name


def _person(value: str, label: str) -> str:
    name = one_line(value)
    if not name:
        raise CartableError(f"{label} is empty")
    return name


def _status(doc) -> str:
    value = doc.value("status", default="")
    if not isinstance(value, str):
        return ""
    return value.strip()


def _owner_receipt(name: str, did: str) -> str:
    return render_receipt(
        role="orchestrator",
        who=name,
        base="",
        result="",
        did=did,
        checks="",
        state=parse_state_arg(None),
        unknown="",
        limits="",
        day=today(),
    )


def _display(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return ""
    return str(value)
