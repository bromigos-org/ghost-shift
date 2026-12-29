"""Where a scheduled job's output goes (docs/schedules.md, "Where a job's
output goes"; the owner, 2026-12-09: "the scheduled jobs produce GitHub
issues, not tickets in the company's tracker, and nobody works them").

For a business whose business.yml names a tracker (Plane or Linear):

  * **A finding is a tracker ticket.** Whatever a job asks to file (a
    model's ticket block, a doctor's finding) goes into the run's request
    block (trackeritems.py `block`), and the tick creates it in the tracker
    as a decision-ready ticket (`text`), keyed by a stable `finding/` key
    (`identity`) so a repeat, by the same job or another, is never a second
    ticket while one is open (`similar`, `fingerprint`). It is routed
    (`route`): to the lead when it has no repository, is the control
    repository's or asks for a decision, else to the ghost backlog with the
    repository's label. Never to a builder or a coordinator.
    Never a GitHub issue.
  * **A report is one rolling page.** A job that is not a task keeps one
    page of the company's (`rolling_page`, `page_body`), updated in place by
    each run; its run record is filed closed, so nothing piles up.
  * **GitHub is the tracker only by configuration:** with no tracker in
    business.yml, everything is as before.

Privacy (a tenant's rule, 2026-12-09, for every company): call content stays
in the tracker (a wrap-up, or a job a call starts, keeps no rolling page),
and a page names outside people by company or role only (`private_text`).

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

from . import ticketstyle, trackeritems, workorder

__all__ = ["tracker", "to_tracker", "rolling_page", "fingerprint", "words", "ci_title", "similar", "identity", "identity_re", "fp_of", "route",
           "text", "entry", "private_text", "page", "page_body", "update_block", "updates", "UPDATE_RE", "UPDATE_KEY_RE", "IDENTITY_RE",
           "RECORD_CLOSED_NOTE"]

# A finding's key: its fingerprint, then the day it was first filed (a
# finding that comes back after its ticket closed is a new ticket, a new day).
IDENTITY_RE = re.compile(r"finding/[0-9a-f]{16}/20[0-9]{6}")
SIMILAR = 0.75                     # content words in common, of the larger set: the same finding by other words
MIN_WORDS = 2
RECORD_CLOSED_NOTE = ("This run's record is filed closed: the company's tracker holds its tickets and its rolling page holds its report "
                      "(docs/schedules.md, \"Where a job's output goes\").")

# Words that say nothing of what a finding is about: articles, joins, and the
# verbs a title opens with ("fix", "refresh", "align"), so "Refresh the
# disposable-email list" and "Disposable email list: refresh weekly" are one.
_STOP = frozenset("""
a an the and or but of to in on at for from by with without into onto over under about after before again against across between
is are was were be been being has have had do does did not no nor so than then too very can will just should would could may might
it its this that these those there here we our you your they their he she his her them us i me my
fix fixes fixed add adds added update updates updated make makes made align aligns aligned refresh refreshes refreshed promote
promotes promoted remove removes removed check checks checked ensure ensures keep keeps kept stop stops start starts set sets get gets
use uses used move moves moved handle handles investigate look looks into differ differs different same new now still also every
each all any some one two weekly daily please need needs needed should must
""".split())
_DATE = re.compile(r"\b20[0-9]{2}-[0-9]{2}-[0-9]{2}(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2})?Z?)?\b")
_COUNTS = re.compile(r"\(\s*(?:in )?[0-9]+ (?:wordings?|tickets?|times?|runs?)\s*\)|\bon [0-9]+ tickets?\b|\b[0-9]+ (?:times|runs) in a row\b")
_REF = re.compile(r"\b[A-Za-z0-9._-]+#[0-9]+\b|\b[A-Z][A-Z0-9]{1,11}-[0-9]+\b")
_WORD = re.compile(r"[a-z0-9]+")


def tracker(cfg) -> tuple[str, str] | None:
    """(kind, project) of the business's tracker, or None: GitHub is the tracker."""
    return trackeritems.target(cfg) if cfg is not None else None


