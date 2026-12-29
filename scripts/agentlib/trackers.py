"""Ticket sources (docs/tickets.md): the trackers a company's founders hand
work to ghosts from, without opening GitHub. Plane (docs/plane.md) and
Linear (docs/linear.md) are two sources of one kind; each is a `Source`
here, and everything else (the planner's `handle_tickets`, act.py's
`file_ticket`, scripts/tickets_tick.py) is written once against it.

What a source does, the same for each:

  * fetch: the tick asks the account broker, which holds the tracker's
    token, for the ready items of the configured projects (Plane) or teams
    (Linear): those that carry the ready label (`ghost-ready`) and are not
    done or cancelled, with who made each ready and that person's role;
  * file: an item a workspace member made ready becomes a GitHub issue,
    filed as the bot, the lead's way: the issue first (without the start
    label), then its line in this month's ledger issue of the source
    (`Plane 2026-11`, `Linear 2026-11`), then the start label. From there
    it is a start like any other, with every check, reviewer and limit;
  * follow: every tick, each item an issue was filed for in the last 30
    days gets one keyed update for where its issue stands (picked up, a
    pull request, merged, closed, needs a person);
  * report back: the tick sends the updates to the broker, which posts each
    key once as a comment on the item (and a link, and a state).

The ledger line. One comment per mirrored item on this month's ledger issue
in the control repository, written by the tick:

    <!-- agent-plane-ticket repo=app issue=12 item=<uuid> project=<uuid> ref=ACME-7 run=<the tick's run> by=<uuid> ghost=<id> ghostby=<how> -->
    app#12: mirrored from Plane ACME-7 for a ghost

(`agent-linear-ticket` and "from Linear" for Linear; `project` is the
team's id there.) `by` is the tracker user who handed the item over (by
the ready label or by assigning it to a ghost): the item goes back to them
when it needs a person. `ghost` is the ghost the tick put on it when it
filed it (one a person assigned it to, else the wheel's), which the work
wears; `ghostby` is how it was chosen (agentlib/ghosts.py `ASSIGNED_BY`).
The three are optional: lines from before them read as they always did. It is what makes the bot's start label on that issue
count (the planner accepts a label the bot applied only for an issue the
bot opened with such a line, written by github-actions[bot] from a tick run
on the default branch that was alive when the line was written, and never
edited since), and it is the one record of which item an issue mirrors.
Nothing in it is text a person or a model wrote: names, numbers and ids,
each checked for its shape.

The issue. Its title and body are the item's name and description, which
workspace members wrote: made plain here (no mentions, no HTML, no markup
that hides text, no closing keywords; `agent-may-edit:` lines taken apart
unless everyone who wrote the description is a member: `vouched`), then a
footer the system writes. The planner holds the result to the hidden-text
rules every bot-filed ticket is held to; one that could hide text is
refused, not filed. To find the issue again after a tick that died
half-way, its whole body is compared with the one the system writes for the
item, and only on an issue the bot opened.

What goes back is plain text the tick writes from fixed words, names and
numbers, plus links it builds itself; the broker escapes it into the
comment (broker.py `plane_comment_html`, linear.py `comment_markdown`).
Each update has a key, so the tracker keeps each one once however often the
tick sends it.
"""

from __future__ import annotations

import hashlib
import html.parser
import re
from dataclasses import dataclass

from . import handover, markers, prompts, protected, task as tasks, thread, workorder, worth
from .leadtickets import _plain

__all__ = ["Source", "PLANE", "LINEAR", "SOURCES", "by_kind", "vouched", "trusted_vouch", "trusted_filed", "filed_as", "trusted_line", "trusted_call", "VOUCH_RE", "FILED_RE", "MONTHS", "MEMBER_ROLE", "MAX_TEXT_CHARS", "REPO_PREFIX", "html_text",
           "markdown_text", "ticket_title", "fingerprint", "repo_choice", "receipt_summary", "update", "handover_update", "web_of"]

# The most a tracker's items may be: what the fetch step takes from the broker (scripts/tickets_tick.py), and
# what the plan step takes from its file, a little more for what the fetch adds. One pair, side by side: from
# 2026-12-16 the fetch took 8 MiB and the plan still 4, and when the list grew past that on 2026-12-22 every
# tick fetched it, called that a success and planned without a single item.
MAX_ITEMS_BYTES = 8 * 1024 * 1024
MAX_ITEMS_FILE_BYTES = MAX_ITEMS_BYTES + 64 * 1024
MONTHS = 6
# A workspace member's role, the way Plane numbers it: 20 admin, 15 member,
# 5 guest. The broker gives Linear's users the same numbers (an admin 20, a
# member 15, a guest 5, anyone else 0). Guests cannot make an item ready for
# a ghost.
MEMBER_ROLE = 15
# The longest description text (after the markup is taken off) an issue gets.
MAX_TEXT_CHARS = 20000
MAX_NAME_CHARS = 255
REPO_PREFIX = "repo:"
# The most people the broker lists as having written one description.
MAX_WRITERS = 50
# How `leadtickets._plain` takes an `agent-may-edit:` line apart.
_TAKEN_APART = protected.OPT_IN[:-1] + "\u200b:"

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_RE = re.compile(rf"\A{_UUID}\Z")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_REF = r"[A-Z0-9]{1,12}-[0-9]{1,9}"
_EDIT_SLACK_SECONDS = 2
_GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")
_GHOST = r"[a-z][a-z0-9_]{0,40}"
_GHOST_BY = ("pin", "role", "registry", "rotation", "handoff")
# The shared any-ghost account (business.yml tickets.plane.ghosts `ghosts`;
# in Linear, the broker's app as an issue's delegate).
SHARED = "ghosts"


