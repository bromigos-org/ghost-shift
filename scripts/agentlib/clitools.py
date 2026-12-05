"""Which repository owns each command-line tool a ticket's "Done when" may
run, and the commands whose script here is clear: read from the business's
own docs/cli.md, "Which command runs what here" (never a guess, and no
business's names in the engine).

A ghost works in one repository. A ticket filed in this repository whose
"Done when" runs a command another repository's command line holds asks
for something the writer can neither change nor run, and the writer says
the work "cannot be done honestly as asked" after minutes of a run
(the related change, #1303, #1265, #1297 on 3 Dec 2026). Grooming reads the table
(groom.other_repo_commands) before it promotes an item. Each row of it:

    | `<command>` | <the repository that owns it> | `<its script here>` or none |

A row whose command is one word names the tool and its owner; a longer one
whose last cell is a script says the command's work is that script in the
control repository (the repository that runs the ghosts), as a person runs
it. A business with no such page has no tools: nothing is held for it.

tests/test_groom_honest.py checks this business's page and that each
script is in this repository. Standard library only.
"""

from __future__ import annotations

import os
import re

__all__ = ["CONTROL", "PAGE", "Table", "parse", "table", "owner", "entry"]

# The control repository, whatever its name in a business (`cfg.control_repo`).
CONTROL = "control"
PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs", "cli.md")
_SECTION = "## Which command runs what here"
_ROW = re.compile(r"^\|\s*`([a-z][a-z0-9 <>_-]{0,120})`[^|]{0,80}\|\s*([A-Za-z0-9][A-Za-z0-9._-]{0,99})\s*\|\s*(?:`([^`|]{1,200})`|[^|]{0,80})\s*\|\s*$")


class Table:
    """The tools and the commands with a script here, as the page says them."""

    def __init__(self, tools: dict | None = None, entries: tuple = ()):
        self.tools = dict(tools or {})          # a tool's name: its owner
        self.entries = tuple(entries)           # (command, its repository, its script)


def parse(text: str) -> Table:
    """The table of a docs/cli.md text (its "Which command runs what here"
    section only); an empty one when it has none."""
    text = str(text or "")
    start = text.find(_SECTION)
    if start < 0:
        return Table()
    section = text[start + len(_SECTION):]
    end = section.find("\n## ")
    tools, entries = {}, []
    for line in (section if end < 0 else section[:end]).splitlines():
        match = _ROW.match(line.strip())
        if not match:
            continue
        command, owns, run = " ".join(match.group(1).split()), match.group(2), match.group(3)
        words = command.split()
        tools.setdefault(words[0], owns)
        if len(words) > 1 and run:
            entries.append((command, CONTROL, " ".join(run.split())))
    return Table(tools, tuple(entries))


_CACHE: dict = {}


def table(path: str = PAGE) -> Table:
    """This repository's table (docs/cli.md), read once; empty without the page."""
    if path not in _CACHE:
        try:
            with open(path, encoding="utf-8") as handle:
                _CACHE[path] = parse(handle.read())
        except OSError:
            _CACHE[path] = Table()
    return _CACHE[path]


def owner(tool: str, found: Table | None = None) -> str:
    """The repository that owns a command-line tool, or ''."""
    return (found or table()).tools.get(str(tool or "").strip().lower(), "")


def entry(command: str, found: Table | None = None) -> tuple[str, str, str] | None:
    """(the command as the table has it, its repository, the script with the
    command's own further words after it) for a command the table holds (its
    words begin with an entry's), or None."""
    words = str(command or "").split()
    for head, repo, run in (found or table()).entries:
        named = head.split()
        if [w.lower() for w in words[:len(named)]] == named:
            return head, repo, " ".join([run] + words[len(named):])
    return None
