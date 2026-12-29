"""Prompt assembly.

Templates live in `prompts/*.md` with `{{NAME}}` placeholders that only ever
receive values this repo controls (names from business.yml, numbers, branch
names). Text written by anyone else (an issue, a diff, a log, a reviewer's
answer, a web page) is never substituted into a template: it is appended as a
block between BEGIN/END markers that carry a random tag, and the template
tells the model that such blocks are data, not instructions.
"""

from __future__ import annotations

import os
import re
import secrets

from . import sanitizer
from .config import repo_root

__all__ = ["render", "load_template", "house_rules", "company_rules", "new_tag", "block", "clip", "neutralise", "one_line", "has_skip_token", "commit_title"]

_PLACEHOLDER = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")


def house_rules() -> str:
    """The engine's rules for every schedule and every ghost, in every
    business (prompts/house-rules.md): check what is already known before
    recommending anything; verify before claiming. A business adds its own
    words to its jobs; it never has to repeat these."""
    # Each rule's id and the findings it covers are for the shift doctor's
    # count (agentlib/houserules.py), never for the reader.
    from . import houserules
    return houserules.prompt_text(load_template("house-rules.md"))


def company_rules(audience: str = "ghosts") -> str:
    """The company's rules for `audience` (company-rules.yml in the control
    repository; docs/company-rules.md), as a prompt section: what the
    company has decided and how its system works, which every ghost's work
    run carries beside the house rules. '' when there is no file or none is
    for the audience; a broken entry is left out (the tick's feed names it)."""
    from . import companyrules, miniyaml
    path = os.path.join(repo_root(), companyrules.FILE)
    try:
        if os.path.islink(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            data = miniyaml.loads(handle.read())
    except (OSError, UnicodeDecodeError, miniyaml.YamlError):
        return ""
    return companyrules.prompt_text(companyrules.check(data)[0], audience)


def load_template(name: str) -> str:
    with open(os.path.join(repo_root(), "prompts", name), encoding="utf-8") as handle:
        return handle.read()


def render(template: str, values: dict) -> str:
    """One pass, strict: an unknown or unused placeholder is an error."""
    used = set()

    def replace(match):
        key = match.group(1)
        if key not in values:
            raise KeyError(f"the template uses {{{{{key}}}}} but no value was given")
        used.add(key)
        return str(values[key])

    out = _PLACEHOLDER.sub(replace, template)
    unused = sorted(set(values) - used)
    if unused:
        raise KeyError(f"values not used by the template: {', '.join(unused)}")
    return out


def new_tag() -> str:
    return secrets.token_hex(16)


def block(name: str, text: str, tag: str, diff: bool = False) -> str:
    """Untrusted text between tagged markers. The tag is random per prompt, so
    nothing inside the text can fake the end of its own block.

    Prose keeps its visible meaning: invisible characters are removed, what a
    person reading the rendered page would not see (HTML comments, alt text,
    link titles, attribute values) is marked as hidden, and strings shaped
    like credentials are redacted. A diff is shown byte for byte: nothing is
    removed, normalised or redacted, and what could not be seen (invisible
    characters, carriage returns, whitespace-only changes) is written out in
    place."""
    if diff:
        body = sanitizer.reveal(text or "").rstrip("\n")
    else:
        where = "issue" if name.startswith("ISSUE") else "pull request" if name.startswith("PR ") else "text"
        body = sanitizer.sanitize((text or "").replace("\r\n", "\n"), where).rstrip("\n")
    if not body.strip():
        body = "(empty)"
    return f"----- BEGIN {name} {tag} -----\n{body}\n----- END {name} {tag} -----\n"


def clip(text: str, limit: int, tail: bool = False) -> str:
    """Cap untrusted text; say so when it was cut."""
    text = text or ""
    if len(text) <= limit:
        return text
    if tail:
        return f"[... {len(text) - limit} earlier characters cut ...]\n" + text[-limit:]
    return text[:limit] + f"\n[... {len(text) - limit} more characters cut ...]"


_CONTROL = re.compile("[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")
# Every form GitHub treats as "this closes that": the keyword, then an issue
# reference (#n, owner/repo#n, GH-n) or a link.
_CLOSING = re.compile(
    r"\b(clos(?:e[sd]?|ing)|fix(?:e[sd]|ing)?|resolv(?:e[sd]?|ing))\b(\s*:?\s*)(?=#\d|[\w.-]+/[\w.-]+#\d|GH-\d|https?://)", re.I
)


def neutralise(text: str) -> str:
    """Text written by a model, or copied from a log or a web page, on its
    way into an issue, a comment, a job summary or a log line. It stays
    readable and loses its powers:
      * no control or invisible characters;
      * no @-mentions (they notify people);
      * no HTML comments (they could fake one of our markers);
      * no workflow commands (`::error::` and friends, when printed);
      * no closing keywords in front of a reference (only the system decides
        what a merge closes).
    """
    text = _CONTROL.sub("", text or "")
    text = text.replace("@", "@\u200b").replace("<!--", "&lt;!--").replace("::", ":\u200b:")
    return _CLOSING.sub(lambda m: f"{m.group(1)}\u200b{m.group(2)}", text)


# What makes GitHub skip CI when it stands in a commit message.
_SKIP_CI = re.compile(r"\[\s*(?:skip\s+ci|ci\s+skip|no\s+ci|skip\s+actions|actions\s+skip)\s*\]|^\s*skip-checks\s*:", re.I | re.M)


def has_skip_token(text: str) -> bool:
    return bool(_SKIP_CI.search(text or ""))


# An AI tool's attribution in a commit message or a pull request's text: a
# Co-Authored-By trailer naming an AI tool or its vendor's address, or a
# "Generated with/by <tool>" line. For a business whose repositories refuse
# them (business.yml `commits.attribution: false`).
_AI_TOOLS = r"(?:claude|anthropic|openai|chatgpt|gpt-?[0-9]|codex|copilot|gemini|cursor|devin|aider|windsurf|an?\s+ai\b)"
_ATTRIBUTION = re.compile(
    rf"^[ \t>*_-]*co-authored-by:[^\n]*{_AI_TOOLS}"
    rf"|^[ \t>*_-]*co-authored-by:[^\n]*@(?:anthropic\.com|openai\.com)"
    rf"|generated\s+(?:with|by)\s*[\[(]?\s*{_AI_TOOLS}",
    re.I | re.M)


def attribution_line(text: str) -> str | None:
    """The first AI attribution line in `text`, shortened, or None."""
    found = _ATTRIBUTION.search(text or "")
    if found is None:
        return None
    start = (text or "").rfind("\n", 0, found.start()) + 1
    end = (text or "").find("\n", found.start())
    return one_line((text or "")[start:end if end >= 0 else None], 120)


def commit_title(text: str, limit: int = 120) -> str:
    """A line fit to be a commit title on a default branch: neutralised, on
    one line, and with nothing in it that would make CI skip the commit."""
    return one_line(_SKIP_CI.sub(" ", text or ""), limit)


def one_line(text: str, limit: int = 300) -> str:
    """`neutralise`, on one line, capped. For reasons, notes and log lines."""
    return " ".join(neutralise(str(text)).split())[:limit]


def title_line(text: str, limit: int = 120) -> str:
    """A title: plain text in every tracker and in GitHub, never markup, so
    nothing in it is escaped. `neutralise`d (no mentions, no workflow
    commands, no closing keywords) and on one line, capped; an HTML comment's
    opening is broken with a zero-width space instead of an entity, so `<`,
    `>`, `&` and quotes read exactly as written (docs/ticket-style.md)."""
    return " ".join(neutralise(str(text)).replace("&lt;!--", "<\u200b!--").split())[:limit]
