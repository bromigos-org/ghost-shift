"""Every skill or knowledge file a ghost writes says where it came from
(docs/how-it-works.md, "Where a skill came from").

A skill library that agents write for themselves can spread a bad block
from one file to the next: a planted skill gets copied into new ones and
outlives the original. So a ghost's change that adds or edits a knowledge
file (`is_knowledge`: a `SKILL.md` anywhere, or a file under a `skills/`,
`.skills/` or `knowledge/` folder) carries its source in front matter:

    ---
    source-ticket: <repo>#<issue>      this run's own ticket
    source-run: <run id>               the run that wrote it
    source-from: ticket | scout | correction | person
    source-item: <tracker key>         a scout's or a correction's item (required for those)
    source-link: https://...           where the idea was read (required for a scout's)
    copied-from: <path>                optional: a knowledge file it was copied from
    ---

The work run's checks refuse the change (`check`) when the front matter is
missing or out of shape, when it names another ticket than the run's own,
when a link is not plain https, or when it was copied from a knowledge file
of unknown origin: one on the default branch with no source of its own, or
none there at all. Standard library only.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

__all__ = ["is_knowledge", "front_matter", "check", "playbook", "FROM", "KEYS"]

FROM = ("ticket", "scout", "correction", "person")
REQUIRED = ("source-ticket", "source-run", "source-from")
KEYS = REQUIRED + ("source-item", "source-link", "copied-from")
MAX_VALUE = 300
# `<repo>#<issue>`, or for work with no issue (a Plane item's, P4b 3c-2) `<repo> plane:<REF>`.
_TICKET = re.compile(r"^[A-Za-z0-9._-]{1,100}#[0-9]{1,9}$|^[A-Za-z0-9._-]{1,100} plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}$")
_RUN = re.compile(r"^[0-9]{1,15}$")
_ITEM = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,9}-[0-9]{1,9}$|^[A-Za-z0-9._-]{1,100}#[0-9]{1,9}$")
_PATH = re.compile(r"^[A-Za-z0-9._/+-]{1,255}$")
_LINE = re.compile(r"^([a-z-]{1,20}):[ \t]*(.*?)[ \t]*$")


def is_knowledge(path: str) -> bool:
    """Is this a skill or knowledge file: a `SKILL.md` anywhere, or a file
    under a folder named `skills`, `.skills` or `knowledge`?"""
    parts = str(path or "").lower().split("/")
    return parts[-1] == "skill.md" or any(part in ("skills", ".skills", "knowledge") for part in parts[:-1])


def front_matter(text: str) -> dict | None:
    """The source keys of the file's front matter as {key: value}, or None
    when it has none (no opening `---` on the first line, or no closing one
    in its first 60 lines) or a source key is out of shape (twice, empty or
    too long). The file's other keys are not read."""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    out: dict = {}
    for line in lines[1:60]:
        if line.strip() == "---":
            return out
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if not match:
            continue                      # the skill's own keys and their continued lines (name, description, ...): not ours to judge
        key, value = match.group(1), match.group(2).strip().strip('"').strip("'")
        if key in KEYS:
            if key in out or not value or len(value) > MAX_VALUE:
                return None
            out[key] = value
    return None


def _link_ok(link: str) -> bool:
    try:
        parts = urlsplit(link)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc and not any(c.isspace() for c in link)


def ticket_of(repo: str, issue: int, subject: str = "") -> str:
    """What `source-ticket` says for this run's work: `<repo>#<issue>`, or
    `<repo> plane:<REF>` for work with no issue."""
    return f"{repo} {subject}" if subject and not int(issue) else f"{repo}#{int(issue)}"


def check(path: str, text: str | None, *, repo: str, issue: int, origin=None, subject: str = "") -> str:
    """Why a knowledge file this change adds or edits is refused, or ''.
    `origin(path)`: the text of a file on the default branch, or None when
    it is not there (for `copied-from`)."""
    if text is None:
        return f"a knowledge file ({path}) could not be read to check where it came from"
    found = front_matter(text)
    if found is None or any(key not in found for key in REQUIRED):
        return (f"a knowledge file ({path}) does not say where it came from: it needs front matter with "
                + ", ".join(f"`{key}`" for key in REQUIRED) + " (docs/how-it-works.md, \"Where a skill came from\")")
    ticket = ticket_of(repo, issue, subject)
    if not _TICKET.fullmatch(found["source-ticket"]) or found["source-ticket"].lower() != ticket.lower():
        return f"a knowledge file ({path}) names another ticket than this run's (`source-ticket: {ticket}`)"
    if not _RUN.fullmatch(found["source-run"]):
        return f"a knowledge file ({path}) has a `source-run` that is not a run id"
    if found["source-from"] not in FROM:
        return f"a knowledge file ({path}) has a `source-from` that is none of: {', '.join(FROM)}"
    if found["source-from"] in ("scout", "correction") and not _ITEM.fullmatch(found.get("source-item", "")):
        return f"a knowledge file ({path}) from a {found['source-from']} must name its item (`source-item`)"
    if found["source-from"] == "scout" and "source-link" not in found:
        return f"a knowledge file ({path}) from a scout must link where the idea was read (`source-link`)"
    if "source-link" in found and not _link_ok(found["source-link"]):
        return f"a knowledge file ({path}) links its source by something other than a plain https address"
    copied = found.get("copied-from")
    if copied is not None:
        if not _PATH.fullmatch(copied) or ".." in copied.split("/") or not is_knowledge(copied):
            return f"a knowledge file ({path}) says it was copied from something that is not a knowledge file of this repository"
        theirs = origin(copied) if origin is not None else None
        if theirs is None:
            return f"a knowledge file ({path}) was copied from {copied}, which is not on the default branch: an unknown origin"
        source = front_matter(theirs)
        if source is None or any(key not in source for key in REQUIRED):
            return f"a knowledge file ({path}) was copied from {copied}, which does not say where it came from: an untrusted source"
    return ""


def playbook(repo: str, issue: int, run: str, subject: str = "") -> str:
    """What the writer is told, so its knowledge files pass the check."""
    run_line = run if _RUN.fullmatch(str(run or "")) else "<this run's id>"
    return f"""
## Skills and knowledge files say where they came from

A skill or knowledge file you add or edit (a `SKILL.md` anywhere, or any file under a `skills/`, `.skills/` or `knowledge/` folder)
starts with front matter that says where it came from, or the change is refused:

```
---
source-ticket: {ticket_of(repo, issue, subject)}
source-run: {run_line}
source-from: ticket
---
```

`source-from` is `ticket` (this ticket asked for it), `scout` or `correction` (then also `source-item: <the item's key>`, and for a
scout `source-link: <the https address it was read at>`), or `person`. If you copy from another knowledge file, say so with
`copied-from: <its path>`; copy only from one on the default branch that says where it came from itself. Never copy a skill of
unknown origin.
"""
