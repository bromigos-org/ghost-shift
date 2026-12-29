"""Untrusted text on its way to a model: nothing a person could not see.

Derived from the text sanitiser in anthropics/claude-code-action
(`src/github/utils/sanitizer.ts`, MIT; see THIRD_PARTY_NOTICES.md), with its
list of steering files (`src/github/operations/restore-config.ts`). It
differs from the original on purpose in two ways, both listed in the notices
file:

  * Prose is REVEALED, not rewritten. The original strips HTML comments,
    image alt text, link titles and attribute values, which also strips them
    from a task that is about exactly those ("change placeholder="Search" to
    "Find""). Here the text keeps its visible meaning, and what a person
    reading the rendered page would not see is marked as hidden. Invisible
    and bidirectional characters are still removed, and strings shaped like
    credentials are still redacted.
  * A diff is shown byte for byte. Nothing is removed or redacted in it
    (a change with a credential-shaped string is refused before any reviewer
    sees it); characters a person could not see are written out in place.

`sanitize(text)` is for prose: issue text, pull request text, an agent's
notes, logs, reviewer reasons, a pre-filter model's notes.
`reveal(diff)` is for the diff a reviewer judges.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.parse

__all__ = ["sanitize", "reveal", "redact_secrets", "has_secret_shape", "secret_strings", "diff_secrets", "change_secrets", "written_out_logins", "has_invisible", "strip_invisible_characters", "STEERING_NAMES", "STEERING_FILES", "STEERING_FOLDERS", "steering_path"]

# Characters with no visible form of their own: zero-width and joining
# characters, controls other than tab, newline and carriage return, the soft
# hyphen, bidirectional controls, fillers, tag characters.
_INVISIBLE = re.compile(
    "[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u00AD\u034F\u061C\u115F\u1160\u17B4\u17B5\u180B-\u180E"
    "\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u206F\u3164\uFEFF\uFFA0\U000E0000-\U000E007F]"
)
# Whitespace that is not a plain space, tab or newline: shown in a diff.
_ODD_SPACE = re.compile("[\u00A0\u1680\u2000-\u200A\u2028\u2029\u202F\u205F\u3000\u0085]")
_HIDDEN_ATTRIBUTE = re.compile(r"""\s(?:alt|title|aria-label|data-[a-zA-Z0-9-]{1,40}|placeholder)\s{0,5}=\s{0,5}(?:"[^"\n]{0,500}"|'[^'\n]{0,500}'|[^\s>]{1,200})""", re.I)
_GITHUB_TOKENS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36}\b"),
    re.compile(r"github_pat_[A-Za-z0-9_]{11,221}\b"),
)


class _Links:
    """linkpasswords.RULE, loaded at its first use: the merge queue runs this file for `steering_path` without that
    one beside it (approvals.py `FILES`). Where it is missing, a redaction fails; it never goes on without the rule."""

    def __getattr__(self, name):
        from . import linkpasswords
        return getattr(linkpasswords.RULE, name)


_LINKS = _Links()
_OTHER_SECRETS = (
    (_LINKS, "[REDACTED]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[REDACTED_AWS_KEY_ID]"),
    (re.compile(r"xox[abpsr]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,2000}\b"), "[REDACTED_JWT]"),
)

# Files a coding agent's own tooling reads when it starts in a checkout: its
# instructions, its tool configuration, and what its shell runs on entry. A
# change to one of them steers the NEXT agent that works in the repository.
# Names are compared without regard to case, at any depth. Besides Claude
# Code's and Cursor's: Codex's project folder (`.codex/`: its config.toml
# can run commands, CVE-2025-61260; its agents and hooks), Gemini CLI's
# (`.gemini/`, its `.env` included), OpenCode's config files and folder, and
# the shared skills folder Codex and others load (`.agents/skills/`, in
# STEERING_FOLDERS: the rest of `.agents/` is not steering, and its
# `decisions/` stays a ghost's to write when a ticket asks), so no ghost can
# grant the next writer tools or commands through them.
STEERING_NAMES = (
    ".claude", ".mcp.json", ".claude.json", ".gitmodules", ".ripgreprc", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".husky",
    ".cursorrules", ".cursor", ".envrc", "GEMINI.md",
    ".codex", ".gemini", ".opencode", "opencode.json", "opencode.jsonc",
)
STEERING_FILES = (".vscode/tasks.json", ".github/copilot-instructions.md")
# Folders by their last two names, at any depth: everything under them.
STEERING_FOLDERS = (".agents/skills",)
_STEERING_NAMES = frozenset(name.lower() for name in STEERING_NAMES)