def to_tracker(cfg, schedule) -> bool:
    """Does this job's output go to the tracker? Yes for every job of a
    business with a tracker; `file_to: tracker` alone without one changes
    nothing (the tick says it has no tracker)."""
    return tracker(cfg) is not None


def rolling_page(cfg, schedule) -> bool:
    """Does this job keep a rolling page (one page, each run its next
    version)? A members' report job of a business with a tracker that has
    no page of its own. Never a wrap-up, a security job, a doctor (its own
    issue is its page), a job a call starts (call content stays in the
    tracker), an owners-only job, or one kept only so long."""
    if tracker(cfg) is None or getattr(schedule, "page", False):
        return False
    if getattr(schedule, "kind", "digest") not in ("digest", "retro", "corrections", "experiments", "highlights"):
        return False
    if getattr(schedule, "audience", "members") != "members" or getattr(schedule, "keep_days", 0):
        return False
    if {"call", "call_ended"} & set(getattr(schedule, "on", None) or {}) or "meeting-read" in (getattr(schedule, "tools", ()) or ()):
        return False
    return True


def _stem(word: str) -> str:
    for end in ("ing", "es", "ed", "s"):
        if len(word) > len(end) + 3 and word.endswith(end):
            return word[: -len(end)]
    return word


def words(title: str) -> frozenset:
    """A title's content words: its date, counts and references taken out,
    lowercased, the joining words and opening verbs dropped, light stems."""
    text = _REF.sub(" ", _COUNTS.sub(" ", _DATE.sub(" ", str(title or ""))))
    return frozenset(_stem(w) for w in _WORD.findall(text.casefold().replace("_", " ")) if w not in _STOP and not w.isdigit())


def fingerprint(title: str) -> str:
    """16 hex characters for a title's content words: the same finding said
    in the same words by any job, on any day, has the same one. A CI doctor's
    also counts its workflow, branch and repository as they are written: a
    name can be all joining words (a repository `one`), and `words` drops those."""
    named = _CI_TITLE.match(str(title or ""))
    exact = [named[k].lower() for k in ("workflow", "branch", "repo")] if named and named["repo"] else []
    return hashlib.sha256(" ".join([*sorted(words(title)), *exact]).encode()).hexdigest()[:16]


# A CI doctor's title (schedules/ci-doctor.md), in the tracker with its repository.
_CI_TITLE = re.compile(r"\ACI: (?P<workflow>.{1,200}?) fails on (?P<branch>[^\s:]{1,200})(?: in (?P<repo>[A-Za-z0-9._-]{1,100}))?:")


def ci_title(title: str, repo: str) -> str:
    """A CI doctor's title as the tracker has it, with the repository named:
    one tracker holds every repository's, and two of them have a workflow and
    a branch of the same names."""
    found = _CI_TITLE.match(str(title or ""))
    return title if not repo or not found or found["repo"] else f"{title[:found.end() - 1]} in {repo}{title[found.end() - 1:]}"


def finding_fp(job: str, key: str) -> str:
    """The same, for a finding whose job gives it a key of its own (a doctor's): one per job and key, whatever its words."""
    return hashlib.sha256(f"{job}|{key}".encode()).hexdigest()[:16]


def similar(a: str, b: str) -> bool:
    """Are two titles the same finding? The same content words, or at least
    SIMILAR of the larger set in common (each with at least MIN_WORDS). Two
    of a CI doctor's never are when they name another workflow, branch or
    repository, however alike the rest is."""
    one, other = _CI_TITLE.match(str(a or "")), _CI_TITLE.match(str(b or ""))
    if one and other and (one["workflow"], one["branch"]) != (other["workflow"], other["branch"]):
        return False
    if one and other and (one["repo"] or "").lower() != (other["repo"] or "").lower():
        return False                # one that names no repository (filed before titles did) may be any's
    left, right = words(a), words(b)
    if len(left) < MIN_WORDS or len(right) < MIN_WORDS:
        return left == right and bool(left)
    return len(left & right) / max(len(left), len(right)) >= SIMILAR


