#!/usr/bin/env python3
"""The desk workflow's finish job (docs/desk.md): what VECTOR's desk leaves
behind, written by a trusted job that runs no model. Everything the desk
job handed on is hostile data: held to its exact shape here, or dropped.

  1. Its artifacts. The media kit's line in the `Reviews` ledger (the same
     line a work run's publishing job writes), so the tick records each
     stored file on the call's session (`artifact.recorded`); and the desk's
     own line on the call's page (agentlib/desk.py `artifacts_comment`):
     every artifact with its storage key and checksum, and the decisions,
     which the next call's prepare job reads back.
  2. Its notes, as the call's record when Meet and the tracker have none
     (docs/meetings.md): on the call's page, in a fence (agentlib/desk.py
     `notes_comment`), for `meeting-read` to take.
  3. What it heard while the call was on (desk/livecall.py): the items
     with the founders' words, on the call's page in a fence (agentlib/
     desk.py `live_comment`), for the wrap-up to reconcile against the
     call's record. Never the session store.
  4. Its tickets. `tickets.json` in the shared shape, as a ghost tickets
     request line (source `desk`) in the `Reviews` ledger: the tick files
     them for the company, and policy.yml decides which a ghost starts on by
     itself, exactly as for a ghost's tickets (docs/tickets.md).

Reads: GH_TOKEN (issues write), DESK_VIEW_URL (optional), DESK_RESULT_TAR (the desk job's archive;
missing when the desk never ran), CALL_ISSUE, CALL_DATE, GITHUB_RUN_ID,
GITHUB_RUN_ATTEMPT, DESK_STORED (desk-finish.yml: where the broker says the
always-on desk's call stored its files; only those are listed), and on the
lab's forge DESK_FINISHED (the broker's id of what the desk left: a run that
failed is started again there, so what an earlier one wrote is not written twice).
"""

from __future__ import annotations

import json
import os
import re
import sys
import tarfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, desk, deskplace, ghosttickets, ledgerwrite, markers, projects, receipt, runtime, ticketshape  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

REVIEWS_BODY = "The ledger of reviews and stored files (docs/how-it-works.md)."
MAX_FILE_BYTES = 256 * 1024


WANTED = ("media.json", "desk.json", "tickets.json", desk.NOTES_FILE, desk.LIVE_FILE)


def unpack(path: str) -> dict:
    """The three files the finish job reads, from the desk job's archive, as
    text: each a plain file at the archive's top, at most MAX_FILE_BYTES.
    Nothing is written to disk; anything else in the archive is ignored."""
    found = {}
    if not path or not os.path.isfile(path):
        return found
    try:
        with tarfile.open(path, "r:") as tar:
            for member in tar:
                name = member.name[2:] if member.name.startswith("./") else member.name
                if name in WANTED and member.isfile() and 0 < member.size <= MAX_FILE_BYTES and name not in found:
                    handle = tar.extractfile(member)
                    if handle is not None:
                        found[name] = handle.read(MAX_FILE_BYTES).decode("utf-8")
    except (tarfile.TarError, OSError, UnicodeDecodeError):
        return {}
    return found


