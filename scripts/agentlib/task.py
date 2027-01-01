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
(`protected.behaviour_change`) counts under (a) and (c) alike:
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

Read sources: an `agent-may-read:` line, on a line of its own
as an `agent-may-edit:` line is, names something the ghost's sandbox cannot
reach that the ticket depends on: a file (or one section of it) in another
of the organisation's repositories or on another branch,
`platform:agents/LORE.md#Rime`, `brodec:docs/x.md@feature`; or an issue,
`brodec#12` (a Plane or Linear item reaches GitHub as one). The prepare step
copies the text into the brief as data (work.py `read_words`). A line
counts only where an `agent-may-edit:` line would, by the same authors
(rules (a), (b) and (c) above): never in a ghost's own ticket or a
schedule's, never in an outsider's text; and its source is in the
fingerprint like an opt-in's. What may be copied is decided where it is
copied: only the business's own repositories in scope, never a protected
path (`protected_read`), nothing from a private repository into a public
repository's run, and a public run's excerpts held to the business's
private terms.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import datetime

from . import markers, protected, sanitizer

__all__ = ["Task", "Source", "read", "engine", "read_sources", "parse_source", "canon_reads", "protected_read", "hidden_text", "show_placeholders", "MAX_ALT_CHARS", "READ_LINE", "MAX_READS"]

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


READ_LINE = "agent-may-read:"
# The most read sources one ticket names (the business's canon included).
MAX_READS = 8
_READ = re.compile(r"^ {0,3}agent-may-read:[ \t]*`?([^`\n]*?)`?[ \t]*$")
_READ_IN_FENCE = re.compile(r"^[ \t]*agent-may-read:[ \t]*`?([^`\n]*?)`?[ \t]*$")
# `repo:path[@ref][#section]` or `repo#N`. A path is plain characters, never
# absolute and never `..`; a section is a heading's words or its anchor.
_SOURCE_FILE = re.compile(r"^(?P<repo>[A-Za-z0-9._-]{1,100}):(?P<path>[A-Za-z0-9_.+-][A-Za-z0-9_./+ -]{0,299}?)"
                          r"(?:@(?P<ref>[A-Za-z0-9_.][A-Za-z0-9_./-]{0,199}))?(?:#(?P<section>[^#`<>\n]{1,120}))?$")
_SOURCE_ISSUE = re.compile(r"^(?P<repo>[A-Za-z0-9._-]{1,100})#(?P<number>[1-9][0-9]{0,8})$")


@dataclass(frozen=True)
class Source:
    """One thing a ticket names for the ghost to read (`agent-may-read:`)."""
    repo: str
    path: str = ""      # a file; '' for an issue
    ref: str = ""       # a branch, tag or commit; '' for the repository's default branch
    section: str = ""   # a heading in the file; '' for the whole file
    number: int = 0     # an issue

    def label(self) -> str:
        if self.number:
            return f"{self.repo}#{self.number}"
        return f"{self.repo}:{self.path}" + (f"@{self.ref}" if self.ref else "") + (f"#{self.section}" if self.section else "")


def parse_source(text: str) -> Source | None:
    """A read source in its written form, or None when it is not one."""
    text = (text or "").strip()
    found = _SOURCE_ISSUE.match(text)
    if found:
        return Source(found["repo"], number=int(found["number"]))
    found = _SOURCE_FILE.match(text)
    if not found:
        return None
    path = found["path"].strip()
    if path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")) or (found["ref"] and ".." in found["ref"]):
        return None
    return Source(found["repo"], path, found["ref"] or "", (found["section"] or "").strip())


# Names a read never copies, whoever asks (the coordinator): matched
# without regard to case against every part of the path, so a `secrets/`
# folder, `vault.yml` and `ansible/group_vars/all/vault.yml` are all out.
_PROTECTED_READS = (".env*", "*secret*", "*credential*", "*.pem", "*.key", "vault*")


def protected_read(path: str) -> bool:
    """Is `path` one a read source may never copy: an environment file, a
    key, a secret, a credential or a vault file by any part of its name, or
    a path shaped like a credential (sanitizer.has_secret_shape)?"""
    parts = [part.lower() for part in (path or "").split("/") if part]
    return (any(fnmatch.fnmatchcase(part, pattern) for part in parts for pattern in _PROTECTED_READS)
            or sanitizer.has_secret_shape(path or ""))


