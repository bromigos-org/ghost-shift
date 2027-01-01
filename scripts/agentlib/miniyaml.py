"""A tiny, strict parser for the YAML subset this repo uses.

It reads `business.yml` and the front matter of `schedules/*.md`, so the
workflows need nothing beyond the Python standard library. It is strict on
purpose: anything outside the subset is an error with a line number, never a
guess.

The subset:
  * mappings (`key: value`, or `key:` followed by an indented block; a key is
    letters, digits, `_`, `.` and `-`, and may end in `[bot]`, as an App's login does)
  * lists of scalars, as a block (`- item`) or inline (`[a, b]`)
  * scalars: double or single quoted strings, plain strings, integers,
    `true` / `false`
  * comments (`# ...` on their own line, or after a value and a space)
  * indentation with spaces, two per level

Not supported (all errors): tabs, anchors, tags, multi-line strings, flow
mappings, lists of mappings, nested lists, duplicate keys, null.
"""

from __future__ import annotations

import re

__all__ = ["YamlError", "loads", "split_front_matter"]

# A key may be an App's login (`name[bot]: 3`), which any YAML reader takes there too.
_KEY = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*(?:\[bot\])?):(?:\s+(.*))?$")
_INT = re.compile(r"^-?(0|[1-9][0-9]*)$")
_PLAIN_FORBIDDEN_START = set("[]{}&*!|>%@`\"'#,?-:")


class YamlError(ValueError):
    def __init__(self, message: str, line: int | None = None):
        self.line = line
        super().__init__(f"line {line}: {message}" if line else message)


def _strip_comment(text: str, line: int) -> str:
    """Remove a trailing comment that sits outside quotes."""
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
        i += 1
    if quote:
        raise YamlError("unterminated quoted string", line)
    return text.rstrip()


def _lines(text: str) -> list[tuple[int, str, int]]:
    out = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if "\t" in raw:
            raise YamlError("tabs are not allowed", number)
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent % 2:
            raise YamlError("indent with two spaces per level", number)
        content = _strip_comment(raw.strip(), number)
        if content:
            out.append((indent, content, number))
    return out


def _quoted(text: str, line: int):
    quote = text[0]
    if len(text) < 2 or text[-1] != quote:
        raise YamlError("unterminated quoted string", line)
    inner = text[1:-1]
    if quote == "'":
        if "'" in inner.replace("''", ""):
            raise YamlError("stray quote in single-quoted string", line)
        return inner.replace("''", "'")
    out = []
    i = 0
    while i < len(inner):
        c = inner[i]
        if c == '"':
            raise YamlError("stray quote in double-quoted string", line)
        if c == "\\":
            if i + 1 >= len(inner) or inner[i + 1] not in '"\\':
                raise YamlError('only \\" and \\\\ escapes are supported', line)
            out.append(inner[i + 1])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _scalar(text: str, line: int):
    text = text.strip()
    if not text:
        raise YamlError("empty value (null is not supported)", line)
    if text[0] in "\"'":
        return _quoted(text, line)
    if text in ("true", "false"):
        return text == "true"
    if text in ("null", "~", "yes", "no", "on", "off", "True", "False", "Yes", "No"):
        raise YamlError(f"ambiguous value {text!r}: use true/false or quote it", line)
    if _INT.match(text):
        return int(text)
    if text[0] in _PLAIN_FORBIDDEN_START:
        raise YamlError(f"quote this value: {text!r}", line)
    if ": " in text or text.endswith(":"):
        raise YamlError(f"quote this value (it contains a colon): {text!r}", line)
    return text


def _split_inline(inner: str, line: int) -> list[str]:
    parts, current, quote = [], [], None
    i = 0
    while i < len(inner):
        c = inner[i]
        if quote:
            current.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(inner):
                current.append(inner[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            current.append(c)
        elif c in "[]{}":
            raise YamlError("nested inline collections are not supported", line)
        elif c == ",":
            parts.append("".join(current))
            current = []
        else:
            current.append(c)
        i += 1
    parts.append("".join(current))
    return parts


def _value(text: str, line: int):
    text = text.strip()
    if text.startswith("["):
        if not text.endswith("]"):
            raise YamlError("unterminated inline list", line)
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_scalar(part, line) for part in _split_inline(inner, line)]
    if text.startswith("{"):
        raise YamlError("inline mappings are not supported", line)
    return _scalar(text, line)


def _block(lines, index: int, indent: int):
    """Parse the block starting at `index` whose lines sit at `indent`."""
    if lines[index][1].startswith("- ") or lines[index][1] == "-":
        items = []
        while index < len(lines) and lines[index][0] == indent:
            _, content, number = lines[index]
            if not content.startswith("- "):
                raise YamlError("expected a list item", number)
            item = content[2:].strip()
            if _KEY.match(item) and item[0] not in "\"'":
                raise YamlError("lists of mappings are not supported", number)
            items.append(_scalar(item, number))
            index += 1
        if index < len(lines) and lines[index][0] > indent:
            raise YamlError("unexpected indent", lines[index][2])
        return items, index

    mapping: dict = {}
    while index < len(lines) and lines[index][0] == indent:
        _, content, number = lines[index]
        match = _KEY.match(content)
        if not match:
            hint = " (a key stands without quotes)" if content.startswith(('"', "'")) else ""
            raise YamlError(f"expected `key: value`{hint}, got {content!r}", number)
        key, rest = match.group(1), match.group(2)
        if key in mapping:
            raise YamlError(f"duplicate key {key!r}", number)
        index += 1
        if rest is not None and rest.strip():
            mapping[key] = _value(rest, number)
            if index < len(lines) and lines[index][0] > indent:
                raise YamlError("unexpected indent", lines[index][2])
            continue
        if index >= len(lines) or lines[index][0] <= indent:
            raise YamlError(f"key {key!r} has no value (null is not supported)", number)
        if lines[index][0] != indent + 2:
            raise YamlError("indent with two spaces per level", lines[index][2])
        mapping[key], index = _block(lines, index, indent + 2)
    return mapping, index


def loads(text: str) -> dict:
    """Parse a document whose top level is a mapping."""
    lines = _lines(text)
    if not lines:
        return {}
    if lines[0][0] != 0:
        raise YamlError("the first line must not be indented", lines[0][2])
    value, index = _block(lines, 0, 0)
    if index != len(lines):
        raise YamlError("unexpected indent or content", lines[index][2])
    if not isinstance(value, dict):
        raise YamlError("the top level must be a mapping", lines[0][2])
    return value


def split_front_matter(text: str) -> tuple[dict, str]:
    """Split `---\\n<yaml>\\n---\\n<body>` into (mapping, body)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise YamlError("the file must start with a `---` front matter line", 1)
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta = loads("\n".join(lines[1:i]))
            return meta, "\n".join(lines[i + 1 :]).strip() + "\n"
    raise YamlError("front matter is not closed with `---`", len(lines))