@dataclass(frozen=True)
class Source:
    """One kind of tracker. `kind` names it everywhere it is a name:
    business.yml's `tickets.<kind>`, the label `agent-<kind>`, the broker's
    routes `/v1/<kind>/items` and `/v1/<kind>/updates`, the ledger line's
    `agent-<kind>-ticket`, the action `file_<kind>_ticket`, the plan's
    `<kind>_updates` and `<kind>_notes`, the tick's `<kind>.json` and
    `<kind>-results.json`. `name` is how people call it. `container` is
    what holds its items (a Plane project, a Linear team). `description` is
    the field of an item, as the broker sends it, that holds its
    description, and `markup` how it is written there (`html`, `markdown`).
    `lag` is why who made an item ready can be unknown for a moment."""
    kind: str
    name: str
    container: str
    description: str
    markup: str
    body: str
    lag: str

    @property
    def title(self) -> str:
        """The ledger issue's title (with the month: `Plane 2026-11`)."""
        return self.name

    @property
    def footer_start(self) -> str:
        return f"Filed for a ghost from {self.name}."

    @property
    def action(self) -> str:
        return f"file_{self.kind}_ticket"

    def settings(self, cfg):
        """business.yml's `tickets.<kind>` (config.TrackerTickets), or None."""
        return getattr(cfg, self.kind, None)

    # ------------------------------------------------------------ the ledger

    def _line_re(self):
        return re.compile(rf"\A<!-- agent-{self.kind}-ticket repo=({_NAME}) issue=([0-9]{{1,9}}) item=({_UUID}) project=({_UUID}) ref=({_REF}) "
                          rf"run=([0-9]{{1,15}})(?: by=({_UUID}))?(?: ghost=({_GHOST}) ghostby=({'|'.join(_GHOST_BY)}))? -->(?:\n|\Z)")

    def marker(self, repo: str, issue: int, item: str, project: str, ref: str, run: int, by: str = "", ghost: dict | None = None) -> str:
        line = f"<!-- agent-{self.kind}-ticket repo={repo} issue={int(issue)} item={item} project={project} ref={ref} run={int(run)}"
        if by:
            line += f" by={by}"
        if ghost:
            line += f" ghost={ghost['id']} ghostby={ghost['assigned_by']}"
        line += " -->"
        if not self._line_re().match(line):
            raise ValueError(f"bad {self.name} ledger line")
        return line

    @property
    def vouch_line(self) -> str:
        """The second line of a ledger comment whose issue keeps the item's
        `agent-may-edit:` lines, because every one who wrote the item's
        description is a member or an admin (`vouched`)."""
        return f"<!-- agent-{self.kind}-opens -->"

    @property
    def fills_line(self) -> str:
        """A line of a ledger comment whose item is the system's own proposal
        that nobody accepted, promoted because a writer stood free: it starts
        after every accepted ticket (agentlib/workorder.py)."""
        return f"<!-- agent-{self.kind}-fills -->"

    @property
    def own_line(self) -> str:
        """The last line of a ledger comment whose item VECTOR filed itself, in
        fields that code put together, and whose text no other account ever
        wrote (the planner's `systems_words`): its "Done when" may open the
        existing tests (agentlib/filedtests.py)."""
        return f"<!-- agent-{self.kind}-own -->"

    def follows_line(self, repo: str, issue: int) -> str:
        """A line of a ledger comment: the ticket this issue continues, whose
        kept commits its first start picks up (agentlib/beforework.py)."""
        return f"<!-- agent-{self.kind}-follows {repo}#{int(issue)} -->"

    def _follows(self, rows: list) -> tuple | None:
        found = next((m for row in rows if (m := re.fullmatch(rf"<!-- agent-{self.kind}-follows ({_NAME})#([1-9][0-9]{{0,8}}) -->", row))), None)
        return (found.group(1), int(found.group(2))) if found else None

    def comment(self, repo: str, issue: int, item: str, project: str, ref: str, run: int, by: str = "", ghost: dict | None = None,
                vouched: bool = False, call: str = "", fills: bool = False, follows: tuple | None = None, own: bool = False) -> str:
        """The ledger comment. `call`: the founders' call and line the item
        came from (agentlib/thread.py), on a line of its own after the vouch
        line, where a reader of the first line never looks. `fills`: the same
        for `fills_line`, after it. `follows`: the same for `follows_line`, after that. `own`: `own_line`, last."""
        return (f"{self.marker(repo, issue, item, project, ref, run, by, ghost)}\n" + (f"{self.vouch_line}\n" if vouched else "")
                + (f"{thread.ledger_line(call)}\n" if call else "") + (f"{self.fills_line}\n" if fills else "")
                + (f"{self.follows_line(*follows)}\n" if follows else "") + (f"{self.own_line}\n" if own else "")
                + f"{repo}#{int(issue)}: mirrored from {self.name} {ref} for a ghost" + (" (its `agent-may-edit` lines count)" if vouched else ""))

    def lines(self, comments: list[dict], author: str) -> list[dict]:
        """Every well-formed line of this source's ledger written by
        `author` and never edited, oldest first: {repo, issue, item,
        project, ref, run, at, vouched, call, fills, follows, own}. `own`: it has `own_line`. `follows`: (repo, issue) or None. `call`: the founders' call
        and line the item came from, or None. `fills`: it has `fills_line`. `vouched`: the line's second line
        is `vouch_line` (the issue keeps the item's `agent-may-edit:`
        lines). Whether the run that wrote a line checks out is the
        caller's to ask."""
        pattern, out = self._line_re(), []
        for entry in comments:
            if (entry.get("user") or {}).get("login") != author or _edited(entry):
                continue
            body = str(entry.get("body") or "").replace("\r\n", "\n")
            match = pattern.match(body)
            if not match:
                continue
            try:
                at = markers.parse_time(entry["created_at"])
            except (KeyError, TypeError, ValueError):
                continue
            rows = body.split("\n")
            out.append({"repo": match.group(1), "issue": int(match.group(2)), "item": match.group(3), "project": match.group(4), "ref": match.group(5),
                        "run": int(match.group(6)), "at": at, "by": match.group(7) or "",
                        "ghost": {"id": match.group(8), "assigned_by": match.group(9)} if match.group(8) else None,
                        "vouched": len(rows) > 1 and rows[1] == self.vouch_line, "call": thread.from_ledger(body),
                        "fills": self.fills_line in rows[1:4], "follows": self._follows(rows[1:5]),
                        "own": self.own_line in rows[1:6]})
        out.sort(key=lambda e: e["at"])
        return out

    # ------------------------------------------------------------- the issue

    def text(self, description: str) -> str:
        """An item's description as a reader of it sees it, without markup."""
        return html_text(description) if self.markup == "html" else markdown_text(description)

    def ticket_body(self, item: dict, url: str, vouched: bool = False) -> tuple[str, str]:
        """(the issue's body, what in it could still hide text from a
        reader, or ''). The item's description made plain, then the footer
        the system writes: where it came from and what the task is.

        `vouched` (`vouched(item)`: everyone who wrote the description is
        a member or an admin of the workspace): its `agent-may-edit:` lines
        are kept as written, and count (agentlib/task.py, with the ledger
        line's `vouch_line`). Otherwise they are taken apart, as in every
        issue the bot files."""
        # A placeholder (`<world>`) is shown, not dropped as an unknown tag
        # (decided 1 Dec 2026).
        text = tasks.show_placeholders(_plain(item["text"]).strip()) or f"_The {self.name} item has no description._"
        if vouched:
            text = text.replace(_TAKEN_APART, protected.OPT_IN)
        footer = [
            "---",
            self.footer_start,
            (f"{self.name} item: [{item['ref']}]({url}) ({item['id']})" if url else f"{self.name} item: {item['ref']} ({item['id']})"),
            self.task_line,
        ]
        if item.get("order"):
            # What it was marked when it was filed (agentlib/workorder.py `line`).
            footer.append(item["order"])
        if vouched and protected.opt_ins(text):
            footer.append(f"Its `{protected.OPT_IN}` lines count: everyone who wrote the item's description is a member of the {self.name} workspace.")
        body = text + "\n\n" + "\n".join(footer)
        return body, tasks.hidden_text(ticket_title(item), body, system_text=True)

    @property
    def task_line(self) -> str:
        """What the footer says of the task, and where a word to the ghost at work goes (docs/sessions.md, "Comments that steer")."""
        return (f"{self.task_line_before.removesuffix('. What happens here is written back to the item.')}, and neither does a comment there. "
                "A comment on this issue does, by someone who may start the ghosts' work: once, at the ghost's next step or run. "
                "What happens here is written back to the item.")

    @property
    def task_line_before(self) -> str:
        """The same line as every ticket filed until 2026-12-27 has it."""
        return (f"The task is the item's title and description as they were when this issue was filed: later edits in {self.name} do not reach it. "
                "What happens here is written back to the item.")

    def same_ticket(self, issue: dict, item: dict, url: str, vouched: bool = False) -> bool:
        """Is this open issue the one an earlier tick filed for this item and
        then died before writing it down? Its body must be exactly what
        `ticket_body` writes for the item now, but for the line of what it was
        marked: a mark changed since makes it no other ticket, and nor does
        the footer's line as it was before (`task_line_before`). Who opened
        it and its labels are the caller's to check."""
        bare = lambda body: workorder.without_line(body.replace("\r\n", "\n").replace(self.task_line_before, self.task_line))  # noqa: E731
        return bare(str(issue.get("body") or "")) == bare(self.ticket_body(item, url, vouched)[0])

    def mirrors(self, issue: dict, item_id: str) -> bool:
        """Does this issue's body name this item in the footer the system
        writes? Only a hint, for finding an earlier issue: the body is
        editable."""
        text = str(issue.get("body") or "").replace("\r\n", "\n")
        return f"\n{self.name} item: " in text and f" ({item_id})\n" in text

    # --------------------------------------------------- what the broker sent

    def parse_items(self, document, settings) -> tuple[list[dict], list[str]]:
        """The ready items in what the tick fetched (broker.py
        `PlaneDesk.items`, linear.py `LinearDesk.items`), each checked for
        its shape, for the configured projects or teams only: ([item],
        [warning]). Each item: {id, project_id, project, ref, sequence_id,
        name, text, truncated, labels, state, ready_by, assignees,
        assigned_by, state_by, written_by, fingerprint}. `ready_by` and `assigned_by`
        (who handed it over by the ready label, or by assigning it to a
        ghost's account): {id, name, role, bot, at} (and `ghost` for
        `assigned_by`: the roster id, or `ghosts` for the shared account), or
        None. `state_by`: who last moved the item's state, and when, in the
        same shape ({id, name, role, bot, at}), or None (Plane only; the
        broker reads it from the item's activity log). `written_by` is who wrote the description, each with their role
        ([{id, role}]), or None when the broker could not tell.
        Nothing in it is trusted: the names and the description are text
        workspace members wrote."""
        items, warnings = [], []
        where = f"tickets.{self.kind}.workspace"
        if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("projects"), list):
            return [], [f"the {self.name} items could not be read from the file the tick fetched"]
        if document.get("workspace") != settings.workspace:
            return [], [f"the account broker acts in the {self.name} workspace {str(document.get('workspace'))[:50]!r}, not {settings.workspace!r} "
                        f"({where}): nothing from {self.name} is taken this tick"]
        wanted = {project.identifier for project in settings.projects}
        for project in document["projects"]:
            if not isinstance(project, dict) or project.get("identifier") not in wanted:
                continue
            identifier = project["identifier"]
            if project.get("id") is None:
                warnings.append(f"{self.name} has no {self.container} {identifier} in workspace {settings.workspace} (or its token cannot see it)")
                continue
            if not isinstance(project.get("id"), str) or not _UUID_RE.match(project["id"]):
                continue
            if project.get("label") is not True:
                warnings.append(f"{self.name} {self.container} {identifier} has no label {settings.ready_label!r}: nothing there can be made ready for a ghost")
                continue
            if isinstance(project.get("more"), int) and project["more"] > 0:
                warnings.append(f"{self.name} {self.container} {identifier}: {project['more']} more ready item(s) wait for a later tick")
            for raw in project.get("items") or []:
                if not isinstance(raw, dict):
                    continue
                item_id, sequence = raw.get("id"), raw.get("sequence_id")
                name, description = _text(raw.get("name"), MAX_NAME_CHARS), _text(raw.get(self.description), 40000)
                labels, state, ready_by = raw.get("labels"), raw.get("state"), raw.get("ready_by")
                if (not isinstance(item_id, str) or not _UUID_RE.match(item_id) or isinstance(sequence, bool) or not isinstance(sequence, int)
                        or not 1 <= sequence < 10**9 or name is None or description is None or not isinstance(labels, list)
                        or not all(isinstance(label, str) and len(label) <= 100 for label in labels) or not isinstance(state, dict)
                        or state.get("group") not in _GROUPS):
                    warnings.append(f"a ready item of {self.name} {self.container} {identifier} was not in the expected shape; it was left alone")
                    continue
                by = _who(ready_by)
                assigned_by = _who(raw.get("assigned_by"))
                if assigned_by is not None:
                    ghost = (raw.get("assigned_by") or {}).get("ghost")
                    assigned_by["ghost"] = ghost if isinstance(ghost, str) and re.fullmatch(_GHOST, ghost) else None
                    if assigned_by["ghost"] is None:
                        assigned_by = None
                assignees = []
                for entry in raw.get("assignees") or []:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str) and _UUID_RE.match(entry["id"]):
                        ghost = entry.get("ghost")
                        assignees.append({"id": entry["id"], "ghost": ghost if isinstance(ghost, str) and re.fullmatch(_GHOST, ghost) else None,
                                          "bot": entry.get("bot") is True})
                writers = raw.get("written_by")
                written = None
                if (isinstance(writers, list) and 0 < len(writers) <= MAX_WRITERS
                        and all(isinstance(w, dict) and isinstance(w.get("id"), str) and _UUID_RE.match(w["id"]) and isinstance(w.get("role"), int)
                                and not isinstance(w.get("role"), bool) for w in writers)):
                    written = [{"id": w["id"], "role": w["role"]} for w in writers]
                items.append({
                    "id": item_id, "project_id": project["id"], "project": identifier, "ref": f"{identifier}-{sequence}", "sequence_id": sequence,
                    "name": name, "text": self.text(description), "truncated": raw.get("truncated") is not False, "labels": labels,
                    "state": {"name": _text(state.get("name"), 100) or "", "group": state["group"]}, "ready_by": by,
                    "key": _text(raw.get("key"), 220) or "", "assignees": assignees[:10], "assigned_by": assigned_by, "state_by": _who(raw.get("state_by")), "written_by": written,
                    "linked": linked_ids(raw),
                    "fingerprint": fingerprint(name, description, labels),
                })
        return items, warnings


