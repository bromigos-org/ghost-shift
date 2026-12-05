"""The task an agent is given: the issue's text, the read-only paths it
opens, and the fingerprint that ties a run to exactly that.

Whether an `agent-may-edit:` line counts is decided by WHO wrote it, not by
how well it can be found:

  (a) in the issue's body, only if a person in `allowed_actors` opened the
      issue and every edit of its body was by such a person, and only where
      the line is plain visible text (agentlib/protected.py);
  (b) in a comment, only if a person in `allowed_actors` wrote the comment
      before the run was triggered and nobody else ever edited it;
  (c) in the body of an issue the bot opened for a tracker's item (Plane,
      Linear), only if the caller found that item's ledger line, written by
      the tick, saying the lines were kept because everyone who wrote the
      item's description is a member or an admin of the workspace
      (`vouched`, agentlib/trackers.py), and nobody but the bot or a person
      in `allowed_actors` ever edited the body.

A test file the issue's body names by its exact path opens that one file,
under the same rule as (a): the ticket's own text, by a trusted author,
asking for that file to be extended, is as clear as the line would be
(`protected.named_tests`; test files only, never test configuration or a
file that steers agents, which still need the line).

A "Done when" in the body that names a behaviour change
(`protected.behaviour_change`, the related change) counts under (a) and (c) alike:
then `behaviour` holds it, and the run may edit existing test files by their
name (`protected.behaviour_opens`), each edit judged apart by a reviewer of
another model family (agentlib/testreview.py). It adds no source: it comes
from the body, which the fingerprint already covers, and whose authors are
checked again on every read.

In an issue anyone else opened (an outsider, a schedule's bot), lines in the
body never count: the person who applied the label may not have seen them.
This is the one place issue comments are read, and the cut-off is the
trigger: a comment made after the start label went on opens nothing.

The fingerprint covers what was used: the title, the body, and for every
source of an opt-in who wrote it and, for a comment, its id and a hash of
its text. A run recomputes it and refuses if it no longer matches, so an
opt-in that is edited, deleted or added after the planner chose the task
ends the run instead of changing what it may touch.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime

from . import markers, protected, sanitizer

__all__ = ["Task", "read", "hidden_text", "show_placeholders", "MAX_ALT_CHARS"]

# `<kind>:<item>` of a tracker's ledger line that keeps an item's lines.
_VOUCHED = re.compile(r"\A(?:plane|linear):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
# The longest alt text or link title that still counts as a caption.
MAX_ALT_CHARS = 120
_HTML = re.compile(r"<[A-Za-z/!?]")
# An inline code span on one line, between single backticks that no backslash
# escapes: GitHub shows what is in it as written (`<world>` reads "<world>"),
# so nothing in it is hidden. A longer backtick run, or a span over a line
# break, is not taken out: the stricter reading stays.
_CODE_SPAN = re.compile(r"(?<![\\`])`([^`\n]+)`(?!`)")
# A placeholder a ticket writes in a command line, `theme set <world>`:
# a bare lower-case name in angle brackets, with no attributes.
_PLACEHOLDER = re.compile(r"(?<![`\w<])<([a-z][a-z0-9_-]{0,30})>(?![`])")
_DETAILS = re.compile(r"<details\b", re.I)
_REFERENCE = re.compile(r"(?m)^ {0,3}\[[^\]\n]{1,300}\]:")
_ALT = re.compile(r"!\[([^\]]{0,4000})\]")
_TITLE = re.compile(r"""\]\([^()\n]{0,2000}?[ \t\n]+(?:"([^"]{0,4000})"|'([^']{0,4000})')[ \t\n]*\)""")


def hidden_text(title: str | None, body: str | None, system_text: bool = False) -> str:
    """What in an issue a person applying the start label may not have seen,
    in fixed words, or '' if there is nothing of the kind.

    For issues that someone outside `allowed_actors` opened: the planner
    does not start those when this finds something. It is not a parser of
    intentions; it names the places where text can sit without being read:
    an HTML comment, a `<details>` block, any other raw HTML, an image or a
    link whose alt text or title is long or runs over a line break, a link
    reference definition (also a footnote), a fenced block GitHub draws
    instead of showing, and invisible or bidirectional characters. Fenced
    code blocks are text a reader sees and are not looked into (fences as
    CommonMark has them: agentlib/protected.py). So is an inline code span
    between single backticks on one line, which GitHub shows as written
    (`<world>` reads "<world>"; decided 2026-12-01, after a ticket was
    refused for `theme set <world>`). Anything that starts outside
    a span, as a tag whose attribute holds a backtick does, is still seen.

    `system_text` is for an issue the system's own bot filed: its text went
    through `prompts.neutralise`, which itself puts in zero-width characters,
    so those are not counted there.
    """
    title, body = title or "", body or ""
    if not system_text and sanitizer.has_invisible(title + body):
        return "invisible or bidirectional characters"
    lines = protected.fenced(body)
    if any(kind == "drawn" for kind, _line in lines):
        return "a block that is drawn as a diagram, a map, a model or a formula instead of shown as text"
    # Everything outside fenced code, with its line breaks.
    outside = title + "\n\n" + "\n".join(line if kind == "text" else "" for kind, line in lines)
    outside = _CODE_SPAN.sub(" ", outside)
    if "<!--" in outside:
        return "an HTML comment"
    if _DETAILS.search(outside):
        return "a collapsed `<details>` block"
    if _HTML.search(outside):
        return "raw HTML"
    if _REFERENCE.search(outside):
        return "a link reference definition or a footnote"
    for found in list(_ALT.finditer(outside)) + list(_TITLE.finditer(outside)):
        text = next((group for group in found.groups() if group is not None), "")
        if "\n" in text or len(text) > MAX_ALT_CHARS:
            return "an image or a link whose alt text or title is long or runs over a line break"
    return ""


