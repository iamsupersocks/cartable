#!/usr/bin/env python3
"""Zero-dependency stdio MCP server for Cartable level-0 cards.

Exposes the Cartable contract over newline-delimited JSON-RPC 2.0 on stdio so
Claude Code, Codex, Cursor, T3 Code, Hermes, OpenCode, and any other MCP client
share the same card, receipt, stats, and lint semantics as the ``cartable`` CLI.

Security boundaries enforced in code:
- Read-only by default; pass ``--allow-mutations`` to enable write tools.
- ``cartable_grant`` is intentionally omitted: only humans grant permissions.
- ``role="human"`` is rejected on receipts and status changes over MCP.
- Orchestrator-only card management tools (init, open, update, claim, release)
  require ``orchestrator`` in ``--allowed-roles`` and are hidden from
  ``tools/list`` when disabled.
- When ``--root`` is set on startup, per-call ``root`` overrides are refused.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, TextIO

from cartable_cli import __version__
from cartable_cli.cards import (
    DELIVERY_KEYS,
    DELIVERY_VALUES,
    GRANTS,
    OPTIONAL_STATE_KEYS,
    STATE_KEYS,
    STATE_VALUES,
    STATES,
    WHO_MAY_SET,
    card_id_from_name,
    closing_warning,
    decide_evidence,
    filename_title,
    find_card,
    iter_card_paths,
    iter_receipts,
    load_approvers,
    load_document,
    matching_cards,
    next_id,
    one_line,
    owner_name,
    parse_delivery_arg,
    parse_state_arg,
    read_text,
    render_receipt,
    resolve_layout,
    save_document,
    set_owner,
    slugify,
    today,
    update_card,
)
from cartable_cli.check import (
    Finding,
    check_text,
    closing_notes,
    done_problems,
    duplicate_findings,
    publication_notes,
)
from cartable_cli.cli import open_prefix
from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import Document
from cartable_cli.grants_guard import verify_grants
from cartable_cli.receipts import (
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
from cartable_cli.stats import compute_stats

SERVER_NAME = "cartable-mcp"
SERVER_VERSION = __version__

PROTOCOL_VERSION = "2025-06-18"
_SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-06-18", "2025-03-26", "2024-11-05"})

# Agents never forge human receipts or grants over MCP.
AGENT_ROLES = ("planner", "worker", "verifier", "orchestrator")

_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602


class ToolError(Exception):
    """Structured tool error surfaced with MCP ``isError: true``."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"error": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


class ServerConfig:
    """Explicit process-level configuration for the MCP server."""

    def __init__(
        self,
        *,
        root: str | None = None,
        allow_mutations: bool = False,
        allowed_roles: frozenset[str] | None = None,
        remote: bool = False,
        allowed_signers: str | None = None,
        require_expect_revision: bool = False,
    ) -> None:
        self.root = str(Path(root).expanduser().resolve()) if root else None
        self.allow_mutations = bool(allow_mutations)
        self.require_expect_revision = bool(require_expect_revision)
        # ``remote`` is set by network transports: clients may not name
        # server-side files and git refs must not look like options.
        self.remote = bool(remote)
        self.allowed_signers = (
            str(Path(allowed_signers).expanduser().resolve()) if allowed_signers else None
        )
        if allowed_roles is None:
            self.allowed_roles = frozenset(AGENT_ROLES)
        else:
            invalid = sorted(set(allowed_roles) - set(AGENT_ROLES))
            if invalid:
                raise ValueError(
                    f"invalid MCP roles {invalid!r}; allowed: {', '.join(AGENT_ROLES)}"
                )
            if not allowed_roles:
                raise ValueError("allowed_roles cannot be empty")
            self.allowed_roles = frozenset(allowed_roles)


def _rel_path(path: Path, project: Path) -> str:
    try:
        return path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _resolve_root(arguments: dict[str, Any], config: ServerConfig) -> tuple[Path, Path]:
    arg_root = arguments.get("root")
    if arg_root is not None:
        if not isinstance(arg_root, str) or not arg_root.strip():
            raise ToolError("invalid_input", "'root' must be a non-empty string")
        if config.root is not None:
            raise ToolError(
                "root_pinned",
                "server is pinned to a fixed --root; per-call 'root' overrides are refused",
            )
        explicit: str | None = arg_root.strip()
    else:
        explicit = config.root
    project, cartable = resolve_layout(explicit)
    if config.remote and config.root is not None:
        _refuse_links_outside(Path(config.root), cartable)
    return project, cartable


def _refuse_links_outside(root: Path, cartable: Path) -> None:
    """Fail closed when cartable/ holds a link that leaves the pinned root.

    A checkout can carry symbolic links. A remote client must not read or write
    another directory through one, not even through a dangling link.
    """
    for folder in (cartable, cartable / "cards", cartable / "memory"):
        links = [folder] if folder.is_symlink() else []
        if folder.is_dir():
            with os.scandir(folder) as entries:
                links += [Path(entry.path) for entry in entries if entry.is_symlink()]
        for link in links:
            if not link.resolve().is_relative_to(root):
                raise ToolError(
                    "link_outside_root",
                    f"{link.name} is a link that leaves the server's fixed --root; remove it",
                )