PLANE = Source(
    kind="plane", name="Plane", container="project", description="description_html", markup="html",
    body=("Work items from Plane that ghosts took, one comment per item, written by the tick when it filed the item's issue (docs/plane.md): which "
          "repository and issue, which Plane item. A start label the bot applied counts only for an issue that has a line here. Do not edit."),
    lag="Plane writes its activity log a moment later",
)
LINEAR = Source(
    kind="linear", name="Linear", container="team", description="description", markup="markdown",
    body=("Issues from Linear that ghosts took, one comment per issue, written by the tick when it filed its GitHub issue (docs/linear.md): which "
          "repository and issue, which Linear issue. A start label the bot applied counts only for an issue that has a line here. Do not edit."),
    lag="Linear has not written its history of the label yet",
)
SOURCES = (PLANE, LINEAR)


def by_kind(kind: str) -> Source | None:
    return next((source for source in SOURCES if source.kind == kind), None)


def linked_ids(raw: dict) -> dict:
    """{source kind: the item's id there} of a tracker item that is another
    tracker's, copied by the account broker (broker/linearsync.py)."""
    linked = raw.get("linked")
    return {kind: ident for kind, ident in linked.items() if by_kind(kind) is not None and isinstance(ident, str) and _UUID_RE.match(ident)} \
        if isinstance(linked, dict) else {}