def show_placeholders(text: str) -> str:
    """Text the system files, with each bare placeholder (`<world>`, a lower-
    case name in angle brackets with no attributes and no closing tag in the
    text) put in backticks, so GitHub shows it instead of dropping it as an
    unknown tag. Fenced code, and a span already in backticks, are left as
    they are. Real markup (`<b>bold</b>`, `<!-- -->`, `<details>`) is left
    for `hidden_text` to refuse."""
    out = []
    for kind, line in protected.fenced(str(text or "")):
        if kind == "text":
            line = _PLACEHOLDER.sub(lambda m: m.group(0) if re.search(rf"</{re.escape(m.group(1))}\s*>", text, re.I) else f"`{m.group(0)}`", line)
        out.append(line)
    return "\n".join(out)


@dataclass(frozen=True)
class Task:
    fingerprint: str
    opened: tuple[str, ...] = ()
    sources: tuple[str, ...] = field(default_factory=tuple)
    # The ticket's "Done when" when it names a behaviour change and the body
    # counts; '' otherwise (protected.behaviour_change).
    behaviour: str = ""


def _login(node) -> str:
    return ((node or {}).get("login") or "") if isinstance(node, dict) else ""


def read(gh, cfg, repo: str, issue: dict, trigger: datetime | None, vouched: str = "") -> Task:
    """The task as it stands on GitHub now. `issue` is the issue from the
    REST API; `trigger` is when the start label went on (None if unknown:
    then no comment counts). `vouched` is `<kind>:<item>` when the caller
    found a tracker's ledger line for this issue that counts and keeps the
    item's lines (agentlib/trackers.py `trusted_vouch`; the planner checks
    the same lines itself), else ''. Raises GitHubError if the opt-in
    sources cannot be read; the caller must not go on with a guess."""
    title, body = issue.get("title") or "", issue.get("body") or ""
    change = protected.behaviour_change(body)
    if protected.OPT_IN not in body and issue.get("comments") == 0 and not protected.named_tests(body) and not change:
        return Task(markers.task_hash(title, body))  # nothing could open anything
    trust = gh.issue_trust(cfg.org, repo, issue["number"])
    allowed = set(cfg.allowed_actors)
    opened: list[str] = []
    sources: list[str] = []
    behaviour = ""

    author = _login(issue.get("user"))
    if author in allowed and trust["author"] == author and all(editor in allowed for editor in trust["editors"]):
        globs = protected.opt_ins(body) + protected.named_tests(body)
        if globs:
            opened += globs
            sources.append(f"body:{author}")
        behaviour = change
    elif (vouched and _VOUCHED.match(vouched) and author == cfg.bot_login and trust["author"] in (author, author.removesuffix("[bot]"))
          and all(editor in allowed or editor in (author, author.removesuffix("[bot]")) for editor in trust["editors"])):
        globs = protected.opt_ins(body)
        if globs:
            opened += globs
            sources.append(f"body:{vouched}")
        behaviour = change

    for comment in trust["comments"] if trigger is not None else []:
        writer = comment["author"]
        if writer not in allowed or any(editor != writer for editor in comment["editors"]):
            continue
        try:
            if markers.parse_time(comment["created_at"]) > trigger:
                continue
        except (ValueError, TypeError):
            continue
        globs = protected.opt_ins(comment["body"])
        if globs:
            opened += globs
            digest = hashlib.sha256(comment["body"].encode("utf-8", "replace")).hexdigest()
            sources.append(f"comment:{int(comment['id'])}:{writer}:{digest}")
    return Task(markers.task_hash(title, body, sources), tuple(dict.fromkeys(opened)), tuple(sorted(sources)), behaviour)


def taken_back(gh, cfg, repo: str, issue: dict) -> set:
    """The paths a person in `allowed_actors` took back with an
    `agent-may-not-edit:` line (agentlib/grants.py): in the issue's body
    when such a person opened it and only such people edited it, or in a
    comment such a person wrote and nobody else edited, at any time (taking
    back only ever closes). Raises GitHubError when the issue cannot be
    read: the caller refuses then, it does not open a grant on a guess."""
    from . import grants
    trust = gh.issue_trust(cfg.org, repo, issue["number"])
    allowed = set(cfg.allowed_actors)
    texts = []
    author = _login(issue.get("user"))
    if author in allowed and trust["author"] == author and all(editor in allowed for editor in trust["editors"]):
        texts.append(issue.get("body") or "")
    texts += [c["body"] for c in trust["comments"] if c["author"] in allowed and all(editor == c["author"] for editor in c["editors"])]
    return grants.undone(texts)
