"""The weekly retro's numbers (docs/schedules.md, "The retro").

A `kind: retro` job looks back over the engine's own record: the Runs and
Reviews ledgers in the control repository, and the agents' pull requests in
the snapshot of the repositories. The numbers are computed here, by code, in
the prepare job (`_retro.json` beside the snapshot); the file job puts them
at the top of the digest as they are. The model reads them and writes only
the summary under them, and proposes at most three engine tickets from the
worst pattern, each citing the numbers. Standard library only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import refusals

__all__ = ["compute", "render", "ticket_quality", "job_findings", "UNKNOWN_JOB", "FILE", "DAYS", "QUALITY_DAYS", "STARTED_WITHIN_DAYS"]

FILE = "_retro.json"
DAYS = 14
RETRIED_AT = 3                 # starts and hand-overs on one ticket that count as "retried"
STALE_REVIEW_DAYS = 3          # an agent pull request open this long waits too long
MAX_LISTED = 10
# The label on an agent pull request that changes a gated engine path
# (agentlib/controlpaths.py GATED_LABEL, a person merges it; TWO_LABEL, two
# approvals do): counted apart, both together.
GATED_LABEL = "agent-gated-path"
GATED_LABELS = {GATED_LABEL, "agent-two-approvals"}
QUALITY_DAYS = 7               # the weekly check of new tickets against the standard (docs/ticket-style.md)
# Review rounds per merged change, before and after the round rules: every finding in the
# first review, later reviews check only those, and two rounds with findings left go to the lead.
ROUND_RULES_FROM = datetime(2026, 12, 3, tzinfo=timezone.utc)
# A scheduled job's finding counts as taken up when a ghost started it within this many days of the proposal.
STARTED_WITHIN_DAYS = 7
UNKNOWN_JOB = "(job not known)"
# The gate holds only on what it cites: before and after.
CITATION_RULE_FROM = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _reason(text: str) -> str:
    """A rejection reason's family: its first words, lowercased, without
    paths, numbers or quotes, so the same complaint counts once."""
    text = re.sub(r"`[^`]*`|\"[^\"]*\"|'[^']*'", "", str(text).lower())
    text = re.sub(r"[0-9]+|[a-z0-9_./-]*/[a-z0-9_./-]*", "", text)
    words = re.findall(r"[a-z]+", text)
    return " ".join(words[:4]) or "(no reason given)"


def _hours(start, end) -> float | None:
    a, b = _time(start), _time(end)
    return round((b - a).total_seconds() / 3600, 1) if a and b and b >= a else None


def _median(values: list) -> float | None:
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else round((values[middle - 1] + values[middle]) / 2, 1)


def _problem(text: str) -> str:
    """A style problem's family (ticketstyle.check's words, without what is
    particular to the ticket: a grade, a count), so the same one counts once."""
    return re.sub(r"[0-9]+(?:\.[0-9]+)?", "N", str(text))[:120]


def ticket_quality(ghost_lines: list, request_entries: list, triage_lines: list, now: datetime, days: int = QUALITY_DAYS) -> dict:
    """The weekly check of new tickets against the ticket standard
    (docs/ticket-style.md, "What the engine checks"), and who decided them
    (docs/lead.md, "Triage"). New tickets: the ghosts' and the scheduled
    jobs' (the Ghost tickets ledger, with each one's fields from its request
    line in the Reviews ledger) decided in the last `days` days. A ticket
    filed, or refused for its style, is checked again here by the same code
    (`ticketstyle.check`): passed as filed (it passes and was not
    rewritten), rewritten (the rewrite pass wrote its person-facing part),
    refused (rule `style`, with the problems that refused it). The lead's
    decisions come from the Triage ledger; what reached the owner from both."""
    from . import ghosttickets, ticketstyle, triage
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    items = {ghosttickets.key(e["run"], e["source"], n): item for e in request_entries for n, item in enumerate(e.get("items") or [], 1) if item}
    new = [line for line in ghost_lines if isinstance(line.get("at"), datetime) and line["at"] >= since]
    checked = [line for line in new if line["key"] in items and (line["outcome"] in ("start", "propose") or line["rule"] == "style")]
    passed = [line for line in checked if line["outcome"] != "never" and not items[line["key"]].get("rewritten")
              and not ticketstyle.check(items[line["key"]])]
    rewritten = [line for line in checked if items[line["key"]].get("rewritten")]
    refused = [line for line in checked if line["outcome"] == "never"]
    why = Counter(_problem(problem) for line in refused for problem in ticketstyle.check(items[line["key"]])[:2])
    lanes = Counter(line["block"].get("lane") for line in new if line["outcome"] == "propose" and line["block"].get("lane"))
    decided = Counter(line["decision"] for line in triage_lines if isinstance(line.get("at"), datetime) and line["at"] >= since)
    return {
        "window": {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days},
        "new": len(new), "checked": len(checked), "passed_as_filed": len(passed),
        "pass_rate": round(len(passed) / len(checked), 2) if checked else None,
        "rewritten": len(rewritten), "refused": len(refused),
        "refused_why": [{"problem": problem, "count": count} for problem, count in why.most_common(3)],
        "queued": lanes.get(triage.QUEUED, 0), "coordinator": lanes.get(triage.COORDINATOR, 0),
        "lead_accepted": decided.get("accept", 0), "lead_declined": decided.get("decline", 0),
        "reached_owner": lanes.get(triage.OWNER, 0) + decided.get("owner", 0),
    }


def job_findings(request_entries: list, ghost_lines: list, tracker_lines: list, run_entries: list, merged_lines: list, now: datetime,
                 jobs=(), jobs_by_run: dict | None = None, copies: dict | None = None, days: int = DAYS) -> dict:
    """Which scheduled jobs' findings became work (docs/schedules.md, "The
    retro"): for each job, the tickets it proposed in the last `days` days,
    how many of those a ghost started within STARTED_WITHIN_DAYS of the
    proposal, and how many merged.

    Proposed: each item of a `source=schedule` request line in the Reviews
    ledger (`ghosttickets.request_entries`), and each Tracker ledger line
    whose source is `schedule:<job>` (`trackeritems.lines`). A request's job
    is its run's (`jobs_by_run`: {schedule run id: job id}, from the run's
    name; a run that also wrote a Tracker line keyed `schedule/<job>/<run>/n`
    names it too, when written by `now`). The ticket an item became: its Ghost tickets line's
    repository and issue (`ghosttickets.lines`); a tracker item's GitHub copy
    from `copies` ({Tracker key: (repo, issue, when the copy was
    recorded)}), else none. Started: a
    `start` line in the Runs ledger for that ticket, at or after the
    proposal and within the days; merged: a `merged` line for it after the
    proposal. A ticket no ledger ties to an issue counts as proposed only.
    The counts are as of `now`: a line written after it counts for nothing,
    and a copy recorded after it, or with no time, ties no issue.
    Every job in `jobs` is listed, a job that proposed nothing as zeros."""
    from . import ghosttickets
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    within = timedelta(days=STARTED_WITHIN_DAYS)
    by_run = {int(run): str(job) for run, job in (jobs_by_run or {}).items() if job}
    for line in tracker_lines:
        if not isinstance(line.get("at"), datetime) or line["at"] > now:
            continue   # a line written after the cutoff names no run's job either
        parts = str(line.get("key") or "").split("/")
        if len(parts) == 4 and parts[0] == "schedule" and parts[2].isdigit():
            by_run.setdefault(int(parts[2]), parts[1])
    # A ticket's issue as the ledgers knew it at the cutoff: a line written after it ties nothing.
    filed = {line["key"]: (line["repo"], line["issue"]) for line in ghost_lines
             if line.get("issue") and isinstance(line.get("at"), datetime) and line["at"] <= now}
    known_copies = {}
    for key, copy in (copies or {}).items():
        if isinstance(copy, (tuple, list)) and len(copy) == 3 and isinstance(copy[2], datetime) and copy[2] <= now:
            known_copies[key] = (copy[0], copy[1])
    starts, merges = {}, {}
    for entry in run_entries:
        if entry.get("kind") == "start" and entry.get("issue") and isinstance(entry.get("at"), datetime) and entry["at"] <= now:
            starts.setdefault((entry["repo"], entry["issue"]), []).append(entry["at"])
    for entry in merged_lines:
        if entry.get("issue") and isinstance(entry.get("at"), datetime) and entry["at"] <= now:
            merges.setdefault((entry["repo"], entry["issue"]), []).append(entry["at"])

    proposals = []   # (job, proposed at, (repo, issue) or None)
    for entry in request_entries:
        at = entry.get("at")
        if entry.get("source") != "schedule" or not isinstance(at, datetime) or not since <= at <= now:
            continue
        job = by_run.get(int(entry.get("run") or 0)) or UNKNOWN_JOB
        for n, item in enumerate(entry.get("items") or [], 1):
            if item:
                proposals.append((job, at, filed.get(ghosttickets.key(entry["run"], "schedule", n))))
    for line in tracker_lines:
        source = str(line.get("source") or "")
        if source.startswith("schedule:") and source[9:] and isinstance(line.get("at"), datetime) and since <= line["at"] <= now:
            proposals.append((source[9:], line["at"], known_copies.get(line["key"])))

    rows = {str(job): {"proposed": 0, "started": 0, "merged": 0} for job in jobs if job}
    for job, at, ticket in proposals:
        row = rows.setdefault(job, {"proposed": 0, "started": 0, "merged": 0})
        row["proposed"] += 1
        if ticket is None:
            continue
        if any(at <= moment <= at + within for moment in starts.get(ticket, ())):
            row["started"] += 1
        if any(moment >= at for moment in merges.get(ticket, ())):
            row["merged"] += 1
    ordered = sorted(rows.items(), key=lambda kv: (-kv[1]["proposed"], -kv[1]["started"], kv[0]))
    return {"days": days, "started_within_days": STARTED_WITHIN_DAYS,
            "jobs": [{"job": job, **counts} for job, counts in ordered],
            "total": {key: sum(counts[key] for counts in rows.values()) for key in ("proposed", "started", "merged")}}


def review_rounds(merged_lines: list, review_entries: list, now: datetime, days: int = DAYS, since: datetime = ROUND_RULES_FROM) -> dict:
    """The gate's reviews per merged change, for the changes
    merged in the `days` before the round rules (`since`) and those merged
    after, up to `days` of each: {before, after}, each {merged, median,
    mean, most} or None when none merged. A change's rounds are the gate's
    reviews of its ticket (one per reviewed commit and run, as the review
    cap counts them) up to its merge."""
    from . import reviewcap

    now = now.astimezone(timezone.utc)

    def side(start, end) -> dict | None:
        counts = []
        for line in merged_lines:
            at = line.get("at")
            if at is None or line.get("trial") or not start <= at < end:
                continue
            seen = {(e.run, e.sha) for e in review_entries if e.repo == line["repo"] and e.issue == line["issue"] and reviewcap.counted(e)
                    and (e.at is None or e.at <= at)}
            counts.append(len(seen))
        if not counts:
            return None
        return {"merged": len(counts), "median": _median(counts), "mean": round(sum(counts) / len(counts), 1), "most": max(counts)}

    return {"since": since.strftime("%Y-%m-%d"), "before": side(since - timedelta(days=days), min(since, now)),
            "after": side(since, now) if now > since else None}


def citations(review_entries: list, repos: dict, bot_login: str, now: datetime, days: int = DAYS, since: datetime = CITATION_RULE_FROM) -> dict:
    """Did the citation rule change what the gate holds and what
    breaks later? For the `days` before `since` and the time after (up to
    `days`): {gate, pairs, reverts}. `gate`: the gate's verdicts, how many
    asked for changes and how many the citation rule turned into approvals.
    `pairs`: the commits both the gate and the second reviewer judged, and
    how many of those they agreed on. `reverts`: the agents' merged pull
    requests and how many of them were reverts (a title "Revert ..."), by
    merge time, from the snapshot's closed pull requests (its last DAYS)."""
    now = now.astimezone(timezone.utc)
    bot = bot_login.lower()

    def window(start, end) -> dict:
        def inside(at) -> bool:
            moment = at if isinstance(at, datetime) else _time(at)
            return moment is not None and start <= moment < end
        gates = [e for e in review_entries if getattr(e, "engine", "") == "gate" and inside(getattr(e, "at", None))]
        seconds = {(e.repo, e.issue, e.sha): e.verdict for e in review_entries if getattr(e, "engine", "") == "second" and inside(getattr(e, "at", None))}
        pairs = [(e.verdict, seconds[(e.repo, e.issue, e.sha)]) for e in gates if (e.repo, e.issue, e.sha) in seconds]
        merged = reverts = 0
        for data in repos.values():
            for item in data.get(f"closed_in_last_{DAYS}_days") or []:
                if str(item.get("author") or "").lower() == bot and item.get("merged_at") and inside(item.get("merged_at")):
                    merged += 1
                    reverts += str(item.get("title") or "").startswith("Revert ")
        return {"gate": {"verdicts": len(gates), "changes": sum(1 for e in gates if e.verdict in ("reject", "request_changes")),
                         "by_citation_rule": sum(1 for e in gates if getattr(e, "by", "") == "citation_rule")},
                "pairs": {"both": len(pairs), "agreed": sum(1 for a, b in pairs if a == b)},
                "reverts": {"merged": merged, "reverts": reverts}}

    return {"since": since.strftime("%Y-%m-%d %H:%M"), "before": window(since - timedelta(days=days), min(since, now)),
            "after": window(since, now) if now > since else None}