def synced_twice(docs: dict, cfg) -> tuple[dict, list[str]]:
    """(the documents, what to say): where the broker copies a team's issues
    from Linear into a Plane project and business.yml takes work from both,
    each issue would be filed twice. So nothing new is taken from either,
    the project and the team are left out of the documents, until one is off;
    what ghosts already took is followed as always."""
    out, said = dict(docs), []
    for project in (docs.get("plane") or {}).get("projects") or []:
        synced = project.get("synced_from") if isinstance(project, dict) else None
        for kind, teams in (synced.items() if isinstance(synced, dict) else ()):
            other, plane = by_kind(kind), PLANE.settings(cfg)
            theirs = other.settings(cfg) if other is not None and other is not PLANE else None
            if theirs is None or plane is None or not isinstance(teams, list) or plane.project(project.get("identifier")) is None:
                continue
            both = [team for team in teams if isinstance(team, str) and theirs.project(team) is not None]
            if not both:
                continue
            names = ", ".join(both)
            for key, gone in (("plane", {project["identifier"]}), (kind, set(both))):
                if isinstance(out.get(key), dict):
                    out[key] = {**out[key], "projects": [p for p in out[key].get("projects") or [] if not (isinstance(p, dict) and p.get("identifier") in gone)]}
            said.append(f"no new work is taken from {other.name} {other.container} {names} or Plane project {project['identifier']}: the account broker copies "
                        f"{names} into {project['identifier']}, so each issue would be filed twice. Turn one off: `tickets.{kind}` for {names} in business.yml "
                        f"to work from Plane, or the broker's `{kind}.sync` to go on working from {other.name}")
    return out, said


