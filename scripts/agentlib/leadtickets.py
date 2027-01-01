"""Tickets the lead asked for: the `Lead` ledger, and the issue the system
files.

The lead (docs/lead.md) hands start requests to the account broker; the tick
decides each one (agentlib/policy.py) and files it. This module is the only
place that writes or reads the two shapes that come of it.

The ledger line. One comment per decided request on this month's `Lead`
issue in the control repository, written by the tick:

    <!-- agent-lead-ticket repo=app issue=12 request=<32 hex> outcome=start rule=start_alone.fix intake=<32 hex> run=<the tick's run> -->
    ```json
    {"kind":"fix","max_changed_lines":400,"paths":["src/parser.py","tests/**"],"size":40}
    ```
    app#12: started for the owner

It is what makes the bot's start label on that issue count (the planner
accepts a label the bot applied only for an issue the bot opened with such
a line, outcome `start`, written by github-actions[bot] from a tick run on
the default branch that was alive when the line was written, and never
edited since), and it is where the work run reads what the change may
touch: the block under the marker, never the issue, which people with write
access to the target repository can edit. The same check of the writing
run serves both (`starts.run_checks_out`, the one the `Runs` ledger's lines
and a started run's own start line are held to).

The ledger is one issue per month, `Lead 2026-11`, like the others; it is
read MONTHS months back (the others two), so that a ticket the lead started
stays the lead's, with its limits, for that long.

The issue. Its title and its body are text a model wrote from text a person
wrote. They are made plain here before they are filed (no mentions, no
markup that could hide text, no HTML), and the footer under them is written
by the system from the request's fields, each made plain the same way. An
issue the bot filed can open no read-only path for an agent: `agent-may-edit:`
lines count only in an issue a person in `allowed_actors` wrote
(agentlib/task.py). The footer is for people; nothing reads it back. To
find the issue again after a tick that died half-way, the whole body is
compared with the one the system writes for the request (`same_ticket`),
and only on an issue the bot itself opened.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from . import globs, ledgerread, markers, policy as policies, prompts, protected, runtime, starts, task as tasks
from .github import ACTIONS_BOT

__all__ = ["TITLE", "BODY", "MONTHS", "marker", "comment", "lines", "scope_of", "ticket_title", "ticket_body", "FOOTER_START",
           "trusted_start", "scope_refusal", "same_ticket", "bot_started"]

TITLE = "Lead"
BODY = (
    "Tickets the lead asked for, one comment per request, written by the tick when it decided the request (policy.yml): which repository and issue, "
    "the request, the outcome (start, propose, never) and the rule that decided. A start label the bot applied counts only for an issue that has a "
    "line here with outcome `start`; the block under a line is what that ticket's change may touch. Do not edit."
)
_NAME = r"[A-Za-z0-9._-]{1,100}"
_LINE = re.compile(
    rf"\A<!-- agent-lead-ticket repo=({_NAME}) issue=([0-9]{{1,9}}) request=([0-9a-f]{{32}}) outcome=(start|propose|never) rule=([a-z0-9._-]{{1,60}}) "
    r"intake=([0-9a-f]{32}) run=([0-9]{1,15}) -->\n"
)
_SCOPE = re.compile(r"\A```json\n(\{[^\n]{0,8000}\})\n```(?:\n|\Z)")
# A drafted job's line (docs/lead.md, "Jobs: the schedule kind"): a second
# block with the draft's file, its checksum and its branch.
_DRAFT = re.compile(r"\A```json\n(\{\"schedule_draft\":[^\n]{0,1000}\})\n```(?:\n|\Z)")
_RULE = re.compile(r"^[a-z0-9._-]{1,60}$")
FOOTER_START = "Filed by the lead for the owner."
# How many months of the Lead ledger are read, this one included.
MONTHS = 6
# A ledger comment edited after it was written (GitHub's two times differ by
# more than this) is no line: the tick never edits one.
_EDIT_SLACK_SECONDS = 2


# ---------------------------------------------------------------- the ledger

def marker(repo: str, issue: int, request_id: str, outcome: str, rule: str, intake_id: str, run: int) -> str:
    if (not re.fullmatch(_NAME, repo or "") or outcome not in ("start", "propose", "never") or not _RULE.match(rule or "")
            or not re.fullmatch(r"[0-9a-f]{32}", request_id or "") or not re.fullmatch(r"[0-9a-f]{32}", intake_id or "")):
        raise ValueError("bad lead ledger line")
    return f"<!-- agent-lead-ticket repo={repo} issue={int(issue)} request={request_id} outcome={outcome} rule={rule} intake={intake_id} run={int(run)} -->"


def comment(repo: str, issue: int, request: dict, outcome: str, rule: str, max_changed_lines: int, run: int, note: str,
            draft: dict | None = None) -> str:
    """A whole ledger comment: the line, what the change may touch, and
    words for people. The block holds nothing a person or a model worded:
    the kind, the declared paths (checked as repository globs), two numbers.
    A drafted job's line has a second block (`draft`: its path, the file's
    SHA-256, its branch, the action)."""
    scope = {"kind": request["kind"], "max_changed_lines": int(max_changed_lines), "paths": list(request["paths"]), "size": int(request["size"])}
    block = json.dumps(scope, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    extra = ""
    if draft is not None:
        extra = "```json\n" + json.dumps({"schedule_draft": draft}, sort_keys=False, separators=(",", ":"), ensure_ascii=True) + "\n```\n"
    return f"{marker(repo, issue, request['request_id'], outcome, rule, request['source']['intake_id'], run)}\n```json\n{block}\n```\n{extra}{note}"


def draft_of(rest: str) -> dict | None:
    """A drafted job's second block, after the scope block: {path, sha256,
    branch, action}, or None."""
    scope = _SCOPE.match(rest or "")
    if not scope:
        return None
    match = _DRAFT.match(rest[scope.end():])
    if not match:
        return None
    try:
        data = json.loads(match.group(1)).get("schedule_draft")
    except (ValueError, AttributeError):
        return None
    if not isinstance(data, dict) or set(data) != {"path", "sha256", "branch", "action"} or not all(isinstance(data[k], str) for k in data):
        return None
    job = (re.fullmatch(r"schedules/[a-z0-9][a-z0-9-]{0,48}\.md", data["path"]) and re.fullmatch(r"schedule-draft/[a-z0-9][a-z0-9-]{0,48}-[0-9a-f]{8}", data["branch"])
           and data["action"] in ("add", "change", "pause", "resume", "tune"))
    # A change to the goals (agentlib/goalsdraft.py) is drafted the same way.
    goals = (data["path"] == "goals.md" and re.fullmatch(r"goals-draft/[0-9a-f]{8}", data["branch"])
             and data["action"] in ("add", "change", "remove", "approve", "quarter"))
    if not (job or goals) or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"]):
        return None
    return data


def scope_of(body: str) -> dict | None:
    """What the block under a ledger line says the change may touch:
    {paths, max_changed_lines, kind, size}, or None if the block is not
    exactly what `comment` writes."""
    match = _SCOPE.match(body or "")
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"kind", "max_changed_lines", "paths", "size"}:
        return None
    paths, limit, size = data["paths"], data["max_changed_lines"], data["size"]
    if not isinstance(paths, list) or not all(policies.path_ok(path) for path in paths) or not isinstance(data["kind"], str):
        return None
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in (limit, size)):
        return None
    return {"paths": tuple(paths), "max_changed_lines": limit, "kind": data["kind"], "size": size}


def _edited(item: dict) -> bool:
    created, updated = item.get("created_at"), item.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed line of the Lead ledger written by `author` and
    never edited, oldest first: {repo, issue, request, outcome, rule, intake,
    run, at, scope}. A line without a time is no line. Whether the run that
    wrote a line checks out is the caller's to ask (`trusted_start`, or the
    planner's own cached check)."""
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author or _edited(item):
            continue
        body = str(item.get("body") or "").replace("\r\n", "\n")
        match = _LINE.match(body)
        if not match:
            continue
        try:
            at = markers.parse_time(item["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({
            "repo": match.group(1), "issue": int(match.group(2)), "request": match.group(3), "outcome": match.group(4), "rule": match.group(5),
            "intake": match.group(6), "run": int(match.group(7)), "scope": scope_of(body[match.end():]), "at": at,
            "draft": draft_of(body[match.end():]),
        })
    out.sort(key=lambda e: e["at"])
    return out