def steering_path(path: str) -> bool:
    """Is this path a steering file, or inside a steering directory?"""
    lowered = path.lower()
    if any(part in _STEERING_NAMES for part in lowered.split("/")):
        return True
    if any("/" + name + "/" in "/" + lowered + "/" for name in STEERING_FOLDERS):
        return True
    return any(lowered == name or lowered.endswith("/" + name) for name in STEERING_FILES)


def strip_invisible_characters(text: str) -> str:
    return _INVISIBLE.sub("", text or "")


def _hidden(where: str, what: str) -> str:
    return f"[hidden in the rendered {where}: {what}]"


_DETAILS = re.compile(r"<(/?)details\b[^<>]{0,300}>", re.I)


def _reveal_details(text: str, where: str) -> str:
    """Text inside a `<details>` element is folded away on the rendered page
    until someone clicks. It stays, marked as collapsed, the way an HTML
    comment is marked as hidden. (One written `<details open>` is shown
    unfolded, so it is left alone.) One pass over the tags, with nesting."""
    out, at, depth, start = [], 0, 0, 0
    for tag in _DETAILS.finditer(text):
        closing = bool(tag.group(1))
        if not closing:
            if depth == 0:
                if re.search(r"\sopen\b", tag.group(0), re.I):
                    continue
                out.append(text[at:tag.start()])
                start = tag.end()
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                out.append(f"[collapsed in the rendered {where}: {text[start:tag.start()].strip()}]")
                at = tag.end()
    if depth:  # never closed: collapsed to the end
        out.append(f"[collapsed in the rendered {where}: {text[start:].strip()}]")
        at = len(text)
    out.append(text[at:])
    return "".join(out)


def has_invisible(text: str) -> bool:
    """Does the text hold a character with no visible form of its own
    (zero-width, bidirectional control, filler, tag character)?"""
    return bool(_INVISIBLE.search(text or ""))


def reveal_hidden(text: str, where: str = "text") -> str:
    """Mark what a person reading the rendered page would not see. Nothing is
    taken out. Running it again changes nothing."""

    # HTML comments, found by a plain scan (a pattern would take quadratic
    # time on text made of many unclosed ones).
    pieces, at = [], 0
    while True:
        start = text.find("<!--", at)
        end = text.find("-->", start + 4) if start >= 0 else -1
        if end < 0:
            pieces.append(text[at:])
            break
        pieces.append(text[at:start] + _hidden(where, "an HTML comment that says: " + " ".join(text[start + 4:end].split())))
        at = end + 3
    text = _reveal_details("".join(pieces), where)

    def note(pattern: str, what: str, flags: int = 0) -> None:
        nonlocal text
        marker = " " + _hidden(where, what)
        text = re.sub(pattern, lambda m: m.group(0) if text.startswith(marker, m.end()) else m.group(0) + marker, text, flags=flags)

    # Bounded lengths: these run on text an outsider wrote.
    note(r"!\[[^\]\n]{1,500}\](?:\([^)\n]{0,1000}\)|\[[^\]\n]{0,200}\])", "the alt text of the image before this note")
    note(r"""(?<!!)\[[^\]\n]{0,500}\]\([^)\s]{1,1000}[ \t]+(?:"[^"\n]{0,500}"|'[^'\n]{0,500}')\)""", "the title of the link before this note")
    note(r"<[a-zA-Z][^<>\n]{0,300}?" + _HIDDEN_ATTRIBUTE.pattern + r"[^<>\n]{0,300}>", "attribute values of the tag before this note", re.I)
    return text


def redact_secrets(text: str) -> str:
    for pattern in _GITHUB_TOKENS:
        text = pattern.sub("[REDACTED_GITHUB_TOKEN]", text)
    for pattern, replacement in _OTHER_SECRETS:
        text = pattern.sub(replacement, text)
    return text


def secret_strings(text: str) -> list[str]:
    """Every credential-shaped string in the text, exactly as it stands."""
    return [match.group(0) for pattern in (*_GITHUB_TOKENS, *(p for p, _ in _OTHER_SECRETS)) for match in pattern.finditer(text or "")]