def identity(fp: str, day: datetime | str) -> str:
    """The tracker key of a finding first filed on `day`."""
    stamp = day.strftime("%Y%m%d") if isinstance(day, datetime) else re.sub(r"[^0-9]", "", str(day))[:8]
    key = f"finding/{fp}/{stamp}"
    if not IDENTITY_RE.fullmatch(key) or not trackeritems.KEY_RE.fullmatch(key):
        raise ValueError(f"not a finding key: {key}")
    return key


def identity_re() -> re.Pattern:
    return IDENTITY_RE


# A ticket that ended while its job still finds the trouble comes back after this: an alert's two hours later (a merged fix
# needs its time to go live), any other a day later; then a day more for each time it came back, at most a week.
AGAIN_FIRST = {"block": timedelta(hours=2)}
AGAIN_DAYS_MOST = 7


def again_wait(severity: str, times: int) -> timedelta:
    return timedelta(days=min(times, AGAIN_DAYS_MOST)) if times > 0 else AGAIN_FIRST.get(severity, timedelta(days=1))


def again_note(name: str, since: str = "") -> str:
    """What a ticket that comes back says of the one before."""
    return (f"\n\n## Filed again\n\nIts ticket {name} was closed while the problem is still there." + (f" The doctor has found it since {since} and still does." if since else "")
            + " Read that ticket and what was done on it first: the cause may be written down there. Closed again with the problem still there, it comes back again.")


def fp_of(key: str) -> str:
    """The fingerprint of a finding key, or ''."""
    return key.split("/")[1] if IDENTITY_RE.fullmatch(str(key or "")) else ""


def route(repo: str, body: str, control_repo: str, lane: str = "", start: bool = False) -> tuple[str, list[str]]:
    """(where, labels) for a finding, by code: `lead` (no repository, the
    control repository, or triage put it on the lead's or the owner's lane:
    for:lead), else `ghost` (the
    ghost backlog: queued, on the to-do board, with the repository's label;
    its GitHub copy is filed in that repository and a ghost starts it).
    `start`: it starts by itself, from the control repository too (the few
    checks of doctor.STARTS_IN_CONTROL).

    `coordinator`, which most of the doctor's checks still say, is no lane of
    its own: nothing waits on a session (2026-12-21: 17 findings sat there).
    The work it names is the ghosts' or the lead's like any finding's, and a
    file that is not open to ghosts is grooming's to name (groom.file_wait).

    Nothing a job finds goes to the owner (the owner, 2026-12-09): never
    `needs-owner`, never a founder's question. The lead ends each finding one
    of three ways: work a ghost starts, closed as already done with the
    evidence, or closed as not needed with the reason; VECTOR when the lead
    is stuck."""
    repo = str(repo or "")
    repo_label = [f"repo:{repo}"] if re.fullmatch(r"[A-Za-z0-9._-]{1,45}", repo) else []
    if not repo_label or ((repo == control_repo or lane in ("lead", "owner")) and not start):
        # No finding sits in the control repository as a loose GitHub issue
        # (the owner, 2026-12-09). That it gets no copy at all is how we read
        # that: its findings are the lead's to promote, narrow or close. One
        # that starts by itself has its item, its linked copy and its ghost at
        # once, so it is neither loose nor waiting.
        return "lead", ["for:lead"] + repo_label
    return "ghost", ["queued", "board:todo"] + repo_label


_WHERE_WORDS = {"lead": "the lead, who ends it one of three ways: work a ghost starts, closed as already done with the evidence, or closed as "
                        "not needed with the reason",
                "ghost": "the ghost backlog: its GitHub copy is filed in the repository and a ghost starts it"}