def trusted_start(gh, cfg, repo: str, issue: int, now: datetime | None = None, comments: list[dict] | None = None) -> dict | None:
    """The Lead ledger's `start` line for exactly this repository and issue
    that counts, or None: written by github-actions[bot], never edited,
    from a tick.yml run of this repository on its default branch, started
    by the schedule or a dispatch, alive when the line was written. The
    EARLIEST such line: the first decision bound the ticket, and nothing
    written later can widen it. For the work run's deterministic checks
    (scripts/work.py); the planner holds the same lines to the same check
    with its own cache of runs.

    Raises GitHubError when the ledger or a run cannot be read: the caller
    refuses then, it does not guess."""
    if comments is None:
        comments = ledgerread.of_repo(gh, cfg, TITLE, repo, now, MONTHS)
    branch = None
    for line in lines(comments, ACTIONS_BOT):
        if line["outcome"] != "start" or line["repo"] != repo or line["issue"] != int(issue):
            continue
        if branch is None:
            branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
        if starts.checked_run(gh, cfg.org, cfg.control_repo, line["run"],
                              gh.workflow_run(cfg.org, cfg.control_repo, line["run"]), (starts.TICK,), branch, at=line["at"]):
            return line
    return None


def scope_refusal(scope: dict | None, cfg, paths, changed_lines: int, binaries=()) -> str:
    """Why the commits of a ticket the lead started may not go on, or ''.
    `scope` is the block under its ledger line (`scope_of`), never anything
    the issue says; `paths` are the files the whole change touches,
    `changed_lines` its size, and `binaries` the files git counts no lines
    for. Refused: a block that cannot be read, a path outside the declared
    ones, a high-risk path (business.yml) or one the lead always asks about,
    any binary file (its size in lines is unknown, so the limit could not
    hold), and more changed lines than the block allows.

    An alert's fix (`scope["alert"]`) starts by itself and names no files: the
    event bus cannot know them (policy.py `Counters.alarm`, docs/events.md).
    So it has no list to stay inside. A file no code may start work on
    unasked (policy.py `reserved_glob`: payments, secrets, access,
    migrations, CI, a licence), a binary file and the line limit refuse it as
    before, and a high-risk path asks for the second reviewer as in any
    change. Until 2026-12-25 every file was outside its empty list: none of
    the three alert fixes that had started by themselves could be published."""
    if not scope:
        return "it is a ticket the lead started, and what it may touch cannot be read from its line in the Lead ledger"
    if binaries:
        return (f"it is a ticket the lead started, and it adds, changes or deletes a binary file ({protected.show_path(sorted(binaries)[0])[:160]}), "
                "which such a ticket may not do; a person files a ticket for it")
    declared = scope["paths"]
    for path in paths:
        shown = protected.show_path(path)[:160]
        if scope.get("alert"):
            if policies.reserved_glob(path):
                return f"it is an alert's fix the system started by itself, and it changes {shown}, a path no code may start work on unasked (payments, secrets, access rights, migrations, CI, CODEOWNERS, a licence)"
            continue
        if not any(globs.match(pattern, path) for pattern in declared):
            return (f"it is a ticket the lead started, and it changes {shown}, which is outside the paths it declared "
                    f"({', '.join(declared) or 'none'}); stay inside them, or a person files a wider ticket")
        if policies.ask_path(cfg, path):
            return f"it is a ticket the lead started, and it changes {shown}, a path the lead may never change alone (high-risk, payments, secrets, access rights, CODEOWNERS, a licence or SQL)"
    if changed_lines > scope["max_changed_lines"]:
        return (f"it is a ticket the lead started, and it changes {changed_lines} lines, more than the {scope['max_changed_lines']} "
                "its line in the Lead ledger allows; make it smaller, or a person files a wider ticket")
    return ""