def _require_str(
    arguments: dict[str, Any],
    key: str,
    *,
    required: bool = True,
    allow_empty: bool = False,
) -> str:
    if key not in arguments or arguments[key] is None:
        if required:
            raise ToolError("invalid_input", f"missing required parameter '{key}'")
        return ""
    value = arguments[key]
    if not isinstance(value, str):
        raise ToolError("invalid_input", f"parameter '{key}' must be a string")
    if not allow_empty and not value.strip():
        raise ToolError("invalid_input", f"parameter '{key}' must not be empty")
    return value


def _optional_bool(arguments: dict[str, Any], key: str, default: bool = False) -> bool:
    val = arguments.get(key, default)
    if not isinstance(val, bool):
        raise ToolError("invalid_input", f"'{key}' must be a boolean")
    return val


def _check_extra_args(arguments: dict[str, Any], allowed: set[str], tool_name: str) -> None:
    extra = sorted(set(arguments) - allowed)
    if extra:
        raise ToolError(
            "invalid_input",
            f"{tool_name}: unexpected parameter(s): {', '.join(extra)}",
            {"unexpected": extra},
        )


def _require_orchestrator(config: ServerConfig, action: str) -> None:
    if "orchestrator" not in config.allowed_roles:
        raise ToolError(
            "role_not_allowed",
            f"{action} requires the 'orchestrator' role to be enabled on this server",
        )


def _validate_agent_role(role: str, config: ServerConfig, param: str) -> str:
    if role == "human":
        raise ToolError(
            "forbidden_role",
            f"{param}='human' is not allowed over MCP; human grants and receipts belong on the CLI or board",
        )
    if role not in AGENT_ROLES:
        raise ToolError(
            "invalid_input",
            f"{param} must be one of: {', '.join(AGENT_ROLES)}",
        )
    if role not in config.allowed_roles:
        raise ToolError(
            "role_not_allowed",
            f"role '{role}' is not enabled on this server (allowed: {', '.join(sorted(config.allowed_roles))})",
        )
    return role


def _parse_mcp_state(raw: Any) -> dict[str, str]:
    if raw is None:
        return parse_state_arg(None)
    if isinstance(raw, str):
        return parse_state_arg(raw)
    if isinstance(raw, dict):
        result = {key: "unknown" for key in STATE_KEYS}
        allowed_state = set(STATE_KEYS) | set(OPTIONAL_STATE_KEYS)
        for key, value in raw.items():
            if key not in allowed_state:
                raise ToolError(
                    "invalid_input",
                    f"unknown state key {key!r}; valid keys: {', '.join(STATE_KEYS)}",
                )
            if not isinstance(value, str) or value not in STATE_VALUES:
                raise ToolError(
                    "invalid_input",
                    f"state {key!r} must be one of: {', '.join(STATE_VALUES)}",
                )
            result[key] = value
        return result
    raise ToolError(
        "invalid_input",
        "'state' must be a comma-separated string or an object mapping state keys to values",
    )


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


def _handle_list(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "status"}, "cartable_list")
    status_filter = _require_str(arguments, "status", required=False, allow_empty=True).strip()
    if status_filter and status_filter not in STATES:
        raise ToolError(
            "invalid_input",
            f"status must be one of: {', '.join(STATES)}",
        )
    project, cartable = _resolve_root(arguments, config)
    cards_dir = cartable / "cards"
    if not cards_dir.is_dir():
        raise CartableError("no cartable/cards directory; run cartable_init")
    cards: list[dict[str, str]] = []
    for path in iter_card_paths(cards_dir):
        text = read_text(path)
        doc = Document.parse(text, path)
        status = str(doc.value("status", default=""))
        if status_filter and status != status_filter:
            continue
        title = doc.value("title", default=None)
        if not isinstance(title, str) or not title.strip():
            title = filename_title(path)
        card_id = doc.value("id", default="")
        if not isinstance(card_id, str) or not card_id.strip():
            card_id = card_id_from_name(path.name) or path.stem.split("-", 1)[0]
        cards.append(
            {
                "id": str(card_id),
                "revision": revision_of(text),
                "status": status,
                "owner": owner_name(doc),
                "title": one_line(title),
                "path": _rel_path(path, project),
            }
        )
    return {
        "root": project.as_posix(),
        "count": len(cards),
        "cards": cards,
    }


def _handle_show(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "card_id", "include_body"}, "cartable_show")
    card_id = _require_str(arguments, "card_id")
    include_body = _optional_bool(arguments, "include_body", False)
    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)
    text = read_text(path)
    doc = Document.parse(text, path)
    title = doc.value("title", default=None)
    if not isinstance(title, str) or not title.strip():
        title = filename_title(path)
    receipts = iter_receipts(doc.text())
    last_receipt: str | None = None
    if receipts:
        last = receipts[-1]
        body = doc.lines[last.start : last.end]
        while body and body[-1] == "":
            body = body[:-1]
        last_receipt = "\n".join(body)
    payload: dict[str, Any] = {
        "id": str(doc.value("id", default="")),
        "title": one_line(title),
        "status": str(doc.value("status", default="")),
        "owner": owner_name(doc),
        "repo": str(doc.value("repo", default="")),
        "base": str(doc.value("base", default="")),
        "memory": str(doc.value("memory", default="")),
        "permissions": {
            grant: doc.value(grant, "permissions", default=False) for grant in GRANTS
        },
        "path": _rel_path(path, project),
        "receipt_count": len(receipts),
        "last_receipt": last_receipt,
        "revision": revision_of(text),
    }
    if include_body:
        payload["body"] = text
    return payload


