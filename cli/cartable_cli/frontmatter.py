"""Line-oriented frontmatter for the Cartable card subset.

The subset is what ``cartable/cards/_template.md`` uses: scalars, quoted
strings, one-level maps, and empty lists. Edits replace a value in place and
keep the trailing comment and the key order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from cartable_cli.errors import CartableError

_KEY_LINE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][A-Za-z0-9_-]*):(?P<rest>.*)$"
)
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")


@dataclass
class Scalar:
    line: int
    indent: str
    key: str
    parent: str | None
    value: object
    quoted: bool
    comment: str
    is_map: bool


@dataclass
class Document:
    lines: list[str]
    fm_end: int
    scalars: list[Scalar]
    path: object = None

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"

    def scalar(self, key: str, parent: str | None = None) -> Scalar | None:
        for item in self.scalars:
            if item.key == key and item.parent == parent:
                return item
        return None

    def value(self, key: str, parent: str | None = None, default: object = None) -> object:
        item = self.scalar(key, parent)
        if item is None or item.is_map:
            return default
        return item.value

    def set_scalar(self, key: str, value: object, parent: str | None = None) -> None:
        item = self.scalar(key, parent)
        if item is None or item.is_map:
            where = f"{parent}.{key}" if parent else key
            raise CartableError(f"field not found: {where}")
        self.lines[item.line] = _render_line(item, value)
        self._reparse()

    def ensure_top_level_map(self, key: str, *, after: str) -> None:
        existing = self.scalar(key)
        if existing is not None:
            if not existing.is_map:
                raise CartableError(f"{key} is not a map")
            return
        anchor_name = after if self.scalar(after) is not None else "status"
        anchor = self.scalar(anchor_name)
        index = anchor.line + 1 if anchor is not None else 1
        if anchor is not None:
            for item in self.scalars:
                if item.parent == anchor.key and item.line >= index:
                    index = item.line + 1
        self.lines.insert(index, f"{key}:")
        self._reparse()

    def set_map_value(self, parent: str, key: str, value: str) -> None:
        existing = self.scalar(key, parent)
        if existing is not None:
            if existing.is_map:
                raise CartableError(f"{parent}.{key} is a map")
            self.set_scalar(key, value, parent=parent)
            return
        parent_item = self.scalar(parent)
        if parent_item is None or not parent_item.is_map:
            raise CartableError(f"field not found: {parent}")
        index = parent_item.line + 1
        for item in self.scalars:
            if item.parent == parent and item.line >= index:
                index = item.line + 1
        rendered = format_value(value, False)
        self.lines.insert(index, f"{parent_item.indent}  {key}: {rendered}")
        self._reparse()

    def insert_top_level(self, key: str, value: str, after: str = "id") -> None:
        existing = self.scalar(key)
        if existing is not None and not existing.is_map:
            self.set_scalar(key, value)
            return
        anchor = self.scalar(after)
        index = anchor.line + 1 if anchor is not None else 1
        self.lines.insert(index, f"{key}: {quote(value)}")
        self._reparse()

    def section_bounds(self, name: str) -> tuple[int, int]:
        """Heading line and end of a section. Headings inside HTML comments do not count.

        A heading whose own line opens a comment that closes further down is
        refused: replacing the text below it would break the comment and hide
        or delete the sections that follow.
        """
        visible = blank_comments("\n".join(self.lines)).split("\n")
        heading = None
        for index in range(self.fm_end + 1, len(self.lines)):
            match = _H2.match(visible[index])
            if match is None:
                continue
            if heading is not None:
                return heading, index
            if match.group(1).strip() == name:
                if "<!--" in COMMENT_RE.sub("", self.lines[index]):
                    raise CartableError(
                        f"section {name}: close the HTML comment on the heading line"
                    )
                heading = index
        if heading is None:
            raise CartableError(f"section not found: {name}")
        return heading, len(self.lines)

    def set_section(self, name: str, body: str) -> None:
        heading, end = self.section_bounds(name)
        body_lines = body.strip("\n").split("\n") if body.strip("\n") else []
        self.lines[heading + 1 : end] = ["", *body_lines, ""]
        self._reparse()

    def append_to_section(self, name: str, block: str) -> None:
        _heading, end = self.section_bounds(name)
        while end - 1 > _heading and self.lines[end - 1] == "":
            del self.lines[end - 1]
            end -= 1
        block_lines = block.strip("\n").split("\n")
        self.lines[end:end] = ["", *block_lines, ""]
        self._reparse()

    def _reparse(self) -> None:
        fresh = parse_lines(self.lines)
        self.fm_end = fresh.fm_end
        self.scalars = fresh.scalars

    @classmethod
    def parse(cls, text: str, path: object = None) -> Document:
        doc = parse_lines(split_lines(text))
        doc.path = path
        return doc


_H2 = re.compile(r"^##\s+(.+?)\s*$")
COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def blank_comments(text: str) -> str:
    """Replace HTML comments with spaces, keeping newlines and line numbers."""

    def repl(match: re.Match[str]) -> str:
        return "".join("\n" if char == "\n" else " " for char in match.group(0))

    return COMMENT_RE.sub(repl, text)


def split_lines(text: str) -> list[str]:
    if text == "":
        return []
    parts = text.split("\n")
    if text.endswith("\n"):
        parts = parts[:-1]
    return parts


def quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def parse_lines(lines: list[str]) -> Document:
    if not lines or lines[0].strip() != "---":
        raise CartableError("missing frontmatter")
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        raise CartableError("unterminated frontmatter")
    return Document(lines=lines, fm_end=end, scalars=_scalars(lines, end))


_LIST_ITEM = re.compile(r"^[ \t]*-\s+")
_MAP_KEYS = frozenset({"permissions", "roles", "delivery"})


def _next_nonempty_indent(lines: list[str], start: int, end: int) -> int:
    for idx in range(start, end):
        line = lines[idx]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        leading = line[: len(line) - len(line.lstrip(" \t"))]
        return len(leading.expandtabs(2))
    return -1


def _scalars(lines: list[str], end: int) -> list[Scalar]:
    scalars: list[Scalar] = []
    stack: list[tuple[int, str]] = []
    seen: set[tuple[str | None, str]] = set()
    for index in range(1, end):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY_LINE.match(line)
        if match is None:
            if _LIST_ITEM.match(line) is not None:
                continue
            raise CartableError(f"unsupported frontmatter syntax (line {index + 1})")
        indent = match.group("indent")
        key = match.group("key")
        indent_len = len(indent.expandtabs(2))
        while stack and indent_len <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1] if stack else None
        if (parent, key) in seen:
            full_key = f"{parent}.{key}" if parent else key
            raise CartableError(f"duplicate frontmatter key '{full_key}' (line {index + 1})")
        seen.add((parent, key))
        has_children = _next_nonempty_indent(lines, index + 1, end) > indent_len
        allow_empty_map = has_children or (parent is None and key in _MAP_KEYS)
        try:
            value, quoted, comment, is_map = _parse_rest(
                match.group("rest"), allow_empty_map=allow_empty_map
            )
        except CartableError as exc:
            raise CartableError(f"{exc} (line {index + 1})") from exc
        if is_map:
            stack.append((indent_len, key))
        scalars.append(
            Scalar(
                line=index,
                indent=indent,
                key=key,
                parent=parent,
                value=value,
                quoted=quoted,
                comment=comment,
                is_map=is_map,
            )
        )
    return scalars


def _parse_rest(
    rest: str, *, allow_empty_map: bool = True
) -> tuple[object, bool, str, bool]:
    stripped = rest.lstrip(" \t")
    if stripped == "" or stripped.startswith("#"):
        if allow_empty_map:
            return None, False, _comment_from(rest), True
        return "", False, _comment_from(rest), False
    if stripped[0] in "\"'":
        value, after = _parse_quoted(stripped)
        return value, True, after, False
    raw, comment = _split_unquoted(rest)
    return _interpret(raw), False, comment, False


def _parse_quoted(text: str) -> tuple[str, str]:
    quote_char = text[0]
    chars: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            chars.append(text[index + 1])
            index += 2
            continue
        if char == quote_char:
            return "".join(chars), text[index + 1 :]
        chars.append(char)
        index += 1
    raise CartableError("unterminated quote in frontmatter")


def _split_unquoted(rest: str) -> tuple[str, str]:
    match = re.search(r"\s#", rest)
    if match is None:
        return rest.strip(), ""
    index = match.start()
    while index > 0 and rest[index - 1].isspace():
        index -= 1
    return rest[:index].strip(), rest[index:]


def _comment_from(rest: str) -> str:
    match = re.search(r"\s#", rest)
    if match is None:
        hash_at = rest.find("#")
        if hash_at == -1:
            return ""
        return rest[hash_at:]
    index = match.start()
    while index > 0 and rest[index - 1].isspace():
        index -= 1
    return rest[index:]


def _interpret(raw: str) -> object:
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "[]":
        return []
    return raw


def _render_line(scalar: Scalar, value: object) -> str:
    return f"{scalar.indent}{scalar.key}: {format_value(value, scalar.quoted)}{scalar.comment}"


def format_value(value: object, quoted: bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        if value:
            raise CartableError("only empty lists can be written")
        return "[]"
    text = "" if value is None else str(value)
    if quoted or text == "" or _PLAIN.fullmatch(text) is None:
        return quote(text)
    return text
