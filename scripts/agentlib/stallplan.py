"""Work that stalls gets its next step by itself, in the planner (ticket 1234;
agentlib/stall.py; docs/how-it-works.md, "Work that stalls").

A mixin of the planner's `_Planner`, like unstickplan.py: it reads what the
planner already loaded this tick (the pull request, its checks, the issue's
events, the ledgers) and adds no read of its own, but one: a pull request
GitHub has not worked out for two hours is read once more (control#1168).

    stall_progress  the newest progress on a pull request or ticket
    stall_step      at a wait no one moves (handle_pull, handle_issue): when
                    the work has had no progress for `stall_hours`, its next
                    step by its shape, its try written down first; after
                    `stall_tries` tries of the same step on the same head,
                    the coordinator's lane
    owner_merge     a finished change only the owner may land: into the day's
                    one question to them (agentlib/ownermerge.py)
    stall_report    every ghost pull request and worked ticket with no
                    progress for `stall_hours`, and who moves it next; those
                    with no step queued are a warning (there should be none)
"""

from __future__ import annotations

import re
from datetime import datetime

from . import approvals, controlpaths, markers, ownermerge, prompts, stall, task as tasks, trackeritems, trackers
from .github import GitHubError

MAX_ROWS = 40
STALL_ITEM_READS = 5      # the lane's items whose pull request a tick reads to close them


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
        self.stall_item_reads = 0
        self.owner_merges: list[dict] = []      # the finished changes only the owner may land, not asked about yet
        self.owner_closed: list[dict] = []      # the files a person closed that a change's ready patch needs, not told yet
        self.handoff_reads = 0
        self.handoff_first: dict = {}          # a hand-off's row id: the (title, text) of the ticket it was handed off from
        self.handoffs_unread: set = set()       # the hand-offs whose ticket this tick could not read, by ref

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

    def stall_step(self, name: str, issue: int, pr: int, sha: str, shape: str, progress, take=None, draft: bool = False,
                   title: str = "") -> str:
        """The stall pass at a wait no one moves. '' when it does nothing (the
        stall pass is off, a draft, progress within `stall_hours`, or the last
        try is under an hour old and waits for its outcome); else the step it
        queued: `take()` queues `fix` or `review` (the planner's own steps),
        `rerun` and `reread` are the Stalls line's own (act.py starts the
        checks again; the caller reads the pull request again), and `lane`
        is the coordinator's: a tracker item for a builder with the reason
        and the tries, and, after the tries, the ticket off the ghosts' queue."""
        if getattr(self, "lab_ship", None):
            return ""                   # a forge-shipped pull request goes back to its ghost instead (planner `lab_back`)
        at_once = shape in stall.AT_ONCE
        if not self.stall_on() or draft or not (at_once or stall.stalled(self.now, progress, self.stall_hours)):
            return ""
        progress = progress or self.now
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
            self.stall_lane(name, issue, pr, sha, shape, step, used, hours, off_queue=step != "lane", title=title)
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

    def stall_lane(self, name: str, issue: int, pr: int, sha: str, shape: str, step: str, used: list, hours: float, off_queue: bool,
                   title: str = "") -> None:
        """The coordinator's lane (as `for_builder`): a tracker item for a
        builder with the reason and the tries, once per head (its Stalls
        line); after the tries, the ticket also leaves the ghosts' queue."""
        item = (self.open_issues.get(name) or {}).get(issue) or {}
        title = prompts.one_line(title or item.get("title") or f"{name}#{issue or pr}", 100)
        card = f"{name}#{issue or pr}"
        where = trackeritems.target(self.cfg)
        filed = False
        if where is not None and not (shape != "gate" and issue and self.builder_item(name, issue)):       # its ticket's own hand-off item is open: never a second one
            kind, project = where
            text = (stall.merge_text(card, pr, sha, self.links.url(name, pr, "pull") or f"{name}#{int(pr)}") if shape == "gate"
                    else stall.lane_text(card, pr, sha, shape, step, used, hours, title))[:trackeritems.MAX_TEXT_CHARS]
            # The lane is its label: until 2026-12-17 these items had none, so they were filed and on no one's list.
            # The lead's, but for one that only waits for its pull request to merge (planner.groom names that wait).
            made = trackeritems.item(stall.item_key(name, issue, pr, sha), project, f"{'Merge it' if shape == 'gate' else 'Builder'}: {title}"[:120], text,
                                     ["for:coordinator" if shape == "gate" else "for:lead", f"repo:{name}"])
            if made is not None:
                filed = True
                self.act("file_tracker_item", f"{card} stalled: a ticket of its own", kind=kind, source="coordinator:stall", item=made,
                         repo=self.control, number=0)
        reason = (f"{len(used)} tries of {stall.STEP_WORDS.get(step, step)} on the same head did not move it" if used
                  else stall.SHAPE_WORDS.get(shape, shape))
        self.act("stall", f"{name}#{pr or issue}: {reason}; handed on", repo=name, number=pr or issue, issue=issue, pr=pr, sha=sha,
                 shape=shape, step="lane", try_=len(used), tries=self.stall_tries)
        if off_queue:
            self.act("for_builder", f"{card} stalled: {reason}", repo=name, number=issue, path="", labels=sorted(l for l in _labels(item) if isinstance(l, str)),
                     comment=(f"Handed to the lead: no progress for {hours:.1f} hours ({stall.SHAPE_WORDS.get(shape, shape)}), and {reason}. It is off "
                              "the ghosts' queue" + (", and a ticket with the tries is on the lead's list in the tracker." if filed else ".")
                              + " The lead decides what is left of it; to start this one again, `agent-builder` comes off and `agent-ready` goes on."))
        self.stall_seen[(name, pr or issue)] = {"shape": shape, "step": "lane", "try": len(used), "laned": True}

    def stall_item_over(self, row: dict, server: str, lead: str, done: str) -> dict | None:
        # `server`: kept for its callers; the link goes by the repository's home (self.links).
        """The update that closes one of the lane's items (grooming, an open
        row whose key `stall.item_of` reads), or None while what it names
        still waits: its pull request merged, closed, or at another head
        (which has an item of its own if it waits again). One read of the
        pull request, at most STALL_ITEM_READS a tick, and none while the
        tick already sees it open at that head. A notice that its checks
        never finished ends sooner: once they finished, or the ticket is
        back with a ghost or on the lead's list of stopped work."""
        repo, issue, pr, head = stall.item_of(row.get("key"))
        facts = self.pull_facts.get((repo, pr)) or {}
        if pr and head and str(facts.get("head") or "").startswith(head) and (moved := self.stall_moved(repo, issue, pr, facts, row)):
            return trackers.update(row["id"], row["project_id"], f"stallmoved/{repo}/{pr}/{head}", moved, self.links.of(repo, pr, "pull"),
                                   "group:cancelled", ghost=lead)
        over = self.stall_change_over(repo, pr, head)
        return over and trackers.update(row["id"], row["project_id"], f"stallover/{repo}/{pr}/{head}", over[0], self.links.of(repo, pr, "pull"),
                                        done if over[1] else "group:cancelled", ghost=lead)

    def stall_change_over(self, repo: str, pr: int, head: str) -> tuple | None:
        """(what became of it, whether it merged) once this pull request is
        merged, closed or at another head than `head`; None while it waits,
        or while this tick can't tell."""
        facts = self.pull_facts.get((repo, pr)) or {}
        if not pr or repo not in self.open_issues or str(facts.get("sha") or "").startswith(head) or self.stall_item_reads >= STALL_ITEM_READS:
            return None
        self.stall_item_reads += 1
        try:
            pull = self.gh.pull(self.org, repo, pr)
        except GitHubError:
            return None
        sha = str((pull.get("head") or {}).get("sha") or "")
        if pull.get("state") == "open" and (not sha or sha.startswith(head)):
            return None
        merged = bool(pull.get("merged_at") or pull.get("merged"))
        return (f"Merged: {repo}#{pr}." if merged else f"{repo}#{pr} was closed without a merge, so nothing waits here." if pull.get("state") != "open"
                else f"{repo}#{pr} has new commits ({sha[:12]}): they are checked and reviewed first, and come back here as an item of their own if they wait."), merged

    # ------------------------------------------- the owner's question (agentlib/ownermerge.py)

    def owner_merge(self, name: str, issue: int, pull: dict, sha: str, files, entries, writers, held: str = "", there: bool = False) -> str:
        """A change that is green and approved, and that a person must merge:
        when a file of it decides who may approve and two approvals of
        exactly this head are on record, it goes into the owner's question,
        and what this returns says so for its wait. '' for any other, which
        waits as before. It decides nothing about the merge."""
        if not self.stall_on() or name.lower() != self.control.lower() or held or pull.get("draft"):
            return ""
        files = files() if callable(files) else files       # read only for a change that may be theirs
        if not ownermerge.reason_paths(files):
            return ""
        if approvals.refused(self.review_lines, sha):
            return ""
        found, _why = approvals.pair(entries, approvals.settings_of(self.cfg), writers)
        if found is None:
            return ""
        number = pull["number"]
        if stall.laned(self.stall_ok(), name, issue, number, sha) is None:
            self.owner_merges.append(ownermerge.change(name, issue, pull, sha, self.links.url(name, number, "pull") or f"{name}#{number}", files, entries, found, there))
        self.stall_seen[(name, number)] = {"shape": "gate", "step": "lane", "try": 0, "laned": True}
        return "; the owner is asked, and only their own Approve lands it"

    def closed_file(self, name: str, issue: int, pull: dict, path: str, who: str) -> str:
        """A pull request waits for a file that `who` closed for its ticket.
        Nobody else opens it, so it goes into the owner's question, once for
        each ticket and file. Returns what its wait says of that ('' where
        no question can be asked)."""
        if not self.stall_on() or trackeritems.target(self.cfg) is None:
            return ""
        asked = {(repo, number, at) for line in self.tracker_lines if ownermerge.is_question(line["item"].get("key"))
                 for repo, number, _pr, at in ownermerge.files_in(line["item"].get("text"))}
        if (name, issue, path) not in asked:
            self.owner_closed.append(ownermerge.closed_file(name, issue, pull, self.links.url(name, issue) or f"{name}#{issue}", path, who))
        return "; the owner is told once"

    def owner_question(self) -> None:
        """File the day's question for the changes `owner_merge` found and
        the files of `closed_file`, unless today has one already: then they
        go into tomorrow's."""
        where = trackeritems.target(self.cfg)
        key = ownermerge.key_of(self.now.astimezone(self.cfg.tz).date())
        if not (self.owner_merges or self.owner_closed) or where is None or any(line["item"].get("key") == key for line in self.tracker_lines):
            return
        title, text, taken = ownermerge.question(sorted(self.owner_merges, key=lambda c: c["pr"]), sorted(self.owner_closed, key=lambda c: c["pr"]))
        made = trackeritems.item(key, where[1], title, text, ["needs-owner"])
        if made is None:
            self.warnings.append("the owner's question about changes only they may land could not be written")
            return
        self.act("file_tracker_item", f"{len(taken)} finished change(s) only the owner may land, {len(ownermerge.files_in(text))} file(s) a person closed: one question", kind=where[0], source="coordinator:stall",
                 item=made, repo=self.control, number=0)
        for c in taken:
            self.act("stall", f"{c['repo']}#{c['pr']}: {stall.SHAPE_WORDS['gate']}; the owner is asked", repo=c["repo"], number=c["pr"], issue=c["issue"],
                     pr=c["pr"], sha=c["sha"], shape="gate", step="lane", try_=0, tries=self.stall_tries)

    def owner_question_over(self, row: dict, lead: str, done: str) -> dict | None:
        """The update that closes the owner's question once every change in it
        is merged, closed or at another head, and every closed file it told
        of is over (`closed_file_over`); None while one waits. What it holds is read from the line the tick wrote when it filed it."""
        text = next((line["item"].get("text") for line in reversed(self.tracker_lines) if line["item"].get("key") == row.get("key")), "")
        over = []
        for repo, _issue, pr, head in ownermerge.changes_in(text):
            found = self.stall_change_over(repo, pr, head)
            if found is None:
                return None
            over.append(found)
        for told in ownermerge.files_in(text):
            found = self.closed_file_over(*told)
            if found is None:
                return None
            over.append(found)
        if not over:
            return None
        return trackers.update(row["id"], row["project_id"], f"stallover/{row['key']}", " ".join(said for said, _merged in over), (),
                               done if any(merged for _said, merged in over) else "group:cancelled", ghost=lead)

    def closed_file_over(self, repo: str, issue: int, pr: int, path: str) -> tuple | None:
        """(what became of it, whether that is done) once the pull request is
        merged or closed, or nobody keeps the file closed for its ticket any
        more; None while it waits, or while this tick can't tell."""
        item = (self.open_issues.get(repo) or {}).get(issue)
        if repo not in self.open_issues or self.stall_item_reads >= STALL_ITEM_READS:
            return None
        self.stall_item_reads += 1
        try:
            pull = self.gh.pull(self.org, repo, pr)
            if pull.get("state") != "open":
                merged = bool(pull.get("merged_at") or pull.get("merged"))
                return f"{repo}#{pr} was {'merged' if merged else 'closed without a merge'}, so nothing waits here.", merged
            if item is None or controlpaths.person_closed(path, tasks.taken_back(self.gh, self.cfg, repo, item)):
                return None
        except GitHubError:
            return None
        return f"Nobody keeps {path} closed for {repo}#{issue} any more: {repo}#{pr} goes on by itself.", True

    def stall_moved(self, repo: str, issue: int, pr: int, facts: dict, row: dict) -> str:
        """What moved this pull request on since a stall notice (never a
        "Merge it" item) was filed for the head it still has, or ''. On
        2026-12-23 eleven stood on a list nobody worked, though each ticket
        was somewhere the system moves it already."""
        item = (self.open_issues.get(repo) or {}).get(issue)
        if not str(row.get("name") or "").startswith("Builder: ") or item is None or self.cfg.label("builder") in _labels(item):
            return ""
        what = ("its checks finished since" if facts.get("checks") in ("success", "failure") else
                "a ghost's run works on it" if (repo, issue) in self.active_work else
                "it waits for a file to be opened, on the lead's list of stopped work" if (repo, issue) in self.needs_file_holds else
                "it is on the lead's list of stopped work" if (repo, issue) in self.stuck_pulls else "")
        return f"Not needed: {repo}#{pr} goes on without this item; {what}." if what else ""

    def handoff_ticket(self, row: dict, lead: str, done: str) -> dict | None:
        """What the ticket of a builder's hand-off (`builder/<repo>/<n>`)
        says of its card, or None: {"over": the update that closes the card}
        once that ticket is closed, {"wait"} while the ghosts have it again,
        {"wait", "unread"} when a later tick has to look. Closed too while the
        ghosts have the ticket and its ready patches name no file that only a
        person opens: it goes on by itself (planner `patch_ask`, `patch_go`).
        Until 2026-12-23 nobody asked: 21 of 67 such cards stood for a ticket
        already closed or back with a ghost, the lead said yes to ten of
        them, and the next step was a second ticket for the same work. One
        read of a ticket the tick doesn't list as open, at most
        STALL_ITEM_READS a tick; a card whose ticket is still to be read
        waits for it, and nothing is written on it."""
        found = re.fullmatch(r"builder/([A-Za-z0-9._-]{1,45})/([1-9][0-9]{0,8})", self.key_now(row.get("key")))
        if found is None or found[1] not in self.open_issues:
            return None
        repo, number = found[1], int(found[2])
        wait = {"wait": {"kind": "issue", "line": f"issue {repo}#{number} closed"}}
        item = self.open_issues[repo].get(number)
        if item is None:
            if self.handoff_reads >= STALL_ITEM_READS:
                return dict(wait, unread=True)
            self.handoff_reads += 1
            try:
                item = self.gh.issue(self.org, repo, number) or {}
            except GitHubError:
                return dict(wait, unread=True)
        if item.get("state") == "closed":
            finished = (item.get("state_reason") or "completed") == "completed"
            said = (f"Closed with its ticket: {repo}#{number} is closed as done." if finished else
                    f"Closed with its ticket: {repo}#{number} was closed without being done, and what was left of it has a ticket of its own or was given up "
                    "there. Its ready patch, if it had one, stays on that ticket.")
            return {"over": trackers.update(row["id"], row["project_id"], f"handoffover/{repo}/{number}", said,
                                            self.links.of(repo, number),
                                            done if finished else "group:cancelled", ghost=lead)}
        if (item.get("user") or {}).get("login") == self.cfg.bot_login:
            # Filed by the system, so only who may write here has changed it since: what the card's new ticket asks.
            words = str(item.get("body") or "").replace("\r\n", "\n")
            for source in trackers.SOURCES:
                words = words.split(f"\n---\n{source.footer_start}", 1)[0]          # never its footer: the new ticket gets its own
            self.handoff_first[row["id"]] = (str(item.get("title") or ""), words.strip())
        labels = {str(label.get("name") if isinstance(label, dict) else label) for label in item.get("labels") or []}
        mine = {self.cfg.label("ready"), self.cfg.label("working")} & labels and self.cfg.label("builder") not in labels
        if mine and self.unstick_policy is not None:
            left = self.ready_patches_of(repo, number)
            paths = list(dict.fromkeys(p["path"] for entry in left for p in entry["patches"]))
            if paths and not self.patch_sides(repo, paths, self.patch_engine(repo, number))[0]:
                # Only a file that a person alone opens keeps such a card (planner `handle_ready_patches`).
                return {"over": trackers.update(row["id"], row["project_id"], f"handoffgoes/{repo}/{number}",
                                                f"Not needed: {repo}#{number} goes on by itself. VECTOR may open {', '.join(paths)} for it, and the ghost's "
                                                "next run finishes the change with its patch in hand.", self.links.of(repo, number), "group:cancelled", ghost=lead)}
            started = self.unstick_start(repo, number)
            if not left and started and (filed := _time(row.get("created_at"))) and started["at"] > filed:
                return {"over": trackers.update(row["id"], row["project_id"], f"handoffgoes/{repo}/{number}",
                                                f"Not needed: the lead started {repo}#{number} again, and it goes on by itself.", self.links.of(repo, number),
                                                "group:cancelled", ghost=lead)}
        return wait if mine else None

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
        if wait is not None and wait.get("kind") == "review" and not any(r == name and n == pr for r, n, _sha in self.active_review):
            # No reviewer run alive: not "queued or in progress" (another company's ticket read so for 3.4 h, 2026-12-09).
            why = prompts.one_line(str(wait.get("why") or ""), 160)
            if "asked again at" in why or "waiting before retrying" in why or "trying again" in why:
                return f"{stall.MOVERS['review']}: {why}"
            return f"the review is stuck: no reviewer run alive ({why})"
        if wait is not None and wait.get("kind") == "needs-file" and ownermerge.CLOSED in str(wait.get("why") or ""):
            return "the person who closed a file it needs"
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
        self.owner_question()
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
