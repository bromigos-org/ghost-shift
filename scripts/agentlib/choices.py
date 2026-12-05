"""A person's choice on a card, carried out by the tick (docs/sessions.md,
"Choices"; docs/lead.md, "Choices"): try again, try again narrower, hand to
the coordinator, drop.

The session store keeps the choice, made from the one route every surface
uses (owners only, only a choice the card offers now, `drop` only when
confirmed). The tick reads the queued ones through the account broker's
relay (`choices.json`, written by `scripts/tickets_tick.py fetch`), decides
each in the planner, and carries it out in Act. Before any label or close,
Act writes one line in the `Choices <yyyy-mm>` ledger here:

    <!-- agent-choice id=cho_... kind=retry repo=app issue=12 run=<tick run> sha=<branch head or -> -->
    ```json
    {"brief": "...", "line": "Started again: a ghost picks it up within a tick."}
    ```

The line is what makes the bot's start label count for that issue (planner
`label_counts`): only a line github-actions[bot] wrote, never edited, from a
tick.yml run of this repository on its default branch that was alive when
it was written. A choice came only from the store's relay, so only an
owner's choice ever writes one. The line also records the outcome the card
shows, and for `drop` the branch's last commit, so it can be restored.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import markers

__all__ = ["TITLE", "BODY", "MONTHS", "KINDS", "RETRIES", "ISSUE_KINDS", "ITEM_KINDS", "JOB_KINDS", "EDIT_KINDS", "comment", "lines", "parse", "issue_of",
           "paused", "LINES", "detail_of"]

TITLE = "Choices"
BODY = ("The tick's ledger of the choices people made on cards (docs/sessions.md, \"Choices\"): one line per choice, written before it is "
        "carried out; written by the tick only. Do not edit.")
MONTHS = 2
KINDS = ("retry", "retry_narrow", "handoff", "drop", "accept", "decline", "run_again", "pause_job", "resume_job", "stop", "pause", "resume",
         "edit_job", "duplicate_job", "remove_job", "add_job")
RETRIES = ("retry", "retry_narrow")
ISSUE_KINDS = ("retry", "retry_narrow", "handoff", "drop", "stop", "pause", "resume")     # on a ticket's GitHub issue
ORDER_KINDS = ("stop", "pause", "resume")                      # an owner's order on a ghost's work (docs/sessions.md, "Orders")
ITEM_KINDS = ("accept", "decline")                             # on a proposal in the tracker's intake
JOB_KINDS = ("run_again", "pause_job", "resume_job")           # on a scheduled job
# A change to a scheduled job from the Schedules screen (docs/sessions.md):
# made as a pull request to this repository, merged on that choice.
EDIT_KINDS = ("edit_job", "duplicate_job", "remove_job", "add_job")
MAX_BRIEF = 300
MAX_LINE = 200
_ID = r"cho_[0-9a-hjkmnp-tv-z]{26}"
_NAME = r"[A-Za-z0-9._-]{1,100}"
_LINE = re.compile(rf"^<!-- agent-choice id=({_ID}) kind=({'|'.join(KINDS)}) repo=({_NAME}) issue=([0-9]{{1,9}}) run=([0-9]{{1,15}}) "
                   r"sha=([0-9a-f]{40}|-) -->\n```json\n(\{.*?\})\n```", re.S)

# What the card shows, as it is (docs/ticket-style.md: plain, no rule names).
LINES = {
    "retry": "Started again: a ghost picks it up within a tick.",
    "retry_narrow": "Started again, narrower: a ghost picks it up within a tick.",
    "handoff": "Handed to the coordinator, who takes it from here.",
    "drop": "Dropped: the ticket and its pull request are closed.",
    "drop_kept": "Dropped: the ticket and its pull request are closed; its branch is kept because it has newer commits.",
    "closed": "Refused: this ticket was already closed.",
    "not_stuck": "Refused: it isn't stuck any more, so there is nothing to start again.",
    "no_coordinator": "Refused: no coordinator is set up for this company.",
    "no_ticket": "Refused: this card has no ticket the system can act on.",
    "not_ours": "Refused: the system doesn't work on that repository.",
    "accept": "Accepted: {ref} is in the backlog.",
    "decline": "Declined: {ref} is cancelled with your reason.",
    "decline_plain": "Declined: {ref} is cancelled.",
    "item_gone": "Refused: {ref} isn't waiting in the intake any more.",
    "run_again": "Started: {job} runs now.",
    "run_busy": "Not started: {job} is running already.",
    "run_paused": "Not started: {job} is paused; resume it first.",
    "run_no_account": "Not started: no account is free right now; it runs on its schedule.",
    "pause_job": "Paused: {job} won't run until you resume it.",
    "resume_job": "Resumed: {job} runs on its schedule again.",
    "job_gone": "Refused: there is no such job any more.",
    # Orders: what the tick did; a working run says what it did itself.
    "stop": "Stopped: it will not start again until someone starts it (agent-ready is off the issue).",
    "pause": "Paused: no ghost starts on it until you resume it.",
    "resume": "Resumed: a ghost can pick it up again when a slot is free.",
    "edits_off": "Refused: schedule changes from the screen aren't turned on for this company.",
    "edit_invalid": "Refused: the file would not load: {why}",
    "id_taken": "Refused: a job with that id exists already.",
    "merge_failed": "Refused: the change could not be merged: {why}",
    "make_failed": "Refused: GitHub would not let the tick make the change: {why}",
    "no_app": "Refused: {why}.",
    "template_gone": "Refused: this company's engine has no such template.",
}


def tracker_words(kind: str, brief: str | None) -> str:
    """The comment a tracker item gets for a person's accept or decline from
    a card (docs/sessions.md, "Choices"): a decline carries the owner's
    reason. One wording for Act's first send and the planner's re-send."""
    if kind == "accept":
        return "Accepted by the owner from the Command Center."
    reason = " ".join((brief or "").split())[:300]
    return "Declined by the owner from the Command Center" + (f": {reason}" if reason else ".")


def issue_of(display, org: str) -> tuple[str, int] | None:
    """(repository, issue number) from the store's ref of a session's issue
    (`org/repo#12`), only in this organisation; else None."""
    found = re.fullmatch(rf"{re.escape(org)}/({_NAME})#([1-9][0-9]{{0,8}})", str(display or ""))
    return (found.group(1), int(found.group(2))) if found else None


_DETAIL_KEYS = {"job", "new_id", "name", "from", "to", "template"}
_JOB = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")


def detail_of(value) -> dict | None:
    """A job change's detail from the store (schedact.check), held to its
    shape: {job, from, to} and for a duplicate {new_id, name}. Of another
    shape: None, and the change is refused."""
    if not isinstance(value, dict) or set(value) - _DETAIL_KEYS or not isinstance(value.get("job"), str) or not _JOB.fullmatch(value["job"]):
        return None
    to, before = value.get("to") or {}, value.get("from") or {}
    if not isinstance(to, dict) or not isinstance(before, dict) or set(to) - {"when", "model", "skip_unchanged", "auto_start", "may_file", "file_to"}:
        return None
    if "auto_start" in to and not isinstance(to["auto_start"], bool):
        return None
    if "may_file" in to and (isinstance(to["may_file"], bool) or not isinstance(to["may_file"], int) or not 0 <= to["may_file"] <= 9):
        return None
    if "file_to" in to and to["file_to"] not in ("github", "tracker"):
        return None
    if "when" in to and not (isinstance(to["when"], str) and len(to["when"]) <= 60):
        return None
    if "model" in to and to["model"] not in ("local", "gateway", "frontier"):
        return None
    if "skip_unchanged" in to and not isinstance(to["skip_unchanged"], bool):
        return None
    if value.get("new_id") is not None and not (isinstance(value["new_id"], str) and _JOB.fullmatch(value["new_id"])):
        return None
    if value.get("name") is not None and not (isinstance(value["name"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}", value["name"])):
        return None
    if value.get("template") is not None and not (isinstance(value["template"], str) and _JOB.fullmatch(value["template"])):
        return None
    return {"job": value["job"], "new_id": value.get("new_id"), "name": value.get("name"), "from": dict(before), "to": dict(to),
            **({"template": value["template"]} if value.get("template") else {})}


def parse(document) -> list[dict]:
    """The queued choices from `choices.json` (the store's answer through the
    broker), each held to its shape: {choice_id, choice, brief, issue}. Of
    another shape: left out."""
    out = []
    for entry in (document or {}).get("choices") or [] if isinstance(document, dict) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("choice_id"), str) or not re.fullmatch(_ID, entry["choice_id"]):
            continue
        if entry.get("choice") not in KINDS:
            continue
        brief = entry.get("brief") if isinstance(entry.get("brief"), str) else None
        target = entry.get("target") if isinstance(entry.get("target"), str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", entry["target"]) else None
        item = entry.get("item") if isinstance(entry.get("item"), str) and re.fullmatch(r"[0-9A-Za-z-]{1,64}", entry["item"]) else None
        out.append({"choice_id": entry["choice_id"], "choice": entry["choice"], "brief": " ".join(brief.split())[:MAX_BRIEF] if brief else None,
                    "issue": entry.get("issue") if isinstance(entry.get("issue"), str) else None, "target": target, "item": item,
                    **({"detail": detail_of(entry.get("detail")), "at": markers.parse_time(entry.get("at") or "")}
                       if entry["choice"] in EDIT_KINDS else {})})
    return out[:50]


def paused(lines_: list[dict], counts) -> set:
    """The jobs an owner paused from a card and has not resumed: for each job
    its newest pause or resume line that counts (`counts(line)`, the run
    check). A job's line names the job as `repo` with issue 0."""
    latest = {}
    for line in sorted(lines_, key=lambda l: l["at"]):
        if line["kind"] in ("pause_job", "resume_job") and line["issue"] == 0 and counts(line):
            latest[line["repo"]] = line["kind"]
    return {job for job, kind in latest.items() if kind == "pause_job"}