def _who(raw) -> dict | None:
    """Who handed an item over, as the broker said it, checked for shape:
    {id, name, role, bot, at}, or None. A broker from before `bot` says
    nothing of it: not a bot."""
    if not (isinstance(raw, dict) and isinstance(raw.get("id"), str) and _UUID_RE.match(raw["id"]) and isinstance(raw.get("role"), int)
            and not isinstance(raw.get("role"), bool)):
        return None
    return {"id": raw["id"], "name": _text(raw.get("name"), 100) or "", "role": raw["role"], "bot": raw.get("bot") is True,
            "at": raw.get("at") if isinstance(raw.get("at"), str) and len(raw["at"]) <= 40 else None}


def vouched(item: dict, by: dict | None = None) -> bool:
    """May the item's `agent-may-edit:` lines count in the issue filed for
    it? Only when the tracker's own records say who wrote the description
    (the broker's `written_by`: its creator and every editor of the
    description, from the activity log or history, never from the text)
    and every one of them is a member or an admin, and a member or an admin
    handed it over (`by`: who made it ready, or assigned it to a ghost;
    the ready label's by default). Anything unknown is no (docs/tickets.md)."""
    writers, by = item.get("written_by"), (by if by is not None else item.get("ready_by"))
    return (isinstance(by, dict) and isinstance(by.get("role"), int) and by["role"] >= MEMBER_ROLE and isinstance(writers, list) and bool(writers)
            and all(isinstance(w.get("role"), int) and w["role"] >= MEMBER_ROLE for w in writers))


VOUCH_RE = re.compile(rf"\A(?:plane|linear):{_UUID}\Z")
OWN = ":own"
FILED_RE = re.compile(rf"\Afiled:(?:plane|linear):{_UUID}(?:{OWN})?\Z")


def trusted_line(gh, cfg, repo: str, issue: int, now=None) -> dict | None:
    """The EARLIEST ledger line of a configured tracker for exactly this
    repository and issue that counts (written by github-actions[bot], never
    edited, from a tick.yml run of this repository on its default branch
    that was alive when the line was written), with its `kind`; None when
    there is none. The planner holds the same lines to the same check with
    its own cache of runs.

    Raises GitHubError when a ledger or a run cannot be read: the caller
    refuses then, it does not guess."""
    from . import runtime, starts   # here: runtime imports what imports this module
    from .github import ACTIONS_BOT
    branch = None
    for source in SOURCES:
        if source.settings(cfg) is None:
            continue
        for line in source.lines(runtime.ledger_comments(gh, cfg, source.title, now, MONTHS), ACTIONS_BOT):
            if line["repo"] != repo or line["issue"] != int(issue):
                continue
            if branch is None:
                branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
            if starts.checked_run(gh, cfg.org, cfg.control_repo, line["run"],
                                  gh.workflow_run(cfg.org, cfg.control_repo, line["run"]), (starts.TICK,), branch, at=line["at"]):
                return dict(line, kind=source.kind)
    return None


def trusted_follows(gh, cfg, repo: str, issue: int, now=None) -> list:
    """For the work run: the tickets this issue continues, the nearest first
    (agentlib/beforework.py); [] when it continues none. Each step comes from
    that ticket's own line that counts (`trusted_line`)."""
    from . import beforework
    return beforework.chain(lambda name, number: (trusted_line(gh, cfg, name, number, now) or {}).get("follows"), repo, issue)


def trusted_vouch(gh, cfg, repo: str, issue: int, now=None) -> str:
    """For the work run (scripts/work.py) and the review run: `<kind>:<item>`
    when the line that counts for this issue (`trusted_line`) carries
    `vouch_line`; '' otherwise. That is what lets the `agent-may-edit:`
    lines of an issue the bot opened count (agentlib/task.py)."""
    line = trusted_line(gh, cfg, repo, issue, now)
    return f"{line['kind']}:{line['item']}" if line and line["vouched"] else ""


def trusted_filed(gh, cfg, repo: str, issue: int, now=None) -> str:
    """For the work run: `trusted_vouch`'s answer, or `filed:<kind>:<item>` when the line that counts says the system filed
    this issue but not that its `agent-may-edit:` lines count. Those stay shut; its "Done when" may open the existing tests
    (agentlib/filedtests.py)."""
    line = trusted_line(gh, cfg, repo, issue, now)
    return f"{line['kind']}:{line['item']}" if line and line["vouched"] else filed_as(line) if line else ""