def _handle_check(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "card_id", "strict_session"}, "cartable_check")
    card_id = _require_str(arguments, "card_id", required=False, allow_empty=True).strip()
    strict_session = _optional_bool(arguments, "strict_session", False)
    project, cartable = _resolve_root(arguments, config)
    cards_dir = cartable / "cards"
    approvers = load_approvers(cartable)
    allowed = set(approvers) if approvers is not None else None
    if not cards_dir.is_dir():
        raise CartableError("no cartable/cards directory; run cartable_init")
    scan = iter_card_paths(cards_dir)
    paths = matching_cards(cartable, card_id) if card_id else scan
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
            check_text(path, text, approvers=allowed, strict_session=strict_session)
        )
        notes.extend(publication_notes(path, text))
        if not strict_session:
            notes.extend(closing_notes(path, text))
    selected = {path.resolve() for path in paths}
    for finding in duplicate_findings(scan):
        if finding.path.resolve() in selected:
            findings.append(finding)

    def shown(items: list[Finding]) -> list[dict[str, Any]]:
        return [
            {"path": _rel_path(f.path, project), "line": f.line, "message": f.message}
            for f in items
        ]

    payload: dict[str, Any] = {
        "ok": not findings,
        "finding_count": len(findings),
        "findings": shown(findings),
    }
    if notes:
        payload["warnings"] = shown(notes)
    return payload


def _handle_stats(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "by_worker"}, "cartable_stats")
    by_worker = _optional_bool(arguments, "by_worker", False)
    _project, cartable = _resolve_root(arguments, config)
    return compute_stats(cartable, by_worker=by_worker)


def _handle_verify_grants(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments,
        {"root", "card_id", "base", "allowed_signers"},
        "cartable_verify_grants",
    )
    card_id = _require_str(arguments, "card_id", required=False, allow_empty=True).strip() or None
    base = _require_str(arguments, "base", required=False, allow_empty=True).strip() or None
    allowed_signers = (
        _require_str(arguments, "allowed_signers", required=False, allow_empty=True).strip() or None
    )
    if config.remote:
        if allowed_signers is not None:
            raise ToolError(
                "client_path_refused",
                "remote clients cannot name server-side files; start the server with --allowed-signers",
            )
        if base is not None and (base.startswith("-") or any(ch.isspace() for ch in base)):
            raise ToolError("invalid_input", "'base' must be a git ref, not an option")
    if allowed_signers is None:
        allowed_signers = config.allowed_signers
    report = verify_grants(
        layout=_resolve_root(arguments, config),
        card_id=card_id,
        base=base,
        allowed_signers=allowed_signers,
        allow_in_repo_signers=False,
    )
    return {
        "ok": report.ok,
        "verified": [
            {
                "path": e.path,
                "commit": e.commit,
                "signer": e.signer,
                "changes": list(e.changes),
            }
            for e in report.verified
        ],
        "violations": [
            {
                "path": v.path,
                "commit": v.commit,
                "reason": v.reason,
            }
            for v in report.violations
        ],
    }


def _handle_init(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root"}, "cartable_init")
    _require_orchestrator(config, "initializing a cartable")
    project, cartable = _resolve_root(arguments, config)
    template = cartable / "cards" / "_template.md"
    decisions = cartable / "memory" / "decisions.md"
    template_status, decisions_status = init_cartable(cartable)
    return {
        "root": project.as_posix(),
        "template": {"path": _rel_path(template, project), "status": template_status},
        "decisions": {"path": _rel_path(decisions, project), "status": decisions_status},
    }


def _handle_open(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "title", "outcome", "prefix"}, "cartable_open")
    _require_orchestrator(config, "opening a card")
    raw_title = _require_str(arguments, "title")
    raw_outcome = arguments.get("outcome")
    raw_prefix = arguments.get("prefix")
    if raw_outcome is not None and not isinstance(raw_outcome, str):
        raise ToolError("invalid_input", "'outcome' must be a string")
    if raw_prefix is not None and not isinstance(raw_prefix, str):
        raise ToolError("invalid_input", "'prefix' must be a string")

    project, cartable = _resolve_root(arguments, config)
    cards = cartable / "cards"
    template = cards / "_template.md"
    if not template.is_file():
        raise CartableError("missing cartable/cards/_template.md; run cartable_init")
    title = one_line(raw_title)
    if not title:
        raise CartableError("title must contain at least one letter or digit")
    prefix = open_prefix(raw_prefix)
    with creation_lock(cards):
        card_id = next_id(cards, prefix)
        path = cards / f"{card_id}-{slugify(title)}.md"
        if path.exists():
            raise CartableError(f"card file already exists: {path.name}")
        doc = load_document(template)
        doc.set_scalar("id", card_id)
        doc.set_scalar("status", "draft")
        doc.insert_top_level("title", title, after="id")
        if raw_outcome is not None:
            outcome = one_line(raw_outcome)
            if not outcome:
                raise CartableError("outcome is empty")
            doc.set_section("Outcome", outcome)
        new_text = doc.text()
        try:
            save_document(doc, path)
        except OSError as exc:
            raise CartableError(
                f"cannot write {path.name}: {exc.strerror or 'write failed'}"
            ) from exc
    return {
        "id": card_id,
        "revision": revision_of(new_text),
        "status": "draft",
        "title": title,
        "path": _rel_path(path, project),
    }