_FENCED = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)", re.M | re.S)
_DONE_WHEN = re.compile(r"^#{1,4}\s*Done when\s*$", re.I | re.M)


def done_when(body: str, job: str) -> str:
    """The finding's Done when: its own section when the job wrote one,
    else the job's next run no longer finding it, merged and live. One in a
    code block is what the job quotes (a log, a page), never its own."""
    body = _FENCED.sub("", body or "")
    found = _DONE_WHEN.search(body)
    if found:
        rest = body[found.end():].strip()
        nxt = re.search(r"^#{1,4}\s", rest, re.M)
        own = (rest[: nxt.start()] if nxt else rest).strip()
        if own:
            return own[:800]
    return f"The change is merged and live, and the next run of \"{job}\" no longer finds this."


def text(title: str, body: str, job: str, where: str, key: str, run_url: str = "", size: str = "", repo: str = "") -> str:
    """The ticket's text, decision-ready (docs/ticket-style.md): what it is,
    why it matters, what accepting and declining lead to, its size, who
    raised it, its repository and its Done when; then the details for
    whoever does the work, and the key last."""
    details = str(body or "").strip()
    first = ticketstyle.first_words(details) or title
    size = size or ("Small: one finding of one job, about an hour of a ghost's work." if len(details) < 1500
                    else "Medium: the details below are long; the ghost sizes it before starting, and splits it if it is larger.")
    parts = [
        f"## What this is\n\n{first[:400]}",
        f"## Why it matters\n\nThe scheduled job \"{job}\" found it" + (f" ([run]({run_url}))" if run_url else "") + "; it holds until someone does it.",
        f"## If you accept\n\nIt goes to {_WHERE_WORDS.get(where, where)}.",
        "## If you decline\n\nClose it as already done, with the evidence (a pull request, a commit, or the check now passing), or as not "
        "needed, with the reason. The job files it again only if it finds it again after it is closed.",
        f"## Size and risk\n\n{size}",
        f"## Who raised it\n\nThe scheduled job \"{job}\".",
        f"## Repository\n\n{repo or 'Not named: the lead names it, or ends this item.'}",
        f"## Done when\n\n{done_when(details, job)}",
        f"## Details for whoever does the work\n\n{details}",
        f"For the system: key {key}",
    ]
    head = "\n\n".join(parts[:-2])
    room = trackeritems.MAX_TEXT_CHARS - len(head) - len(parts[-1]) - 8
    tail = parts[-2] if len(parts[-2]) <= room else parts[-2][: max(0, room - 1)] + "…"
    return (head + "\n\n" + tail + "\n\n" + parts[-1])[: trackeritems.MAX_TEXT_CHARS]


# The tracker label of a finding whose work reads the lab (a doctor's lab check):
# its GitHub copy gets the business's `lab` label, which routes its run to the
# shell set that reads the lab (agentlib/labread.py).
LAB_LABEL = "lab"


def entry(title: str, body: str, repo: str, job: str, control_repo: str, day: datetime, run_url: str = "", lane: str = "",
          start: bool = False, fp: str = "", lab: bool = False, suggested: str = "") -> dict:
    """One request-block entry (trackeritems.py `requests`) for a finding:
    {title, text, labels, assignee, identity}. `fp`: a doctor's own
    fingerprint (its finding's key), else the title's. `lab`: its work
    reads the lab (LAB_LABEL). `suggested`: the priority its check's level
    suggests (agentlib/workorder.py `FROM_DOCTOR`)."""
    where, labels = route(repo, body, control_repo, lane, start)
    if lab:
        labels = labels + [LAB_LABEL]
    labels = labels + workorder.suggested_label(suggested)
    key = identity(fp or fingerprint(title), day)
    return {"title": " ".join(str(title).split())[: trackeritems.MAX_TITLE_CHARS], "text": text(title, body, job, where, key, run_url, repo=repo),
            "labels": labels, "assignee": "", "identity": key}


# ----------------------------------------------------------- the run's updates