def filed_as(line: dict) -> str:
    """`filed:<kind>:<item>` of a line whose item nobody handed over: a job's finding in the job's words, or what the lead
    promoted, which only the workspace's members and the system's own account ever wrote (groom.py `writers`). '' for one
    that a person or a bot made ready: who wrote that is not known here. With `:own` at its end when the line says VECTOR
    filed the item itself (`own_line`)."""
    return "" if line["by"] else f"filed:{line['kind']}:{line['item']}{OWN if line.get('own') else ''}"


def trusted_subject(gh, cfg, repo: str, issue: int, now=None) -> str:
    """For the work run: the work's identity in the tracker, `plane:<REF>`
    (agentlib/planeitem.py `subject`), when the line that counts for this
    issue (`trusted_line`) is a Plane line; '' otherwise. The pull request
    names the item by it (docs/plane.md, "Starting from the item")."""
    line = trusted_line(gh, cfg, repo, issue, now)
    return f"plane:{line['ref']}" if line and line["kind"] == "plane" else ""


def trusted_call(gh, cfg, repo: str, issue: int, now=None) -> str:
    """For the work run: `<call reference> <item ref>` when the line that
    counts for this issue (`trusted_line`) names the founders' call it came
    from (agentlib/thread.py); '' otherwise."""
    line = trusted_line(gh, cfg, repo, issue, now)
    return f"{line['call']} {line['ref']}" if line and line.get("call") else ""


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def _text(value, limit: int) -> str | None:
    return value if isinstance(value, str) and len(value) <= limit else None


# ----------------------------------------------------------------- the text

class _Text(html.parser.HTMLParser):
    """Plane keeps a description as HTML (its editor's). This takes the text
    out of it, as a reader of the item sees it: paragraphs, list items,
    line breaks, code blocks as fenced blocks, a link's address after its
    text. Every tag and attribute is dropped; nothing of the HTML is kept."""

    _BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "tr", "ul", "ol", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.pre = 0
        self.lists: list[list] = []
        self.links: list[tuple[str, int]] = []

    def _break(self, count: int = 2):
        text = "".join(self.parts)
        have = len(text) - len(text.rstrip("\n"))
        if text.strip():
            self.parts.append("\n" * max(0, count - have))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self._BLOCKS:
            # A list inside a list item goes on the next line, not after a gap.
            self._break(1 if tag in ("ul", "ol") and self.lists else 2)
        if tag in ("ul", "ol"):
            self.lists.append([tag, 0])
        elif tag == "li":
            self._break(1)
            depth = max(0, len(self.lists) - 1)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.parts.append("  " * depth + f"{self.lists[-1][1]}. ")
            else:
                self.parts.append("  " * depth + "- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "pre":
            self._break()
            self.pre += 1
            self.parts.append("\x00PRE\x00")
        elif tag == "img":
            self.parts.append("[image]")
        elif tag == "a":
            href = next((value for name, value in attrs if name == "href" and value), "")
            self.links.append((href, len("".join(self.parts))))
        elif tag == "mention-component":
            self.parts.append("[mention]")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self._BLOCKS:
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
            self._break(1 if tag in ("ul", "ol") and self.lists else 2)
        elif tag == "pre" and self.pre:
            self.pre -= 1
            self.parts.append("\x00/PRE\x00")
            self._break()
        elif tag == "a" and self.links:
            href, start = self.links.pop()
            shown = "".join(self.parts)[start:].strip()
            if re.match(r"https?://", href) and href != shown:
                self.parts.append(f" ({href})")

    def handle_data(self, data):
        self.parts.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        raw = "".join(self.parts)
        out, at = [], 0
        for match in re.finditer(r"\x00PRE\x00(.*?)\x00/PRE\x00", raw, re.S):
            out.append(raw[at:match.start()])
            code = match.group(1).strip("\n")
            # A fence longer than any run of backticks inside: nothing in
            # the code can close it.
            fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", code)), default=0) + 1)
            out.append(f"\n{fence}\n{code}\n{fence}\n")
            at = match.end()
        out.append(raw[at:])
        text = "".join(out).replace("\x00PRE\x00", "").replace("\x00/PRE\x00", "")
        lines_ = [line.rstrip() for line in text.split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines_)).strip()


def html_text(value: str) -> str:
    parser = _Text()
    try:
        parser.feed(str(value or ""))
        parser.close()
    except Exception:  # noqa: BLE001  (a parser that gives up gives no text)
        return ""
    return parser.text()


_IMAGE = re.compile(r"!\[[^\]\n]{0,500}\]\([^)\n]{0,2000}\)")


def markdown_text(value: str) -> str:
    """Linear keeps a description as Markdown. A reader of the issue sees it
    as written, except an image (Linear's uploads open only when signed in
    to Linear): that becomes `[image]`, outside fenced code. Everything else
    is made plain and held to the hidden-text rules later, as any text."""
    from . import protected
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    lines_ = [line if kind != "text" else _IMAGE.sub("[image]", line) for kind, line in protected.fenced(text)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in lines_)).strip()


def ticket_title(item: dict) -> str:
    return prompts.title_line(_plain(item["name"], markup=False), 200).replace("`", "'") + f" ({item['ref']})"