def _handle_update(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments,
        {
            "root",
            "card_id",
            "expect_revision",
            "title",
            "repo",
            "base",
            "budget",
            "memory",
            "roles",
            "outcome",
            "scope",
            "acceptance",
            "context",
            "rollback",
            "decision",
            "evidence",
            "delivery",
        },
        "cartable_update",
    )
    _require_orchestrator(config, "updating a card")
    card_id = _require_str(arguments, "card_id")
    expect = _optional_revision(arguments, config)

    str_fields: dict[str, str | None] = {}
    for key in (
        "title",
        "repo",
        "base",
        "budget",
        "memory",
        "outcome",
        "scope",
        "acceptance",
        "context",
        "rollback",
        "decision",
        "evidence",
    ):
        val = arguments.get(key)
        if val is not None and not isinstance(val, str):
            raise ToolError("invalid_input", f"parameter '{key}' must be a string")
        str_fields[key] = val
    delivery = _parse_mcp_delivery(arguments.get("delivery"))

    raw_roles = arguments.get("roles")
    roles: dict[str, str] | None = None
    if raw_roles is not None:
        if not isinstance(raw_roles, dict):
            raise ToolError("invalid_input", "'roles' must be an object mapping role names to strings")
        roles = {}
        for rk, rv in raw_roles.items():
            if not isinstance(rk, str) or not isinstance(rv, str):
                raise ToolError("invalid_input", "'roles' entries must map string keys to string values")
            roles[rk] = rv

    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)

    def _apply(doc: Document) -> list[str]:
        return update_card(
            doc,
            title=str_fields["title"],
            repo=str_fields["repo"],
            base=str_fields["base"],
            budget=str_fields["budget"],
            memory=str_fields["memory"],
            roles=roles,
            outcome=str_fields["outcome"],
            scope=str_fields["scope"],
            acceptance=str_fields["acceptance"],
            context=str_fields["context"],
            rollback=str_fields["rollback"],
            decision=str_fields["decision"],
            evidence=str_fields["evidence"],
            delivery=delivery,
            day=today(),
        )

    doc, revision, updated = mutate_card(
        path,
        _apply,
        action="update",
        expect_revision=expect,
    )
    return {
        "card_id": str(doc.value("id", default=card_id)),
        "revision": revision,
        "updated": updated,
        "path": _rel_path(path, project),
    }


def _handle_receipt(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments,
        {
            "root",
            "card_id",
            "role",
            "who",
            "session",
            "base",
            "result",
            "did",
            "checks",
            "state",
            "unknown",
            "limits",
            "pin_contract",
            "idempotency_key",
            "expect_revision",
        },
        "cartable_receipt",
    )
    card_id = _require_str(arguments, "card_id")
    role = _validate_agent_role(_require_str(arguments, "role"), config, "role")
    who = one_line(_require_str(arguments, "who"))
    if not who:
        raise CartableError("who is empty")
    session = _require_str(arguments, "session", required=False, allow_empty=True)
    state = _parse_mcp_state(arguments.get("state"))
    base = _require_str(arguments, "base", required=False, allow_empty=True)
    result = _require_str(arguments, "result", required=False, allow_empty=True)
    did = _require_str(arguments, "did", required=False, allow_empty=True)
    checks = _require_str(arguments, "checks", required=False, allow_empty=True)
    unknown = _require_str(arguments, "unknown", required=False, allow_empty=True)
    limits = _require_str(arguments, "limits", required=False, allow_empty=True)
    pin_contract = _optional_bool(arguments, "pin_contract", False)
    key = _optional_key(arguments)
    expect = _optional_revision(arguments, config)
    request = build_request(
        role=role,
        who=who,
        session=session,
        base=base,
        result=result,
        did=did,
        checks=checks,
        state=state,
        unknown=unknown,
        limits=limits,
        pin_contract=pin_contract,
    )

    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)
    written = record_receipt(
        path,
        request,
        day=today(),
        card_id=card_id,
        key=key,
        expect_revision=expect,
    )
    return receipt_payload(written, _rel_path(path, project))


def _optional_key(arguments: dict[str, Any], *, required: bool = False) -> str | None:
    raw = arguments.get("idempotency_key")
    if raw is None:
        if required:
            raise ToolError("invalid_input", "missing required parameter 'idempotency_key'")
        return None
    try:
        return validate_key(raw)
    except CartableError as exc:
        raise ToolError("invalid_input", str(exc)) from exc


def _optional_revision(
    arguments: dict[str, Any], config: ServerConfig | None = None
) -> str | None:
    raw = arguments.get("expect_revision")
    if raw is None:
        if config is not None and config.require_expect_revision:
            raise ToolError(
                "expect_revision_required",
                "expect_revision is required on this server; read the card with "
                "cartable_show and pass its revision as expect_revision",
            )
        return None
    try:
        return validate_revision(raw)
    except CartableError as exc:
        raise ToolError("invalid_input", str(exc)) from exc


def _handle_receipt_lookup(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments, {"root", "card_id", "idempotency_key"}, "cartable_receipt_lookup"
    )
    card_id = _require_str(arguments, "card_id")
    key = _optional_key(arguments, required=True)
    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)
    return lookup_payload(path, key, card_id=card_id, shown_path=_rel_path(path, project))


def _handle_receipt_export(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "card_id"}, "cartable_receipt_export")
    card_id = _require_str(arguments, "card_id", required=False, allow_empty=True).strip()
    _project, cartable = _resolve_root(arguments, config)
    return receipt_results(cartable, card_id or None)