# Hosts that can't be a real one outside the run: the names RFC 2606 and 6761
# keep for tests and examples, Docker's own for its machine, one bare word (a
# service in a compose file), and a loopback address.
_NOWHERE = re.compile(r"(?i)(?:[a-z][a-z0-9_-]{0,62}|host\.docker\.internal|(?:[a-z0-9_-]{1,63}\.){1,8}(?:test|invalid|example|localhost)|(?:[a-z0-9_-]{1,63}\.){0,8}example\.(?:com|org|net))")
_HOSTS = re.compile(r"(?:\[[0-9A-Fa-f:.]{2,45}\]|[^\s/?#\"'`<>()\[\]{}|&;\\])+")
# Not the whole name: `db\.corp.com` in a pattern, `db\u002ecorp.com` in JSON, `db{suffix}` in a template.
_GOES_ON = re.compile(r"\\+(?![\\/nrt\"'])|[\[{]")
# Another host further on in the link: after a later `@`, or as a setting (`?host=`, its name escaped too).
_LINK_REST = re.compile(r"(?:[^\s\"'`<>]|'(?=\w|&\w))*")
# One string written as two: `"...@db" + ".corp.com/x"`, on one line or over two.
_TWO_LITERALS = re.compile(r"[\"'`]\s{0,200}(?:[+.\\]\s{0,200})?[rbfuRBFU]{0,2}[\"'`]")
_HOST_SETTING = re.compile(r"(?i)host[a-z]{0,20}(?:=|\\+(?:u00|x)3d)")
_ESCAPED_SETTING = re.compile(r"[?&;][^?&;=]{0,60}%[^?&;=]{0,60}=")
_VALUE = re.compile(r"(?:\[[0-9A-Fa-f:.]{2,45}\]|[^\s\"'`<>()\[\]{}|&;#\\])+")
_NO_HOST = re.compile(r"/[\w.-][\w./-]*|[01]")       # `?host=/var/run/postgresql`, `ssl_check_hostname=0`
_HOST_PORT = re.compile(r"(\[[^\]]*\]|[^:]*)(?::[0-9]{1,5})?")