def desk_summary(raw: str) -> dict:
    """desk.json held to its shape: decisions (plain lines) and each stored
    artifact's title by name."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    decisions = [" ".join(d.split())[:400] for d in data.get("decisions") or [] if isinstance(d, str) and d.strip()][:50]
    titles = {}
    for item in data.get("artifacts") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("title"), str):
            titles[item["name"]] = re.sub(r"[\x00-\x1f\x7f<>`|]", " ", item["title"])[:120]
    kinds = {i["name"]: i.get("kind") for i in data.get("artifacts") or [] if isinstance(i, dict) and isinstance(i.get("name"), str)}
    return {"decisions": decisions, "titles": titles, "kinds": kinds}


def page_writer(gh, cfg, issue: int):
    """What writes a comment on the call's page. On the lab's forge one that is there already, from a run that failed
    after it, is not written again: the same but for its first line, which names the run."""
    said = set()
    text = lambda body: str(body or "").replace("\r\n", "\n").partition("\n")[2].strip()
    if brokerclient.on_forge():
        said = {text(c.get("body")) for c in gh.comments(cfg.org, cfg.control_repo, issue) if isinstance(c, dict)}

    def write(body: str) -> None:
        if text(body) not in said:
            gh.comment(cfg.org, cfg.control_repo, issue, body)
    return write


def tied(gh, cfg, issue: int, date: str, tickets: list, registry) -> tuple[list, str]:
    """The desk's tickets tied to the call (ticket 117; agentlib/desk.py
    `call_tie`, `tie_tickets`): the call's `meeting:<date>` label and a link
    to its page, for the tickets of a repository projects.yml (`registry`)
    lists as private; one it does not list counts as public. The page is
    found as the prepare job finds it (the desk's label, `find_call_issue`)
    and must be CALL_ISSUE. Returns (the tickets, a note when they went
    untied because the page could not be read or is not the desk's: never
    tied on a guess)."""
    try:
        page = desk.find_call_issue(runtime.labelled_issues(gh, cfg.org, cfg.control_repo, desk.LABEL, "all"), date)
    except GitHubError as error:
        return tickets, f"not tied to the call: its page could not be read ({error})"[:300]
    tie = desk.call_tie(page) if page is not None and int(page.get("number") or 0) == int(issue) else None
    if tie is None:
        return tickets, f"not tied to the call: #{issue} is not the desk's page for the call of {date}"
    listed = {ticket["repo"]: registry.get(ticket["repo"]) if registry is not None else None for ticket in tickets}
    private = {repo for repo, project in listed.items() if project is not None and not project.public}
    return desk.tie_tickets(tickets, tie, private), ""


def ledger_line(gh, cfg, what: str, line: str) -> None:
    """A line of the Reviews ledger; on the lab's forge once for what the desk left, whichever of its runs writes it."""
    finished = runtime.env("DESK_FINISHED") if brokerclient.on_forge() else ""
    try:
        ledgerwrite.append(gh, cfg, "Reviews", line, REVIEWS_BODY, once=f"{finished} {what}" if finished else "")
    except ledgerwrite.NotWritten as error:
        if not finished or "did not take it: differs" not in str(error.message):
            raise                   # else an earlier run's line is there: the same but for the run it names


def main() -> int:
    cfg = config.load()
    runtime.require_control_repo(cfg)
    gh = deskplace.client(cfg)
    issue = runtime.need_int(runtime.env("CALL_ISSUE"), "CALL_ISSUE")
    date = runtime.env("CALL_DATE")
    try:
        desk.check_date(date)
    except ValueError:
        runtime.fail("CALL_DATE is not a call date")
    run, attempt = runtime.run_id(), int(runtime.env("GITHUB_RUN_ATTEMPT", "1") or 1)
    result = unpack(runtime.env("DESK_RESULT_TAR"))
    stored = runtime.env("DESK_STORED")
    if stored and not desk.STORED_RE.fullmatch(stored):
        runtime.fail("DESK_STORED is not a place of the always-on desk's")
    bucket, items = receipt.parse_media(result.get("media.json", ""), stored.split("-")[0] or str(run))
    if stored:
        items = [item for item in items if item["key"].split("/")[1] == stored]
    summary = desk_summary(result.get("desk.json", ""))
    lines, write = [], page_writer(gh, cfg, issue)
    if items:
        ledger_line(gh, cfg, "media", markers.media_comment(cfg.control_repo, issue, run, attempt, bucket, items, stored))
        lines.append(f"{len(items)} artifact(s) recorded on the call's session")
    # The live view's address (the repository variable AGENT_DESK_VIEW): each
    # artifact on the call's page links to <view>/made/<key>, which opens it
    # for a signed-in member of the company on any of their devices.
    view_url = runtime.env("DESK_VIEW_URL").rstrip("/")
    if view_url and not desk.VIEW_URL_RE.fullmatch(view_url):
        view_url = ""
    rows = [{**item, "title": summary["titles"].get(item["name"]) or item.get("caption") or item["name"],
             "kind": summary["kinds"].get(item["name"]) if summary["kinds"].get(item["name"]) else item.get("kind", "file"),
             **({"url": f"{view_url}/made/{item['key']}"} if view_url else {})} for item in items]
    write(desk.artifacts_comment(date, run, attempt, bucket or "none", rows, summary["decisions"], stored))
    notes = result.get(desk.NOTES_FILE, "")
    if notes.strip():
        ended = runtime.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        write(desk.notes_comment(date, run, attempt, ended, notes))
        lines.append(f"the call's notes ({len(notes)} characters) on its page, its record when Meet has none")
    try:
        heard = desk.live_items(json.loads(result.get(desk.LIVE_FILE) or "{}"))
    except ValueError:
        heard = []
    if heard:
        write(desk.live_comment(date, run, attempt, heard))
        lines.append(f"{len(heard)} item(s) heard live on its page, for the wrap-up to check against the record")
    tickets, problems = ghosttickets.parse_file(result.get(ghosttickets.FILE, ""), ticketshape.goal_ids())
    if tickets:
        tickets, note = tied(gh, cfg, issue, date, tickets, projects.load())
        if note:
            lines.append(note)
        ledger_line(gh, cfg, "tickets", ghosttickets.request_comment(cfg.control_repo, issue, 0, run, "desk", tickets))
        lines.append(f"{len(tickets)} ticket(s) handed to the tick to file")
    runtime.summary(f"VECTOR's desk, call of {date} (#{issue}): " + ("; ".join(lines) if lines else "nothing stored, nothing to file")
                    + f"; {len(summary['decisions'])} decision(s) on the call's page."
                    + ("\n\nTickets left out: " + "; ".join(problems[:6]) if problems else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
