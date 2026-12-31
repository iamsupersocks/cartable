"""Cards on disk: discovery, receipts, and the edits the commands share."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import stat
from dataclasses import dataclass, field
from datetime import date
from importlib.resources import files
from pathlib import Path

from cartable_cli.errors import CartableError
from cartable_cli.frontmatter import COMMENT_RE, Document, blank_comments

ROLES = ("planner", "worker", "verifier", "orchestrator", "human")
STATES = (
    "draft",
    "ready",
    "in_progress",
    "review",
    "human_review",
    "blocked",
    "done",
)
GRANTS = ("implement", "push", "merge", "deploy", "publish")
STATE_KEYS = ("implemented", "verified", "published", "deployed")
STATE_VALUES = ("yes", "no", "failed", "unknown", "n/a")
OPTIONAL_STATE_KEYS = ("merged",)
DELIVERY_KEYS = ("merge", "deploy", "publish")
DELIVERY_VALUES = ("required", "n/a")
DELIVERY_STATE = {"merge": "merged", "deploy": "deployed", "publish": "published"}
_STATE_TOKEN_KEYS = frozenset(STATE_KEYS) | frozenset(OPTIONAL_STATE_KEYS)

# Section 2 of the contract: who may move a card into each state.
WHO_MAY_SET = {
    "draft": set(ROLES),
    "ready": {"human", "orchestrator"},
    "in_progress": {"orchestrator"},
    "review": {"orchestrator"},
    "human_review": set(ROLES),
    "blocked": set(ROLES),
    "done": {"orchestrator"},
}

SHA_RE = re.compile(r"[0-9a-fA-F]{7,64}\Z")
_MEMORY_RE = re.compile(r"(?s)^(?:written|not needed):\s*\S.*\Z")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_RECEIPT_HEAD = re.compile(
    r"^###\s+Receipt\s+[—–-]\s+"
    r"(planner|worker|verifier|orchestrator|human)\s+[—–-]\s+"
    r"(\d{4}-\d{2}-\d{2})\s*$"
)
_H2 = re.compile(r"^##\s+")
_SAFE_PUBLIC_ID = re.compile(r"(?:[0-9]+|[a-z][a-z0-9]{0,7}-[0-9]+)\Z")
_UNIQUE_SECTIONS = ("Scope", "Acceptance", "Receipts")
_WHO_LINE = re.compile(r"^-\s+Who:\s*(.*?)\s*$")
_SESSION_LINE = re.compile(r"^-\s+Session:\s*(.*?)\s*$")
_DID_LINE = re.compile(r"^-\s+Did:\s*(.*?)\s*$")
_BASE_LINE = re.compile(r"^-\s+Base:\s*(.*?)\s*$")
_RESULT_LINE = re.compile(r"^-\s+Result:\s*(.*?)\s*$")
_RESULT_INLINE = re.compile(r"^(?:(?P<base>.*?)\s+)?Result:\s*(?P<result>.*)$")
_CONTRACT_LINE = re.compile(r"^-\s+Contract:\s*(.*?)\s*$")
_TOKEN_COMMIT = re.compile(r"(?<![A-Za-z0-9])commit:([^\s]+)")
_TOKEN_ARTIFACT = re.compile(r"(?<![A-Za-z0-9])artifact:([^\s]+)")
_VALID_COMMIT = re.compile(r"[0-9a-fA-F]{7,64}\Z")
_VALID_ARTIFACT = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_LEGACY_COMMIT = re.compile(
    r"(?<![A-Za-z0-9])commit[ \t]+([0-9a-fA-F]{7,64})(?![A-Za-z0-9])"
)
_PIN_RE = re.compile(r"[0-9a-f]{64}\Z")
_GRANT_ANY = re.compile(
    r"^Grants `([a-z]+)`(?: for commit [0-9a-fA-F]{7,64}| = (?:true|false))\.?$"
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_QUOTE = re.compile(r"^ {0,3}> ?")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-*+]|([0-9]{1,9})[.)])(?: {1,4}(?=[^ ])| (?= )|$)")
_RULE = re.compile(r"^ {0,3}([-*_])(?: *\1){2,}$")
_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)$")
_ATX = re.compile(r"^ {0,3}#{1,6}(?: |$)")
_TASK = re.compile(r"\s*(?:[-*+]|[0-9]+[.)])\s+\[[ xX]\]\s+")
_TABLE = re.compile(r"^ {0,3}(?:\| *)?:?-+:? *(?:\| *:?-+:? *)*\|?$")
_FOOTNOTE = re.compile(r"^ {0,3}\[\^[^\] ]+\]: *")
_COMMENT_BLOCK = re.compile(r"^ {0,3}<!--")
_LEGACY_GRANT_LINE = re.compile(r"^-\s+(Grants\s+`[a-z]+`(?:\s+for commit [0-9a-fA-F]{7,64}|\s*=\s*(?:true|false))\.?)\s*$")
_GRANT_COMMIT = re.compile(r"^Grants `([a-z]+)` for commit ([0-9a-fA-F]{7,64})\.?$")
_GRANT_TRUE = re.compile(r"^Grants `([a-z]+)` = true\.?$")
_PREFIX_RE = re.compile(r"[a-z][a-z0-9]{0,7}\Z")
# Shared filename key. The id is the leading number, or prefix-number.
# `0042-slug.md` is 0042; `a-0042-slug.md` is a-0042. The first hyphen
# segment alone is not an id: looking up `a` or `0042` must not find `a-0042`.
_CARD_FILENAME = re.compile(
    r"^(?:(?P<prefix>[a-z][a-z0-9]{0,7})-)?(?P<number>[0-9]+)-(?P<slug>.+)\.md\Z"
)
_APPROVER_ITEM = re.compile(r"^\s*[-*]\s+(\S.*?)\s*$")

DECISIONS_MD = (
    "# Decisions\n"
    "\n"
    "Dated decisions that outlive the card that produced them. "
    "Newest first, one entry per decision, each with a link to its card.\n"
)


@dataclass
class Receipt:
    role: str
    date: str
    start: int
    end: int
    state: dict[str, str] = field(default_factory=dict)
    state_line: int | None = None
    state_errors: list[str] = field(default_factory=list)
    who: str = ""
    who_line: int | None = None
    session: str = ""
    session_line: int | None = None
    dids: list[str] = field(default_factory=list)
    legacy_grants: list[str] = field(default_factory=list)
    base: str = ""
    result: str = ""
    contract: str | None = None
    binding_errors: list[tuple[int, str]] = field(default_factory=list)
    owner_only: bool = False


def today() -> str:
    return date.today().isoformat()


def template_bytes() -> bytes:
    return files("cartable_cli").joinpath("templates/_template.md").read_bytes()


def one_line(value: str | None) -> str:
    """Collapse a free-text field so it cannot open a new receipt, comment, or section."""
    if value is None:
        return ""
    text = value.replace("\x00", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    while True:
        cleaned = text.replace("<!--", "").replace("-->", "").replace("###", "")
        if cleaned == text:
            break
        text = cleaned
    return re.sub(r"\s+", " ", text).strip()


def slugify(title: str) -> str:
    slug = _SLUG_RE.sub("-", title.strip().lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    slug = slug[:60].strip("-")
    if not slug:
        raise CartableError("title must contain at least one letter or digit")
    return slug


def has_content(body: str, *, structured: bool) -> bool:
    """True when a section has text outside comments and template placeholders."""
    for line in blank_comments(body).splitlines():
        text = line.strip()
        if not text:
            continue
        if structured and (
            text in {"In:", "Out:", "-", "*"}
            or re.fullmatch(r"[-*]\s+\[[ xX]\]", text)
        ):
            continue
        return True
    return False


def memory_ok(value: object) -> bool:
    return isinstance(value, str) and _MEMORY_RE.fullmatch(value) is not None


def is_granted(value: object) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def grant_value_ok(value: object) -> bool:
    if isinstance(value, bool):
        return True
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def resolve_layout(explicit: str | None) -> tuple[Path, Path]:
    """Return ``(project_root, cartable_dir)``.

    Without ``--root``, walk upward from the working directory until a
    ``cartable/`` directory is found. ``--root`` is that project root, unless
    the path itself is already a ``cartable/`` directory (it holds ``cards/``).
    """
    if explicit:
        given = Path(explicit).expanduser().resolve()
        if given.exists() and not given.is_dir():
            raise CartableError(f"root is not a directory: {given}")
        return _layout_from(given)
    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        nested = candidate / "cartable"
        if nested.is_dir():
            return candidate, nested
    return current, current / "cartable"


def _layout_from(given: Path) -> tuple[Path, Path]:
    nested = given / "cartable"
    # A project root may itself be named "cartable" (a clone of this
    # repository is), so the directory name alone decides nothing.
    if nested.is_dir():
        return given, nested
    if (given / "cards").is_dir():
        return given.parent, given
    return given, nested


def display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def read_text(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CartableError(f"cannot read {path.name}: {exc}") from exc
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CartableError(f"{path.name} is not UTF-8") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _create_unique_temp(parent: Path, name: str, mode: int) -> tuple[int, Path]:
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    for _ in range(32):
        candidate = parent / f".{name}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(candidate, flags, mode)
            return fd, candidate
        except FileExistsError:
            continue
    raise OSError(errno.EEXIST, f"cannot allocate temporary file for {name}")


def _write_bytes_atomic(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    if not exclusive:
        try:
            existing_mode = stat.S_IMODE(path.stat().st_mode) & 0o777
        except FileNotFoundError:
            existing_mode = None
    # Pass 0o666 for new files so the kernel applies the process umask atomically.
    create_mode = 0o600 if existing_mode is not None else 0o666
    tmp_path: Path | None = None
    try:
        fd, tmp_path = _create_unique_temp(path.parent, path.name, create_mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            if existing_mode is not None and hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), existing_mode)
            os.fsync(handle.fileno())
        if exclusive:
            try:
                os.link(tmp_path, path)
            except OSError as exc:
                if exc.errno == errno.EEXIST:
                    raise FileExistsError(
                        errno.EEXIST, os.strerror(errno.EEXIST), str(path)
                    ) from exc
                if exc.errno in {
                    errno.EXDEV,
                    errno.EPERM,
                    errno.ENOSYS,
                    errno.EOPNOTSUPP,
                }:
                    ex_flags = (
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_BINARY", 0)
                    )
                    ex_fd = os.open(path, ex_flags, 0o666)
                    try:
                        with os.fdopen(ex_fd, "wb") as handle:
                            handle.write(data)
                            handle.flush()
                            os.fsync(handle.fileno())
                    except BaseException:
                        try:
                            path.unlink()
                        except OSError:
                            pass
                        raise
                else:
                    raise
        else:
            os.replace(tmp_path, path)
            tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def write_text(path: Path, text: str) -> None:
    _write_bytes_atomic(path, text.encode("utf-8"), exclusive=False)


def write_bytes_exclusive(path: Path, data: bytes) -> bool:
    """Atomically create ``path`` only if absent. Return True if created, False if existing."""
    try:
        _write_bytes_atomic(path, data, exclusive=True)
        return True
    except FileExistsError:
        return False


def load_document(path: Path) -> Document:
    return Document.parse(read_text(path), path)


def save_document(doc: Document, path: Path) -> None:
    write_text(path, doc.text())


def iter_card_paths(cards: Path) -> list[Path]:
    paths = [
        path
        for path in cards.glob("*.md")
        if not path.name.startswith("_") and path.is_file()
    ]

    def sort_key(path: Path) -> tuple[int, str, int, str]:
        parsed = parse_card_filename(path.name)
        if parsed is None:
            return (1, "", 0, path.name)
        prefix, _number_text, number, _slug = parsed
        return (0, prefix or "", number, path.name)

    return sorted(paths, key=sort_key)


def parse_card_filename(name: str) -> tuple[str | None, str, int, str] | None:
    """Return ``(prefix or None, number text, number, slug)`` for a card file."""
    match = _CARD_FILENAME.fullmatch(name)
    if match is None:
        return None
    number_text = match.group("number")
    return match.group("prefix"), number_text, int(number_text), match.group("slug")


def card_id_from_name(name: str) -> str | None:
    """Card id encoded in a file name: ``0001`` or ``a-0001``."""
    parsed = parse_card_filename(name)
    if parsed is None:
        return None
    prefix, number_text, _number, _slug = parsed
    if prefix:
        return f"{prefix}-{number_text}"
    return number_text


def validate_prefix(prefix: str) -> str:
    if _PREFIX_RE.fullmatch(prefix) is None:
        raise CartableError(
            f"invalid id prefix {prefix!r}: expected [a-z][a-z0-9]{{0,7}}"
        )
    return prefix


def next_id(cards: Path, prefix: str | None = None) -> str:
    """Next id for one sequence. ``prefix`` numbers ``a-0001`` apart from ``0001``."""
    if prefix is not None:
        validate_prefix(prefix)
    highest = 0
    if cards.is_dir():
        for path in cards.glob("*.md"):
            parsed = parse_card_filename(path.name)
            if parsed is None or parsed[0] != prefix:
                continue
            highest = max(highest, parsed[2])
    number = f"{highest + 1:04d}"
    if prefix:
        return f"{prefix}-{number}"
    return number


def _reject_card_id(card_id: str) -> None:
    if (
        not card_id
        or card_id.startswith(".")
        or "/" in card_id
        or "\\" in card_id
        or ".." in card_id
    ):
        raise CartableError(f"invalid card id: {card_id}")


def matching_cards(cartable: Path, card_id: str) -> list[Path]:
    """Every card whose id, file name, or stem is exactly ``card_id``.

    ``0042`` matches ``0042-slug.md`` and a frontmatter id of ``0042``.
    It does not match ``a-0042``. ``a`` does not match ``a-0042`` either.
    """
    _reject_card_id(card_id)
    cards = cartable / "cards"
    if not cards.is_dir():
        raise CartableError("no cartable/cards directory; run cartable init")
    matches: list[Path] = []
    broken: list[str] = []
    for path in sorted(cards.glob("*.md")):
        if path.name.startswith("_") or not path.is_file():
            continue
        try:
            doc = load_document(path)
        except CartableError as exc:
            broken.append(f"{path.name}: {exc}")
            continue
        names = {path.name, path.stem}
        front_id = doc.value("id", default="")
        if isinstance(front_id, str) and front_id:
            names.add(front_id)
        parsed = card_id_from_name(path.name)
        if parsed:
            names.add(parsed)
        if card_id in names:
            matches.append(path)
    if not matches:
        detail = f"; {broken[0]}" if broken else ""
        raise CartableError(f"card not found: {card_id}{detail}")
    return matches


def find_card(cartable: Path, card_id: str) -> Path:
    matches = matching_cards(cartable, card_id)
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise CartableError(f"ambiguous card id {card_id}: {names}")
    return matches[0]


def filename_title(path: Path) -> str:
    parsed = parse_card_filename(path.name)
    if parsed is not None:
        return parsed[3]
    return path.stem


def section_info(doc: Document, name: str) -> tuple[int, str] | None:
    """Heading line and body, to tell whether a section exists and has content.

    Comments are blanked over the whole card first, so one that opens on the
    heading line does not leave its text behind as content.
    """
    visible, literal = doc.section_readings(name)
    if visible:
        lines, (heading, end) = doc.visible_lines(), visible[0]
    elif literal:
        lines, (heading, end) = doc.lines, literal[0]
    else:
        return None
    return heading, "\n".join(lines[heading + 1 : end])


def _commented_lines(lines: list[str]) -> set[int]:
    """Lines that Markdown puts inside an HTML comment, first line excluded.

    This follows the block rules of GitHub's Markdown for what decides it: quotes,
    list items, footnotes, paragraphs, tables, fenced code and comments. A comment
    starts on a line that begins with ``<!--``, and ends with ``-->`` or with the
    quote, list item or footnote it is in. A marker in a paragraph, a code span or a code block hides nothing.
    """

    def cells(row: str) -> int:
        return len(re.findall(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", row.strip()))) + 1

    hidden: set[int] = set()
    outer: list[int] = []  # open containers: width of a list item, 0 for a quote, -4 for a footnote
    leaf = ""  # what is open inside: "text", "table", the fence, "<!--", or nothing
    before: str | None = None  # last line of the paragraph, None once it cannot head a table
    bare = False  # the open list item has nothing in it yet
    for index, line in enumerate(lines):
        text = line.expandtabs(4).rstrip("\r")
        depth = 0
        for width in outer:
            quote = None if width else _QUOTE.match(text)
            if width and text.startswith(" " * abs(width)):
                text = text[abs(width) :]
            elif width and not text.strip(" "):
                if line.rstrip("\r") if width < 0 else bare and depth == len(outer) - 1:
                    break
            elif quote:
                text = text[quote.end() :]
            else:
                break
            depth += 1
        text = text.rstrip(" ")
        inside = depth == len(outer)
        bare = bare and inside and not text
        if inside and leaf == "<!--":
            hidden.add(index)
            leaf = "" if "-->" in text else leaf
            continue
        fence = _FENCE.match(text)
        if inside and leaf not in ("", "text", "table"):
            if fence and fence.group(1).startswith(leaf) and not fence.group(2):
                leaf = ""
            continue
        follows = leaf == "text"  # this line may continue a paragraph
        opened: list[int] = []
        while True:
            quote = _QUOTE.match(text)
            note = _FOOTNOTE.match(text)
            item = None if quote or _RULE.match(text) else _LIST_ITEM.match(text)
            if item and follows and inside and not opened:
                # Only "1." and an item with text may interrupt a paragraph.
                if item.end() == len(text) or item.group(1) not in (None, "1"):
                    item = None
            if quote or note:
                opened.append(0 if quote else -4)
                text = text[(quote or note).end() :]
            elif item:
                bare = item.end() == len(text)
                opened.append(item.end() + bare)
                text = text[item.end() :]
                if _TASK.fullmatch(line.rstrip("\r")):
                    bare, text = True, ""
            else:
                break
        fence = _FENCE.match(text)
        if fence and not (fence.group(1)[0] == "`" and "`" in fence.group(2)):
            leaf = fence.group(1)
        elif _COMMENT_BLOCK.match(text):
            leaf = "" if "-->" in text else "<!--"
        elif not text or _ATX.match(text) or _RULE.match(text):
            leaf = ""
        elif follows and not opened:
            if inside and _UNDERLINE.match(text):
                leaf = ""
            elif inside and before is not None and _TABLE.match(text):
                leaf = "table" if cells(text) == cells(before) else leaf
                before = None
            elif before is not None:
                before = text
            continue
        elif text.startswith("    "):
            leaf = ""
        elif leaf != "table" or opened or not inside:
            leaf = "text"
            before = text
        outer[depth:] = opened
    return hidden


def rollback_problem(doc: Document) -> tuple[int, str] | None:
    """Line and reason when the card has no usable Rollback, or None.

    A deploy grant needs a plan a reader can see, so a section whose heading is
    inside an HTML comment does not count, whatever its text.
    """
    found = section_info(doc, "Rollback")
    if found is None:
        return 0, "the Rollback section is empty"
    if not has_content(found[1], structured=False):
        return found[0], "the Rollback section is empty"
    hidden = _commented_lines(doc.lines)
    if found[0] in hidden:
        # A comment above can make the first match the wrong one: look for a title
        # outside comments, however it is written, with text under it.
        shown = [index for index, _name in doc.headings() if index not in hidden]
        for index, line in enumerate(doc.lines):
            title = blank_comments(line).split("<!--")[0].strip(" \t\r#*_")
            if title == "Rollback" and index not in hidden:
                end = min((other for other in shown if other > index), default=len(doc.lines))
                if has_content("\n".join(doc.lines[index + 1 : end]), structured=False):
                    return None
        return found[0], "the Rollback heading is inside an HTML comment"
    return None


def protected_text(doc: Document, name: str) -> tuple[str, bool] | None:
    """Section text for contract pins and the grants guard, and whether it is plain.

    Plain text is the section body. When an HTML comment leaves two ways to
    read where the section is, or hides its heading, the text is each reading in
    full, heading line and comments included, with its kind and length. An edit
    to either then counts, and so does a swap, so a comment cannot take a change
    out of sight.
    """
    visible, literal = doc.section_readings(name)
    if not visible and not literal:
        return None
    if visible == literal:
        heading, end = visible[0]
        return "\n".join(doc.lines[heading + 1 : end]), True
    # A plain body never holds a "## " line, so the two forms cannot collide.
    parts = ["## more than one reading"]
    for kind, extents in (("visible", visible), ("literal", literal)):
        for heading, end in extents:
            parts += [f"{kind}, {end - heading} lines", *doc.lines[heading:end]]
    return "\n".join(parts), False


def _visible_lines(text: str) -> list[str]:
    lines = blank_comments(text).split("\n")
    if text.endswith("\n") and lines:
        lines = lines[:-1]
    return lines


def _heading_name(line: str) -> str | None:
    if _H2.match(line) is None:
        return None
    return line[2:].strip()


def duplicate_section_problems(text: str) -> list[tuple[int, str]]:
    """Second visible Scope, Acceptance, or Receipts heading.

    HTML comments are blanked first, so a heading that exists only inside a
    comment is not a second section.
    """
    found: dict[str, list[int]] = {name: [] for name in _UNIQUE_SECTIONS}
    for index, line in enumerate(_visible_lines(text)):
        name = _heading_name(line)
        if name in found:
            found[name].append(index)
    problems: list[tuple[int, str]] = []
    for name in _UNIQUE_SECTIONS:
        indexes = found[name]
        if len(indexes) > 1:
            problems.append((indexes[1] + 1, f"more than one visible {name} section"))
    return problems


def iter_receipts(text: str) -> list[Receipt]:
    """Receipts inside the first ``## Receipts`` section, outside HTML comments.

    A later ``## Receipts`` heading is not merged into this list. The evidence
    decision rejects that second visible section. Receipt-like headings inside
    Outcome, Scope, Context, or Rollback do not forge verifier or human receipts.
    """
    lines = _visible_lines(text)

    section_start: int | None = None
    section_end = len(lines)
    for index, line in enumerate(lines):
        heading_name = _heading_name(line)
        if heading_name is None:
            continue
        if section_start is not None:
            section_end = index
            break
        if heading_name == "Receipts":
            section_start = index + 1

    if section_start is None:
        return []

    headings: list[tuple[int, str, str]] = []
    for index in range(section_start, section_end):
        match = _RECEIPT_HEAD.match(lines[index])
        if match:
            headings.append((index, match.group(1), match.group(2)))
    receipts: list[Receipt] = []
    for position, (start, role, day) in enumerate(headings):
        end = headings[position + 1][0] if position + 1 < len(headings) else section_end
        state, state_line, errors = _parse_state_lines(lines, start + 1, end)
        who, who_line, session, session_line, dids, legacy_grants = _parse_who_did(
            lines, start + 1, end
        )
        base, result, contract, binding_errors = _parse_binding(lines, start + 1, end)
        receipts.append(
            Receipt(
                role=role,
                date=day,
                start=start,
                end=end,
                state=state,
                state_line=state_line,
                state_errors=errors,
                who=who,
                who_line=who_line,
                session=session,
                session_line=session_line,
                dids=dids,
                legacy_grants=legacy_grants,
                base=base,
                result=result,
                contract=contract,
                binding_errors=binding_errors,
                owner_only=_names_owner_only(lines[start:end], role, who, day),
            )
        )
    return receipts


def _names_owner_only(lines: list[str], role: str, who: str, day: str) -> bool:
    """Whether a receipt is exactly what ``claim`` or ``release`` writes."""
    written = [line.rstrip() for line in lines if line.strip()]
    for verb in ("claimed", "released"):
        text = render_receipt(
            role="orchestrator",
            who=who,
            base="",
            result="",
            did=f"{verb} by {who}",
            checks="",
            state=parse_state_arg(None),
            unknown="",
            limits="",
            day=day,
        )
        if role == "orchestrator" and written == [line.rstrip() for line in text.split("\n")]:
            return True
    return False


def _parse_who_did(
    lines: list[str], start: int, end: int
) -> tuple[str, int | None, str, int | None, list[str], list[str]]:
    who = ""
    who_line: int | None = None
    session = ""
    session_line: int | None = None
    dids: list[str] = []
    legacy_grants: list[str] = []
    for index in range(start, end):
        who_match = _WHO_LINE.match(lines[index])
        if who_match and who_line is None:
            who = who_match.group(1).strip()
            who_line = index
            continue
        session_match = _SESSION_LINE.match(lines[index])
        if session_match and session_line is None:
            session = session_match.group(1).strip()
            session_line = index
            continue
        did_match = _DID_LINE.match(lines[index])
        if did_match:
            dids.append(did_match.group(1).strip())
            continue
        legacy_match = _LEGACY_GRANT_LINE.match(lines[index])
        if legacy_match:
            legacy_grants.append(legacy_match.group(1).strip())
    return who, who_line, session, session_line, dids, legacy_grants


def _parse_state_lines(
    lines: list[str], start: int, end: int
) -> tuple[dict[str, str], int | None, list[str]]:
    state: dict[str, str] = {}
    state_line: int | None = None
    errors: list[str] = []
    seen = False
    for index in range(start, end):
        match = re.match(r"^-\s+State:\s*(.*?)\s*$", lines[index])
        if match is None:
            continue
        if seen:
            errors.append("duplicate State line in receipt")
            continue
        seen = True
        state_line = index
        body = match.group(1)
        if not body.strip():
            errors.append("empty receipt State line")
            continue
        for token in body.split():
            if "=" not in token:
                errors.append(f"invalid receipt state token {token!r}")
                continue
            key, value = token.split("=", 1)
            if key not in _STATE_TOKEN_KEYS:
                errors.append(
                    f"unknown receipt state key {key!r}; "
                    "expected implemented, verified, published, deployed"
                )
                continue
            if key in state:
                errors.append(f"duplicate receipt state key {key!r}")
                continue
            if value not in STATE_VALUES:
                errors.append(
                    f"invalid receipt state value {value!r}; "
                    "expected yes, no, failed, unknown, or n/a"
                )
                continue
            state[key] = value
    return state, state_line, errors


@dataclass(frozen=True)
class Candidate:
    kind: str
    ident: str


@dataclass(frozen=True)
class VerifierVerdict:
    value: str | None
    receipt: Receipt | None
    index: int | None


@dataclass
class EvidenceDecision:
    accepted: bool
    problems: list[str]
    schema_problems: list[str]
    guidance: dict[str, object]
    qa_accepted: bool = False
    retry_note: str | None = None


def _parse_binding(
    lines: list[str], start: int, end: int
) -> tuple[str, str, str | None, list[tuple[int, str]]]:
    base = ""
    result = ""
    contract: str | None = None
    seen_base = False
    seen_result = False
    seen_contract = False
    errors: list[tuple[int, str]] = []
    for index in range(start, end):
        base_match = _BASE_LINE.match(lines[index])
        if base_match:
            raw = base_match.group(1).strip()
            inline = _RESULT_INLINE.match(raw)
            if seen_base:
                errors.append((index, "duplicate Base binding in receipt"))
                if inline and seen_result:
                    errors.append((index, "duplicate Result binding in receipt"))
                continue
            seen_base = True
            if inline:
                base = (inline.group("base") or "").strip()
                if seen_result:
                    errors.append((index, "duplicate Result binding in receipt"))
                else:
                    seen_result = True
                    result = (inline.group("result") or "").strip()
            else:
                base = raw
            continue
        result_match = _RESULT_LINE.match(lines[index])
        if result_match:
            if seen_result:
                errors.append((index, "duplicate Result binding in receipt"))
                continue
            seen_result = True
            result = result_match.group(1).strip()
            continue
        contract_match = _CONTRACT_LINE.match(lines[index])
        if contract_match:
            if seen_contract:
                errors.append((index, "duplicate Contract binding in receipt"))
                continue
            seen_contract = True
            contract = contract_match.group(1).strip()
    return base, result, contract, errors


def inspect_candidate(text: str) -> tuple[Candidate | None, str | None]:
    """Return one explicit candidate, or an error when the token is not exact.

    ``commit:aaaaaaaZ`` is malformed and is not read as ``aaaaaaa``. Two
    different machine tokens in one field are ambiguous. A well-formed
    machine token wins over the legacy ``commit <sha>`` form.
    """
    if not text:
        return None, None
    malformed = False
    machines: list[tuple[int, Candidate]] = []
    distinct: set[tuple[str, str]] = set()
    for match in _TOKEN_COMMIT.finditer(text):
        token = match.group(1)
        if _VALID_COMMIT.fullmatch(token) is None:
            malformed = True
            continue
        candidate = Candidate("commit", token.lower())
        machines.append((match.start(), candidate))
        distinct.add((candidate.kind, candidate.ident))
    for match in _TOKEN_ARTIFACT.finditer(text):
        token = match.group(1)
        if _VALID_ARTIFACT.fullmatch(token) is None:
            malformed = True
            continue
        candidate = Candidate("artifact", token)
        machines.append((match.start(), candidate))
        distinct.add((candidate.kind, candidate.ident))
    if malformed:
        return None, "malformed candidate token"
    if not machines:
        found: Candidate | None = None
        for match in _LEGACY_COMMIT.finditer(text):
            found = Candidate("commit", match.group(1).lower())
        return found, None
    if len(distinct) > 1:
        return None, "ambiguous candidate token"
    machines.sort(key=lambda item: item[0])
    return machines[-1][1], None


def parse_candidate(text: str) -> Candidate | None:
    """Explicit candidate in one Base or Result field.

    A machine form (``commit:<sha>`` or ``artifact:<id>``) wins over the
    legacy ``commit <sha>`` form. Did, Checks, and Outcome are not read.
    A malformed or ambiguous token yields None rather than a shorter sha.
    """
    candidate, _issue = inspect_candidate(text)
    return candidate


def _output_candidate(receipt: Receipt, *, strict: bool) -> Candidate | None:
    """Delivery output. Strict mode never substitutes Base for an empty Result."""
    candidate, issue = inspect_candidate(receipt.result)
    if issue is not None or candidate is not None or strict:
        return candidate
    return parse_candidate(receipt.base)


def records_grant(receipt: Receipt) -> bool:
    if receipt.legacy_grants:
        return True
    for did in receipt.dids:
        if _GRANT_ANY.fullmatch(did.strip()):
            return True
    return False


def last_worker_index(receipts: list[Receipt]) -> int:
    found = -1
    for index, receipt in enumerate(receipts):
        if receipt.role == "worker":
            found = index
    return found


def latest_verifier_verdict(
    receipts: list[Receipt], start_index: int, *, stop_at_worker: bool
) -> VerifierVerdict:
    """Last ``verified=yes`` or ``verified=failed`` after ``start_index``.

    A missing ``verified`` key is neither yes nor failed. When
    ``stop_at_worker`` is set, the next worker receipt ends the window.
    """
    value: str | None = None
    chosen: Receipt | None = None
    chosen_index: int | None = None
    for offset, receipt in enumerate(receipts[start_index + 1 :], start=start_index + 1):
        if stop_at_worker and receipt.role == "worker":
            break
        if receipt.role != "verifier":
            continue
        verdict = receipt.state.get("verified")
        if verdict not in {"yes", "failed"}:
            continue
        value = verdict
        chosen = receipt
        chosen_index = offset
    return VerifierVerdict(value=value, receipt=chosen, index=chosen_index)


def worker_window_verdict(receipts: list[Receipt], worker_index: int) -> str | None:
    """Last verifier verdict in one worker window. The last yes or failed wins."""
    return latest_verifier_verdict(
        receipts, worker_index, stop_at_worker=True
    ).value


def _canonical_section(body: str) -> str:
    normalised = body.replace("\r\n", "\n").replace("\r", "\n")
    blanked = blank_comments(normalised)
    lines = [line.rstrip(" \t") for line in blanked.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def contract_digest(doc: Document) -> str:
    """SHA-256 of canonical Scope, a separator, and canonical Acceptance."""
    scope = protected_text(doc, "Scope")
    acceptance = protected_text(doc, "Acceptance")
    if scope is None or acceptance is None:
        raise CartableError("contract pin requires Scope and Acceptance sections")
    payload = "\n---\n".join(
        _canonical_section(text) if plain else text for text, plain in (scope, acceptance)
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def try_contract_digest(doc: Document) -> str | None:
    try:
        return contract_digest(doc)
    except CartableError:
        return None


def classify_pin(raw: str | None, digest: str | None) -> str:
    if raw is None:
        return "absent"
    if _PIN_RE.fullmatch(raw) is None:
        return "malformed"
    if digest is None or raw != digest:
        return "mismatch"
    return "match"


def evidence_mode(doc: Document) -> tuple[str, list[str]]:
    """Absent ``evidence`` is legacy. Only ``strict`` is the other valid mode."""
    item = doc.scalar("evidence")
    if item is None:
        return "legacy", []
    if (not item.is_map) and isinstance(item.value, str) and item.value == "strict":
        return "strict", []
    return "invalid", ["evidence must be absent or strict"]


def delivery_requirements(doc: Document) -> tuple[list[str], list[str], bool]:
    """Return required keys, schema problems, and whether the map is absent."""
    item = doc.scalar("delivery")
    if item is None:
        return [], [], True
    if not item.is_map:
        return [], ["delivery must be a map"], False
    required: list[str] = []
    problems: list[str] = []
    known = set(DELIVERY_KEYS)
    for child in doc.scalars:
        if child.parent != "delivery":
            continue
        if child.key not in known:
            problems.append(
                f"unknown delivery key {child.key!r}; expected merge, deploy, publish"
            )
            continue
        if child.is_map or child.value not in DELIVERY_VALUES:
            shown = child.value if not child.is_map else "map"
            problems.append(
                f"delivery.{child.key} must be required or n/a (found {shown!r})"
            )
            continue
        if child.value == "required":
            required.append(child.key)
    return required, problems, False


def verifier_yes_after_last_worker(receipts: list[Receipt]) -> bool:
    """True when the decisive verifier after the last worker has ``verified=yes``.

    The latest ``yes`` or ``failed`` wins. A missing ``verified`` key is not ``yes``.
    """
    verdict = latest_verifier_verdict(
        receipts, last_worker_index(receipts), stop_at_worker=False
    )
    return verdict.value == "yes"


def verifier_session_problems(
    receipts: list[Receipt], *, require_session: bool = False
) -> list[str]:
    """Refuse self-verified cards when worker and verifier share a session id."""
    last_index = last_worker_index(receipts)
    last_worker = receipts[last_index] if last_index >= 0 else None
    verdict = latest_verifier_verdict(receipts, last_index, stop_at_worker=False)
    accepting_verifier = verdict.receipt if verdict.value == "yes" else None

    if accepting_verifier is None:
        return []

    problems: list[str] = []
    v_session = accepting_verifier.session.strip()
    if v_session.lower() in {"same", "self"}:
        problems.append(
            f"verifier receipt declares non-independent session {v_session!r}"
        )
    if last_worker is not None:
        w_session = last_worker.session.strip()
        if w_session and v_session and w_session.casefold() == v_session.casefold():
            problems.append(
                f"verifier receipt shares session {v_session!r} with the last "
                "worker receipt (verification must run in a separate session)"
            )
    if require_session:
        if not v_session:
            problems.append(
                "verifier receipt is missing '- Session: <id>' (--strict-session)"
            )
        if last_worker is not None and not last_worker.session.strip():
            problems.append(
                "last worker receipt is missing '- Session: <id>' (--strict-session)"
            )
    return problems


def _closing_receipts(receipts: list[Receipt]) -> tuple[Receipt, Receipt] | None:
    """The last worker receipt and the last orchestrator receipt after it.

    ``claim`` and ``release`` also write orchestrator receipts. They only name
    the owner, so they say nothing about who closes.
    """
    last_index = last_worker_index(receipts)
    if last_index < 0:
        return None
    for receipt in reversed(receipts[last_index + 1 :]):
        if receipt.role == "orchestrator" and not receipt.owner_only:
            return receipts[last_index], receipt
    return None


def self_closing_problem(receipts: list[Receipt]) -> str | None:
    """Set when the session that did the work also wrote the closing receipt."""
    pair = _closing_receipts(receipts)
    if pair is None:
        return None
    worker, closer = (receipt.session.strip() for receipt in pair)
    if not worker or worker.casefold() != closer.casefold():
        return None
    return (
        f"orchestrator receipt shares session {closer!r} with the last worker receipt "
        "(the pass that did the work must not close the card)"
    )


def closing_warning(receipts: list[Receipt]) -> str | None:
    """What to say when a card closes and the worker may have closed its own work.

    Different session ids settle it. Without both ids, the same ``Who`` proves
    nothing either way, since one model may run two separate passes.
    """
    problem = self_closing_problem(receipts)
    if problem is not None:
        return problem
    pair = _closing_receipts(receipts)
    if pair is None or all(receipt.session.strip() for receipt in pair):
        return None
    worker, closer = (receipt.who.strip().casefold() for receipt in pair)
    if not worker or worker != closer:
        return None
    return (
        "the last worker receipt and the orchestrator receipt have the same Who, and "
        "without both '- Session:' ids nothing shows that a different pass closed the card"
    )


def parse_delivery_arg(spec: str) -> dict[str, str]:
    """Parse ``merge=required,deploy=n/a`` into a one-level delivery map."""
    found: dict[str, str] = {}
    if spec.strip() == "":
        raise CartableError("delivery is empty")
    seen: set[str] = set()
    for part in spec.split(","):
        item = part.strip()
        if not item:
            continue
        if "=" not in item:
            raise CartableError(f"invalid delivery item {item!r}; expected key=value")
        key, value = (piece.strip() for piece in item.split("=", 1))
        if key not in DELIVERY_KEYS:
            raise CartableError(
                f"unknown delivery key {key!r}; expected merge, deploy, publish"
            )
        if key in seen:
            raise CartableError(f"duplicate delivery key {key!r}")
        if value not in DELIVERY_VALUES:
            raise CartableError(
                f"invalid delivery value {value!r}; expected required or n/a"
            )
        seen.add(key)
        found[key] = value
    if not found:
        raise CartableError("delivery is empty")
    return found


def _pin_message(role: str, status: str) -> str:
    if status == "malformed":
        return f"{role} contract pin is not 64 lowercase hex"
    return f"{role} contract pin does not match current Scope and Acceptance"


def _candidate_label(candidate: Candidate | None) -> str | None:
    if candidate is None:
        return None
    return candidate.ident


def _evidence_fact(receipt: Receipt, candidate: Candidate | None) -> dict[str, object]:
    verified = receipt.state.get("verified")
    return {
        "role": receipt.role,
        "date": receipt.date,
        "candidate": _candidate_label(candidate),
        "verified": verified,
    }


def _matching_delivery_receipts(
    receipts: list[Receipt],
    delivery_key: str,
    worker_candidate: Candidate | None,
    verifier_index: int | None,
    *,
    strict: bool,
) -> list[Receipt]:
    """Every non-grant receipt that proves one required delivery step."""
    state_key = DELIVERY_STATE[delivery_key]
    found: list[Receipt] = []
    for index, receipt in enumerate(receipts):
        if verifier_index is None or index < verifier_index:
            continue
        if records_grant(receipt):
            continue
        if receipt.state.get(state_key) != "yes":
            continue
        if worker_candidate is None:
            continue
        if _output_candidate(receipt, strict=strict) != worker_candidate:
            continue
        found.append(receipt)
    return found


def _card_status(doc: Document) -> str:
    raw = doc.value("status", default="")
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _shown_status(status: str) -> str:
    if status in STATES:
        return status
    return ""


def _card_public_id(doc: Document) -> str:
    raw = doc.value("id", default="")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _safe_public_id(value: str) -> bool:
    return _SAFE_PUBLIC_ID.fullmatch(value) is not None


def _shown_card_id(doc: Document) -> str:
    raw = _card_public_id(doc)
    if raw == "" or _safe_public_id(raw):
        return raw
    path = doc.path
    if isinstance(path, Path):
        parsed = card_id_from_name(path.name)
        if parsed is not None and _safe_public_id(parsed):
            return parsed
    return ""


def _retry_budget_note(doc: Document, receipts: list[Receipt]) -> str | None:
    """Count receipts across worker attempts without interpreting or echoing the budget."""
    budget = doc.value("budget")
    if not isinstance(budget, str) or not budget.strip():
        return None
    refusals = 0
    for receipt in reversed(receipts):
        if receipt.role == "human":
            break
        if receipt.role == "verifier" and receipt.state.get("verified") == "failed":
            refusals += 1
    if not refusals:
        return None
    return (
        f"Verifier refusals since last human receipt: {refusals}. "
        "Check the budget before retrying. If exhausted, request human review."
    )


def decide_evidence(
    doc: Document, receipts: list[Receipt], *, strict_session: bool
) -> EvidenceDecision:
    """Shared QA decision for done, check, status, stats, next, and explain.

    Absent ``evidence`` is legacy. ``evidence: strict`` is strict. An empty,
    malformed, or other value is a schema error. Legacy cards do not block on
    a missing pin or a one-sided candidate. A present pin that does not match,
    two explicit candidates that differ, or a malformed candidate token blocks
    in both modes. A second visible Scope, Acceptance, or Receipts section, or a
    second Base, Result, or Contract binding in one receipt, also blocks in both
    modes. HTML comments are not counted. The worker candidate is Result only.
    The verifier candidate is Base only. Strict delivery does not substitute
    Base for Result.
    ``qa_accepted`` is chronology plus those bindings. It does not include
    delivery, memory, or session independence. ``accepted`` is closure.
    """
    mode, mode_problems = evidence_mode(doc)
    required, delivery_schema, delivery_absent = delivery_requirements(doc)
    schema = [*mode_problems, *delivery_schema]

    last_index = last_worker_index(receipts)
    last_worker = receipts[last_index] if last_index >= 0 else None
    verdict = latest_verifier_verdict(receipts, last_index, stop_at_worker=False)
    digest = try_contract_digest(doc)

    worker_candidate, worker_issue = (
        inspect_candidate(last_worker.result) if last_worker is not None else (None, None)
    )
    verifier_candidate, verifier_issue = (
        inspect_candidate(verdict.receipt.base) if verdict.receipt is not None else (None, None)
    )
    worker_pin = classify_pin(None if last_worker is None else last_worker.contract, digest)
    verifier_pin = classify_pin(
        None if verdict.receipt is None else verdict.receipt.contract, digest
    )

    problems: list[str] = []
    problems.extend(schema)
    if worker_issue is not None:
        problems.append("worker result has a malformed or ambiguous candidate token")
    if verifier_issue is not None:
        problems.append("verifier base has a malformed or ambiguous candidate token")

    state_errors = [error for receipt in receipts for error in receipt.state_errors]
    comment_problems = [message for _line, message in comment_integrity_problems(doc.text())]
    record_problems = [*state_errors, *comment_problems]
    problems.extend(record_problems)

    structure_notes: list[str] = []
    seen_notes: set[str] = set()
    for section_problem in duplicate_section_problems(doc.text()):
        section_message = section_problem[1]
        if section_message not in seen_notes:
            seen_notes.add(section_message)
            structure_notes.append(section_message)
    for receipt in receipts:
        for binding_problem in receipt.binding_errors:
            binding_message = binding_problem[1]
            if binding_message not in seen_notes:
                seen_notes.add(binding_message)
                structure_notes.append(binding_message)
    structure_blocked = bool(structure_notes)
    problems.extend(structure_notes)

    qa_rejected = verdict.value == "failed"
    if qa_rejected:
        problems.append(
            "verifier receipt has verified=failed after the last worker receipt"
        )

    pin_stale = False
    stale_notes: list[str] = []
    if worker_pin in {"malformed", "mismatch"}:
        pin_stale = True
        note = _pin_message("worker", worker_pin)
        problems.append(note)
        stale_notes.append(note)
    if verifier_pin in {"malformed", "mismatch"}:
        pin_stale = True
        note = _pin_message("verifier", verifier_pin)
        problems.append(note)
        stale_notes.append(note)

    mismatch = (
        worker_issue is None
        and verifier_issue is None
        and worker_candidate is not None
        and verifier_candidate is not None
        and worker_candidate != verifier_candidate
    )
    if mismatch:
        note = "worker result candidate does not match verifier base candidate"
        problems.append(note)
        stale_notes.append(note)
    if worker_issue is not None:
        stale_notes.append("worker result candidate token is malformed or ambiguous")
    if verifier_issue is not None:
        stale_notes.append("verifier base candidate token is malformed or ambiguous")
    if structure_blocked:
        stale_notes.extend(structure_notes)

    worker_candidate_hole = (
        mode == "strict" and worker_candidate is None and worker_issue is None
    )
    worker_pin_hole = mode == "strict" and worker_pin == "absent"
    verifier_candidate_hole = (
        mode == "strict" and verifier_candidate is None and verifier_issue is None
    )
    verifier_pin_hole = mode == "strict" and verifier_pin == "absent"
    candidate_missing = worker_candidate_hole or verifier_candidate_hole
    contract_missing = worker_pin_hole or verifier_pin_hole
    if candidate_missing:
        problems.append(
            "strict evidence requires an explicit candidate on the worker result "
            "and the verifier base"
        )
    if contract_missing:
        problems.append(
            "strict evidence requires a contract pin on the worker and verifier receipts"
        )

    qa_missing = verdict.value not in {"yes", "failed"}
    if qa_missing:
        problems.append(
            "no verifier receipt with verified=yes after the last worker receipt"
        )

    session_problems: list[str] = []
    if verdict.value == "yes":
        session_problems = verifier_session_problems(
            receipts, require_session=strict_session
        )
        problems.extend(session_problems)
    self_closing = self_closing_problem(receipts) if strict_session else None
    if self_closing is not None:
        problems.append(self_closing)

    qa_state_blocked = bool(
        (last_worker is not None and last_worker.state_errors)
        or (verdict.receipt is not None and verdict.receipt.state_errors)
    )
    bindings_ok = (
        not schema
        and not pin_stale
        and not mismatch
        and not candidate_missing
        and not contract_missing
        and worker_issue is None
        and verifier_issue is None
        and not qa_state_blocked
        and not comment_problems
        and not structure_blocked
        and verdict.value == "yes"
    )
    delivery_gaps: list[str] = []
    delivery_missing: list[str] = []
    matched: list[Receipt] = []
    if bindings_ok:
        for delivery_key in required:
            matches = _matching_delivery_receipts(
                receipts,
                delivery_key,
                worker_candidate,
                verdict.index,
                strict=mode == "strict",
            )
            if not matches:
                delivery_missing.append(delivery_key)
                delivery_gaps.append(
                    f"delivery {delivery_key}=required is not evidenced "
                    "for the accepted candidate"
                )
            else:
                matched.extend(matches)
        problems.extend(delivery_gaps)

    qa_accepted = bindings_ok
    accepted = (
        qa_accepted
        and not session_problems
        and self_closing is None
        and not delivery_gaps
        and not record_problems
    )

    limitations: list[str] = []
    if mode == "legacy":
        limitations.append("legacy_chronology")
        if not (worker_pin == "match" and verifier_pin == "match"):
            limitations.append("contract_unbound")
        candidates_bound = (
            worker_issue is None
            and verifier_issue is None
            and worker_candidate is not None
            and verifier_candidate is not None
            and worker_candidate == verifier_candidate
        )
        if not candidates_bound:
            limitations.append("candidate_unbound")
        if delivery_absent:
            limitations.append("delivery_unbound")

    evidence: list[dict[str, object]] = []
    included_starts: set[int] = set()
    if last_worker is not None:
        evidence.append(_evidence_fact(last_worker, None if worker_issue else worker_candidate))
        included_starts.add(last_worker.start)
    if verdict.receipt is not None:
        evidence.append(
            _evidence_fact(verdict.receipt, None if verifier_issue else verifier_candidate)
        )
        included_starts.add(verdict.receipt.start)
    if bindings_ok:
        seen_delivery: set[int] = set()
        ordered = sorted(matched, key=lambda receipt: receipt.start)
        for receipt in ordered:
            if receipt.start in seen_delivery or receipt.start in included_starts:
                seen_delivery.add(receipt.start)
                continue
            seen_delivery.add(receipt.start)
            included_starts.add(receipt.start)
            evidence.append(
                _evidence_fact(receipt, _output_candidate(receipt, strict=mode == "strict"))
            )

    status = _card_status(doc)
    card_id = _shown_card_id(doc)
    latest_verifier = None
    for receipt in receipts[last_index + 1 :]:
        if receipt.role == "verifier":
            latest_verifier = receipt
    observed_verified = None
    if latest_verifier is not None:
        observed_verified = latest_verifier.state.get("verified")
    reason, owner_role, next_step = _guidance_reason(
        status=status,
        card_id=card_id,
        qa_rejected=qa_rejected,
        record_blocked=bool(record_problems),
        comment_blocked=bool(comment_problems),
        state_blocked=bool(state_errors),
        schema_blocked=bool(schema),
        schema_note=_schema_note(mode_problems, delivery_schema),
        evidence_stale=bool(
            pin_stale or mismatch or worker_issue or verifier_issue or structure_blocked
        ),
        stale_notes=stale_notes,
        structure_blocked=structure_blocked,
        worker_issue=worker_issue is not None,
        verifier_issue=verifier_issue is not None,
        candidate_missing=candidate_missing,
        contract_missing=contract_missing,
        worker_candidate_hole=worker_candidate_hole,
        worker_pin_hole=worker_pin_hole,
        verifier_candidate_hole=verifier_candidate_hole,
        verifier_pin_hole=verifier_pin_hole,
        qa_missing=qa_missing,
        verifier_present=latest_verifier is not None,
        observed_verified=observed_verified,
        session_blocked=bool(session_problems),
        self_closing=self_closing is not None,
        delivery_blocked=bool(delivery_gaps),
        delivery_missing=delivery_missing,
        accepted_candidate=_candidate_ref(worker_candidate),
        memory_blocked=not memory_ok(doc.value("memory", default="")),
    )
    retry_note = None
    if reason == "qa_rejected" and status in {"in_progress", "review"}:
        retry_note = _retry_budget_note(doc, receipts)
        if retry_note:
            next_step = (
                f"Worker: verified=failed. {retry_note} "
                "If a retry is allowed, add a new worker receipt, then a new verifier."
            )
    guidance: dict[str, object] = {
        "id": card_id,
        "status": _shown_status(status),
        "reason": reason,
        "owner_role": owner_role,
        "next": next_step,
        "limitations": sorted(limitations),
        "evidence": evidence,
    }
    return EvidenceDecision(
        accepted=accepted,
        problems=problems,
        schema_problems=schema,
        guidance=guidance,
        qa_accepted=qa_accepted,
        retry_note=retry_note,
    )


def _schema_note(mode_problems: list[str], delivery_schema: list[str]) -> str:
    notes: list[str] = []
    if mode_problems:
        notes.append("evidence must be absent or strict; empty or other values are invalid")
    if delivery_schema:
        notes.append(
            "each delivery key must be merge, deploy, or publish and the value must be required or n/a"
        )
    return "; ".join(notes)


def _candidate_ref(candidate: Candidate | None) -> str | None:
    if candidate is None:
        return None
    return f"{candidate.kind}:{candidate.ident}"


def _role_label(role: str) -> str:
    if not role:
        return "Orchestrator"
    return role[0].upper() + role[1:]


def _guidance_reason(
    *,
    status: str,
    card_id: str,
    qa_rejected: bool,
    record_blocked: bool,
    comment_blocked: bool,
    state_blocked: bool,
    schema_blocked: bool,
    schema_note: str,
    evidence_stale: bool,
    stale_notes: list[str],
    structure_blocked: bool,
    worker_issue: bool,
    verifier_issue: bool,
    candidate_missing: bool,
    contract_missing: bool,
    worker_candidate_hole: bool,
    worker_pin_hole: bool,
    verifier_candidate_hole: bool,
    verifier_pin_hole: bool,
    qa_missing: bool,
    verifier_present: bool,
    observed_verified: str | None,
    session_blocked: bool,
    self_closing: bool,
    delivery_blocked: bool,
    delivery_missing: list[str],
    accepted_candidate: str | None,
    memory_blocked: bool,
) -> tuple[str, str, str]:
    early = {
        "draft": ("draft", "human", "Human: finish the contract. Do not dispatch a worker."),
        "blocked": ("blocked", "human", "Human: unblock the card. Do not dispatch a worker."),
        "human_review": (
            "human_review",
            "human",
            "Human: decide on the card. Do not dispatch a worker.",
        ),
        "ready": (
            "ready",
            "orchestrator",
            "Orchestrator: plan or claim the card. Do not dispatch a worker.",
        ),
    }
    if status not in STATES:
        return (
            "evidence_stale",
            "orchestrator",
            "Orchestrator: status is missing or not a contract state. Do not close the card.",
        )
    if status in early:
        return early[status]
    if record_blocked:
        if comment_blocked and state_blocked:
            record_note = (
                "a receipt State line is malformed or ambiguous and an HTML comment hides evidence"
            )
        elif comment_blocked:
            record_note = "an HTML comment hides a receipt or is unterminated"
        else:
            record_note = "a receipt State line is malformed or ambiguous"
        return (
            "evidence_stale",
            "orchestrator",
            f"Orchestrator: {record_note}. Fix the card record. Do not close.",
        )
    if qa_rejected:
        return (
            "qa_rejected",
            "worker",
            "Worker: verified=failed is a rejection, not a missing check and not unknown. "
            "Add a new worker receipt, then a new verifier.",
        )
    if schema_blocked:
        return (
            "evidence_stale",
            "orchestrator",
            "Orchestrator: "
            + (schema_note or "evidence or delivery is invalid")
            + ". Do not re-run QA.",
        )
    if evidence_stale:
        pin_or_mismatch = any(
            ("pin" in note or "does not match" in note) for note in stale_notes
        )
        detail = " ".join(stale_notes) if stale_notes else "the pin or candidate is stale"
        if structure_blocked and not pin_or_mismatch and not worker_issue and not verifier_issue:
            return (
                "evidence_stale",
                "orchestrator",
                f"Orchestrator: {detail}. Fix the card record. Do not close.",
            )
        if worker_issue and not verifier_issue and not pin_or_mismatch:
            owner_role = "worker"
        else:
            owner_role = "verifier"
        return (
            "evidence_stale",
            owner_role,
            f"{_role_label(owner_role)}: {detail}. Re-verify that binding. Do not dispatch a worker.",
        )
    if candidate_missing or contract_missing:
        if worker_candidate_hole or worker_pin_hole:
            owner_role = "worker"
            reason = "candidate_missing" if worker_candidate_hole else "contract_missing"
        else:
            owner_role = "verifier"
            reason = "candidate_missing" if candidate_missing else "contract_missing"
        missing_bits: list[str] = []
        if worker_candidate_hole:
            missing_bits.append("worker Result candidate")
        if verifier_candidate_hole:
            missing_bits.append("verifier Base candidate")
        if worker_pin_hole:
            missing_bits.append("worker --pin-contract")
        if verifier_pin_hole:
            missing_bits.append("verifier --pin-contract")
        missing_text = ", ".join(missing_bits) if missing_bits else "the strict binding"
        return (
            reason,
            owner_role,
            f"{_role_label(owner_role)}: strict mode is missing {missing_text}. "
            "Record it. Do not substitute Base for Result.",
        )
    if qa_missing:
        if not verifier_present:
            next_step = (
                "Verifier: no verifier receipt after the last worker. "
                "Missing is not a failure. Record verified=yes or verified=failed."
            )
        elif observed_verified in {None, "", "unknown"}:
            next_step = (
                "Verifier: verified is unknown. Unknown is not a failure and not a pass. "
                "Record verified=yes or verified=failed."
            )
        else:
            next_step = (
                f"Verifier: verified={observed_verified} is not a pass and not a failure. "
                "Record verified=yes or verified=failed."
            )
        return ("qa_missing", "verifier", next_step)
    if session_blocked:
        return (
            "session_not_independent",
            "verifier",
            "Verifier: the verifier session is missing or shared with the worker. "
            "Record a verifier receipt in a separate session. Do not dispatch a worker.",
        )
    if delivery_blocked:
        missing_text = ", ".join(delivery_missing) if delivery_missing else "delivery"
        candidate_text = accepted_candidate or "the accepted candidate"
        return (
            "delivery_pending",
            "orchestrator",
            f"Orchestrator: record the missing delivery ({missing_text}) for {candidate_text}. "
            "Do not re-run QA.",
        )
    if memory_blocked:
        return (
            "memory_missing",
            "orchestrator",
            "Orchestrator: set memory to written: <link> or not needed: <reason>. Do not re-run QA.",
        )
    if self_closing:
        return (
            "session_not_independent",
            "orchestrator",
            "Orchestrator: the session that did the work also wrote the last orchestrator "
            "receipt. Accept the card from another session, with its own receipt. "
            "Do not re-run QA.",
        )
    if status == "done":
        return ("done", "orchestrator", "No action.")
    return (
        "eligible",
        "orchestrator",
        f"Orchestrator: cartable status {card_id} done --as orchestrator",
    )


def parse_state_arg(spec: str | None) -> dict[str, str]:
    """Parse ``--state``. Omitted keys default to ``unknown`` (fail closed)."""
    state = {key: "unknown" for key in STATE_KEYS}
    if spec is None or not spec.strip():
        return state
    seen: set[str] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise CartableError(f"invalid state item {part!r}; expected key=value")
        key, value = (piece.strip() for piece in part.split("=", 1))
        if key not in _STATE_TOKEN_KEYS:
            raise CartableError(
                f"unknown state key {key!r}; "
                "expected implemented, verified, published, deployed"
            )
        if key in seen:
            raise CartableError(f"duplicate state key {key!r}")
        if value not in STATE_VALUES:
            raise CartableError(
                f"invalid state value {value!r}; "
                "expected yes, no, failed, unknown, or n/a"
            )
        seen.add(key)
        state[key] = value
    return state


def render_state(state: dict[str, str]) -> str:
    parts = [f"{key}={state[key]}" for key in STATE_KEYS]
    for key in OPTIONAL_STATE_KEYS:
        if key in state:
            parts.append(f"{key}={state[key]}")
    return " ".join(parts)


def render_receipt(
    *,
    role: str,
    who: str,
    base: str,
    result: str,
    did: str,
    checks: str,
    state: dict[str, str],
    unknown: str,
    limits: str,
    day: str,
    session: str = "",
    contract: str = "",
    idempotency: str = "",
) -> str:
    # Contract section 5. The em dash is the one used in the card template.
    lines = [
        f"### Receipt \u2014 {role} \u2014 {day}",
        f"- Who: {who}",
    ]
    if session:
        lines.append(f"- Session: {session}")
    lines.append(f"- Base: {base}   Result: {result}")
    if contract:
        lines.append(f"- Contract: {contract}")
    if idempotency:
        lines.append(f"- Idempotency: {idempotency}")
    lines.extend(
        [
            f"- Did: {did}",
            f"- Checks: {checks}",
            f"- State: {render_state(state)}",
            f"- Unknown: {unknown}",
            f"- Limits and follow-ups: {limits}",
        ]
    )
    return "\n".join(lines)


def parse_grant(spec: str) -> tuple[str, object]:
    if "=" not in spec:
        raise CartableError("grant must be <grant>=<value>")
    name, raw = spec.split("=", 1)
    name = name.strip()
    raw = raw.strip()
    if name not in GRANTS:
        raise CartableError(
            f"unknown grant {name!r}; expected implement, push, merge, deploy, publish"
        )
    if raw == "true":
        return name, True
    if raw == "false":
        return name, False
    if SHA_RE.fullmatch(raw):
        return name, raw
    raise CartableError(
        f"invalid grant value {raw!r}; expected true, false, or a commit sha"
    )


def grant_did(name: str, value: object) -> str:
    if isinstance(value, str):
        return f"Grants `{name}` for commit {value}."
    written = "true" if value else "false"
    return f"Grants `{name}` = {written}."


def is_positive_grant(did: str) -> bool:
    """A human Did line that records a grant other than ``= false``."""
    text = did.strip()
    return _GRANT_COMMIT.fullmatch(text) is not None or _GRANT_TRUE.fullmatch(text) is not None


def parse_grant_did(did: str) -> tuple[str, bool] | None:
    """Return ``(grant_name, bound_to_commit)`` for a positive grant line, else None."""
    text = did.strip()
    commit_match = _GRANT_COMMIT.fullmatch(text)
    if commit_match is not None:
        return commit_match.group(1), True
    true_match = _GRANT_TRUE.fullmatch(text)
    if true_match is not None:
        return true_match.group(1), False
    return None


def _clean_section_body(value: str, section_name: str) -> str:
    text = value.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    if "<!--" in text or "-->" in text:
        raise CartableError(
            f"{section_name.lower()} cannot contain HTML comment markers ('<!--' or '-->')"
        )
    for line in text.splitlines():
        if _H2.match(line):
            raise CartableError(
                f"{section_name.lower()} cannot contain a level-2 heading ('## ')"
            )
        if re.match(r"^###\s+Receipt\b", line):
            raise CartableError(
                f"{section_name.lower()} cannot contain a receipt heading ('### Receipt')"
            )
    return text.strip("\n")


_RECEIPT_INLINE = re.compile(
    r"###\s+Receipt\s+[—–-]\s+"
    r"(?:planner|worker|verifier|orchestrator|human)\s+[—–-]\s+"
    r"\d{4}-\d{2}-\d{2}\b"
)


def comment_integrity_problems(text: str) -> list[tuple[int, str]]:
    """Detect unterminated HTML comments or comments hiding concrete receipts."""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    problems: list[tuple[int, str]] = []
    for match in COMMENT_RE.finditer(normalised):
        inner = match.group(0)[4:-3]
        start_line = normalised.count("\n", 0, match.start()) + 1
        for offset, line in enumerate(inner.splitlines()):
            if _RECEIPT_INLINE.search(line):
                problems.append(
                    (
                        start_line + offset,
                        "HTML comment hides a concrete receipt heading",
                    )
                )
    stripped = blank_comments(normalised)
    pos = stripped.find("<!--")
    if pos != -1:
        line = stripped.count("\n", 0, pos) + 1
        problems.append((line, "unterminated HTML comment ('<!--')"))
    return problems


def _set_or_insert_top_level(doc: Document, key: str, value: str, *, after: str) -> None:
    existing = doc.scalar(key)
    if existing is not None and not existing.is_map:
        doc.set_scalar(key, value)
        return
    anchor = after if doc.scalar(after) is not None else "id"
    doc.insert_top_level(key, value, after=anchor)


def update_card(
    doc: Document,
    *,
    title: str | None = None,
    repo: str | None = None,
    base: str | None = None,
    budget: str | None = None,
    memory: str | None = None,
    roles: dict[str, str] | None = None,
    outcome: str | None = None,
    scope: str | None = None,
    acceptance: str | None = None,
    context: str | None = None,
    rollback: str | None = None,
    decision: str | None = None,
    evidence: str | None = None,
    delivery: dict[str, str] | None = None,
    day: str | None = None,
) -> list[str]:
    """Update allowed non-permission fields and body sections of a card.

    Permissions, status, id, and owner are intentionally excluded so their
    dedicated gated commands remain the only writers.
    """
    updated: list[str] = []
    if title is not None:
        clean = one_line(title)
        if not clean:
            raise CartableError("title is empty")
        _set_or_insert_top_level(doc, "title", clean, after="id")
        updated.append("title")
    if repo is not None:
        _set_or_insert_top_level(doc, "repo", one_line(repo), after="status")
        updated.append("repo")
    if base is not None:
        anchor = "repo" if doc.scalar("repo") is not None else "status"
        _set_or_insert_top_level(doc, "base", one_line(base), after=anchor)
        updated.append("base")
    if budget is not None:
        _set_or_insert_top_level(doc, "budget", one_line(budget), after="base")
        updated.append("budget")
    if memory is not None:
        clean = one_line(memory)
        if clean and not memory_ok(clean):
            raise CartableError('memory must be "written: …" or "not needed: …"')
        _set_or_insert_top_level(doc, "memory", clean, after="base")
        updated.append("memory")
    if evidence is not None:
        clean_evidence = one_line(evidence)
        if clean_evidence != "strict":
            raise CartableError("evidence must be strict")
        existing_evidence = doc.scalar("evidence")
        if existing_evidence is not None and existing_evidence.is_map:
            raise CartableError("evidence must be absent or strict")
        _set_or_insert_top_level(doc, "evidence", clean_evidence, after="status")
        updated.append("evidence")
    if delivery:
        for delivery_key, delivery_value in delivery.items():
            if delivery_key not in DELIVERY_KEYS:
                raise CartableError(
                    f"unknown delivery key {delivery_key!r}; expected merge, deploy, publish"
                )
            if delivery_value not in DELIVERY_VALUES:
                raise CartableError(
                    f"invalid delivery value {delivery_value!r}; expected required or n/a"
                )
        doc.ensure_top_level_map("delivery", after="permissions")
        for delivery_key, delivery_value in delivery.items():
            doc.set_map_value("delivery", delivery_key, delivery_value)
        updated.append("delivery")
    if roles:
        valid_roles = {"orchestrator", "planner", "worker", "verifier"}
        for role_key, role_val in roles.items():
            if role_key not in valid_roles:
                raise CartableError(
                    f"unknown role field {role_key!r}; expected orchestrator, planner, worker, verifier"
                )
            doc.set_scalar(role_key, one_line(role_val), parent="roles")
            updated.append(f"roles.{role_key}")
    for section_name, raw_val in (
        ("Outcome", outcome),
        ("Scope", scope),
        ("Acceptance", acceptance),
        ("Context", context),
        ("Rollback", rollback),
    ):
        if raw_val is not None:
            doc.set_section(section_name, _clean_section_body(raw_val, section_name))
            updated.append(section_name.lower())
    if decision is not None:
        clean = one_line(decision)
        if not clean:
            raise CartableError("decision is empty")
        if not re.match(r"^\d{4}-\d{2}-\d{2}\b", clean):
            entry = f"{day or today()} \u2014 {clean}"
        else:
            entry = clean
        doc.append_to_section("Decisions", entry)
        updated.append("decisions")
    if not updated:
        raise CartableError("nothing to update: pass at least one field or section")
    return updated


def parse_approvers_text(text: str | None) -> frozenset[str] | None:
    """Parse approver names from ``approvers.md`` text, or None if absent."""
    if text is None:
        return None
    names: list[str] = []
    seen: set[str] = set()
    for line in blank_comments(text.replace("\r\n", "\n").replace("\r", "\n")).splitlines():
        match = _APPROVER_ITEM.match(line)
        if match is None:
            continue
        name = one_line(match.group(1))
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return frozenset(names)


def owner_name(doc: Document) -> str:
    value = doc.value("owner", default="")
    if not isinstance(value, str):
        return ""
    return one_line(value)


def set_owner(doc: Document, name: str) -> None:
    """Set ``owner``, inserting the field when an older card does not have it."""
    existing = doc.scalar("owner")
    if existing is not None and not existing.is_map:
        doc.set_scalar("owner", name)
        return
    if doc.scalar("base") is not None:
        after = "base"
    elif doc.scalar("status") is not None:
        after = "status"
    else:
        after = "id"
    doc.insert_top_level("owner", name, after=after)


def load_approvers(cartable: Path) -> list[str] | None:
    """Names from ``cartable/approvers.md``, or None when that file is absent.

    A Markdown list item is one name (``- alice``). Other lines are ignored.
    ``cartable init`` does not create the file.
    """
    path = cartable / "approvers.md"
    if not path.exists():
        return None
    if not path.is_file():
        raise CartableError("cartable/approvers.md is not a file")
    names: list[str] = []
    seen: set[str] = set()
    for line in blank_comments(read_text(path)).splitlines():
        match = _APPROVER_ITEM.match(line)
        if match is None:
            continue
        name = one_line(match.group(1))
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names