def _handle_status(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments,
        {"root", "card_id", "expect_revision", "state", "as_role", "strict_session"},
        "cartable_status",
    )
    card_id = _require_str(arguments, "card_id")
    target = _require_str(arguments, "state")
    if target not in STATES:
        raise ToolError("invalid_input", f"state must be one of: {', '.join(STATES)}")
    role = _validate_agent_role(_require_str(arguments, "as_role"), config, "as_role")
    expect = _optional_revision(arguments, config)
    strict_session = _optional_bool(arguments, "strict_session", False)
    allowed = WHO_MAY_SET[target]
    if role not in allowed:
        if target == "done":
            raise CartableError(
                f"refusing done: only the orchestrator can move a card to done (role was {role})"
            )
        raise CartableError(f"role {role} cannot move a card to {target}")

    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)

    def _apply(doc: Document) -> str | None:
        warning = None
        if target == "done":
            problems = done_problems(doc.text(), strict_session=strict_session)
            if problems:
                raise CartableError("refusing done: " + "; ".join(problems))
            warning = closing_warning(iter_receipts(doc.text()))
        doc.set_scalar("status", target)
        return warning

    doc, revision, warning = mutate_card(
        path,
        _apply,
        action="status",
        expect_revision=expect,
    )
    payload: dict[str, Any] = {
        "card_id": str(doc.value("id", default=card_id)),
        "revision": revision,
        "status": target,
        "path": _rel_path(path, project),
    }
    if warning is not None:
        payload["warning"] = warning
    return payload


def _parse_mcp_delivery(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return parse_delivery_arg(raw)
    if isinstance(raw, dict):
        if not raw:
            raise ToolError("invalid_input", "delivery is empty")
        found: dict[str, str] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ToolError("invalid_input", "delivery entries must be strings")
            if key not in DELIVERY_KEYS:
                raise CartableError(
                    f"unknown delivery key {key!r}; expected merge, deploy, publish"
                )
            if value not in DELIVERY_VALUES:
                raise CartableError(
                    f"invalid delivery value {value!r}; expected required or n/a"
                )
            found[key] = value
        return found
    raise ToolError("invalid_input", "delivery must be a string or an object")


def _handle_guidance(arguments: dict[str, Any], config: ServerConfig, tool_name: str) -> dict[str, Any]:
    _check_extra_args(arguments, {"root", "card_id", "strict_session"}, tool_name)
    card_id = _require_str(arguments, "card_id")
    strict_session = _optional_bool(arguments, "strict_session", False)
    _project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)
    doc = load_document(path)
    decision = decide_evidence(
        doc, iter_receipts(doc.text()), strict_session=strict_session
    )
    return decision.guidance