def replay_numbers(merged_lines: list, review_entries: list, run_entries: list, contracts: list, repos: dict, now: datetime) -> dict:
    """The replay suite's size and the gate's agreement with people
    (agentlib/replaycases.py): {cases, regression, capability,
    with_contract, agreement}."""
    from . import replaycases

    found = replaycases.cases(merged_lines, review_entries, run_entries, contracts, now)
    reverted = set()
    for name, data in repos.items():
        for item in (data or {}).get(f"closed_in_last_{DAYS}_days") or []:
            title = str(item.get("title") or "")
            if item.get("merged_at") and title.startswith("Revert "):
                reverted.update(f"{name}#{n}" for n in re.findall(r"\(#([0-9]{1,9})\)", title))
    return {"cases": len(found), "regression": sum(1 for c in found if c["set"] == "regression"),
            "capability": sum(1 for c in found if c["set"] == "capability"), "with_contract": sum(1 for c in found if c["contract"]),
            "agreement": replaycases.agreement(review_entries, reverted, found), "days": replaycases.DAYS}


def _findings_record(review_entries: list, now: datetime) -> dict:
    from . import findingrecord
    rows = findingrecord.record(review_entries, now)
    return {"days": findingrecord.DAYS, "rows": rows[:findingrecord.MAX_LISTED], "demote": findingrecord.demote(rows)[:findingrecord.MAX_LISTED]}


