"""Work that stalls gets its next step by itself, in the planner (the related change;
agentlib/stall.py; docs/how-it-works.md, "Work that stalls").

A mixin of the planner's `_Planner`, like unstickplan.py: it reads what the
planner already loaded this tick (the pull request, its checks, the issue's
events, the ledgers) and adds no read of its own, but one: a pull request
GitHub has not worked out for two hours is read once more (the related change).

    stall_progress  the newest progress on a pull request or ticket
    stall_step      at a wait no one moves (handle_pull, handle_issue): when
                    the work has had no progress for `stall_hours`, its next
                    step by its shape, its try written down first; after
                    `stall_tries` tries of the same step on the same head,
                    the coordinator's lane
    stall_report    every ghost pull request and worked ticket with no
                    progress for `stall_hours`, and who moves it next; those
                    with no step queued are a warning (there should be none)
"""

from __future__ import annotations

from datetime import datetime

from . import markers, prompts, stall, trackeritems

MAX_ROWS = 40


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in (item or {}).get("labels") or []}


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return markers.parse_time(value) if isinstance(value, str) and value else None
    except (TypeError, ValueError):
        return None


class Stalls:
    def stall_init(self) -> None:
        self.stall_lines: list[dict] = []
        # What the stall pass did this tick, by (repo, pull request or ticket number): {shape, step, try, trying}.
        self.stall_seen: dict = {}

    def stall_on(self) -> bool:
        """policy.yml `unstick:` on, with its `stall` (on unless it says `false`)."""
        rules = self.unstick_policy
        return rules is not None and getattr(rules, "stall", True)

    @property
    def stall_hours(self) -> int:
        return getattr(self.unstick_policy, "stall_hours", 2)

    @property
    def stall_tries(self) -> int:
        return getattr(self.unstick_policy, "stall_tries", 3)

    def stall_ok(self) -> list:
        """The Stalls lines that count (the run check every ledger line is held to)."""
        return [line for line in self.stall_lines if self.lead_line_ok(line)]

    def stall_progress(self, name: str, issue: int, times=()) -> datetime | None:
        """The newest progress on this work: `times` (the pull request's own
        updated time, which a push, a label or a review moves; a CI run's
        finish; the system's label changes on the issue; the ticket's own
        updated time), its newest review verdict, and its newest run ledger
        line (a start, a run's end, a merge)."""
        found = [_time(t) for t in times]
        found += [e.at for e in self.verdicts(name, issue) if e.at]
        found += [line["at"] for line in self.run_lines if line.get("repo") == name and line.get("issue") == issue and line.get("at")]
        return stall.latest(found)

    def stall_step(self, name: str, issue: int, pr: int, sha: str, shape: str, progress, take=None, draft: bool = False) -> str:
        """The stall pass at a wait no one moves. '' when it does nothing (the
        stall pass is off, a draft, progress within `stall_hours`, or the last
        try is under an hour old and waits for its outcome); else the step it
        queued: `take()` queues `fix` or `review` (the planner's own steps),
        `rerun` and `reread` are the Stalls line's own (act.py starts the
        checks again; the caller reads the pull request again), and `lane`
        is the coordinator's: a tracker item for a builder with the reason
        and the tries, and, after the tries, the ticket off the ghosts' queue."""
        if not self.stall_on() or draft or not stall.stalled(self.now, progress, self.stall_hours):
            return ""
        step = stall.STEPS[shape]
        found = self.stall_ok()
        hours = (self.now - progress).total_seconds() / 3600
        key = (name, pr or issue)
        if stall.laned(found, name, issue, pr, sha) is not None:
            self.stall_seen[key] = {"shape": shape, "step": "lane", "try": 0, "laned": True}
            return "lane"
        last = stall.last_try(found, name, issue, pr, sha)
        if last is not None and self.now - last < stall.RETRY:
            self.stall_seen[key] = {"shape": shape, "step": step, "try": len(stall.tries(found, name, issue, pr, sha, step)), "trying": True}
            return ""
        used = stall.tries(found, name, issue, pr, sha, step)
        if step == "lane" or len(used) >= self.stall_tries:
            self.stall_lane(name, issue, pr, sha, shape, step, used, hours, off_queue=step != "lane")
            return "lane"
        try_ = len(used) + 1
        why = stall.words(shape, step, hours, try_, self.stall_tries)
        if take is not None:
            before = len(self.actions)
            take()
            if len(self.actions) == before:
                # It waits (no free slot, no account): queued, not a try.
                self.stall_seen[key] = {"shape": shape, "step": step, "try": len(used), "trying": True}
                return step
        self.act("stall", f"{name}#{pr or issue}: {why}", repo=name, number=pr or issue, issue=issue, pr=pr, sha=sha, shape=shape, step=step,
                 try_=try_, tries=self.stall_tries)
        self.stall_seen[key] = {"shape": shape, "step": step, "try": try_}
        return step

    def stall_lane(self, name: str, issue: int, pr: int, sha: str, shape: str, step: str, used: list, hours: float, off_queue: bool) -> None:
        """The coordinator's lane (as `for_builder`): a tracker item for a
        builder with the reason and the tries, once per head (its Stalls
        line); after the tries, the ticket also leaves the ghosts' queue."""
        item = (self.open_issues.get(name) or {}).get(issue) or {}
        title = prompts.one_line(item.get("title") or f"{name}#{issue}", 100)
        card = f"{name}#{issue}"
        where = trackeritems.target(self.cfg)
        filed = False
        if where is not None:
            kind, project = where
            text = stall.lane_text(card, pr, sha, shape, step, used, hours, title)[:trackeritems.MAX_TEXT_CHARS]
            made = trackeritems.item(f"stall/{name}/{int(issue)}/{int(pr)}/{(sha or 'ticket')[:12]}", project, f"Builder: {title}"[:120], text, [])
            if made is not None:
                filed = True
                self.act("file_tracker_item", f"{card} stalled: the coordinator's lane", kind=kind, source="coordinator:stall", item=made,
                         repo=self.control, number=0)
        reason = (f"{len(used)} tries of {stall.STEP_WORDS.get(step, step)} on the same head did not move it" if used
                  else stall.SHAPE_WORDS.get(shape, shape))
        self.act("stall", f"{name}#{pr or issue}: {reason}; the coordinator's lane", repo=name, number=pr or issue, issue=issue, pr=pr, sha=sha,
                 shape=shape, step="lane", try_=len(used), tries=self.stall_tries)
        if off_queue:
            self.act("for_builder", f"{card} stalled: {reason}", repo=name, number=issue, path="", labels=sorted(l for l in _labels(item) if isinstance(l, str)),
                     comment=(f"A builder takes this: no progress for {hours:.1f} hours ({stall.SHAPE_WORDS.get(shape, shape)}), and {reason}. It is off "
                              "the ghosts' queue" + (", and a ticket for a builder is filed on the tracker with the tries." if filed else ".")
                              + " A builder moves it on, or re-scopes it; then `agent-builder` comes off and `agent-ready` goes on."))
        self.stall_seen[(name, pr or issue)] = {"shape": shape, "step": "lane", "try": len(used), "laned": True}

    # ------------------------------------------------------------ the report

    def stall_mover(self, name: str, issue: int, pr: int, acted: set, waits: dict, draft: bool = False) -> str:
        """Who moves this stalled work next, in words, or '' for no one."""
        if draft:
            return "held by a person: a draft"
        if (name, pr) in acted or (name, issue) in acted:
            return "a step queued this tick"
        if (name, issue) in self.active_work or any(r == name and n == pr for r, n, _sha in self.active_review):
            return "a run is in progress"
        seen = self.stall_seen.get((name, pr or issue)) or {}
        if seen.get("laned"):
            return "the coordinator's lane"
        if seen.get("trying"):
            return f"its last try ({stall.STEP_WORDS.get(seen.get('step'), seen.get('step'))}) waits for its outcome"
        wait = waits.get((name, pr)) if pr else None
        wait = wait or waits.get((name, issue))
        if wait is not None and wait.get("kind") in stall.MOVERS:
            return stall.MOVERS[wait["kind"]]
        return ""

    def stall_report(self) -> dict | None:
        """For the plan and the tick's log: every ghost pull request and worked
        ticket (started, not done) with no progress for `stall_hours`, its
        shape and step, and who moves it next; `none` lists those with no
        step queued (there should be none)."""
        if not self.stall_on():
            return None
        acted = set()
        for a in self.actions:
            for field in ("number", "pr", "issue", "label_number"):
                value = a.get(field)
                if isinstance(value, int) and value > 0 and a.get("repo"):
                    acted.add((a["repo"], value))
        waits = {}
        for w in self.waiting:
            waits[(w.get("repo"), w.get("number"))] = w
        rows, covered = [], set()
        for (name, pr), facts in sorted(self.pull_facts.items()):
            issue = facts.get("issue")
            if not isinstance(issue, int) or self.cfg.is_trial(name):
                continue
            covered.add((name, issue))
            progress = facts.get("progress") or self.stall_progress(name, issue, facts.get("times") or ())
            if not stall.stalled(self.now, progress, self.stall_hours):
                continue
            rows.append(self.stall_row(name, issue, pr, progress, self.stall_mover(name, issue, pr, acted, waits, draft=bool(facts.get("draft")))))
        ready = self.cfg.label("ready")
        started = {(line.get("repo"), line.get("issue")) for line in self.run_lines if line.get("kind") == "start"}
        for name, items in sorted(self.open_issues.items()):
            if self.cfg.is_trial(name):
                continue
            for number, item in sorted(items.items()):
                if (name, number) in covered or (name, number) not in started or ready not in _labels(item):
                    continue
                progress = self.stall_progress(name, number, (item.get("updated_at"),))
                if stall.stalled(self.now, progress, self.stall_hours):
                    rows.append(self.stall_row(name, number, 0, progress, self.stall_mover(name, number, 0, acted, waits)))
        none = [row for row in rows if not row["by"]]
        for row in none[:10]:
            self.warnings.append(f"{row['card']}" + (f" (pull request #{row['pr']})" if row["pr"] else "") + f": no progress for {row['hours']} h and "
                                 "no next step queued")
        return {"hours": self.stall_hours, "tries": self.stall_tries, "count": len(rows), "rows": rows[:MAX_ROWS], "none": none[:MAX_ROWS]}

    def stall_row(self, name: str, issue: int, pr: int, progress, by: str) -> dict:
        seen = self.stall_seen.get((name, pr or issue)) or {}
        return {"card": f"{name}#{issue}", "pr": pr, "hours": round((self.now - progress).total_seconds() / 3600, 1), "since": markers.iso(progress),
                "shape": seen.get("shape") or "", "step": seen.get("step") or "", "try": int(seen.get("try") or 0), "by": by}

    def stall_words(self, report: dict | None) -> list:
        """The tick's one line on stalled work, for its log (`groom_report`)."""
        if not report:
            return []
        if not report["count"]:
            return [f"Stalled work: none (no ghost pull request or worked ticket without progress for {report['hours']} h)."]
        shown = "; ".join(f"{r['card']}" + (f" #{r['pr']}" if r["pr"] else "") + f" {r['hours']} h: {r['by'] or 'NO STEP QUEUED'}"
                          for r in (report["none"] + [r for r in report["rows"] if r["by"]])[:8])
        missing = len(report["none"])
        return [f"Stalled work (no progress for {report['hours']} h or more): {report['count']}, "
                + (f"{missing} with no next step queued" if missing else "each with its next step") + f": {shown}."]