# A doctor's word on its own open ticket, for the tick to send by the ticket's
# key (broker.py: `item: key:<creation key>`): the facts changed (a comment),
# or its check passed again (a comment and done).
#
#     <!-- agent-tracker-update schedule=<id> run=<schedule run>
#     [{"key": "finding/<fp>/<day>", "text": "...", "close": true}]
#     agent-tracker-update -->
UPDATE_RE = re.compile(r"<!-- agent-tracker-update schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]{0,60000}\])\nagent-tracker-update -->")
MAX_UPDATES = 20
# Whose word a ticket takes: a finding's, any job's; a security finding's, the security jobs' alone (planner `finding_updates`).
UPDATE_KEY_RE = re.compile(IDENTITY_RE.pattern + r"|security/[0-9a-f]{16}")


def update_block(schedule_id: str, run: int, wanted: list[dict]) -> str:
    """The orders for the tick, MAX_UPDATES to a block and as many blocks as it takes. Until 2026-12-24 the 21st and
    later were cut away while the doctor's state counted them as told: 53 of its 499 closings of six days were never
    done, and ghosts were sent to cancel twelve runs of GitHub's that had long ended."""
    out = []
    for at in range(0, max(len(wanted), 1), MAX_UPDATES):
        payload = json.dumps([{"key": w["key"], "text": str(w["text"])[:2000], "close": bool(w.get("close"))} for w in wanted[at:at + MAX_UPDATES]],
                             separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")
        out.append(f"<!-- agent-tracker-update schedule={schedule_id} run={int(run)}\n{payload}\nagent-tracker-update -->")
    return "\n".join(out)


def updates(body: str) -> list[tuple[str, int, list[dict]]]:
    """Every update block in a run record: [(schedule id, run, [{key, text, close}])]."""
    out = []
    for match in UPDATE_RE.finditer((body or "").replace("\r\n", "\n")):
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        if not isinstance(data, list):
            continue
        wanted = [{"key": e["key"], "text": e["text"], "close": e.get("close") is True} for e in data[:MAX_UPDATES]
                  if isinstance(e, dict) and UPDATE_KEY_RE.fullmatch(str(e.get("key") or "")) and isinstance(e.get("text"), str) and e["text"].strip()]
        out.append((match.group(1), int(match.group(2)), wanted))
    return out


# ------------------------------------------------------------ the rolling page

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)\b")
_NAMED_EMAIL = re.compile(r"\b(?:[A-Z][a-z'’-]+ ){1,3}<\s*[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9.-]{1,200})\s*>")
_PHONE = re.compile(r"(?<![\w.])\+?[0-9][0-9 ().-]{7,}[0-9](?![\w.])")
_HANDLE = re.compile(r"(?<![\w@/])@([A-Za-z0-9][A-Za-z0-9-]{0,38})\b")
_SAID = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Mx)\.? [A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+)?")


def _company(domain: str) -> str:
    parts = domain.lower().split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "ltd") and len(parts[-1]) == 2:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else domain.lower()


def private_text(text: str, insiders=()) -> str:
    """A page's words with outside people named by company or role only:
    an address becomes "someone at <company>", "Name <address>" the same,
    an @handle not of the company's own people "a
    person", a titled name ("Dr Smith") "a person", and a phone number goes.
    `insiders`: the company's own people (business.yml `people` logins and
    their tracker names), who may be named."""
    keep = {str(name).casefold() for name in insiders if name}
    out = _NAMED_EMAIL.sub(lambda m: f"someone at {_company(m.group(1))}", text or "")
    out = _EMAIL.sub(lambda m: f"someone at {_company(m.group(1))}", out)
    out = _HANDLE.sub(lambda m: m.group(0) if m.group(1).casefold() in keep else "a person", out)
    out = _SAID.sub("a person", out)
    out = _PHONE.sub(lambda m: m.group(0) if len(re.sub(r"[^0-9]", "", m.group(0))) < 9 or _DATE.search(m.group(0)) else "[a phone number]", out)
    return out