def web_of(document) -> str:
    """The tracker's web address as the broker's configuration gives it, if
    it is one (https://host), else ''."""
    from .config import PLANE_WEB_RE
    web = document.get("web") if isinstance(document, dict) else None
    return web if isinstance(web, str) and PLANE_WEB_RE.match(web) else ""


def fingerprint(name: str, description: str, labels) -> str:
    """Ten hex digits for an item's text and labels as they are now: a
    refusal is said once per version of the item."""
    raw = "\x00".join([name, description, *sorted(labels)])
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:10]


def repo_choice(item: dict, project) -> tuple[str, str]:
    """(the repository the item goes to, '') or ('', the refusal's rule): its
    one `repo:<name>` label, else the project's `default_repo`."""
    named = sorted({label[len(REPO_PREFIX):].strip() for label in item["labels"] if label.lower().startswith(REPO_PREFIX)})
    if len(named) > 1:
        return "", "repo-ambiguous"
    if named:
        return (named[0], "") if re.fullmatch(_NAME, named[0]) else ("", "repo-unknown")
    if project is not None and project.default_repo:
        return project.default_repo, ""
    return "", "repo-missing"


_DELIVERED = re.compile(r"\*\*What was delivered\*\*\n((?:>.*(?:\n|$))+)")


def receipt_summary(pull_body: str, limit: int = 600) -> str:
    """"What was delivered" from the receipt in an agent's pull request
    (agentlib/receipt.py `render`), on one line, or ''. The agent's words,
    already cleaned when the pull request was opened; cleaned again here."""
    match = _DELIVERED.search(str(pull_body or "").replace("\r\n", "\n"))
    if not match:
        return ""
    text = " ".join(line[1:].strip().lstrip("\\") for line in match.group(1).split("\n") if line.startswith(">"))
    return prompts.one_line(text, limit)


# Triage's lanes, as an update may set one (docs/lead.md, "Triage"): the
# item's lane label replaced by this one, or `none` for no lane any more.
UPDATE_LANES = ("none", "needs-owner", "queued", "for:lead", "for:coordinator")
# A merged change's step, as an update may set its label (`shipping:<step>`),
# or `none` once it is live (docs/plane.md, "Shipping").
SHIPPING_LABELS = ("pin", "roll", "publish", "check", "none")


# The labels an update may add by name (broker.py `_HANDOFF_LABEL_RE`): a
# handoff record's `handoff` and `stop:<reason>` (planeitem.py `handoff_labels`).
HANDOFF_LABEL_RE = re.compile(r"handoff|stop:(?:done|needs-answer|blocked|ci|quota|model|environment|turn_limit|out-of-scope|failed)")


# The families of the system's comments an update may edit in place (broker
# linear.py `REPLACE_FAMILIES`): `asked`, the lead's question on its item.
REPLACE_FAMILIES = ("asked",)

# The broker's parse_plane_updates enforces this limit for both trackers.
_UPDATE_TEXT_LIMIT = 4000


