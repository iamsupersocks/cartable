"""Argument parsing and the cartable commands."""

from __future__ import annotations

import argparse
import os
import sys

from cartable_cli import __version__
from cartable_cli.cards import (
    DECISIONS_MD,
    GRANTS,
    ROLES,
    STATES,
    WHO_MAY_SET,
    card_id_from_name,
    display_path,
    filename_title,
    find_card,
    grant_did,
    has_content,
    is_granted,
    iter_card_paths,
    iter_receipts,
    load_approvers,
    load_document,
    matching_cards,
    next_id,
    one_line,
    owner_name,
    parse_grant,
    parse_state_arg,
    render_receipt,
    resolve_layout,
    save_document,
    section_info,
    set_owner,
    slugify,
    template_bytes,
    today,
    validate_prefix,
)
from cartable_cli.check import Finding, check_text, done_problems, duplicate_findings
from cartable_cli.errors import CartableError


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
    receipt.add_argument("--base", default="", help="branch or commit the work started from")
    receipt.add_argument("--result", default="", help="commit, pull request, or artifact")
    receipt.add_argument("--did", default="", help="what changed, in one or two lines")
    receipt.add_argument("--checks", default="", help="command and result")
    receipt.add_argument(
        "--state",
        default=None,
        help="implemented=…,verified=…,published=…,deployed=… "
        "(yes|no|failed|unknown|n/a; omitted keys default to unknown)",
    )
    receipt.add_argument("--unknown", default="", help="what was not measured")
    receipt.add_argument("--limits", default="", help="limits and follow-ups")
    receipt.set_defaults(func=cmd_receipt)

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
    grant.set_defaults(func=cmd_grant)

    status = sub.add_parser("status", parents=[common], help="move a card to a contract state")
    status.add_argument("card_id")
    status.add_argument("state", choices=STATES)
    status.add_argument("--as", dest="role", required=True, choices=ROLES)
    status.set_defaults(func=cmd_status)

    claim = sub.add_parser(
        "claim",
        parents=[common],
        help="record who drives a card and move ready to in_progress",
    )
    claim.add_argument("card_id")
    claim.add_argument("--owner", required=True, help="person claiming the card")
    claim.set_defaults(func=cmd_claim)

    release = sub.add_parser(
        "release",
        parents=[common],
        help="clear owner; only the current owner can release",
    )
    release.add_argument("card_id")
    release.add_argument("--owner", required=True, help="current owner")
    release.set_defaults(func=cmd_release)

    check = sub.add_parser(
        "check",
        parents=[common],
        help="lint cards; exit non-zero and print file:line on error",
    )
    check.add_argument("card_id", nargs="?", help="one card; default is every card")
    check.set_defaults(func=cmd_check)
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
    cards = cartable / "cards"
    memory = cartable / "memory"
    cards.mkdir(parents=True, exist_ok=True)
    memory.mkdir(parents=True, exist_ok=True)
    template = cards / "_template.md"
    decisions = memory / "decisions.md"
    if template.exists():
        print(f"unchanged {display_path(template)}")
    else:
        template.write_bytes(template_bytes())
        print(f"created {display_path(template)}")
    if decisions.exists():
        print(f"unchanged {display_path(decisions)}")
    else:
        decisions.write_text(DECISIONS_MD, encoding="utf-8", newline="\n")
        print(f"created {display_path(decisions)}")


def cmd_open(args: argparse.Namespace) -> None:
    _project, cartable = resolve_layout(args.root)
    cards = cartable / "cards"
    template = cards / "_template.md"
    if not template.is_file():
        raise CartableError("missing cartable/cards/_template.md; run cartable init")
    title = one_line(args.title)
    if not title:
        raise CartableError("title must contain at least one letter or digit")
    card_id = next_id(cards, open_prefix(args.prefix))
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
    save_document(doc, path)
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
    doc = load_document(path)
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
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    doc = load_document(path)
    block = render_receipt(
        role=args.role,
        who=who,
        base=one_line(args.base),
        result=one_line(args.result),
        did=one_line(args.did),
        checks=one_line(args.checks),
        state=state,
        unknown=one_line(args.unknown),
        limits=one_line(args.limits),
        day=today(),
    )
    doc.append_to_section("Receipts", block)
    save_document(doc, path)
    print(display_path(path))


def cmd_grant(args: argparse.Namespace) -> None:
    name, value = parse_grant(args.grant)
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    doc = load_document(path)
    who = grant_who(cartable, args.by)
    if name == "deploy" and is_granted(value):
        rollback = section_info(doc, "Rollback")
        if rollback is None or not has_content(rollback[1], structured=False):
            raise CartableError("refusing deploy: write the Rollback section first")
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
    save_document(doc, path)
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
    doc = load_document(path)
    if args.state == "done":
        problems = done_problems(doc.text())
        if problems:
            raise CartableError("refusing done: " + "; ".join(problems))
    doc.set_scalar("status", args.state)
    save_document(doc, path)
    print(f"{args.card_id} {args.state}")


def cmd_claim(args: argparse.Namespace) -> None:
    name = _person(args.owner, "owner")
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    doc = load_document(path)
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
        print(display_path(path))
        return
    set_owner(doc, name)
    if status == "ready":
        doc.set_scalar("status", "in_progress")
    doc.append_to_section("Receipts", _owner_receipt(name, f"claimed by {name}"))
    save_document(doc, path)
    print(display_path(path))


def cmd_release(args: argparse.Namespace) -> None:
    name = _person(args.owner, "owner")
    _project, cartable = resolve_layout(args.root)
    path = find_card(cartable, args.card_id)
    doc = load_document(path)
    current = owner_name(doc)
    if not current:
        raise CartableError("refusing release: card has no owner")
    if current != name:
        raise CartableError(f"refusing release: card is owned by {current}")
    set_owner(doc, "")
    doc.append_to_section("Receipts", _owner_receipt(name, f"released by {name}"))
    save_document(doc, path)
    print(display_path(path))


def cmd_check(args: argparse.Namespace) -> int:
    project, cartable = resolve_layout(args.root)
    cards = cartable / "cards"
    approvers = load_approvers(cartable) or []
    allowed = set(approvers)
    if not cards.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")
    scan = iter_card_paths(cards)
    if args.card_id:
        paths = matching_cards(cartable, args.card_id)
    else:
        paths = scan
    findings: list[Finding] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            findings.append(Finding(path, 1, f"cannot read {path.name}: {exc}"))
            continue
        except UnicodeDecodeError:
            findings.append(Finding(path, 1, f"{path.name} is not UTF-8"))
            continue
        findings.extend(
            check_text(
                path,
                text.replace("\r\n", "\n").replace("\r", "\n"),
                approvers=allowed,
            )
        )
    selected = {path.resolve() for path in paths}
    for finding in duplicate_findings(scan):
        if finding.path.resolve() in selected:
            findings.append(finding)
    for finding in findings:
        print(finding.format(project))
    return 1 if findings else 0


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
