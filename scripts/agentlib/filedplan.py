"""The planner's part of the scheduled runs' receipts on the lab forge
(agentlib/filingreceipt.py; docs/schedules.md, "Nothing a run asks for is
lost"): find each digest where its run says it is, and say by name what nobody
took up. A mixin of planner.py's `_Planner`; at GitHub (`self.filed` None)
nothing of it runs but the check `asked_by` always made.

Standard library only.
"""

from __future__ import annotations

from . import filingreceipt, markers, schedroute, trackeritems
from .github import GitHubError

__all__ = ["Filing"]


class Filing:
    # A filingreceipt.Filed on the forge, None at GitHub.
    filed = None

    def filed_digests(self, listed: list, since: str) -> list[dict]:
        """The digests this tick listed, those the scheduled runs at GitHub
        filed (a run begun before the switch files after it), and each one a
        receipt names that no list has, on whichever side it was written.
        Only what the engine's own account there opened."""
        filed, out, at = self.filed, [], set()

        def take(issue, side) -> bool:
            here = (side, issue.get("number"))
            if (issue.get("user") or {}).get("login") != filed.authors.get(side):
                return False
            if here not in at:
                at.add(here)
                out.append(dict(issue, _side=side))
            return True
        for issue in listed:
            if (issue.get("created_at") or "") >= since:
                take(issue, "forge")
        if filed.earlier is not None:
            try:
                for issue in filed.earlier(since):
                    take(issue, "github")
            except GitHubError as error:
                self.warnings.append(f"the digests of the scheduled runs at GitHub were not read ({error.status}); the next tick reads them")
        for run in filed.runs:
            side = run.receipt.side if run.receipt else ""
            for number in run.receipt.issues if run.receipt else ():
                if (side, number) in at:
                    continue
                try:
                    if side not in filed.clients:
                        raise GitHubError(0, "GET", f"issue {number}", f"no client for {side}")
                    issue = filed.clients[side].issue(self.org, self.control, number)
                except GitHubError as error:
                    self.tracker_notes.append(f"`{run.schedule}`: its digest #{number} ({side}) could not be read ({error.status})")
                    continue
                self.tracker_notes.append(f"`{run.schedule}`: its digest #{number} was not where this tick looks; read where it is, {side}" if take(issue, side)
                                          else f"`{run.schedule}`: its digest #{number} ({side}) is not by the engine's account; ignored")
        return out

    def asked_by(self, issue: dict, run: int, schedule_id: str, opened) -> bool:
        """Is `run` a run of this job that wrote this digest? At GitHub by the
        run itself. On the forge by the store's chain: the run its receipt
        names, in an issue it names; before the receipt, the filing run."""
        if self.filed is None:
            return self.run_ok(run, ("schedule.yml",), lambda p: p["kind"] == "schedule" and p["id"] == schedule_id, at=opened)
        if issue.get("_side") != "forge" and self.filed.of(schedule_id, run) is None:
            return bool(self.filed.ran and self.filed.ran(run, schedule_id, opened))
        found = self.filed.of(schedule_id, run)
        return found is not None and (found.receipt is None or (found.receipt.side == issue.get("_side") and issue.get("number") in found.receipt.issues))

    def filed_and_lost(self) -> None:
        """What a scheduled run asked for and nobody took up within an hour: a
        line of the plan a run, and one ticket a job a day. This tick makes the
        ticket itself: a digest is the very thing that may be lost."""
        filed, where = self.filed, trackeritems.target(self.cfg)
        if filed is None or where is None:
            return
        if not filed.known:
            self.warnings.append("the scheduled runs' receipts could not be read; the next tick checks what they asked for")
            return
        lost: dict = {}
        for run in filed.runs:
            if run.ended is None or self.now - run.ended < filingreceipt.OVERDUE:
                continue
            if run.receipt is None:
                lost.setdefault(run.schedule, []).append((run, "it ended without saying what it filed"))
                continue
            seen = sum(filingreceipt.asked(issue.get("body"), run.schedule, run.receipt.run) for issue in self.recent_digests()
                       if issue.get("_side") == run.receipt.side and issue.get("number") in run.receipt.issues)
            waits = self.asks_waiting.get((run.schedule, run.receipt.run), 0)
            if seen < run.receipt.asked:
                lost.setdefault(run.schedule, []).append((run, f"{run.receipt.asked - seen} of its {run.receipt.asked} requests are not where it says it wrote them"))
            elif waits:
                lost.setdefault(run.schedule, []).append((run, f"{waits} of its {run.receipt.asked} requests still wait for a tick"))
        kind, project = where
        names = {schedule.id: schedule.name for schedule in self.schedule_list}
        known = {line["key"] for line in self.tracker_lines}
        open_titles, _all = self.open_tracker_titles(kind)
        for job in sorted(lost):
            lines = []
            for run, why in lost[job]:
                number = run.receipt.run if run.receipt else run.filing
                there = f" ({run.receipt.side} {', '.join(f'#{n}' for n in run.receipt.issues)})" if run.receipt and run.receipt.issues else ""
                lines.append(f"run {number or 'unknown'}, begun {markers.iso(run.begun)}: {why}{there}")
            self.tracker_notes += [f"`{job}`, {line}" for line in lines]
            title = f"What the scheduled job \"{names.get(job, job)}\" found was not taken up"[:trackeritems.MAX_TITLE_CHARS]
            key = schedroute.identity(schedroute.fingerprint(f"filing receipt {job}"), self.now)
            if key in known or title in open_titles:
                continue
            text = ("The job ran, and what it asked the system's tick for did not arrive within an hour.\n\n" + "\n".join(f"- {line}" for line in lines[:20])
                    + "\n\n## Done when\n\nWhat each run above asked for is taken up or said not needed, and the next run's is taken up by itself.")
            made = trackeritems.item(key, project, title, text[:trackeritems.MAX_TEXT_CHARS], ["for:coordinator"])
            if made is not None:
                self.act("file_tracker_item", f"the scheduled job `{job}` filed and nobody took it up", kind=kind, source="coordinator:filing", item=made,
                         number=0, repo=self.control)