WORK_ID = "work"


def page(schedule) -> dict:
    """The rolling page of a job with no page file: its name, what it is,
    the one note each run writes, and the chain from its findings to work
    (pagefile.py `check` holds it)."""
    from . import pagefile
    return pagefile.check({"schema": 1, "title": str(getattr(schedule, "name", "") or schedule.id)[:120],
                           "about": "This job's report: each run replaces it, so there is one page and no pile",
                           "topics": ["schedules", "report"],
                           "widgets": [{"id": pagefile.NOTE_ID, "kind": "note", "title": "The latest run",
                                        "hint": "What the job's newest run found; its tickets are in the tracker"},
                                       {"id": WORK_ID, "kind": "note", "title": "Work from this report",
                                        "hint": "Each finding of two weeks: its ticket, its GitHub issue and where it stands",
                                        "options": {"text": "Filled by each run."}}]}, schedule.id)


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rsplit(" ", 1)[0] + "…"


def page_body(schedule, digest: str, run_key: str, insiders=(), chain: str = "") -> dict:
    """The broker's page route body for this run's version of the job's
    rolling page: the digest, its ticket block taken out, and the chain
    from findings to work (`chain_note`); ids taken out and outside people
    named by company or role only, cut to fit."""
    from . import pagefile
    note = pagefile.scrub(private_text(digest, insiders)) or "This run found nothing to report."
    body = pagefile.save_body(page(schedule), schedule.id, _cut(note, pagefile.MAX_NOTE), run_key[:64], f"{schedule.name}: this run's version")
    work = _cut(pagefile.scrub(private_text(chain, insiders)) or "No finding of the last two weeks became a ticket yet.", pagefile.MAX_NOTE)
    body["widgets"] = [dict(w, options={"text": work}) if w["id"] == WORK_ID else w for w in body["widgets"]]
    return body


# ------------------------------------------------------- the Findings ledger

# Which tracker item each finding became (the owner, 2026-12-09: "both,
# linked"): the tick's status step writes one line per finding key the
# tracker answered with its item and reference (tickets_tick.py
# `tracker-results.json`), so the next tick can file the finding's GitHub
# copy in its repository through the trackers' own copy path (act.py
# `file_ticket`: the issue, the source's ledger line, the start label, and
# the item told with the issue's link), after which the copy's state follows
# both ways (planner `handle_tickets`, the close-the-copy and shipping sync).
#
#     <!-- agent-finding key=finding/<fp>/<day> kind=plane item=<uuid> ref=ACME-12 run=<tick run> -->
FINDINGS_TITLE = "Findings"
FINDINGS_BODY = ("Which tracker item each scheduled job's finding became (docs/schedules.md, \"Where a job's output goes\"). One line per "
                 "finding, written by the tick's status step. Written by the tick only. Do not edit.")
FINDINGS_MONTHS = 2
_FINDING_LINE = re.compile(r"\A<!-- agent-finding key=(finding/[0-9a-f]{16}/20[0-9]{6}) kind=(plane|linear) "
                           r"item=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}) ref=([A-Z0-9]{1,12}-[1-9][0-9]{0,8}) run=([0-9]{1,15}) -->")


def finding_line(key: str, kind: str, item: str, ref: str, run: int) -> str:
    line = f"<!-- agent-finding key={key} kind={kind} item={item} ref={ref} run={int(run)} -->"
    if not _FINDING_LINE.match(line):
        raise ValueError("bad Findings ledger line")
    return line + f"\n{key}: {ref} in {kind}"