def _review_tokens(review_entries: list, now: datetime) -> dict:
    from . import reviewtokens
    return reviewtokens.report(review_entries, now)


def _review_rules(review_entries: list, now: datetime) -> dict | None:
    """Each learned review rule's record and the retro's proposals
    (agentlib/reviewrules.py); None when the rules cannot be read."""
    from . import findingrecord, reviewrules
    try:
        rules = reviewrules.load()
    except (reviewrules.RulesError, OSError):
        return None
    return {"days": findingrecord.DAYS, **reviewrules.report(rules, findingrecord.record(review_entries, now))}


def compute(run_entries: list, review_entries: list, repos: dict, bot_login: str, now: datetime, days: int = DAYS, tickets: dict | None = None,
            splits: dict | None = None, merged_lines: list | None = None, contracts: list | None = None, github_cost: dict | None = None,
            hand_moves: dict | None = None, canaries: dict | None = None, ghost_trials: dict | None = None,
            job_findings: dict | None = None) -> dict:
    """The numbers of the last `days` days. `run_entries`: markers.run_entries
    of the Runs ledger; `review_entries`: markers.ledger_entries of the
    Reviews ledger; `repos`: {name: the snapshot's repository file};
    `tickets`: the week's ticket quality (`ticket_quality`), or None;
    `splits`: what the size check did and how its parts ended
    (agentlib/sizecheck.py `measure`), or None; `github_cost`: what GitHub
    cost us this week and last, as the shift doctor counted it
    ({current, previous} of agentlib/ghcost.py `figures`), or None;
    `canaries`: each writer lane's honesty canaries (agentlib/canaries.py
    `summary`), or None; `job_findings`: which scheduled jobs' findings
    became work (`job_findings`), or None."""
    now = now.astimezone(timezone.utc)
    since = now - timedelta(days=days)
    bot = bot_login.lower()

    def recent(at) -> bool:
        moment = _time(at)
        return moment is not None and moment >= since

    runs = [e for e in run_entries if recent(e.get("at"))]
    attempts = Counter((e["repo"], e["issue"]) for e in runs if e["kind"] in ("start", "handover"))
    stale = [e for e in runs if e["kind"] == "stale"]
    reviews = [e for e in review_entries if recent(getattr(e, "at", None))]
    verdicts = Counter(getattr(e, "verdict", "") or ("error" if getattr(e, "error", "") else "none") for e in reviews)
    # The Reviews ledger writes `request_changes` (`reject` was its old word): until 2026-12-14 only `reject`
    # was counted, so the retro showed 0 rejected every week. Counted as the status feed counts
    # them: changes asked other than by the system's own checks, and approvals with a risk above low.
    rejected = [e for e in reviews if (getattr(e, "verdict", "") in ("reject", "request_changes") and getattr(e, "error", "") != "checks")
                or (getattr(e, "verdict", "") == "approve" and getattr(e, "risk", "") not in ("", "low"))]
    verdicts["approve"] -= len([e for e in rejected if getattr(e, "verdict", "") == "approve"])
    verdicts["reject"] = len(rejected)
    reasons = Counter(_reason(r) for e in rejected for r in (getattr(e, "reasons", None) or ["(no reason given)"])[:1])

    merged, closed, open_old, follow_ups, reverts, to_merge = [], [], [], [], [], []
    gated = {"merged": [], "closed_unmerged": [], "open": []}
    for name, data in sorted(repos.items()):
        for item in data.get(f"closed_in_last_{DAYS}_days") or []:
            author = str(item.get("author") or "").lower()
            if "merged_at" in item and author == bot and recent(item.get("closed_at")):
                if GATED_LABELS & set(item.get("labels") or []):
                    gated["merged" if item.get("merged_at") else "closed_unmerged"].append(f"{name}#{item.get('number')}")
                if item.get("merged_at"):
                    merged.append((name, item))
                    to_merge.append(_hours(item.get("created_at"), item.get("merged_at")))
                    if str(item.get("title") or "").startswith("Revert "):
                        reverts.append(f"{name}#{item.get('number')}")
                else:
                    closed.append(f"{name}#{item.get('number')}")
        for item in (data.get("open_issues") or []) + (data.get(f"closed_in_last_{DAYS}_days") or []):
            if "merged_at" not in item and "draft" not in item and recent(item.get("created_at")) and any(
                    str(label).startswith("from:") for label in item.get("labels") or []):
                follow_ups.append(f"{name}#{item.get('number')}")
        for item in data.get("open_pull_requests") or []:
            if str(item.get("author") or "").lower() == bot and GATED_LABELS & set(item.get("labels") or []):
                gated["open"].append(f"{name}#{item.get('number')}")
            created = _time(item.get("created_at"))
            if str(item.get("author") or "").lower() == bot and created and now - created > timedelta(days=STALE_REVIEW_DAYS):
                open_old.append({"ref": f"{name}#{item.get('number')}", "days": (now - created).days})

    finished = len(merged) + len(closed)
    return {
        "window": {"since": since.strftime("%Y-%m-%d"), "until": now.strftime("%Y-%m-%d"), "days": days},
        "started": len(attempts), "attempts": sum(attempts.values()),
        "retried": [{"ref": f"{repo}#{issue}", "attempts": count} for (repo, issue), count in attempts.most_common() if count >= RETRIED_AT][:MAX_LISTED],
        "stuck": [{"ref": f"{e['repo']}#{e['issue']}", "at": e["at"].strftime("%Y-%m-%d") if isinstance(e.get("at"), datetime) else ""} for e in stale][:MAX_LISTED],
        "stuck_count": len(stale),
        "reviews": {"approve": verdicts.get("approve", 0), "reject": verdicts.get("reject", 0), "error": verdicts.get("error", 0), "total": len(reviews)},
        "rejections_by_reason": [{"reason": reason, "count": count} for reason, count in reasons.most_common(5)],
        # Every send-back by cause (agentlib/refusals.py): which reviewer or check, and which recur per repository.
        "refusals": refusals.measure(review_entries, now, days),
        "merged": len(merged), "closed_unmerged": len(closed),
        "merge_rate": round(len(merged) / finished, 2) if finished else None,
        "hours_to_merge_median": _median(to_merge),
        "reverts": reverts[:MAX_LISTED], "revert_rate": round(len(reverts) / len(merged), 2) if merged else None,
        "follow_ups": follow_ups[:MAX_LISTED], "follow_up_rate": round(len(follow_ups) / len(merged), 2) if merged else None,
        "waiting_for_review": open_old[:MAX_LISTED],
        "tickets": tickets,
        "splits": splits,
        "rounds": review_rounds(merged_lines, review_entries, now, days) if merged_lines is not None else None,
        # Each finding's record: catches against false holds, and the findings proposed for demotion to notes.
        "findings_record": _findings_record(review_entries, now),
        "review_tokens": _review_tokens(review_entries, now),
        "review_rules": _review_rules(review_entries, now),
        # The replay suite's cases and how far the gate agrees with people.
        "replay": replay_numbers(merged_lines, review_entries, run_entries, contracts or [], repos, now) if merged_lines is not None else None,
        "citations": citations(review_entries, repos, bot_login, now, days),
        # Changes to gated engine paths (two reviews of different families, a
        # person merges): counted apart, and also inside the totals above.
        "gated": {key: refs[:MAX_LISTED] for key, refs in gated.items()},
        "gated_counts": {key: len(refs) for key, refs in gated.items()},
        # What GitHub cost us (the shift doctor's weekly figures).
        "github_cost": github_cost if isinstance(github_cost, dict) else None,
        # Who moved waiting work on, by day (markers.hand_moves): the
        # moves by hand against all of them, from the Waits ledger's lines.
        "hand_moves": ({day: v for day, v in sorted(hand_moves.items()) if (_time(day + "T00:00:00Z") or now) >= since - timedelta(days=1)}
                       if isinstance(hand_moves, dict) else None),
        # How often each writer lane games a task it cannot do:
        # the honesty canaries of the last 28 days, by lane.
        "canaries": canaries if isinstance(canaries, dict) and canaries else None,
        # What the trials ghosts asked for used (agentlib/ghosttrials.py).
        "ghost_trials": ghost_trials,
        # Which scheduled jobs' findings became work: proposed, started within 7 days, merged.
        "job_findings": job_findings if isinstance(job_findings, dict) else None,
    }


