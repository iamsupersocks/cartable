"""Receipt writes with optional idempotency keys and revision preconditions.

One module serves the ``cartable`` CLI and the MCP server, so both surfaces
share the same replay, conflict, and staleness rules. The idempotency record
lives inside the receipt it protects, as one ``- Idempotency:`` line holding
three SHA-256 digests (the key, the normalised request, and the receipt as
written). The key and the receipt are therefore written in the same atomic file
replace: there is no separate journal that can disagree with the card.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, TypeVar

try:
    import fcntl
except ImportError:
    fcntl = None

from cartable_cli.cards import (
    DECISIONS_MD,
    OPTIONAL_STATE_KEYS,
    ROLES,
    STATE_KEYS,
    STATE_VALUES,
    _visible_lines,
    blank_comments,
    card_id_from_name,
    comment_integrity_problems,
    contract_digest,
    duplicate_section_problems,
    find_card,
    iter_card_paths,
    iter_receipts,
    matching_cards,
    one_line,
    read_text,
    render_receipt,
    template_bytes,
    write_bytes_exclusive,
    write_text,
)
from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import Document

_T = TypeVar("_T")

REFUSED_EXIT = 3
EXPORT_SCHEMA = "cartable.receipt_results.v1"
REFUSAL_REASONS = (
    "idempotency_conflict",
    "idempotency_uncertain",
    "revision_stale",
    "outcome_unknown",
)
LOOKUP_STATUSES = ("recorded", "not_recorded", "uncertain")

_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_REVISION_RE = re.compile(r"[0-9a-f]{64}\Z")
_IDEMPOTENCY_ANY = re.compile(r"^\s*[-*]\s+Idempotency\s*:", re.IGNORECASE)
_IDEMPOTENCY_LINE = re.compile(
    r"^-\s+Idempotency:\s+key=([0-9a-f]{64})\s+request=([0-9a-f]{64})"
    r"\s+receipt=([0-9a-f]{64})\s*$"
)
_IDEMPOTENCY_ANYWHERE = re.compile(r"[-*]\s+Idempotency\s*:", re.IGNORECASE)
_LOCK_ATTEMPTS = 64


class ReceiptRefused(CartableError):
    """A guarded card write that did not write, or whose outcome is unknown."""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        details: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message, code=REFUSED_EXIT)
        self.reason = reason
        self.details = details or {}

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"error": self.reason, "message": str(self)}
        if self.details:
            payload["details"] = dict(self.details)
        return payload


@dataclass(frozen=True)
class ReceiptRequest:
    """The normalised content of one receipt request. The date is not part of it."""

    role: str
    who: str
    session: str
    base: str
    result: str
    did: str
    checks: str
    state: tuple[tuple[str, str], ...]
    unknown: str
    limits: str
    pin_contract: bool

    def state_map(self) -> dict[str, str]:
        return dict(self.state)

    def digest(self) -> str:
        state = self.state_map()
        payload = {
            "v": 1,
            "role": self.role,
            "who": self.who,
            "session": self.session,
            "base": self.base,
            "result": self.result,
            "did": self.did,
            "checks": self.checks,
            "state": {
                name: state.get(name, "unknown") for name in (*STATE_KEYS, *OPTIONAL_STATE_KEYS)
            },
            "unknown": self.unknown,
            "limits": self.limits,
            "pin_contract": self.pin_contract,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(b"cartable.receipt.request.v1\n" + encoded).hexdigest()


@dataclass(frozen=True)
class ReceiptWrite:
    outcome: str
    card_id: str
    role: str
    block: str
    revision: str


@dataclass(frozen=True)
class KeyLookup:
    status: str
    request: str | None = None
    role: str | None = None
    date: str | None = None
    block: str | None = None


def build_request(
    *,
    role: str,
    who: str,
    session: str,
    base: str,
    result: str,
    did: str,
    checks: str,
    state: dict[str, str],
    unknown: str,
    limits: str,
    pin_contract: bool,
) -> ReceiptRequest:
    clean_who = one_line(who)
    if not clean_who:
        raise CartableError("who is empty")
    ordered = tuple(
        (key, state[key]) for key in (*STATE_KEYS, *OPTIONAL_STATE_KEYS) if key in state
    )
    return ReceiptRequest(
        role=role,
        who=clean_who,
        session=one_line(session),
        base=one_line(base),
        result=one_line(result),
        did=one_line(did),
        checks=one_line(checks),
        state=ordered,
        unknown=one_line(unknown),
        limits=one_line(limits),
        pin_contract=bool(pin_contract),
    )


def validate_key(raw: object) -> str:
    if not isinstance(raw, str) or _KEY_RE.fullmatch(raw) is None:
        raise CartableError(
            "idempotency key must be 1 to 128 characters from A-Z a-z 0-9 . _ : / - "
            "and start with a letter or digit"
        )
    return raw


def validate_revision(raw: object) -> str:
    if not isinstance(raw, str) or _REVISION_RE.fullmatch(raw) is None:
        raise CartableError(
            "expected revision must be the 64 lowercase hex characters returned by a card read"
        )
    return raw


def key_digest(key: str) -> str:
    return hashlib.sha256(("cartable.receipt.key.v1\n" + key).encode("utf-8")).hexdigest()


def revision_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def card_revision(path: Path) -> str:
    return revision_of(read_text(path))


@contextmanager
def card_lock(path: Path, *, required: bool = False) -> Iterator[None]:
    """Hold an exclusive lock on the card file for one read-modify-write.

    Writers replace the file, so the lock is taken on the open file and then
    checked against the path again. A waiter that wakes up on a replaced file
    retries on the new one. Without POSIX locks, unguarded writes proceed as
    before and guarded writes are refused.
    """
    if fcntl is None:
        if required:
            raise CartableError(
                "idempotency keys and revision checks need POSIX file locks, "
                "which this platform does not provide"
            )
        yield
        return
    handle = _acquire(path)
    try:
        yield
    finally:
        os.close(handle)


@contextmanager
def creation_lock(cards: Path) -> Iterator[None]:
    """Hold one lock on the cards directory from choosing an id to writing the card.

    A card that does not exist yet cannot be locked itself. Without this, two
    clients could pick the same id, or one could replace a card just created.
    """
    if fcntl is None:
        yield
        return
    try:
        handle = os.open(cards, os.O_RDONLY)
    except OSError as exc:
        raise CartableError(f"cannot open the cards directory: {exc.strerror}") from exc
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def _acquire(path: Path) -> int:
    for _attempt in range(_LOCK_ATTEMPTS):
        try:
            handle = os.open(path, os.O_RDONLY)
        except OSError as exc:
            raise CartableError(f"cannot open {path.name}: {exc.strerror}") from exc
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            opened = os.fstat(handle)
            current = os.stat(path)
        except FileNotFoundError as exc:
            os.close(handle)
            raise CartableError(f"card file disappeared while locking: {path.name}") from exc
        except BaseException:
            os.close(handle)
            raise
        if (opened.st_dev, opened.st_ino) == (current.st_dev, current.st_ino):
            return handle
        os.close(handle)
    raise CartableError(f"cannot lock {path.name}: the card kept changing")


def init_cartable(cartable: Path) -> tuple[str, str]:
    """Atomically create ``_template.md`` and ``decisions.md`` under ``creation_lock``."""
    cards = cartable / "cards"
    memory = cartable / "memory"
    try:
        cards.mkdir(parents=True, exist_ok=True)
        memory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CartableError(
            f"cannot create cartable directories: {exc.strerror or 'mkdir failed'}"
        ) from exc
    template = cards / "_template.md"
    decisions = memory / "decisions.md"
    with creation_lock(cards):
        try:
            template_status = (
                "created"
                if write_bytes_exclusive(template, template_bytes())
                else "unchanged"
            )
            decisions_status = (
                "created"
                if write_bytes_exclusive(decisions, DECISIONS_MD.encode("utf-8"))
                else "unchanged"
            )
        except OSError as exc:
            raise CartableError(
                f"cannot initialize cartable files: {exc.strerror or 'write failed'}"
            ) from exc
    return template_status, decisions_status


def mutate_card(
    path: Path,
    mutator: Callable[[Document], _T],
    *,
    action: str,
    expect_revision: str | None = None,
) -> tuple[Document, str, _T]:
    """Read, optionally verify ``expect_revision``, mutate, and save one card under lock.

    When ``expect_revision`` does not match the current card text on disk, raises
    :class:`ReceiptRefused` with reason ``revision_stale`` (exit code 3) without
    writing anything. When ``mutator`` leaves the document unchanged, skips the
    write and returns the current revision.
    """
    if expect_revision is not None:
        validate_revision(expect_revision)
    with card_lock(path, required=expect_revision is not None):
        text = read_text(path)
        current = revision_of(text)
        if expect_revision is not None and expect_revision != current:
            raise ReceiptRefused(
                "revision_stale",
                f"refusing {action}: the card changed after the expected revision "
                f"was read (expected {expect_revision[:12]}, current {current[:12]}); "
                "nothing was written; read the card again before retrying",
                details={
                    "expected_revision": expect_revision,
                    "current_revision": current,
                },
            )
        doc = Document.parse(text, path)
        before_lines = list(doc.lines)
        result = mutator(doc)
        if doc.lines != before_lines:
            new_text = doc.text()
            try:
                write_text(path, new_text)
            except OSError as exc:
                raise CartableError(
                    f"cannot write {path.name}: {exc.strerror or 'write failed'}"
                ) from exc
            new_revision = revision_of(new_text)
        else:
            new_revision = current
        return doc, new_revision, result


def _block_text(text: str, start: int, end: int) -> str:
    lines = text.split("\n")[start:end]
    while lines and lines[-1].strip() == "":
        lines.pop()
    return "\n".join(lines)


def _seal(block: str, key: str, request: str) -> str:
    """Digest of a keyed receipt as written: every line except the Idempotency one.

    Blank lines and trailing spaces are ignored. Any other edit, including to
    the date or the contract pin, gives another digest.
    """
    lines = [line.rstrip() for line in block.split("\n")]
    kept = [line for line in lines if line and not _IDEMPOTENCY_ANY.match(line)]
    payload = "\n".join(["cartable.receipt.block.v1", key, request, *kept])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def lookup_key(text: str, key: str) -> KeyLookup:
    """Find the receipt recorded under ``key`` in one card text.

    ``uncertain`` is never a success. It is returned when the record cannot be
    trusted for keys: a malformed, duplicated, or misplaced Idempotency line,
    an Idempotency line inside an HTML comment, the digest of the asked key
    anywhere else than on its own Idempotency line, two receipts with the same key
    (whichever key is asked for), a second Receipts section, an HTML comment
    that is unterminated or hides a receipt, or a receipt under the asked key
    whose content no longer matches its recorded digests. These checks catch
    accidental drift; they do not defend against a deliberate editor.
    """
    lines = _visible_lines(text)
    marked_total = sum(1 for line in lines if _IDEMPOTENCY_ANY.match(line))
    wanted = key_digest(key)
    marked_in_receipts = 0
    uncertain = len(_IDEMPOTENCY_ANYWHERE.findall(text)) != len(
        _IDEMPOTENCY_ANYWHERE.findall(blank_comments(text))
    )
    seen_keys: set[str] = set()
    matches: list[tuple[int, int, re.Match[str], str, str]] = []
    for receipt in iter_receipts(text):
        records: list[re.Match[str]] = []
        for index in range(receipt.start + 1, receipt.end):
            if not _IDEMPOTENCY_ANY.match(lines[index]):
                continue
            marked_in_receipts += 1
            parsed = _IDEMPOTENCY_LINE.match(lines[index])
            if parsed is None:
                uncertain = True
                continue
            records.append(parsed)
        if len(records) > 1:
            uncertain = True
            continue
        if not records:
            continue
        recorded_key = records[0].group(1)
        if recorded_key in seen_keys:
            uncertain = True
        seen_keys.add(recorded_key)
        if recorded_key == wanted:
            matches.append(
                (receipt.start, receipt.end, records[0], receipt.role, receipt.date)
            )
    if marked_in_receipts != marked_total:
        uncertain = True
    if comment_integrity_problems(text):
        uncertain = True
    if any("Receipts section" in message for _line, message in duplicate_section_problems(text)):
        uncertain = True
    # A damaged label or a lost dash leaves the digest behind: not a free key.
    if text.count(wanted) != len(matches):
        uncertain = True
    if uncertain or len(matches) > 1:
        return KeyLookup("uncertain")
    if not matches:
        return KeyLookup("not_recorded")
    start, end, record, role, day = matches[0]
    block = _block_text(text, start, end)
    if _seal(block, record.group(1), record.group(2)) != record.group(3):
        return KeyLookup("uncertain")
    return KeyLookup(
        "recorded",
        request=record.group(2),
        role=role,
        date=day,
        block=block,
    )


def _card_id(doc: Document, fallback: str) -> str:
    value = doc.value("id", default=None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return fallback


def record_receipt(
    path: Path,
    request: ReceiptRequest,
    *,
    day: str,
    card_id: str,
    key: str | None = None,
    expect_revision: str | None = None,
) -> ReceiptWrite:
    """Append one receipt, or replay the one already recorded under ``key``.

    Order: key replay or conflict first, then the revision precondition, then
    the write. A replay ignores the precondition and the date, because the
    receipt already exists. Nothing is written on any refusal.
    """
    guarded = key is not None or expect_revision is not None
    with card_lock(path, required=guarded):
        text = read_text(path)
        doc = Document.parse(text, path)
        current = revision_of(text)
        shown_id = _card_id(doc, card_id)
        request_digest = request.digest()
        if key is not None:
            found = lookup_key(text, key)
            if found.status == "uncertain":
                raise ReceiptRefused(
                    "idempotency_uncertain",
                    "refusing receipt: the card record is ambiguous for idempotency keys "
                    "(malformed, duplicated, hidden, or misplaced Idempotency line, a key "
                    "recorded twice, a keyed receipt edited after it was written, second "
                    "Receipts section, or broken HTML comment); nothing was written; fix "
                    "the card record before retrying",
                )
            if found.status == "recorded":
                if found.request != request_digest:
                    raise ReceiptRefused(
                        "idempotency_conflict",
                        "refusing receipt: this idempotency key already recorded a "
                        "different receipt on this card; nothing was written",
                    )
                return ReceiptWrite(
                    outcome="replayed",
                    card_id=shown_id,
                    role=found.role or request.role,
                    block=found.block or "",
                    revision=current,
                )
        if expect_revision is not None and expect_revision != current:
            raise ReceiptRefused(
                "revision_stale",
                "refusing receipt: the card changed after the expected revision was read; "
                "nothing was written; read the card again before writing a new receipt",
                details={
                    "expected_revision": expect_revision,
                    "current_revision": current,
                },
            )
        fields = {
            "role": request.role,
            "who": request.who,
            "session": request.session,
            "base": request.base,
            "result": request.result,
            "did": request.did,
            "checks": request.checks,
            "state": request.state_map(),
            "unknown": request.unknown,
            "limits": request.limits,
            "day": day,
            "contract": contract_digest(doc) if request.pin_contract else "",
        }
        block = render_receipt(**fields)
        if key is not None:
            wanted = key_digest(key)
            seal = _seal(block, wanted, request_digest)
            block = render_receipt(
                **fields, idempotency=f"key={wanted} request={request_digest} receipt={seal}"
            )
        doc.append_to_section("Receipts", block)
        new_text = doc.text()
        if key is not None and lookup_key(new_text, key).status != "recorded":
            raise ReceiptRefused(
                "idempotency_uncertain",
                "refusing receipt: it could not be read back from this card under its key; "
                "nothing was written; fix the card record before retrying",
            )
        try:
            write_text(path, new_text)
        except OSError as exc:
            raise ReceiptRefused(
                "outcome_unknown",
                f"receipt write outcome is unknown ({exc.strerror or 'write failed'}); "
                "this is not a success; look the key up or read the card before retrying",
            ) from exc
        return ReceiptWrite(
            outcome="written",
            card_id=shown_id,
            role=request.role,
            block=block,
            revision=revision_of(new_text),
        )


def receipt_payload(written: ReceiptWrite, shown_path: str) -> dict[str, object]:
    return {
        "card_id": written.card_id,
        "role": written.role,
        "path": shown_path,
        "receipt": written.block,
        "outcome": written.outcome,
        "revision": written.revision,
    }


def lookup_payload(path: Path, key: str, *, card_id: str, shown_path: str) -> dict[str, object]:
    """Read-only key lookup. It never writes and never takes the write lock."""
    text = read_text(path)
    doc = Document.parse(text, path)
    found = lookup_key(text, key)
    payload: dict[str, object] = {
        "card_id": _card_id(doc, card_id),
        "status": found.status,
        "revision": revision_of(text),
        "path": shown_path,
    }
    if found.status == "recorded":
        payload["role"] = found.role
        payload["date"] = found.date
        payload["receipt"] = found.block
    return payload


def _export_path(cartable: Path, card_id: str) -> Path:
    """The card. Only if no readable card matches, the one file whose name does."""
    try:
        matching_cards(cartable, card_id)
    except CartableError:
        named = [
            path
            for path in iter_card_paths(cartable / "cards")
            if card_id in (path.name, path.stem, card_id_from_name(path.name))
        ]
        if len(named) != 1:
            raise
        return named[0]
    return find_card(cartable, card_id)


def receipt_results(cartable: Path, card_id: str | None = None) -> dict[str, object]:
    """Closed-value export of receipt results, safe to share.

    Every value comes from a fixed list: role names, state keys, and state
    values. Card ids, titles, paths, dates, Who, Session, Base, Result, refs,
    keys, and any free text are never copied, even when they are malformed.
    """
    cards_dir = cartable / "cards"
    if not cards_dir.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")
    paths = [_export_path(cartable, card_id)] if card_id else iter_card_paths(cards_dir)
    allowed_keys = (*STATE_KEYS, *OPTIONAL_STATE_KEYS)
    cards: list[dict[str, object]] = []
    total = 0
    for path in paths:
        try:
            text = read_text(path)
        except CartableError:
            cards.append({"readable": False, "receipts": []})
            continue
        entries: list[dict[str, object]] = []
        for receipt in iter_receipts(text):
            if receipt.role not in ROLES:
                continue
            role = ROLES[ROLES.index(receipt.role)]
            state: dict[str, str] = {}
            for state_key in allowed_keys:
                value = receipt.state.get(state_key)
                if value in STATE_VALUES:
                    state[state_key] = STATE_VALUES[STATE_VALUES.index(value)]
            entries.append(
                {"role": role, "state": state, "state_ok": not receipt.state_errors}
            )
        total += len(entries)
        cards.append({"readable": True, "receipts": entries})
    return {
        "schema": EXPORT_SCHEMA,
        "card_count": len(cards),
        "receipt_count": total,
        "cards": cards,
    }