def _handle_next(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    return _handle_guidance(arguments, config, "cartable_next")


def _handle_explain(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    return _handle_guidance(arguments, config, "cartable_explain")


def _handle_claim(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments, {"root", "card_id", "expect_revision", "owner"}, "cartable_claim"
    )
    _require_orchestrator(config, "claiming a card")
    card_id = _require_str(arguments, "card_id")
    expect = _optional_revision(arguments, config)
    name = one_line(_require_str(arguments, "owner"))
    if not name:
        raise CartableError("owner is empty")
    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)

    def _apply(doc: Document) -> tuple[str, bool]:
        raw_status = doc.value("status", default="")
        status = raw_status.strip() if isinstance(raw_status, str) else ""
        if status == "draft":
            raise CartableError("refusing claim: a draft card cannot be claimed")
        if status == "done":
            raise CartableError("refusing claim: a done card cannot be claimed")
        if status not in STATES:
            raise CartableError(f"refusing claim: status {status!r} cannot be claimed")
        current = owner_name(doc)
        if current and current != name:
            raise CartableError(f"refusing claim: card is owned by {current}")
        if current == name and status != "ready":
            return status, False
        set_owner(doc, name)
        new_status = "in_progress" if status == "ready" else status
        if status == "ready":
            doc.set_scalar("status", "in_progress")
        doc.append_to_section("Receipts", _owner_receipt(name, f"claimed by {name}"))
        return new_status, True

    doc, revision, (new_status, changed) = mutate_card(
        path,
        _apply,
        action="claim",
        expect_revision=expect,
    )
    return {
        "card_id": str(doc.value("id", default=card_id)),
        "revision": revision,
        "owner": name,
        "status": new_status,
        "changed": changed,
        "path": _rel_path(path, project),
    }


def _handle_release(arguments: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    _check_extra_args(
        arguments, {"root", "card_id", "expect_revision", "owner"}, "cartable_release"
    )
    _require_orchestrator(config, "releasing a card")
    card_id = _require_str(arguments, "card_id")
    expect = _optional_revision(arguments, config)
    name = one_line(_require_str(arguments, "owner"))
    if not name:
        raise CartableError("owner is empty")
    project, cartable = _resolve_root(arguments, config)
    path = find_card(cartable, card_id)

    def _apply(doc: Document) -> str:
        current = owner_name(doc)
        if not current:
            raise CartableError("refusing release: card has no owner")
        if current != name:
            raise CartableError(f"refusing release: card is owned by {current}")
        set_owner(doc, "")
        doc.append_to_section("Receipts", _owner_receipt(name, f"released by {name}"))
        raw_status = doc.value("status", default="")
        return raw_status.strip() if isinstance(raw_status, str) else ""

    doc, revision, status = mutate_card(
        path,
        _apply,
        action="release",
        expect_revision=expect,
    )
    return {
        "card_id": str(doc.value("id", default=card_id)),
        "revision": revision,
        "owner": "",
        "status": status,
        "path": _rel_path(path, project),
    }


_ROOT_PROP = {
    "type": "string",
    "description": "Project root containing cartable/ (omitted when the server is pinned with --root).",
}

_EXPECT_REVISION_PROP = {
    "type": "string",
    "description": (
        "Card revision from cartable_show, cartable_list, cartable_receipt_lookup, "
        "or the previous write response. Fails with revision_stale if the card changed on disk."
    ),
}

_TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "cartable_list",
        "description": "List Cartable cards with id, revision, status, owner, title, and path.",
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_list,
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": list(STATES)},
                "root": _ROOT_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_show",
        "description": "Read a Cartable card's frontmatter, permissions, and last receipt (optionally full Markdown body).",
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_show,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "Card id such as 0001 or a-0001."},
                "include_body": {
                    "type": "boolean",
                    "description": "Include the full card Markdown (Outcome, Scope, Acceptance, Receipts).",
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_check",
        "description": "Lint one Cartable card or all cards against the contract (status, duplicates, verifier-after-worker, session independence, memory, approvers).",
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_check,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "Optional single card id to lint."},
                "strict_session": {
                    "type": "boolean",
                    "description": "Require explicit, distinct '- Session:' ids on worker and verifier receipts for done cards, and fail when the worker's session also closed.",
                },
                "root": _ROOT_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_next",
        "description": (
            "Read-only next step for one card. Returns id, status, reason, owner_role, "
            "next, limitations, and evidence. Does not run the step, grant, or write memory."
        ),
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_next,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "strict_session": {
                    "type": "boolean",
                    "description": "Require explicit, distinct '- Session:' ids on worker and verifier receipts, and block when the worker's session also closed.",
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_explain",
        "description": (
            "Read-only explanation of one card's evidence state. Same object as cartable_next. "
            "Does not echo Outcome, Scope, Acceptance, receipt prose, Who, or the owner name."
        ),
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_explain,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "strict_session": {
                    "type": "boolean",
                    "description": "Require explicit, distinct '- Session:' ids on worker and verifier receipts, and block when the worker's session also closed.",
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_stats",
        "description": "Compute field-report counts (status, verification, refusals, grants, cycle days) from cartable/cards/ without exposing card titles or receipt text.",
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_stats,
        "inputSchema": {
            "type": "object",
            "properties": {
                "by_worker": {
                    "type": "boolean",
                    "description": "Include per-worker first-pass acceptance and pass/fail scorecards.",
                },
                "root": _ROOT_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_verify_grants",
        "description": "Verify cryptographic git signatures on commits and working-tree edits introducing grants, human receipts, post-grant contract edits, or approvers.md changes.",
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_verify_grants,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "Optional single card id to inspect."},
                "base": {"type": "string", "description": "Optional git base ref (e.g. origin/main)."},
                "allowed_signers": {
                    "type": "string",
                    "description": "Path to an out-of-repo SSH allowed_signers file.",
                },
                "root": _ROOT_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_receipt_lookup",
        "description": (
            "Read-only lookup of an idempotency key on one card. Returns status recorded, "
            "not_recorded, or uncertain, plus the current revision. uncertain is never a success. "
            "Does not write."
        ),
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_receipt_lookup,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "idempotency_key": {
                    "type": "string",
                    "description": "Key passed to cartable_receipt.",
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id", "idempotency_key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_receipt_export",
        "description": (
            "Read-only, shareable receipt results: role, state keys, and state values only. "
            "No card id, title, path, date, Who, Session, Base, Result, key, or free text."
        ),
        "read_only": True,
        "orchestrator_only": False,
        "idempotent": True,
        "handler": _handle_receipt_export,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string", "description": "Optional single card id."},
                "root": _ROOT_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_init",
        "description": "Create cartable/cards/_template.md and cartable/memory/decisions.md if missing (requires --allow-mutations and orchestrator role).",
        "read_only": False,
        "orchestrator_only": True,
        "idempotent": True,
        "handler": _handle_init,
        "inputSchema": {
            "type": "object",
            "properties": {"root": _ROOT_PROP},
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_open",
        "description": "Open a new draft card from the template (requires --allow-mutations and orchestrator role).",
        "read_only": False,
        "orchestrator_only": True,
        "idempotent": False,
        "handler": _handle_open,
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short card title."},
                "outcome": {"type": "string", "description": "Observable result written into Outcome."},
                "prefix": {
                    "type": "string",
                    "description": "Optional personal prefix matching [a-z][a-z0-9]{0,7}.",
                },
                "root": _ROOT_PROP,
            },
            "required": ["title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_update",
        "description": "Update non-permission fields and sections (title, repo, base, budget, memory, roles, outcome, scope, acceptance, context, rollback, decision, evidence, delivery) on an existing card (requires --allow-mutations and orchestrator role).",
        "read_only": False,
        "orchestrator_only": True,
        "supports_expect_revision": True,
        "idempotent": False,
        "handler": _handle_update,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "expect_revision": _EXPECT_REVISION_PROP,
                "title": {"type": "string"},
                "repo": {"type": "string"},
                "base": {"type": "string"},
                "budget": {"type": "string"},
                "memory": {
                    "type": "string",
                    "description": '"written: <link>" or "not needed: <reason>" (empty clears it).',
                },
                "roles": {
                    "type": "object",
                    "properties": {
                        "orchestrator": {"type": "string"},
                        "planner": {"type": "string"},
                        "worker": {"type": "string"},
                        "verifier": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                "outcome": {"type": "string"},
                "scope": {"type": "string"},
                "acceptance": {"type": "string"},
                "context": {"type": "string"},
                "rollback": {"type": "string"},
                "decision": {
                    "type": "string",
                    "description": "Appends a dated decision entry to ## Decisions.",
                },
                "evidence": {
                    "type": "string",
                    "description": "Evidence mode. The only accepted value is strict.",
                },
                "delivery": {
                    "description": "merge, deploy, and publish as required or n/a. String merge=required,deploy=n/a or an object.",
                    "oneOf": [
                        {"type": "string"},
                        {
                            "type": "object",
                            "properties": {
                                "merge": {"type": "string", "enum": ["required", "n/a"]},
                                "deploy": {"type": "string", "enum": ["required", "n/a"]},
                                "publish": {"type": "string", "enum": ["required", "n/a"]},
                            },
                            "additionalProperties": False,
                        },
                    ],
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_receipt",
        "description": "Append a contract section-5 receipt for planner, worker, verifier, or orchestrator (requires --allow-mutations; human role refused).",
        "read_only": False,
        "orchestrator_only": False,
        "supports_expect_revision": True,
        "idempotent": False,
        "handler": _handle_receipt,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "role": {"type": "string", "enum": list(AGENT_ROLES)},
                "who": {"type": "string", "description": "Observed harness and model."},
                "session": {
                    "type": "string",
                    "description": "Optional session or thread id proving worker and verifier ran in separate sessions.",
                },
                "base": {"type": "string"},
                "result": {"type": "string"},
                "did": {"type": "string"},
                "checks": {"type": "string"},
                "state": {
                    "description": "Comma-separated string or object of implemented/verified/published/deployed, plus optional merged, -> yes|no|failed|unknown|n/a. merged is stored only when provided.",
                    "oneOf": [
                        {"type": "string"},
                        {
                            "type": "object",
                            "properties": {
                                state_key: {"type": "string", "enum": list(STATE_VALUES)}
                                for state_key in (*STATE_KEYS, *OPTIONAL_STATE_KEYS)
                            },
                            "additionalProperties": False,
                        },
                    ],
                },
                "unknown": {"type": "string"},
                "limits": {"type": "string"},
                "pin_contract": {
                    "type": "boolean",
                    "description": "Write Contract as the SHA-256 of the current Scope and Acceptance.",
                },
                "idempotency_key": {
                    "type": "string",
                    "description": (
                        "Optional key, stable per card. An identical retry returns outcome "
                        "replayed without writing; a different request with the same key "
                        "fails with idempotency_conflict."
                    ),
                },
                "expect_revision": _EXPECT_REVISION_PROP,
                "root": _ROOT_PROP,
            },
            "required": ["card_id", "role", "who"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_status",
        "description": "Move a card to a contract state as an agent role (requires --allow-mutations; enforces done verifier, session independence, and memory gates).",
        "read_only": False,
        "orchestrator_only": False,
        "supports_expect_revision": True,
        "idempotent": False,
        "handler": _handle_status,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "expect_revision": _EXPECT_REVISION_PROP,
                "state": {"type": "string", "enum": list(STATES)},
                "as_role": {"type": "string", "enum": list(AGENT_ROLES)},
                "strict_session": {
                    "type": "boolean",
                    "description": "Require explicit, distinct '- Session:' ids on worker and verifier receipts for done, and refuse when the worker's session also closes.",
                },
                "root": _ROOT_PROP,
            },
            "required": ["card_id", "state", "as_role"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_claim",
        "description": "Claim ownership of a card and move ready to in_progress (requires --allow-mutations and orchestrator role).",
        "read_only": False,
        "orchestrator_only": True,
        "supports_expect_revision": True,
        "idempotent": False,
        "handler": _handle_claim,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "expect_revision": _EXPECT_REVISION_PROP,
                "owner": {"type": "string"},
                "root": _ROOT_PROP,
            },
            "required": ["card_id", "owner"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cartable_release",
        "description": "Release ownership of a card held by owner (requires --allow-mutations and orchestrator role).",
        "read_only": False,
        "orchestrator_only": True,
        "supports_expect_revision": True,
        "idempotent": False,
        "handler": _handle_release,
        "inputSchema": {
            "type": "object",
            "properties": {
                "card_id": {"type": "string"},
                "expect_revision": _EXPECT_REVISION_PROP,
                "owner": {"type": "string"},
                "root": _ROOT_PROP,
            },
            "required": ["card_id", "owner"],
            "additionalProperties": False,
        },
    },
)

TOOLS_BY_NAME: dict[str, dict[str, Any]] = {spec["name"]: spec for spec in _TOOL_SPECS}


def list_tools(config: ServerConfig | None = None) -> list[dict[str, Any]]:
    """Return MCP tool definitions with safety annotations, filtered by ``config`` when given."""
    tools: list[dict[str, Any]] = []
    for spec in _TOOL_SPECS:
        if config is not None:
            if not spec["read_only"] and not config.allow_mutations:
                continue
            if spec["orchestrator_only"] and "orchestrator" not in config.allowed_roles:
                continue
        schema = spec["inputSchema"]
        if (
            config is not None
            and config.require_expect_revision
            and spec.get("supports_expect_revision")
        ):
            required = list(schema.get("required", ()))
            if "expect_revision" not in required:
                required.append("expect_revision")
            schema = {**schema, "required": required}
        tools.append(
            {
                "name": spec["name"],
                "description": spec["description"],
                "inputSchema": schema,
                "annotations": {
                    "readOnlyHint": spec["read_only"],
                    "destructiveHint": False,
                    "idempotentHint": spec["idempotent"],
                    "openWorldHint": False,
                },
            }
        )
    return tools


def run_tool(
    name: str,
    arguments: dict[str, Any],
    config: ServerConfig | None = None,
) -> dict[str, Any]:
    """Validate permissions and run one tool, returning a JSON-serialisable dict."""
    cfg = config if config is not None else ServerConfig()
    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        raise ToolError("unknown_tool", f"unknown tool: {name}")
    if not spec["read_only"] and not cfg.allow_mutations:
        raise ToolError(
            "mutation_disabled",
            f"tool '{name}' mutates cards and the server is read-only; start with --allow-mutations",
        )
    handler: Callable[[dict[str, Any], ServerConfig], dict[str, Any]] = spec["handler"]
    try:
        return handler(arguments, cfg)
    except ReceiptRefused as exc:
        raise ToolError(exc.reason, str(exc), exc.details or None) from exc
    except CartableError as exc:
        raise ToolError("cartable_error", str(exc)) from exc


def _response(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_error_result(err: ToolError) -> dict[str, Any]:
    payload = err.to_payload()
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": True,
    }


def _handle_initialize(params: dict[str, Any]) -> dict[str, Any]:
    client_version = params.get("protocolVersion")
    if isinstance(client_version, str) and client_version in _SUPPORTED_PROTOCOL_VERSIONS:
        version = client_version
    else:
        version = PROTOCOL_VERSION
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
    }


def _handle_tools_call(params: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    name = params.get("name")
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(name, str) or not name:
        raise ToolError("invalid_input", "tools/call requires a tool 'name'")
    if not isinstance(arguments, dict):
        raise ToolError("invalid_input", f"{name}: 'arguments' must be an object")
    payload = run_tool(name, arguments, config)
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": False,
    }


def handle_message(
    message: dict[str, Any], config: ServerConfig | None = None
) -> dict[str, Any] | None:
    """Handle one decoded JSON-RPC message; return a response or None for notifications."""
    cfg = config if config is not None else ServerConfig()
    req_id = message.get("id")
    method = message.get("method")
    params = message.get("params")
    if params is None:
        params = {}
    is_notification = "id" not in message

    if not isinstance(method, str):
        if is_notification:
            return None
        return _error(req_id, _JSONRPC_INVALID_REQUEST, "missing method")
    if not isinstance(params, dict):
        if is_notification:
            return None
        return _error(req_id, _JSONRPC_INVALID_PARAMS, "params must be an object")

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _response(req_id, _handle_initialize(params))
    if method == "ping":
        return _response(req_id, {})
    if method == "tools/list":
        return _response(req_id, {"tools": list_tools(cfg)})
    if method == "tools/call":
        try:
            return _response(req_id, _handle_tools_call(params, cfg))
        except ToolError as err:
            return _response(req_id, _tool_error_result(err))
    if is_notification:
        return None
    return _error(req_id, _JSONRPC_METHOD_NOT_FOUND, f"unknown method: {method}")


def serve(
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    config: ServerConfig | None = None,
) -> int:
    """Run the newline-delimited JSON-RPC loop until EOF."""
    cfg = config if config is not None else ServerConfig()
    for raw_line in stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            stdout.write(
                json.dumps(
                    _error(None, _JSONRPC_PARSE_ERROR, f"invalid JSON: {exc}"),
                    ensure_ascii=False,
                )
                + "\n"
            )
            stdout.flush()
            continue
        if not isinstance(message, dict):
            stdout.write(
                json.dumps(
                    _error(None, _JSONRPC_INVALID_REQUEST, "request must be an object"),
                    ensure_ascii=False,
                )
                + "\n"
            )
            stdout.flush()
            continue
        reply = handle_message(message, cfg)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=SERVER_NAME,
        description=(
            "Stdio MCP server for Cartable level-0 cards "
            f"({SERVER_NAME} {SERVER_VERSION}). Read-only by default."
        ),
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Pin the server to one project root (or cartable/ directory). Refuses per-call root overrides.",
    )
    parser.add_argument(
        "--allow-mutations",
        action="store_true",
        help="Enable write tools (init, open, update, receipt, status, claim, release). Grants stay human-only.",
    )
    parser.add_argument(
        "--allowed-roles",
        default=None,
        help=f"Comma-separated agent roles permitted for receipts and status (subset of: {', '.join(AGENT_ROLES)}).",
    )
    parser.add_argument(
        "--require-expect-revision",
        action="store_true",
        help="Require expect_revision on every mutation of an existing card.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    allowed_roles: frozenset[str] | None = None
    if args.allowed_roles is not None:
        parsed = frozenset(
            item.strip() for item in args.allowed_roles.split(",") if item.strip()
        )
        try:
            config = ServerConfig(
                root=args.root,
                allow_mutations=args.allow_mutations,
                allowed_roles=parsed,
                require_expect_revision=args.require_expect_revision,
            )
        except ValueError as exc:
            parser.error(str(exc))
    else:
        config = ServerConfig(
            root=args.root,
            allow_mutations=args.allow_mutations,
            allowed_roles=allowed_roles,
            require_expect_revision=args.require_expect_revision,
        )
    return serve(config=config)


if __name__ == "__main__":
    raise SystemExit(main())