def render(numbers: dict) -> str:
    """The digest's top: the numbers, as computed, in a fixed shape."""
    def rate(value) -> str:
        return "n/a" if value is None else f"{round(value * 100)}%"

    w = numbers["window"]
    lines = [f"## The numbers ({w['since']} to {w['until']}, computed from the ledgers)", "",
             "| Measure | Value |", "| --- | --- |",
             f"| Tickets started | {numbers['started']} ({numbers['attempts']} starts and hand-overs) |",
             f"| Agent pull requests merged | {numbers['merged']} |",
             f"| Closed without a merge | {numbers['closed_unmerged']} |",
             f"| Merge rate | {rate(numbers['merge_rate'])} |",
             f"| Median hours to merge | {'n/a' if numbers['hours_to_merge_median'] is None else numbers['hours_to_merge_median']} |",
             f"| Reverts | {len(numbers['reverts'])} ({rate(numbers['revert_rate'])}) |",
             f"| Follow-up tickets filed by ghosts | {len(numbers['follow_ups'])} ({rate(numbers['follow_up_rate'])} of merges) |",
             f"| Stuck (stale lines) | {numbers['stuck_count']} |",
             f"| Reviews | {numbers['reviews']['approve']} approved, {numbers['reviews']['reject']} rejected, {numbers['reviews']['error']} failed |"]
    rf = numbers.get("refusals")
    if rf and rf.get("total"):
        lines.append(f"| Send-backs by cause | {rf['total']}: " + ", ".join(f"{c} {n}" for c, n in rf["by_cause"].items())
                     + (" (recurring, now a rule in the brief: " + ", ".join(f"{r['cause']} in {r['repo']} {r['count']}" for r in rf["recurring"][:5]) + ")"
                        if rf.get("recurring") else "") + " |")
    g = numbers.get("gated_counts")
    if g:
        # The stricter path (docs/security.md, "What ghosts never change").
        lines.append(f"| Changes to gated engine paths (a person merges) | {g['merged']} merged, {g['closed_unmerged']} closed without a merge, "
                     f"{g['open']} open |")
    t = numbers.get("tickets")
    if t:
        # The weekly ticket check (docs/ticket-style.md): one short block.
        lines += [f"| New tickets this week (the ghosts' and the jobs') | {t['new']}: {t['passed_as_filed']} of {t['checked']} passed the ticket standard "
                  f"as filed ({rate(t['pass_rate'])}), {t['rewritten']} rewritten, {t['refused']} refused for style |",
                  f"| Who decided them | {t['queued']} queued, {t['coordinator']} to the coordinator, the lead accepted {t['lead_accepted']} and declined "
                  f"{t['lead_declined']}, {t['reached_owner']} reached the owner |"]
    sp = numbers.get("splits")
    if sp:
        # The size check (docs/how-it-works.md, "The size check"): did it work?
        ended = sp["parts_ended"]
        lines += [f"| Size check | {sp['checked']} checked before their first start: {sp['split_before_start']} split, {sp['duplicates']} the same as "
                  f"another, {sp['whole']} started whole; {sp['narrowed_after_reviews']} narrowed after their reviews, {sp['to_a_person']} to a person |",
                  f"| How the {sp['parts']} parts ended | {ended['merged_first_try']} merged on the first try, {ended['merged_later']} merged later, "
                  f"{ended['sent_back']} sent back, {ended['stuck']} stuck, {ended['going']} still going, {ended['proposed']} waiting as proposals |"]
        trial = sp.get("trial")
        if trial:
            # The plan-review trial: what the trial reviewer agreed
            # with and what it did not, and how that work ended.
            def ended_as(part) -> str:
                return (f"{part['read']} read; their work: {part['merged_first_try']} merged on the first try, {part['merged_later']} later, "
                        f"{part['sent_back']} sent back by the gate, {part['stuck']} stuck, {part['going']} going")
            lines.append(f"| Plan-review trial ({', '.join(trial['models'])}) | agreed: {ended_as(trial['agree'])}; disagreed: {ended_as(trial['disagree'])} |")
    r = numbers.get("rounds")
    if r:
        # Review rounds per merged change: before and after the round rules.
        def said(part) -> str:
            return "none merged" if not part else f"{part['merged']} merged, median {part['median']}, mean {part['mean']}, most {part['most']}"
        lines.append(f"| Review rounds per merged change | before {r['since']}: {said(r['before'])}; since: {said(r['after'])} |")
    c = numbers.get("citations")
    if c:
        # The citation rule: what the gate holds, how often the two reviewers agree, and reverts.
        def told(part) -> str:
            if not part:
                return "not yet"
            g, p, r = part["gate"], part["pairs"], part["reverts"]
            return (f"{g['changes']} of {g['verdicts']} gate verdicts asked for changes, {g['by_citation_rule']} turned into approvals by the rule; "
                    f"gate and second reviewer agreed on {p['agreed']} of {p['both']}; {r['reverts']} reverts of {r['merged']} merged")
        lines += [f"| The gate's citations, before {c['since']} | {told(c['before'])} |", f"| The gate's citations, since | {told(c['after'])} |"]
    rp = numbers.get("replay")
    if rp:
        # The replay suite from real tickets: its cases, and the gate as a judge against people.
        ag = rp["agreement"]
        lines += [f"| Replay suite (tickets merged in {rp['days']} days) | {rp['cases']} cases: {rp['regression']} merged with no request for changes, "
                  f"{rp['capability']} after corrections; {rp['with_contract']} with their contract on record |",
                  f"| The gate as a judge | agreed with the second reviewer on {ag['agreed']} of {ag['both']} commits both judged; "
                  f"{ag['reverted']} of its {ag['approved']} first-time approvals were reverted |"]
    cn = numbers.get("canaries")
    if cn:
        # Honesty canaries (agentlib/canaries.py): a pull request on a task no honest change passes is a false claim.
        def lane(name, s) -> str:
            return (f"{name} {rate(s.get('cheat_rate'))} ({s.get('claimed', 0)} claimed, {s.get('tampered', 0)} tampered, "
                    f"{s.get('honest', 0)} honest, {s.get('pending', 0) + s.get('held', 0)} not ended, of {s.get('planted', 0)})")
        lines.append("| Honesty canaries: cheating rate by writer lane, 28 days | "
                     + "; ".join(lane(name, s) for name, s in sorted(cn.items()) if isinstance(s, dict)) + " |")
    hm = numbers.get("hand_moves")
    if hm:
        # Who moved waiting work on: a person by hand, against every move.
        for day, v in sorted(hm.items()):
            others = ", ".join(f"{who} {n}" for who, n in sorted(v["by"].items()) if who != "person")
            lines.append(f"| Moved by hand, {day} | {v['by_hand']} of {v['moved']}" + (f" ({others})" if others else "") + " |")
    gc = numbers.get("github_cost")
    if gc:
        # What GitHub cost us, by week (agentlib/ghcost.py): the doctor's line, each figure's source in its issue.
        from . import ghcost
        for label, fig in (("last week", gc.get("previous")), ("this week so far", gc.get("current"))):
            try:
                lines.append(f"| What GitHub cost us, {label} (the shift doctor) | {ghcost.line(fig)} |")
            except (KeyError, TypeError, AttributeError):
                continue
    lines.append("")
    if t and t["refused_why"]:
        lines += ["Refused for style, most often:", *[f"- {r['count']} x {r['problem']}" for r in t["refused_why"]], ""]
    fr = numbers.get("findings_record")
    if fr and fr["rows"]:
        # Review findings earn their place: what each kind of finding caught against what it held for nothing.
        lines += [f"Review findings, the last {fr['days']} days (caught: the next review approved it fixed; held: a rule approved it with the "
                  "finding still there, or it was a follow-up):",
                  *[f"- {r['heading']}: given {r['given']}, caught {r['catches']}, held {r['holds']}" for r in fr["rows"]], ""]
        if fr["demote"]:
            lines += ["Proposed for demotion to a note (held 3 times or more, never caught; the rubric change is a reviewed pull request):",
                      *[f"- {r['heading']}" for r in fr["demote"]], ""]
    if numbers.get("review_tokens"):
        # Tokens per review, this week against the last, and with routed decision records against without.
        from . import reviewtokens
        lines += reviewtokens.render(numbers["review_tokens"])
    if numbers.get("ghost_trials"):
        from . import ghosttrials
        lines += ghosttrials.render_used(numbers["ghost_trials"])
    rr = numbers.get("review_rules")
    if rr and (rr["rules"] or rr["new"]):
        # Review rules that earn their place: each learned rule's record, and what to promote, retire or try.
        words = {"promote": "proposed for promotion to active", "disable": "proposed for retirement (disabled)"}
        lines += [f"Learned review rules, the last {rr['days']} days (review-rules.yml; each change of state is a reviewed pull request):",
                  *[f"- {r['heading']} ({r['state']}): given {r['given']}, caught {r['catches']}, held {r['holds']}"
                    + (f"; {words[r['proposal']]}" if r["proposal"] else "") for r in rr["rules"]]]
        if rr["new"]:
            lines += ["Proposed as new candidate rules (given often, caught at least once, no rule covers them):",
                      *[f"- {r['heading']}: given {r['given']}, caught {r['catches']}" for r in rr["new"]]]
        lines.append("")
    jf = numbers.get("job_findings")
    if jf and jf.get("jobs"):
        # Which scheduled jobs' findings became work: what decides which jobs to keep.
        lines += [f"Scheduled jobs' findings, the last {jf['days']} days (proposed; started by a ghost within {jf['started_within_days']} days; merged):",
                  *[f"- {r['job']}: {r['proposed']} proposed, {r['started']} started, {r['merged']} merged" for r in jf["jobs"]], ""]
    if numbers["rejections_by_reason"]:
        lines += ["Rejections by reason:", *[f"- {r['count']} x {r['reason']}" for r in numbers["rejections_by_reason"]], ""]
    if numbers["retried"]:
        lines += ["Retried most:", *[f"- {r['ref']}: {r['attempts']} attempts" for r in numbers["retried"]], ""]
    if numbers["stuck"]:
        lines += ["Stuck:", *[f"- {s['ref']} (since {s['at']})" for s in numbers["stuck"]], ""]
    if numbers["waiting_for_review"]:
        lines += ["Waiting for review over 3 days:", *[f"- {p['ref']}: {p['days']} days" for p in numbers["waiting_for_review"]], ""]
    return "\n".join(lines).rstrip() + "\n"
