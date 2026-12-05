"""The lead's moves on stopped tickets, in the planner (agentlib/unstick.py;
docs/lead.md, "Moving stopped work on").

A mixin of the planner's `_Planner`, like keepplan.py: it reads what the
planner already loaded (the open issues, the stuck pull requests it saw, the
ledgers, the lead's requests), decides by code, and changes nothing itself:
what it decides is an `unstick` action for act.py, which writes the Unstick
line first and then the change.

    unstick_cards  the stopped tickets the lead may move: labelled stuck (on
                   the issue or on its pull request), stopped by the tick for
                   a reason the lead takes (agentlib/unstick.py `classify`),
                   not the owner's under triage, not parked on a waits-on line;
                   and a ticket waiting in a class no one has (agentlib/held.py
                   `who` nobody: `unowned_waits`), unchanged for `age_hours`,
                   as `aged` (docs/sessions.md, "The question a card asks")
    unstick_check  the lead's moves (requests of kind `unstick`), each checked
                   by code: still stopped for that reason, a move allowed for
                   it, its words of the right shape, within the caps
    unstick_queue  the cards due for the lead (not offered in `every_hours`),
                   with what stopped them and the reviewer's last findings,
                   for the status feed's `for_unstick`
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta

from . import effectivescope, scopeanchor, scopereconcile, ladder, task as tasks
from . import grants as grants_mod, groom as groom_mod, held as held_mod, markers, policy as policies, prompts, trackeritems, triage, unstick
from .github import GitHubError

MAX_READS = 16                    # stopped tickets whose stop is read (their comments) a tick (8 until 3 Dec 2026, the related change)
LADDER_READS = 12                 # more of them, for the hand-off ladder (agentlib/ladder.py): lowest rung first
MAX_QUEUE = 12                    # cards the feed offers the lead at once (feed.FOR_UNSTICK; 4 until 3 Dec 2026, the related change)
STUCK_READS = 40                  # stuck tickets whose label time the day's measure reads a tick
TEXT = 1200
FINDINGS = 6


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return ((item or {}).get(key) or {}).get("login") or ""


class Unsticking:
    def unstick_init(self) -> None:
        self.unstick_lines: list[dict] = []
        self.unstick_requests: list[dict] = []
        self.unstick_queue: list[dict] = []
        # Pull requests labelled stuck, by their issue (handle_pull): {(repo, issue): pr}.
        self.stuck_pulls: dict = {}
        # Blocked tickets the lead moves on, by why (handle_issue, parked_turn):
        # `blocked` (the agent could not do it as asked, or its question ended
        # unanswered) or `declined` (VECTOR declined what it asked).
        self.unstick_hints: dict = {}
        # Tickets the pre-flight holds for a gated engine path or an existing test (handle_issue,
        # planner `preflight_hold`): {(repo, issue): {path, why, epoch}}. VECTOR opens it or re-scopes.
        self.needs_file_holds: dict = {}
        self._unstick_cards: dict | None = None
        self._unstick_reads = 0
        self._ladder_reads = 0

    @property
    def unstick_policy(self):
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        return getattr(policy, "unstick", None) if policy is not None else None

    def unstick_ok(self) -> list[dict]:
        """The Unstick lines that count (the run check every ledger line is held to)."""
        return [line for line in self.unstick_lines if self.lead_line_ok(line)]

    def unstick_start(self, repo: str, number: int) -> dict | None:
        """The newest Unstick line that started this issue again (a restart
        move on the issue itself): what makes the bot's start label count
        (planner `label_counts`), as a Choices line does."""
        found = [line for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["move"] in unstick.RESTARTS
                 and line["where"] == "issue"]
        return found[-1] if found else None

    def unstick_pr_restart(self, repo: str, number: int):
        """When the lead last started this ticket's pull request again (a
        restart move on the pull request), or None: its starts count from
        then (planner `fix_or_stuck`)."""
        found = [line["at"] for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["move"] in unstick.RESTARTS
                 and line["where"] == "pr" and line["at"] is not None]
        return found[-1] if found else None

    def unstick_rescoped(self, repo: str, number: int) -> bool:
        """The latest trusted issue decision supplies a narrower acceptance.
        Its previous stop class does not change that scope. This only avoids
        holding on the old text; it grants no file and the checks still judge it."""
        found = [line for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["where"] == "issue"]
        return bool(found and found[-1]["move"] == "narrow" and found[-1]["done_when"])

    def unstick_reset_at(self, repo: str, number: int):
        """When the lead's one reset of this ticket's review count was made,
        or None (agentlib/reviewcap.py counts reviews after it)."""
        found = [line["at"] for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["reset"]]
        # The newest: each rung of the hand-off ladder starts the count again (agentlib/ladder.py).
        return found[-1] if found else None

    # ------------------------------------------------------------ the cards

    def stop_words(self, repo: str, number: int) -> str:
        """The newest "Needs a person" comment the bot wrote on this issue or
        pull request: the tick's own words for why it stopped ('' if none)."""
        comments = self.gh.comments(self.org, repo, number)
        mine = sorted((c for c in comments if _login(c) == self.cfg.bot_login and ("Needs a person" in str(c.get("body") or "")
                                                                                   or str(c.get("body") or "").startswith(unstick.BLOCKED_WORDS)
                                                                                   or str(c.get("body") or "").startswith(unstick.ESCALATED_WORDS))),
                      key=lambda c: str(c.get("created_at") or ""))
        return str(mine[-1].get("body") or "") if mine else ""

    def refiled(self, repo: str, item: dict) -> bool:
        """Is this ticket one a drop filed again? Its text says so, or its
        title is one a drop filed (the Unstick ledger)."""
        if unstick.REFILED_RE.search(str(item.get("body") or "")):
            return True
        title = " ".join(str(item.get("title") or "").split()).casefold()
        return bool(title) and any(line["move"] == "drop" and line["refile"] and line["title"].casefold() == title for line in self.unstick_ok())

    def unstick_cards(self, wanted=None, ladder_first: bool = False) -> dict:
        """{card: facts} for the stopped tickets the lead may move. `wanted`:
        only these cards are read (a request's), else as many as MAX_READS
        allows, those not offered for longest first. `ladder_first`: the
        hand-off ladder's own read (`ladder_pass`): only tickets labelled
        stuck, the lowest rung first, within LADDER_READS of its own (2 Dec
        2026: the first tick after the ladder read only 8 stopped tickets, all
        never offered before, and none of the 25 stuck ones climbed)."""
        if self._unstick_cards is not None and wanted is None and not ladder_first:
            return self._unstick_cards
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        if policy is None or policy.triage is None:
            return {}
        stuck, blocked = self.cfg.label("stuck"), self.cfg.label("blocked")
        offered = {}
        for line in self.unstick_ok():
            offered[line["card"]] = line["at"]
        found = []
        unowned = self.unowned_waits()
        for repo in sorted(self.open_issues):
            for number, item in sorted(self.open_issues[repo].items()):
                pr = self.stuck_pulls.get((repo, number), 0)
                labels = _labels(item)
                hint = self.unstick_hints.get((repo, number)) if blocked in labels else None
                if (repo, number) in self.needs_file_holds:
                    hint = "needs_file"
                if not hint and stuck not in labels and not pr and (repo, number) in unowned and self.aged(item):
                    # A card that waits on nobody (the related change): VECTOR is its owner, as for a stop with no mover.
                    hint = "aged"
                card = f"{repo}#{number}"
                if wanted is not None and card not in wanted:
                    continue
                if groom_mod.waits_on(str(item.get("body") or "")):
                    # Parked on its waits-on lines: not a stop, unless the only ones that
                    # do not hold are words no one in the system owns, unchanged for
                    # `age_hours` (docs/lead.md, "Moving stopped work on"), and not lifted.
                    unmet = self.parked_on(item.get("body"), repo, number)
                    if not unmet or any(w["kind"] not in unstick.FREE_WAITS for w in unmet) or not self.aged(item):
                        continue
                    hint = "free_wait"
                elif stuck not in labels and not pr and not hint:
                    continue
                if ladder_first and (hint or (stuck not in labels and not pr)):
                    continue
                kind = self.keep_kind(repo, number)
                if triage.stuck_lane(policy, kind, item.get("title") or "", repo)[0] == triage.OWNER:
                    continue                     # the owner's kind of decision: his card, as before
                found.append((offered.get(card) is not None, card, repo, number, item, pr, kind, hint))
        # Never moved first, then in an order that turns every ten minutes (decided 2026-12-02: in name
        # order the same four cards were offered every tick while VECTOR had not moved them, and the rest
        # never reached it). The lead reads each card once a window, so a turning order reaches them all.
        turn = int(self.now.timestamp()) // 600
        if ladder_first:
            # The lowest rung first: what code moves on (rungs 1 and 2, then a builder) before what waits for VECTOR.
            rungs = {f[1]: ladder.rung_of(ladder.rung_lines(self.unstick_ok(), f[2], f[3])) for f in found}
            found.sort(key=lambda f: (rungs[f[1]], hashlib.sha256(f"{turn}|{f[1]}".encode()).hexdigest()))
        else:
            found.sort(key=lambda f: (f[0], hashlib.sha256(f"{turn}|{f[1]}".encode()).hexdigest()))
        out = {}
        for _seen, card, repo, number, item, pr, kind, hint in found:
            if ladder_first:
                if self._ladder_reads >= LADDER_READS:
                    break
                self._ladder_reads += 1
            else:
                if self._unstick_reads >= MAX_READS:
                    break
                self._unstick_reads += 1
            held = self.needs_file_holds.get((repo, number)) if hint == "needs_file" else None
            try:
                words = (f"Held before a start: a ghost needs {held['path']} opened ({held['why']})." if held
                         else self.stop_words(repo, pr or number))
            except GitHubError as error:
                self.warnings.append(f"{card}: its stop could not be read ({error.status}); the lead is offered it later")
                continue
            klass = hint or unstick.classify(words)
            if not klass and self.aged(item):
                # A stop the lead has no class for (a person's own stuck label, no checks
                # ever ran, an edit after the hand-over), with no mover and no change for
                # `age_hours`: the lead gives it one (decided 2026-12-02).
                klass = "aged"
            if not klass:
                continue
            if klass == "too_large" and self.split_policy() is not None and not any(
                    l["repo"] == repo and l["issue"] == number and l["key"].startswith("large/") and l["outcome"] == "person" and self.lead_line_ok(l)
                    for l in getattr(self, "split_lines", [])):
                continue                     # the size check cuts it first (sizeplan `large_gate`); the lead only when it could not
            mine = [l for l in self.unstick_ok() if l["card"] == card]
            restarts = len([l for l in mine if unstick.counts_as_restart(l)])
            other = "claude" if self.written_by(repo, number) == "gpt" else "gpt"
            free = other == "claude" or not self.gpt_ready()
            out[card] = {"card": card, "repo": repo, "issue": number, "pr": pr, "where": "pr" if pr else "issue", "class": klass, "kind": kind,
                         "title": str(item.get("title") or "")[:200], "text": " ".join(str(item.get("body") or "").split())[:TEXT],
                         "stop": prompts.one_line(words.split("Needs a person", 1)[0], 600), "labels": sorted(l for l in _labels(item) if isinstance(l, str)),
                         "restarted": restarts > 0, "refiled": self.refiled(repo, item),
                         "writer": self.written_by(repo, number), "other_writer": other, "path": held["path"] if held else "",
                         "epoch": held["epoch"] if held else "",
                         "moves": (("narrow", "drop") if klass in ladder.CLASSES and self.ladder_on()
                                   # The hand-off ladder's rung 3 (agentlib/ladder.py): VECTOR narrows, splits or re-scopes.
                                   else unstick.allowed(restarts, free, klass))}
            out[card].update(task_card=card, task_at=markers.iso(self.now),
                             task_hash=tasks.read(self.gh, self.cfg, repo, item, self.now, self.tracker_vouch(repo, number)).fingerprint)
        if wanted is None and not ladder_first:
            self._unstick_cards = out
        return out

    def unowned_waits(self) -> set:
        """{(repo, number)} of this tick's waits that no one has: a wait whose
        class (agentlib/held.py) is no one's, the card the store says waits on
        nobody. Not one in no lane (left alone, a trial's)."""
        return {(w.get("repo"), w.get("number")) for w in getattr(self, "waiting", None) or []
                if isinstance(w, dict) and w.get("kind") not in ("ignored", "trial")
                and held_mod.who_of(held_mod.classify(w.get("kind"), w.get("why"))) == "nobody"}

    def aged(self, item: dict) -> bool:
        """No change on the ticket for `unstick.age_hours` (its own updated time)."""
        rules = self.unstick_policy
        try:
            updated = markers.parse_time(item.get("updated_at"))
        except (TypeError, ValueError):
            return False
        return rules is not None and self.now - updated >= timedelta(hours=getattr(rules, "age_hours", 6))

    def lifted(self, repo: str, number: int) -> bool:
        """Did the lead lift this ticket's free-text waits (an Unstick `rule` on
        a `free_wait`)? Then they hold no more (planner `parked_on`)."""
        return any(l["repo"] == repo and l["issue"] == number and l["class"] == "free_wait" and l["move"] == "rule" for l in self.unstick_ok())

    def findings(self, repo: str, number: int) -> list:
        """The reviewer's last findings on this ticket: what it objected to."""
        rejected = [e for e in self.verdicts(repo, number) if (e.verdict == "request_changes" and e.error not in markers.PRE_GATE_ERRORS)
                    or (e.verdict == "approve" and e.risk != "low")]
        return [prompts.one_line(r, 200) for e in rejected[-3:] for r in e.reasons[:2] if str(r).strip()][-FINDINGS:]

    # ------------------------------------------------------------ the lead's moves

    def unstick_answer(self, request: dict, rule: str) -> None:
        if not request.get("_answered"):
            request["_answered"] = True
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": f"unstick.{rule}", "repo": "", "issue": 0})

    def unstick_check(self, request: dict) -> None:
        """One move of the lead's, checked by code and answered once."""
        rules = self.unstick_policy
        if rules is None:
            return self.unstick_answer(request, "off")
        match = unstick.KEY_RE.fullmatch(request["key"])
        card_id = f"{match.group(1)}#{match.group(2)}" if match else ""
        if any(line["request"] == request["request_id"] for line in self.unstick_lines):
            return self.unstick_answer(request, "recorded")
        if any(a["type"] == "unstick" and a["card"] == card_id for a in self.actions):
            return self.unstick_answer(request, "moved")
        card = self.unstick_cards(wanted={card_id}).get(card_id) if card_id else None
        if card is None:
            return self.unstick_answer(request, "gone")
        # VECTOR's own moves only: the ladder's rungs are the tick's, bounded by the ladder itself.
        today = len([l for l in self.unstick_lines if self.now - l["at"] < timedelta(days=1) and l.get("request")])
        this_tick = len([a for a in self.actions if a["type"] == "unstick" and a.get("request_id")])
        if this_tick >= rules.per_tick or today + this_tick >= rules.per_day:
            self.warnings.append(f"the lead's move on {card_id} waits: {rules.per_tick} a tick, {rules.per_day} a day")
            return                                  # no answer: a later tick decides it
        move = request["decision"]
        if move not in card["moves"]:
            return self.unstick_answer(request, "not-allowed")
        fields, problem = unstick.parse_body(move, request["body"], groom_mod.done_shape)
        if fields is None:
            self.warnings.append(f"{card_id}: the lead's move was refused ({problem})")
            return self.unstick_answer(request, "refused")
        if move == "narrow":
            cutoff = unstick.task_cutoff(fields, card_id, self.now)
            item = self.gh.issue(self.cfg.org, card["repo"], card["issue"])
            if cutoff is None or tasks.read(self.gh, self.cfg, card["repo"], item, self.now,
                                            self.tracker_vouch(card["repo"], card["issue"])).fingerprint != fields["task_hash"]:
                return self.unstick_answer(request, "task-changed")
        if self.unstick_move(card, move, fields, request["request_id"]) is False:
            return self.unstick_answer(request, "scope-held")
        return self.unstick_answer(request, move)

    def unstick_move(self, card: dict, move: str, fields: dict, request_id: str) -> bool | None:
        """The `unstick` action (and, for a drop, the narrower item for the
        tracker). The review count is reset with a restart only when the
        reviews stopped it, and only once per ticket (the lead's one reset)."""
        repo, number = card["repo"], card["issue"]
        reset = move in unstick.RESTARTS and card["class"] in ("review_cap", "turned_down") and self.unstick_reset_at(repo, number) is None
        if move == "narrow":
            try:
                pulls = self.gh.pulls_for_branch(self.org, repo, markers.branch_for(number), state="open")
                if pulls:
                    if len(pulls) != 1:
                        raise effectivescope.ScopeError("same-head review needs one unambiguous open pull request")
                    pull = self.gh.pull(self.org, repo, int(pulls[0]["number"]))
                    epoch = next((line["epoch"] for line in reversed(self.run_lines)
                                  if line["repo"] == repo and line["issue"] == number and line["kind"] == "start"
                                  and self.item(repo, number, line["epoch"]).task == fields["task_hash"]), "")
                    target = scopeanchor.Target.parse({"repo": repo, "issue": number, "pr": int(pull["number"]),
                                                       "head": (pull.get("head") or {}).get("sha"), "task_hash": fields["task_hash"], "epoch": epoch})
                    runs = tuple(run["id"] for run in self.failed_reviews.get((repo, target.pr, target.head), []))
                    anchor = scopeanchor.discover(self.gh, self.cfg, target, runs)
                    receipt = scopereconcile.make(self.gh, self.cfg, target, anchor, card["card"], request_id, fields)
                    scopereconcile.validate(self.gh, self.gh, self.cfg, receipt, fields)
                    fields = {**fields, "reconcile": receipt.document()}
                    card = {**card, "where": "issue", "pr": target.pr}
                    reset = False
            except (effectivescope.ScopeError, GitHubError) as error:
                self.wait(repo, card["pr"] or number, "scope", f"same-head review held: {error}")
                return False
        refile, gave_up, writer = None, False, ""
        if move == "drop":
            where = trackeritems.target(self.cfg)
            if card["refiled"]:
                gave_up = True
            elif where is not None:
                kind, project = where
                text = (f"{fields['why']}\n\nDone when: {fields['done_when']}\n\n"
                        f"Re-filed by VECTOR from {repo}#{number} (\"{prompts.one_line(card['title'], 120)}\"), which was dropped after it stopped: "
                        f"{prompts.one_line(card['stop'], 300)}")[:trackeritems.MAX_TEXT_CHARS]
                made = trackeritems.item(unstick.refile_key(repo, number), project, fields["title"], text, [])
                if made is not None:
                    refile = made["key"]
                    self.act("file_tracker_item", f"the lead dropped {repo}#{number} and files it again narrower", kind=kind, source="lead:unstick",
                             item=made, repo=self.control, number=0)
        follow = ""
        if move != "drop" and fields["title"]:
            # A follow-up the lead names with its ruling or narrowing (what is
            # out of this ticket's scope but still wanted): its own item. With
            # a `narrow` it is the rest of the ticket (the split): its "Done
            # when" is the narrowed ticket's, so the rest gets its own when it
            # is groomed. One key per follow-up the ticket has had.
            where = trackeritems.target(self.cfg)
            if where is not None:
                kind, project = where
                before = len([l for l in self.unstick_ok() if l["card"] == card["card"] and l["move"] != "drop" and l["title"]])
                source = f"{repo}#{number} (\"{prompts.one_line(card['title'], 120)}\")"
                text = (f"{fields['why']}\n\nThe rest of {source}, which VECTOR narrowed when it stopped, to: {fields['done_when']} "
                        "That \"Done when\" is the narrowed ticket's, not this item's." if move == "narrow" else
                        f"{fields['why']}\n\nDone when: {fields['done_when']}\n\nA follow-up VECTOR filed from {source} when it stopped."
                        )[:trackeritems.MAX_TEXT_CHARS]
                made = trackeritems.item(unstick.refile_key(repo, number, follow=before + 1), project, fields["title"], text, [])
                if made is not None:
                    follow = fields["title"]
                    self.act("file_tracker_item", f"the lead files a follow-up of {repo}#{number}", kind=kind, source="lead:unstick", item=made,
                             repo=self.control, number=0)
        if move == "writer":
            writer = card["other_writer"]
            fields = {**fields, "writer": writer}
        if move == "open":
            # VECTOR's grant (agentlib/grants.py `by=lead`): one file, this labelling, its reason; the Unstick line
            # below records the move with the same reason.
            if not card.get("path") or grants_mod.grantable(card["path"], repo, self.control, "lead"):
                self.warnings.append(f"{card['card']}: the lead's open was refused: {card.get('path') or 'no file'} cannot be opened by a grant")
                return
            self.act("grant", f"VECTOR opens {card['path']} for {repo}#{number}", repo=repo, issue=number, epoch=card["epoch"], path=card["path"],
                     reason=fields["why"], by="lead")
        line = unstick.words(move, fields, writer={"gpt": "GPT", "claude": "Claude"}.get(writer, ""), refiled=fields["title"] if refile else "",
                             gave_up=gave_up, follow=follow, path=card.get("path") or "")
        self.act("unstick", f"the lead: {move} on {repo}#{number} ({card['class']})", repo=repo, number=card["pr"] or number, issue=number,
                 card=card["card"], klass=card["class"], move=move, reset=reset, where=card["where"], pr=card["pr"], request_id=request_id,
                 fields=fields, refile=refile, gave_up=gave_up, writer=writer, labels=card["labels"], line=line)

    # ------------------------------------------------------------ the queue

    def unstick_offer(self) -> None:
        """The cards due for the lead, for the status feed's `for_unstick`:
        not offered in `every_hours` (no line, no move this tick), those never
        offered first. At most MAX_QUEUE."""
        rules = self.unstick_policy
        if rules is None:
            return
        when = unstick.window(self.now, rules.every_hours)
        moved = {a["card"] for a in self.actions if a["type"] == "unstick"}
        for card in list(self.unstick_cards().values())[:MAX_QUEUE]:
            if card["card"] in moved:
                continue
            reviews = self.reviews_used(card["repo"], card["issue"])
            self.unstick_queue.append({
                "key": unstick.key(card["repo"], card["issue"], when), "card": card["card"], "class": card["class"], "title": card["title"],
                **{key: card[key] for key in unstick.TASK_FIELDS},
                "text": card["text"], "stop": card["stop"], "findings": self.findings(card["repo"], card["issue"]),
                "reviews": {"used": reviews[0], "cap": reviews[1]} if reviews else None,
                "starts": len(markers.work_item(self.run_lines or [], card["repo"], card["issue"], "0").starts),
                "writer": card["writer"], "moves": list(card["moves"]), "refiled": card["refiled"]})

    def stuck_over_day(self) -> int:
        """The ladder's measure (to none over a week): open tickets
        and pull requests whose stuck label went on more than a day ago, by
        their events (2 Dec 2026: counting by a ticket's own updated time read
        0 while 25 were stuck, each touched since). At most STUCK_READS read a
        tick; one that cannot be read is not counted."""
        stuck = self.cfg.label("stuck")
        targets = sorted({(repo, number) for repo, items in self.open_issues.items() for number, item in items.items() if stuck in _labels(item)}
                         | {(repo, pr) for (repo, _issue), pr in self.stuck_pulls.items()})
        old = 0
        for repo, number in targets[:STUCK_READS]:
            try:
                events = self.gh.issue_events(self.org, repo, number)
            except GitHubError:
                continue
            times = [e.get("created_at") for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == stuck]
            try:
                on = max(markers.parse_time(t) for t in times if t) if times else None
            except (TypeError, ValueError):
                on = None
            old += on is not None and self.now - on > timedelta(days=1)
        return old

    def unstick_report(self) -> dict | None:
        """For the status feed and the founders' brief: the lead's moves of
        the last 24 hours, counted by move, a `notice` when the number is
        unusual (most of the day's allowance used, or ten resets or more: a
        notice, never a cap), and what it gave up on in the last 7 days."""
        if self.unstick_policy is None:
            return None
        lines = self.unstick_ok()
        day = [l for l in lines if self.now - l["at"] < timedelta(days=1)]
        mine = [a for a in self.actions if a["type"] == "unstick"]
        counts = {m: len([l for l in day if l["move"] == m]) + len([a for a in mine if a["move"] == m]) for m in unstick.MOVES}
        gave_up = [{"card": l["card"], "why": l["why"], "at": markers.iso(l["at"])} for l in lines
                   if l["move"] == "drop" and not l["refile"] and self.now - l["at"] < timedelta(days=7)]
        # VECTOR's own moves and resets, for the notice: the ladder's rungs are the tick's (agentlib/ladder.py).
        lead_day = [l for l in day if l.get("request")]
        resets = len([l for l in lead_day if l["reset"]]) + len([a for a in mine if a["reset"] and a.get("request_id")])
        total = len(lead_day) + len([a for a in mine if a.get("request_id")])
        notice = (f"VECTOR moved {total} stopped tickets in a day, near its allowance of {self.unstick_policy.per_day}" if total * 5 >= self.unstick_policy.per_day * 4
                  else f"VECTOR reset {resets} tickets' review counts in a day" if resets >= 10 else None)
        if notice:
            self.warnings.append(f"unusual: {notice}")
        old = self.stuck_over_day()
        return {"day": counts, "resets_day": resets, "notice": notice, "gave_up": gave_up[-20:], "stuck_over_day": old,
                # For the lead: after this long, an undecided question goes ahead on the ghost's own pick.
                "pick_after_hours": getattr(self.unstick_policy, "pick_after_hours", 2)}

    def handle_unstick(self) -> None:
        if self.unstick_policy is None:
            for request in self.unstick_requests:
                self.unstick_answer(request, "off")
            return
        # The hand-off ladder first (agentlib/ladder.py): what climbs by code this tick is not offered.
        self.ladder_pass()
        for request in self.unstick_requests:
            self.unstick_check(request)
        self.unstick_offer()