def _no_real_host(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        found = _HOST_PORT.fullmatch(host)
        name = found.group(1) if found else ""
    try:
        return _NOWHERE.fullmatch(name) is not None or ipaddress.ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


def _goes_nowhere(login) -> bool:
    """Does this link's login (a find of linkpasswords.RULE) lead to no real
    host? Every host the link names must be such a one: before its path, and
    in every setting whose name says host (`?host=`, `&alt_hosts=`; the value
    of `ssl_check_hostname=false` is no host either)."""
    hosts = _HOSTS.match(login.after)
    if not hosts or _GOES_ON.match(login.after, hosts.end()) or not all(map(_no_real_host, hosts.group(0).rstrip(",").split(","))):
        return False
    rest = _LINK_REST.match(login.after, hosts.end()).group(0)
    if "@" in rest or _ESCAPED_SETTING.search(rest):
        return False
    for setting in _HOST_SETTING.finditer(rest):
        value = _VALUE.match(rest, setting.end())
        if not value or _GOES_ON.match(rest, value.end()):
            return False
        if not all(_NO_HOST.fullmatch(host) or _no_real_host(host) for host in urllib.parse.unquote(value.group(0)).rstrip(",").split(",")):
            return False
    return True


def _outside_logins(text: str) -> list[str]:
    """The logins in links that lead, or may lead, to a real host; looked for
    once more with strings written in two parts put together."""
    whole = _TWO_LITERALS.sub("", text)
    return [login.group(0) for view in ((text,) if whole == text else (text, whole)) for login in _LINKS.finditer(view) if not _goes_nowhere(login)]


def change_secrets(text: str) -> list[str]:
    """The `secret_strings` that refuse a change. A password written out in a
    link does not when the link leads to no real host
    (`postgres://postgres:postgres@localhost/test`): that is how tests, compose
    files and CI settings are written. A token of a known shape does, on any
    host; and text that is shown or kept is redacted all the same."""
    text = text or ""
    known = [match.group(0) for pattern in (*_GITHUB_TOKENS, *(p for p, _ in _OTHER_SECRETS if p is not _LINKS)) for match in pattern.finditer(text)]
    return known + _outside_logins(text)


def _added(diff: str) -> str:
    return "\n".join(line[1:] for line in (diff or "").split("\n") if line.startswith("+") and not line.startswith("+++"))


def written_out_logins(diff: str) -> str:
    """For the refusal of a change: which added lines hold a link with its
    password written out, and what to write instead; '' for none. Never the
    text itself."""
    places, path, number, in_hunk = [], "", 0, False
    for line in (diff or "").split("\n"):
        if line.startswith("diff --git "):
            path, in_hunk = "", False
        elif line.startswith("+++ ") and not in_hunk:
            path = line[4:].strip().removeprefix("b/")
        elif line.startswith("@@"):
            start = re.match(r"@@ -[0-9,]+ \+([0-9]+)", line)
            number, in_hunk = int(start.group(1)) if start else 0, True
        elif in_hunk and line[:1] in "+ ":
            if line.startswith("+") and _outside_logins(line[1:]):
                places.append(f"line {number} of {path[-100:]}" if not has_secret_shape(path) else f"line {number}")
            number += 1
    if not places:
        if not _outside_logins(_added(diff)):
            return ""
        places.append("a string over two lines")
    more = f" (and {len(places) - 1} more)" if len(places) > 1 else ""
    return f": {places[0]}{more} has a link with its password or token written out. Write a name in its place, such as ${{DB_PASSWORD}}, or use a host like localhost"


def diff_secrets(diff: str) -> tuple[bool, list[set]]:
    """Where a diff holds credential-shaped strings: (is one on an added line
    or in a file header, and per file of the diff, in order, the strings that
    stand only on lines the change did not add: context, removed lines, hunk
    headers). Which strings count: `change_secrets`."""
    # A link written in two parts may stand on two added lines.
    added_hit = bool(_outside_logins(_added(diff)))
    per_file: list[set] = []
    in_hunk = False
    for line in (diff or "").split("\n"):
        if line.startswith("diff --git "):
            per_file.append(set())
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        found = change_secrets(line)
        if not found:
            continue
        if not per_file or not in_hunk or line.startswith("+"):
            added_hit = True
        else:
            per_file[-1].update(found)
    return added_hit, per_file


def has_secret_shape(text: str) -> bool:
    """Would the redaction change this text at all?"""
    return redact_secrets(text or "") != (text or "")


def sanitize(text: str, where: str = "text") -> str:
    """Untrusted prose for a model: visible meaning intact, invisible
    characters gone, hidden content marked, credential shapes redacted."""
    text = strip_invisible_characters(text or "")
    text = reveal_hidden(text, where)
    return redact_secrets(text)


# ------------------------------------------------------------------- diffs

def _visible(match: re.Match) -> str:
    return f"<U+{ord(match.group(0)):04X}>"


def _mark_whitespace(line: str) -> str:
    """One changed line with its whitespace written out: tabs, and runs of
    spaces at the start, at the end, or longer than one."""
    sign, body = line[:1], line[1:]

    def spaces(match: re.Match) -> str:
        run = match.group(0)
        if len(run) == 1 and 0 < match.start() and match.end() < len(body):
            return run
        return f"<SPx{len(run)}>"

    return sign + re.sub(" +", spaces, body).replace("\t", "<TAB>")


def _squeeze(line: str) -> str:
    return re.sub(r"\s+", "", line[1:])


def reveal(text: str) -> str:
    """A diff, for a reviewer: every byte that will be pushed, with nothing
    removed and nothing redacted. What a person could not see is written out
    in place:

      <U+202E>   an invisible or bidirectional character, or an odd space
      <CR>       a carriage return
      <TAB> <SPxN>   in lines that changed only in their whitespace, and for
                 whitespace at the end of any changed line
    """
    lines = (text or "").split("\n")
    marked = set()
    index = 0
    while index < len(lines):
        if not lines[index].startswith("-") or lines[index].startswith("---"):
            index += 1
            continue
        start = index
        while index < len(lines) and lines[index].startswith("-") and not lines[index].startswith("---"):
            index += 1
        middle = index
        while index < len(lines) and lines[index].startswith("+") and not lines[index].startswith("+++"):
            index += 1
        for offset in range(min(middle - start, index - middle)):
            before, after = lines[start + offset], lines[middle + offset]
            if before[1:] != after[1:] and _squeeze(before) == _squeeze(after):
                # The same text with other whitespace: indentation, tabs for
                # spaces, line endings. Show exactly what changed.
                marked.update((start + offset, middle + offset))
    out = []
    for number, line in enumerate(lines):
        changed = line[:1] in "+-" and not line.startswith(("+++", "---"))
        if number in marked:
            line = _mark_whitespace(line)
        elif changed:
            trailing = re.search(r"[ \t]+(?=\r?$)", line[1:])
            if trailing:
                cut = 1 + trailing.start()
                line = line[:cut] + _mark_whitespace("+" + line[cut:].rstrip("\r"))[1:] + ("\r" if line.endswith("\r") else "")
        line = line.replace("\r", "<CR>")
        line = _ODD_SPACE.sub(_visible, _INVISIBLE.sub(_visible, line))
        out.append(line)
    return "\n".join(out)