def update(item: dict | str, project: str, key: str, text: str, links=(), state: str = "", assignee: str = "", ghost: str = "", lane: str = "",
           intake_copy: str = "", intake: str = "", repo: str = "", done_when: str = "", blocked_by=(), shipping: str = "", ready: str = "", drop=(),
           replace: str = "", unlabel=(), title: str = "", module: str = "", labels=(), order: str = "", facts=(), due: str = "", rescope=None,
           if_unchanged: str = "", if_wanted: str = "", reopen: str = "") -> dict:
    """One update for the broker (broker.py `parse_plane_updates`, which the
    Linear routes take too). `assignee`: "" (no change), a tracker user's
    id (Plane: the item's bot assignees are replaced by that member; Linear:
    the issue goes back to that user), or `app` (Linear: the app is its
    delegate). `ghost`: the roster id of the ghost the update is written as
    (Plane: with that ghost's own token, when the broker has it), taken from
    the tick's ledgers, never from a run. `lane` (Plane): the item's lane
    label replaced (`UPDATE_LANES`), after a new comment only. `repo`
    (Plane): the label `repo:<name>` added when the item has no `repo:`
    label (the lead's grooming), after a new comment only. `shipping`
    (Plane): the step a merged change waits for (`pin`, `roll`, `publish`,
    `check`), as the item's one `shipping:<step>` label, or `none` to take
    it off (docs/plane.md, "Shipping"); sent only to a broker whose items
    say `shipping: true`. `ready`: the business's ready label, put on after
    a new comment only (a founder's "go", docs/lead.md "Questions for the
    founders"; on Linear `repo` then adds the repository's label too). `replace`: a family of
    the system's comments (`asked`, the lead's question; the key starts with it): the item's
    earlier comment of that family is edited in place to this one's words, and only when it has
    none is a new one made (docs/lead.md, "Asking again"). `unlabel`: labels taken off by name once the
    comment is on the item (the `reask` label, with a `replace` only). `title`: the item's title set to
    this once the comment is on the item (posted or already there), the lead's title rewritten for its
    figures (docs/lead.md, "The item's title"). `module` (Plane): the item added to that catalog module
    when it is in none (its line of work); sent only to a broker whose items say `modules: true`.
    `labels` (Plane): a handoff record's labels added by name once the comment is on the item, `handoff`
    and one `stop:<reason>` (planeitem.py `handoff_labels`; it replaces the item's other `stop:` label);
    sent only to a broker whose items say `add_labels: true`. `order` (Plane): when the item goes, a
    person's word (workorder.py `WORDS`): `this-first`, `not-now`, `clear`, or a priority; sent only to a
    broker whose items say `order: true`. `facts` (Plane): what the item is worth, one label each of its
    goal, impact and size (worth.py `FACT_RE`), and `due`, a day set while it has none; both sent only to
    a broker whose items say `facts: true`. `rescope` (Plane): VECTOR's narrower
    words for the same item, {from, title, why, done_when}, put above its text (docs/lead.md, "Moving
    stopped work on"); sent only to a broker whose items say `rescopes: true`. `if_unchanged`
    (Plane): the item's `updated_at` as this tick read it: the broker leaves an item changed since as it
    is, and the next tick decides anew; only from a broker that says `given_at` (agentlib/idleghost.py). `if_wanted` (Plane): another
    item's reference; the broker leaves the update out when that one is cancelled or gone by then. `reopen`
    (Plane): this takes a closed item back: `system` only when no person closed it, by Plane's own log, or
    `anyone`; sent only to a broker whose items say `reopens: true`.
    Each is left out of the update when empty, for a broker from before it."""
    item_id = item["id"] if isinstance(item, dict) else item
    out = {"project": project, "item": item_id, "key": key, "text": text[:_UPDATE_TEXT_LIMIT], "links": [dict(link) for link in links][:3], "state": state}
    if assignee:
        out["assignee"] = assignee
    if ghost and re.fullmatch(_GHOST, ghost):
        out["as"] = ghost
    if lane in UPDATE_LANES:
        out["lane"] = lane
        if intake_copy in ("keep", "remove"):
            out["intake_copy"] = intake_copy
    if intake in ("accept", "decline"):
        out["intake"] = intake
    if repo and re.fullmatch(r"[A-Za-z0-9._-]{1,45}", repo):
        out["repo"] = repo
    refs = [r for r in dict.fromkeys(blocked_by or ()) if isinstance(r, str) and re.fullmatch(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", r)][:5]
    if refs:
        out["blocked_by"] = refs           # Plane's own blocked-by relations (docs/lead.md, "What a ticket waits on"), sent in a batch of their own
    if shipping in SHIPPING_LABELS:
        out["shipping"] = shipping
    if ready and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}", ready):
        out["ready"] = ready
        # ... and the labels that made it a question (`needs-founder`), taken off in the same change.
        names = [d for d in dict.fromkeys(drop or ()) if isinstance(d, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}", d)][:5]
        if names:
            out["drop"] = names
    if replace in REPLACE_FAMILIES and key.startswith(replace + "/"):
        out["replace"] = replace
        names = [n for n in dict.fromkeys(unlabel or ()) if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}", n)][:5]
        if names:
            out["unlabel"] = names
    names = [n for n in dict.fromkeys(labels or ()) if isinstance(n, str) and HANDOFF_LABEL_RE.fullmatch(n)][:2]
    if names and sum(1 for n in names if n.startswith("stop:")) <= 1:
        out["labels"] = names
    if order in workorder.WORDS:
        out["order"] = order
    names = [n for n in facts or () if isinstance(n, str) and worth.FACT_RE.fullmatch(n)]
    if names and len({n.partition(":")[0] for n in names}) == len(names):
        out["facts"] = names
    if due and workorder.day_of(due):
        out["due"] = due
    if title and len(title) <= 255 and "\n" not in title:
        out["title"] = title
    if if_unchanged:
        out["if_unchanged"] = if_unchanged
    if if_wanted:
        out["if_wanted"] = if_wanted
    if reopen:
        out["reopen"] = reopen
    if rescope:
        out["rescope"] = {name: " ".join(str(rescope[name]).split()) for name in ("from", "title", "why", "done_when")}
    if module and len(module) <= 200 and "\n" not in module and module.strip():
        out["module"] = module
    if done_when:
        out["done_when"] = " ".join(done_when.split())[:400]      # appended to the item while it has no "Done when" (the lead's grooming)       # a person's accept or decline of a proposal in the intake (docs/sessions.md, "Choices")
    return out


def handover_update(kind: str, item: str, project: str, record: dict, *, assignee: str = "") -> dict:
    """Build one broker update for a native Plane item or Linear issue id.

    The caller resolves the tracker assignee. Pass a member UUID, Linear's
    app delegate, or an empty string to leave assignment alone. On Plane a
    ghost recipient is the comment author, as in the ladder hand-over.
    """
    if kind not in ("plane", "linear"):
        raise handover.Invalid("tracker: expected plane or linear")
    if not isinstance(item, str) or not _UUID_RE.fullmatch(item):
        raise handover.Invalid("item: expected a tracker UUID")
    if not isinstance(project, str) or not (
        _UUID_RE.fullmatch(project) or (kind == "linear" and re.fullmatch(r"[A-Z0-9]{1,12}", project))
    ):
        raise handover.Invalid("project: expected a UUID or a Linear team key")
    if not isinstance(assignee, str) or not (
        assignee == "" or _UUID_RE.fullmatch(assignee) or (kind == "linear" and assignee == "app")
    ):
        raise handover.Invalid("assignee: expected a member UUID, Linear app, or empty string")

    text = handover.render(record)
    if len(text) > _UPDATE_TEXT_LIMIT:
        raise handover.Invalid(f"hand-over comment: at most {_UPDATE_TEXT_LIMIT} characters")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise handover.Invalid("hand-over comment: expected valid Unicode") from None

    # The broker deduplicates on (item, key). Each task sequence gets its own
    # comment, and the same record can be submitted again with the same key.
    task_path = record["task"].replace("#", "/")
    key = f"handover/{task_path}/{record['seq']}"
    recipient = record["to"]
    ghost = recipient["id"] if kind == "plane" and recipient["kind"] == "ghost" else ""
    return update(item, project, key, text, assignee=assignee, ghost=ghost)