def finding_lines(comments: list[dict], author: str) -> dict:
    """{key: {kind, item, ref, run, at}} from the Findings ledger's lines by
    `author`, never edited, the first of each key."""
    out: dict = {}
    for entry in sorted(comments, key=lambda c: str(c.get("created_at") or "")):
        if (entry.get("user") or {}).get("login") != author or trackeritems._edited(entry):
            continue
        match = _FINDING_LINE.match(str(entry.get("body") or ""))
        if not match or match.group(1) in out:
            continue
        try:
            at = datetime.fromisoformat(str(entry["created_at"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        out[match.group(1)] = {"kind": match.group(2), "item": match.group(3), "ref": match.group(4), "run": int(match.group(5)), "at": at}
    return out


def new_finding_lines(results: list, known, run: int) -> list[str]:
    """The Findings lines to write from the tracker step's results: each
    finding key the tracker answered `created` or `present` with its item
    and reference, not known yet, once."""
    out, seen = [], set(known or ())
    for result in results or []:
        if not isinstance(result, dict) or result.get("result") not in ("created", "present"):
            continue
        key = str(result.get("key") or "")
        if not IDENTITY_RE.fullmatch(key) or key in seen:
            continue
        try:
            out.append(finding_line(key, str(result.get("kind") or ""), str(result.get("id") or ""), str(result.get("ref") or ""), run))
        except ValueError:
            continue
        seen.add(key)
    return out


# -------------------------------------------- report -> tickets -> work -> live

CHAIN_FILE = "_chain.json"
CHAIN_DAYS = 14
CHAIN_MOST = 15


def chain_rows(job_id: str, tracker_lines: list, refs: dict, copies: dict, issues: dict, now: datetime) -> list[dict]:
    """The job's findings of the last CHAIN_DAYS and where each stands:
    [{title, ref, repo, issue, stage}], newest first. `tracker_lines`: the
    Tracker ledger's lines (trackeritems.py `lines`); `refs`: the Findings
    ledger (`finding_lines`); `copies`: {item id: (repo, issue)} from the
    sources' ledgers; `issues`: {(repo, issue): the issue as GitHub lists it}.
    `stage` in words: in the tracker, a ghost works on it, in review, done,
    closed as not needed."""
    out = []
    for line in sorted(tracker_lines, key=lambda l: l["at"], reverse=True):
        if line.get("source") != f"schedule:{job_id}" or not IDENTITY_RE.fullmatch(line["key"]) or (now - line["at"]).days > CHAIN_DAYS:
            continue
        ref = refs.get(line["key"]) or {}
        repo, number = copies.get(ref.get("item"), ("", 0))
        issue = issues.get((repo, number)) or {}
        labels = {(l.get("name") if isinstance(l, dict) else str(l)) for l in issue.get("labels") or []}
        if not ref:
            stage = "asked of the tracker"
        elif not number:
            stage = "in the tracker, the lead's to end" if "queued" not in line["item"]["labels"] else "in the tracker, its GitHub copy next"
        elif issue.get("state") == "closed":
            stage = "closed as not needed" if issue.get("state_reason") == "not_planned" else "done"
        elif labels & {"agent-review", "has-pr"}:
            stage = "in review"
        elif labels & {"agent-working", "agent-ready"}:
            stage = "a ghost works on it"
        else:
            stage = "on GitHub, not started"
        out.append({"title": line["item"]["title"], "ref": ref.get("ref", ""), "repo": repo, "issue": number, "stage": stage})
        if len(out) >= CHAIN_MOST:
            break
    return out


def chain_note(rows: list[dict], insiders=()) -> str:
    """The rolling page's "Work from this report" part, in words."""
    if not rows:
        return "No finding of the last two weeks became a ticket yet."
    lines = []
    for row in rows:
        where = " → ".join(part for part in (row["ref"], f"{row['repo']} issue {row['issue']}" if row["issue"] else "") if part)
        lines.append(f"- {private_text(row['title'], insiders)[:120]}" + (f" ({where})" if where else "") + f": {row['stage']}")
    started = sum(1 for row in rows if row["stage"] in ("a ghost works on it", "in review", "done"))
    return f"{len(rows)} finding(s) in two weeks; {started} became work.\n\n" + "\n".join(lines)