# ----------------------------------------------------------------- the issue

_MAY_EDIT = re.compile(re.escape(protected.OPT_IN), re.I)


def _plain(text: str, markup: bool = True) -> str:
    """Text for an issue the system files: `prompts.neutralise` (no
    mentions, no HTML comments, no workflow commands, no closing keywords),
    outside fenced code no `<` that could open a tag, and no
    `agent-may-edit:` line anywhere. (Such a line would not count in an
    issue the bot opened, agentlib/task.py; it is taken apart here so that
    no reader takes it for one.) What is left hides nothing from someone who
    reads the rendered issue. With `markup=False` (a title, or plain text
    the broker escapes into the tracker's markup itself) no `<` is escaped:
    text is escaped exactly once, where it becomes markup."""
    text = prompts.neutralise(str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
    text = _MAY_EDIT.sub(lambda m: m.group(0)[:-1] + "\u200b:", text)
    if not markup:
        return text.replace("&lt;!--", "<\u200b!--")
    return "\n".join(line if kind in ("code", "drawn", "fence") else line.replace("<", "&lt;") for kind, line in protected.fenced(text))


def ticket_title(request: dict) -> str:
    return prompts.title_line(_plain(request["title"], markup=False), 120)


def ticket_body(request: dict, outcome: str, rule: str, owner: str, ready_label: str) -> tuple[str, str]:
    """(the issue's body, what in it could still hide text from a reader, or
    ''). The brief, then the footer the system writes: where the request
    came from, the owner's words, the rule that decided, what the change
    may touch. Every value in the footer is one line, made plain."""
    def one(text, limit=300):
        return prompts.one_line(_plain(text), limit).replace("`", "'")

    source = request["source"]
    paths = ", ".join(f"`{one(path, 200)}`" for path in request["paths"]) or "none declared"
    resolution = request.get("resolution")
    if isinstance(resolution, dict):
        # The follow-up of an answer in the session store (docs/lead.md,
        # "Answers to requests"): who answered, and what they chose.
        who = "the owner" if resolution.get("role") == "owner" else "a member"
        asked = [f"Answered by: {who} ({one(source['provenance'], 40)}) on the {one(resolution.get('via'), 20)} at {one(resolution.get('answered_at'), 40)}, "
                 f"request {one(resolution.get('short_id'), 20)} ({one(resolution.get('request_id'), 40)}) version {int(resolution.get('version') or 0)}; "
                 "signed by the session store.",
                 f"The answer: \"{one(source['quote'], 500)}\""]
    else:
        asked = [f"Asked by: {one(owner, 40)} ({one(source['provenance'], 40)}), message {source['intake_id']}",
                 f"His words: \"{one(source['quote'], 500)}\""]
    footer = [
        "---",
        FOOTER_START,
        f"Request: {request['request_id']}",
        *asked,
        f"Kind: {one(request['kind'], 40)}. May touch: {paths}. Expected size: {int(request['size'])} changed lines.",
        (f"Decided by the planner: starts by itself (rule `{one(rule, 60)}`)." if outcome == "start"
         else f"Decided by the planner: proposed (rule `{one(rule, 60)}`). Label it `{one(ready_label, 50)}` to hand it to an agent."),
    ]
    body = _plain(request["body"]).strip() + "\n\n" + "\n".join(footer)
    return body, tasks.hidden_text(ticket_title(request), body, system_text=True)


_DECISION = re.compile(r"Decided by the planner: (?:starts by itself \(rule `[a-z0-9._-]{1,60}`\)\.|proposed \(rule `[a-z0-9._-]{1,60}`\)\. "
                       r"Label it `[^`\n]{1,50}` to hand it to an agent\.)")


def same_ticket(item: dict, request: dict, owner: str, ready_label: str) -> bool:
    """Is this open issue the ticket an earlier tick filed for this request
    and then died before writing it down? Its body must be exactly what
    `ticket_body` writes for this request (only the last line, the
    planner's decision, may differ: that tick may have decided otherwise),
    and it must have been created after the lead decided the request. Who
    opened it and its labels are the caller's to check."""
    mine = ticket_body(request, "propose", "x", owner, ready_label)[0]
    text = str(item.get("body") or "").replace("\r\n", "\n")
    if "\n" not in text:
        return False
    head, last = text.rsplit("\n", 1)
    if head != mine.rsplit("\n", 1)[0] or not _DECISION.fullmatch(last):
        return False
    try:
        return markers.parse_time(item["created_at"]) > markers.parse_time(request["decided_at"])
    except (KeyError, TypeError, ValueError):
        return False


def bot_started(item: dict, events: list[dict], bot_login: str, lead_label: str, ready_label: str) -> bool:
    """Is this an issue the bot opened for the lead (`lead_label` on it)
    whose start label, as it is on now, the bot applied? Such a label
    counts only with a `start` line in the Lead ledger; a work run that
    finds none refuses (scripts/work.py `lead_scope_of`), it does not take
    the issue for one without bounds."""
    labels = {label.get("name") for label in item.get("labels") or []}
    if (item.get("user") or {}).get("login") != bot_login or lead_label not in labels:
        return False
    current = None
    for event in sorted((e for e in events if e.get("created_at")), key=lambda e: e["created_at"]):
        if (event.get("label") or {}).get("name") != ready_label:
            continue
        if event.get("event") == "unlabeled":
            current = None
        elif event.get("event") == "labeled":
            current = (event.get("actor") or {}).get("login") or ""
    return current == bot_login