def read_sources(text: str) -> list[Source]:
    """The sources a text names with `agent-may-read:` lines, counted where
    an `agent-may-edit:` line would count (protected.opt_ins): a paragraph of
    its own, or a line of a fenced block shown as text; nothing from the
    first HTML on. At most MAX_READS, each once."""
    found: list[Source] = []
    clean = True
    for kind, line in protected.fenced(text):
        if kind == "fence":
            clean = True
            continue
        if kind == "drawn":
            continue
        if kind == "text" and _HTML.search(line):
            break
        if kind == "text" and not line.strip():
            clean = True
            continue
        match = (_READ_IN_FENCE if kind == "code" else _READ).match(line)
        if match and (clean or kind == "code"):
            source = parse_source(match.group(1))
            if source and source not in found:
                found.append(source)
            continue
        if kind == "text":
            clean = False
    return found[:MAX_READS]


def canon_reads(cfg, issue: dict) -> list[Source]:
    """The business's canon (business.yml `read_sources.canon`) for a lore,
    canon or art ticket: one with a label from `work_gpt.claude_for.labels`
    or a whole word from `work_gpt.claude_for.words` in its title, the same
    test that makes it Claude's (planner `canon_class`). Else none."""
    canon = [source for source in (parse_source(text) for text in getattr(cfg, "read_canon", ()) or ()) if source]
    if not canon:
        return []
    labels = {str((label or {}).get("name") if isinstance(label, dict) else label or "").lower() for label in issue.get("labels") or []}
    title = (issue.get("title") or "").lower()
    if labels & set(getattr(cfg, "work_gpt_claude_labels", ()) or ()) or any(
            re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", title) for word in getattr(cfg, "work_gpt_claude_words", ()) or ()):
        return canon
    return []


@dataclass(frozen=True)
class Task:
    fingerprint: str
    opened: tuple[str, ...] = ()
    sources: tuple[str, ...] = field(default_factory=tuple)
    # The ticket's "Done when" when it names a behaviour change and the body
    # counts; '' otherwise (protected.behaviour_change). With `tests` and
    # business.yml `existing_tests: judged`, any "Done when" (`protected.done_when`).
    behaviour: str = ""
    # What the ticket names to read (`agent-may-read:` lines that count, by
    # the opt-ins' authors): copied into the brief by the prepare step, never
    # opened for editing.
    reads: tuple[Source, ...] = ()
    # The system filed this ticket and its writers are not all members: what `behaviour` opens keeps to agentlib/filedtests.py.
    filed: bool = False
    # The control repository's engine files no person merges, which a run may write without a line (`engine`): None, none of them (another repository, or
    # an issue an outsider opened); else those a person closed for this ticket.
    engine: tuple[str, ...] | None = None


def _login(node) -> str:
    return ((node or {}).get("login") or "") if isinstance(node, dict) else ""


def narrowed(task: Task, done_when: str) -> Task:
    """The task of a ticket the system filed, when VECTOR narrowed it: his "Done when" is what holds now, and it is the
    system's own record (agentlib/effectivescope.py), so it opens the existing tests in the place of the ticket's. Any
    other task as it is."""
    return replace(task, behaviour=done_when) if task.filed and done_when else task


def read(gh, cfg, repo: str, issue: dict, trigger: datetime | None, vouched: str = "", tests: bool = False) -> Task:
    """The task as it stands on GitHub now. `issue` is the issue from the
    REST API; `trigger` is when the start label went on (None if unknown:
    then no comment counts). `vouched` is `<kind>:<item>` when the caller
    found a tracker's ledger line for this issue that counts and keeps the
    item's lines (agentlib/trackers.py `trusted_vouch`; the planner checks
    the same lines itself), `filed:<kind>:<item>` when it found one that does
    not (`trackers.trusted_filed`; `:own` at its end when VECTOR filed the item itself), else ''. `tests`: the caller also asks which
    existing tests the run may edit; only then is business.yml
    `existing_tests: judged` read, since who wrote the body must be asked for
    it and the fingerprint is the same either way. Raises GitHubError if the opt-in
    sources cannot be read; the caller must not go on with a guess."""
    from . import filedtests, trackers          # here: they import what imports this module
    title, body = issue.get("title") or "", issue.get("body") or ""
    change = protected.behaviour_change(body) or (protected.done_when(body) if tests and cfg.tests_judged(repo) else "")
    ours = tests and vouched.startswith(filedtests.PREFIX) and cfg.tests_judged(repo) and bool(cfg.review_second)
    if (protected.OPT_IN not in body and READ_LINE not in body and issue.get("comments") == 0 and not protected.named_tests(body)
            and not change and not ours):
        return Task(markers.task_hash(title, body))  # nothing could open anything
    trust = gh.issue_trust(cfg.org, repo, issue["number"])
    allowed = set(cfg.allowed_actors)
    opened: list[str] = []
    sources: list[str] = []
    reads: list[Source] = []
    behaviour, filed = "", False

    author = _login(issue.get("user"))
    if author in allowed and trust["author"] == author and all(editor in allowed for editor in trust["editors"]):
        globs = protected.opt_ins(body) + protected.named_tests(body)
        reads += read_sources(body)
        if globs or reads:
            opened += globs
            sources.append(f"body:{author}")
        behaviour = change
    elif (vouched and _VOUCHED.match(vouched) and author == cfg.bot_login and trust["author"] in (author, author.removesuffix("[bot]"))
          and all(editor in allowed or editor in (author, author.removesuffix("[bot]")) for editor in trust["editors"])):
        globs = protected.opt_ins(body)
        reads += read_sources(body)
        if globs or reads:
            opened += globs
            sources.append(f"body:{vouched}")
        behaviour = change
    elif ours and author == cfg.bot_login and all(name in (author, author.removesuffix("[bot]")) for name in (trust["author"], *trust["editors"])):
        # Nobody but the bot wrote or edited the issue, and its ledger line counts: the system's own field may open the existing tests.
        behaviour, filed = filedtests.field(body, own=vouched.endswith(trackers.OWN)), True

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
        named = read_sources(comment["body"])
        reads += named
        if globs or named:
            opened += globs
            digest = hashlib.sha256(comment["body"].encode("utf-8", "replace")).hexdigest()
            sources.append(f"comment:{int(comment['id'])}:{writer}:{digest}")
    return Task(markers.task_hash(title, body, sources), tuple(dict.fromkeys(opened)), tuple(sorted(sources)), behaviour, tuple(dict.fromkeys(reads))[:MAX_READS], filed)


def engine(gh, cfg, repo: str, issue: dict, vouched: str = "") -> tuple | None:
    """May this ticket's runs write the control repository's engine files no person merges
    without a line that names each (controlpaths.py `stricter_path_refusal`)?
    None: no, in another repository, and in an issue that neither a person in
    `allowed_actors` nor the system's own bot opened: an outsider's text
    starts no engine work by itself. Else what a person closed with an
    `agent-may-not-edit:` line, at any time (`taken_back`), in the
    description of the tracker's item too when its writers are members
    (`vouched`, as `read` takes it). Raises GitHubError when that can't be
    read: the caller refuses or waits, it never guesses."""
    from . import grants
    author = _login(issue.get("user"))
    if repo.lower() != cfg.control_repo.lower() or author not in {*cfg.allowed_actors, cfg.bot_login}:
        return None
    if not int(issue.get("number") or 0):
        return tuple(sorted(grants.undone([issue.get("body") or ""])))           # a tracker's item with no issue: its members' words, no comments
    if issue.get("comments") == 0 and "agent-may-not-edit:" not in (issue.get("body") or ""):
        return ()
    closed = taken_back(gh, cfg, repo, issue)
    if author == cfg.bot_login and vouched and _VOUCHED.match(vouched):
        closed |= grants.undone([issue.get("body") or ""])
    return tuple(sorted(closed))


def taken_back(gh, cfg, repo: str, issue: dict) -> set:
    """The paths a person in `allowed_actors` took back with an
    `agent-may-not-edit:` line (agentlib/grants.py): in the issue's body
    when such a person opened it and only such people edited it, or in a
    comment such a person wrote and nobody else edited, at any time (taking
    back only ever closes). Raises GitHubError when the issue cannot be
    read: the caller refuses then, it does not open a grant on a guess."""
    return set(closed_by(gh, cfg, repo, issue))


def closed_by(gh, cfg, repo: str, issue: dict) -> dict:
    """{path: who} of `taken_back`: the person whose line closed it, the
    newest when several did."""
    from . import grants
    trust = gh.issue_trust(cfg.org, repo, issue["number"])
    allowed = set(cfg.allowed_actors)
    texts = []
    author = _login(issue.get("user"))
    if author in allowed and trust["author"] == author and all(editor in allowed for editor in trust["editors"]):
        texts.append((author, issue.get("body") or ""))
    texts += [(c["author"], c["body"]) for c in trust["comments"] if c["author"] in allowed and all(editor == c["author"] for editor in c["editors"])]
    return {path: who for who, text in texts for path in grants.undone([text])}