def paused_issues(lines_: list[dict], counts) -> set:
    """The tickets an owner paused with an order and has not resumed:
    (repo, issue) by each ticket's newest pause or resume line that counts.
    The planner starts none of them."""
    latest = {}
    for line in sorted(lines_, key=lambda l: l["at"]):
        if line["kind"] in ("pause", "resume") and line["issue"] and counts(line):
            latest[(line["repo"], line["issue"])] = line["kind"]
    return {key for key, kind in latest.items() if kind == "pause"}


def comment(choice_id: str, kind: str, repo: str, issue: int, run: int, sha: str | None, brief: str | None, line: str, url: str | None = None) -> str:
    """The ledger line for one choice. `--` is escaped inside the JSON so
    nothing in it can end the comment. `url`: the pull request a change to
    a job was made in."""
    if not re.fullmatch(_ID, choice_id) or kind not in KINDS or not re.fullmatch(_NAME, repo):
        raise ValueError("bad Choices ledger line")
    data = json.dumps({"brief": (brief or "")[:MAX_BRIEF] or None, "line": line[:MAX_LINE], **({"url": url} if url else {})}, ensure_ascii=True,
                      sort_keys=True)
    data = data.replace("--", "-\\u002d").replace("`", "\\u0060")
    return f"<!-- agent-choice id={choice_id} kind={kind} repo={repo} issue={int(issue)} run={int(run)} sha={sha or '-'} -->\n```json\n{data}\n```"


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    return bool(created and updated and created != updated)


def lines(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed line `author` wrote and never edited, oldest first,
    each choice once (the first): {id, kind, repo, issue, run, sha, brief,
    line, at}. Whether its run checks out is the caller's to ask."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        found = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not found:
            continue
        try:
            data = json.loads(found.group(7))
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("line"), str):
            continue
        out.append({"id": found.group(1), "kind": found.group(2), "repo": found.group(3), "issue": int(found.group(4)), "run": int(found.group(5)),
                    "sha": None if found.group(6) == "-" else found.group(6), "brief": data.get("brief") if isinstance(data.get("brief"), str) else None,
                    "line": data["line"][:MAX_LINE], "at": at,
                    "url": data["url"] if isinstance(data.get("url"), str) and re.fullmatch(r"https://github\.com/[!-~]{1,300}", data["url"]) else None})
    out.sort(key=lambda line: line["at"])
    kept = []
    for line in out:
        if line["id"] not in seen:
            seen.add(line["id"])
            kept.append(line)
    return kept
