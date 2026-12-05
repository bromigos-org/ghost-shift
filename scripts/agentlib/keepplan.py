"""The card keeper in the planner (agentlib/keeper.py; docs/lead.md, "Keeping
the cards true").

A mixin of the planner's `_Planner`, like sizeplan.py: it reads what the
planner already loaded (the open issues, the ledgers, the tracker's
document, the lead's requests), decides by code, and changes nothing itself:
what it decides is a `keep` action for act.py, which writes the Keeper line
first and then the change.

    keep_cards     the owner's cards: open GitHub issues stopped on him
                   (stuck, blocked) or waiting for his yes (filed, not
                   started), and the tracker's items in his lane or his
                   intake, each with what the keeper reads
    keep_facts     what moves a card with no model, every tick: its tracker
                   item was closed while its issue stayed open; a person
                   took it (assigned to someone who is not the owner)
    keep_requests  the lead's readings (requests of kind `keep`), each
                   checked by code: the card is still the owner's and open,
                   a `done` cites a pull request that is merged and newer
                   than the card, an `agent` card is not the owner's under
                   policy.yml, an `owner` line names an action and where, a
                   `not_yet` line what it waits for; within the caps
    keep_settles   a ghost's merged pull request whose receipt says "Also
                   settles: repo#n": each claim checked by code
                   (keeper.settles_check) and, when it holds, the card
                   settled with the merge as evidence
    keep_queue     the cards due for a reading (not read in `every_hours`,
                   untouched `stale_days` first), with the merged pull
                   requests most likely to have settled each, for the
                   status feed's `for_keeper`, which the lead reads
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import keeper, markers, ownerlane, policy as policies, prompts, triage
from .github import GitHubError

# A card on the coordinator's lane this long without a change goes to the
# lead's reading, with the coordinator's standing rules as its basis.
COORDINATOR_QUIET = timedelta(hours=24)
COORDINATOR_BASIS = ("the coordinator's standing rules: docs/decisions in the control repository (and each project's own decisions folder, "
                     "projects.yml `decisions`)")
RULE_PER_TICK = 20                # cards the owner's-lane rule moves in one tick
FACTS_PER_TICK = 10               # cards moved by a fact in one tick (a closed tracker item, a person who took it)
MAX_QUEUE = 8                     # cards the feed asks the lead to read at once (6 until 2026-12-02; policy.yml keep.per_tick is 8)
EVIDENCE_DAYS = 14                # merged pull requests offered as what may have settled a card
MAX_EVIDENCE_PULLS = 50
TEXT = 1200
SETTLES_DAYS = 3                  # the ghosts' pull requests merged this recently are read for "Also settles"
SETTLES_PER_TICK = 5              # cards settled by those claims in one tick
MAX_SETTLES_PULLS = 30


def open_parts(item: dict) -> int:
    """How many of an issue's sub-issues are still open (GitHub's
    `sub_issues_summary`), 0 when it has none or the field is missing. A
    parent with open parts waits on them: no one's card."""
    summary = item.get("sub_issues_summary") if isinstance(item.get("sub_issues_summary"), dict) else {}
    total, done = summary.get("total"), summary.get("completed")
    return max(0, total - done) if isinstance(total, int) and isinstance(done, int) else 0


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return ((item or {}).get(key) or {}).get("login") or ""


def _plain(html: str) -> str:
    """An item's description as lines of plain text (a heading, a paragraph
    or a list item each a line), for the lines that say whose it is."""
    import html as html_mod
    text = re.sub(r"<(?:/?(?:h[1-6]|p|li|br|div|ul|ol)\b)[^>]*>", "\n", html)
    return html_mod.unescape(re.sub(r"<[^>]+>", "", text))


class KeepCards:
    def keep_init(self) -> None:
        # The Keeper ledger's lines (agentlib/keeper.py), the lead's
        # readings this tick, and the cards it is asked to read.
        self.keep_lines: list[dict] = []
        self.keep_requests: list[dict] = []
        self.keeper_queue: list[dict] = []
        self._keep_cards: list[dict] | None = None

    @property
    def keep_policy(self):
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        return policy.keep if policy is not None else None

    def keep_latest(self) -> dict:
        """{card: its newest line that checks out}."""
        return keeper.latest([line for line in self.keep_lines if self.lead_line_ok(line)])

    # ------------------------------------------------------------ the cards

    def keep_kind(self, repo: str, issue: int) -> str:
        kinds = [((line.get("scope") or {}).get("kind")) for line in self.lead_lines if line["repo"] == repo and line["issue"] == issue]
        kinds += [line["block"]["kind"] for line in self.ghost_lines if line["repo"] == repo and line["issue"] == issue]
        return next((k for k in kinds if isinstance(k, str) and k), "")

    def keep_cards(self) -> list[dict]:
        """The owner's cards as the planner knows them this tick, each:
        {card, source (github|plane), title, text, kind, labels, created_at,
        updated_at, lane_now (needs_you|proposed), assignees, and repo,
        issue for an issue; item, project, intake for a tracker item}. A
        card the keeper handed on (its newest line `agent`) is not one."""
        if self._keep_cards is not None:
            return self._keep_cards
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        cfg, out = self.cfg, []
        stuck, blocked, filed = cfg.label("stuck"), cfg.label("blocked"), cfg.label("filed")
        moving = {cfg.label(k) for k in ("ready", "working", "stuck", "blocked")}
        held = {(repo, issue) for (repo, issue) in self.plane_pulls}
        # A ticket the size check split waits on its parts: no one's card
        # (decided 2026-12-01; feed.py shows it as "Split").
        held |= {(line["repo"], line["issue"]) for line in getattr(self, "split_lines", None) or []
                 if line.get("outcome") == "split" and self.lead_line_ok(line)}
        held |= {(repo, number) for repo, issues in self.open_issues.items() for number, item in issues.items() if open_parts(item)}
        latest = self.keep_latest()
        for repo in sorted(self.open_issues):
            for number, item in sorted(self.open_issues[repo].items()):
                labels = _labels(item)
                card = f"{repo}#{number}"
                if stuck in labels or blocked in labels:
                    lane_now = "needs_you"
                    kind = self.keep_kind(repo, number)
                    if policy is not None and policy.triage is not None and triage.stuck_lane(policy, kind, item.get("title") or "", repo)[0] != triage.OWNER:
                        continue
                elif filed in labels and not labels & moving and (repo, number) not in held:
                    lane_now = "proposed"
                    kind = self.keep_kind(repo, number)
                    if triage.lane_of_labels(labels) not in ("", triage.OWNER):
                        continue
                else:
                    continue
                last = latest.get(card)
                if last and last["verdict"] == "agent":
                    continue
                out.append({"card": card, "source": "github", "repo": repo, "issue": number, "title": str(item.get("title") or "")[:200],
                            "why": ownerlane.why_lines(str(item.get("body") or "")), "text_read": True,
                            "steps": ownerlane.has_steps(str(item.get("body") or "")),
                            "text": " ".join(str(item.get("body") or "").split())[:TEXT], "kind": kind, "labels": sorted(l for l in labels if isinstance(l, str)),
                            "created_at": item.get("created_at"), "updated_at": item.get("updated_at"), "lane_now": lane_now,
                            "assignees": sorted(str(a.get("login") or "") for a in item.get("assignees") or [] if isinstance(a, dict))})
        doc = self.docs.get("plane") or {}
        if isinstance(doc, dict) and doc.get("keep") is True:
            from . import groom as groom_mod
            for project in doc.get("projects") or []:
                found = project.get("keep") if isinstance(project, dict) else None
                if not isinstance(found, dict) or not isinstance(project.get("id"), str):
                    continue
                for row in found.get("cards") or []:
                    if not isinstance(row, dict) or not keeper.card_ok(str(row.get("ref") or "")) or not isinstance(row.get("id"), str):
                        continue
                    last = latest.get(row["ref"])
                    if last and last["verdict"] == "agent":
                        continue
                    html = row.get("description_html")
                    text = ""
                    if isinstance(html, str):
                        fields = groom_mod.parse_text(str(row.get("name") or ""), html)
                        text = " ".join(" ".join(str(fields.get(k) or "") for k in ("what", "why", "if_accepted", "details")).split())
                    labels = [l for l in row.get("labels") or [] if isinstance(l, str)]
                    plain = _plain(html) if isinstance(html, str) else ""
                    out.append({"card": row["ref"], "source": "plane", "item": row["id"], "project": project["id"], "intake": row.get("intake") is True,
                                "why": ownerlane.why_lines(plain), "steps": ownerlane.has_steps(plain),
                                "title": str(row.get("name") or "")[:200], "text": text[:TEXT], "text_read": isinstance(html, str),
                                "kind": next((l for l in labels if policy is not None and l in policy.never_kinds), ""), "labels": sorted(labels),
                                "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
                                "lane_now": "proposed" if row.get("intake") is True else "needs_you",
                                "assignees": [a.get("id") for a in row.get("assignees") or [] if isinstance(a, dict) and not a.get("bot")]})
        # The coordinator's lane, a day quiet (the coordinator, 2026-12-02: what
        # waits on the coordinator for more than a day goes to VECTOR, with the
        # coordinator's standing rules as its basis). The lead reads each like
        # an owner's card; its `agent` hands it to the ghosts' queue.
        seen = {card["card"] for card in out}
        for card in self.coordinator_cards():
            updated = keeper._time(card.get("updated_at"))
            last = latest.get(card["card"])
            if card["card"] in seen or (last and last["verdict"] == "agent" and not card.get("builder_handoff")) \
                    or updated is None or self.now - updated < COORDINATOR_QUIET:
                continue
            out.append({**card, "basis": COORDINATOR_BASIS})
        self._keep_cards = out
        return out

    def coordinator_cards(self) -> list[dict]:
        """The tracker's items on the coordinator's lane, as cards (source
        plane) for "Also settles" only (docs/lead.md, "Also settles"): a
        ghost's merged pull request that says it also settles one closes it
        once code checked the claim. Nothing else of the keeper reads them."""
        from . import groom as groom_mod, trackers
        source = trackers.by_kind("plane")
        out = []
        for row in self.coordinator_lane(source) if source is not None else []:
            html = row.get("description_html")
            fields = groom_mod.parse_text(str(row.get("name") or ""), html) if isinstance(html, str) else {}
            text = " ".join(" ".join(str(fields.get(k) or "") for k in ("what", "why", "if_accepted", "details")).split())
            if not text:
                text = " ".join(str(fields.get("plain") or "").split())
            builder = bool(row.get("system") and str(row.get("name") or "").startswith("Builder: ") and re.fullmatch(
                r"(?:builder/[A-Za-z0-9._-]{1,45}/[1-9][0-9]{0,8}|unstick/[A-Za-z0-9._-]{1,45}/[1-9][0-9]{0,8}(?:/follow(?:[2-9]|[1-9][0-9]+)?)?)",
                str(row.get("key") or "")))
            out.append({"card": row["ref"], "source": "plane", "item": row["id"], "project": row["project_id"], "intake": False, "why": [],
                        "steps": False, "title": str(row.get("name") or "")[:200], "text": text[:TEXT], "text_read": isinstance(html, str), "kind": "",
                        "labels": sorted(str(l) for l in row.get("labels") or []), "created_at": row.get("created_at"),
                        "updated_at": row.get("updated_at"), "lane_now": "coordinator", "assignees": [], "builder_handoff": builder})
        return out

    # ------------------------------------------------------------ the facts

    def keep_act(self, card: dict, verdict: str, by: str, evidence: str, lane: str, line: str, request_id: str = "") -> None:
        fields = {k: card.get(k) for k in ("card", "source", "repo", "issue", "item", "project", "intake", "title")}
        self.act("keep", f"the keeper: {verdict} ({by})", repo=card.get("repo") or self.control, card=fields, verdict=verdict, by=by, evidence=evidence,
                 lane=lane, line=keeper.clean_line(line), request_id=request_id, lead=(self.ghosts.lead if self.ghosts is not None else "") or "")

    def keep_facts(self) -> None:
        """What moves an owner's card with no model, every tick: its
        tracker item was finished or cancelled while its issue stayed open
        (the issue is closed, saying so), or a person took it (assigned to
        someone other than the owner and the system: off his list, theirs).
        A card is moved by a fact whatever its kind: a closed ticket is
        closed. At most FACTS_PER_TICK a tick."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        owner = policy.owner if policy is not None else ""
        doc = self.docs.get("plane") or {}
        closed = {}
        if isinstance(doc, dict) and doc.get("keep") is True:
            for project in doc.get("projects") or []:
                for row in ((project.get("keep") or {}).get("closed") or []) if isinstance(project, dict) else []:
                    if isinstance(row, dict) and isinstance(row.get("id"), str) and keeper.card_ok(str(row.get("ref") or "")):
                        closed[row["id"]] = row
        item_of = {}
        for line in self.ticket_lines.get("plane") or []:
            if isinstance(line.get("item"), str) and self.lead_line_ok(line):
                item_of[(line["repo"], line["issue"])] = line
        left = FACTS_PER_TICK
        moved = {a["card"]["card"] for a in self.actions if a["type"] == "keep"}
        for card in self.keep_cards():
            if left <= 0:
                break
            if card["card"] in moved:
                continue
            if card["source"] == "github":
                line = item_of.get((card["repo"], card["issue"]))
                row = closed.get(line["item"]) if line else None
                if row is not None:
                    word = "finished" if row["group"] == "completed" else "cancelled"
                    left -= 1
                    self.keep_act(card, "done", "fact", row["ref"], "", f"its tracker item {row['ref']} was {word} in the tracker")
                    continue
                others = [login for login in card["assignees"] if login and login not in (owner, self.cfg.bot_login, self.cfg.bot_login.removesuffix("[bot]"))]
                if others:
                    left -= 1
                    self.keep_act(card, "agent", "fact", "", "person", f"{others[0]} has it (assigned on GitHub)")

    # ------------------------------------------------------------ the owner's lane

    def keep_lane_rule(self) -> None:
        """policy.yml `owner_lane` (docs/lead.md, "The owner's lane";
        agentlib/ownerlane.py), every tick, for every card already in the
        owner's lane: one that is not his for a reserved reason (money or a
        purchase, a secret or sign-in only his account can give, legal
        terms, arming or the kill switch, sending in his name, an act only
        his own login can do) moves to the lead (a proposal) or the
        coordinator, with why on the item (Keeper line `by=rule`). A card
        whose text was not read this tick waits for its reading; a proposal
        triage itself re-lanes (its Lanes line, `recheck_lanes`) is left to
        triage. At most RULE_PER_TICK a tick."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        rules = getattr(policy, "owner_lane", None)
        if rules is None:
            return
        doc = self.docs.get("plane") or {}
        recent = {line["key"] for line in self.ghost_lines if line["at"] >= self.now - timedelta(days=14)}
        by_triage = {ref for project in doc.get("projects") or [] if isinstance(project, dict)
                     for key, ref in (project.get("intake_refs") or {}).items() if key in recent}
        lead_decides = policy.triage is not None and policy.triage.lead_enabled
        left = RULE_PER_TICK
        for card in self.keep_cards():
            if left <= 0:
                self.warnings.append(f"the owner's lane: more cards to move than {RULE_PER_TICK} a tick; the rest next tick")
                break
            if not card.get("text_read", True) or card["card"] in by_triage or card.get("lane_now") == "coordinator":
                continue                    # the coordinator's lane is the lead's to read, never moved by the owner's rule
            decision = ownerlane.decide({**card, "text": "\n".join(card.get("why") or [])}, rules.logins, lead_decides)
            card["owner_lane"] = decision
            if decision["lane"] == "owner":
                continue
            if decision["lane"] == "lead" and card["source"] == "github" and card["lane_now"] != "proposed":
                decision["lane"] = "coordinator"
            if decision["lane"] == "coordinator" and (policy.triage is None or policy.triage.coordinator is None):
                continue                    # nobody else is set up: it stays his
            left -= 1
            self.keep_act(card, "agent", "rule", "", decision["lane"], decision["why"])

    # ------------------------------------------------------------ the lead's readings

    def keep_answer(self, request: dict, rule: str) -> None:
        if not request.get("_answered"):
            request["_answered"] = True
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": f"keep.{rule}", "repo": "", "issue": 0})

    def keep_check(self, request: dict) -> None:
        """The lead's readings of the owner's cards (requests of kind `keep`),
        each checked by code before anything changes, and answered once."""
        rules = self.keep_policy
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        if rules is None:
            return self.keep_answer(request, "off")
        match = keeper.KEY_RE.fullmatch(request["key"])
        cards = {card["card"]: card for card in self.keep_cards()}
        card = cards.get(match.group(1)) if match else None
        if card is None:
            return self.keep_answer(request, "gone")
        if any(a["type"] == "keep" and a["card"]["card"] == card["card"] for a in self.actions):
            return self.keep_answer(request, "moved")
        latest = self.keep_latest().get(card["card"])
        if any(line["request"] == request["request_id"] for line in self.keep_lines):
            return self.keep_answer(request, "recorded")
        lead_today = len([line for line in self.keep_lines if line["by"] == "lead" and self.now - line["at"] < timedelta(days=1)])
        this_tick = len([a for a in self.actions if a["type"] == "keep" and a["by"] == "lead"])
        if this_tick >= rules.per_tick or lead_today + this_tick >= rules.per_day:
            self.warnings.append(f"the keeper's reading of {card['card']} waits: {rules.per_tick} a tick, {rules.per_day} a day")
            return                              # no answer: it is decided by a later tick
        verdict, body = request["decision"], request["body"]
        never = keeper.never_reason(policy, card)
        if verdict in ("done", "agent", "not_yet") and never:
            # Never taken from the owner, parked or resolved by a reading.
            return self.keep_answer(request, "never-kind")
        if verdict == "agent":
            if card.get("builder_handoff"):
                return self.keep_answer(request, "builder")
            why = keeper.owner_reason(policy, card)
            if why:
                return self.keep_answer(request, "owners")
            lane = request["lane"]
            if card.get("lane_now") == "coordinator":
                # Off the coordinator's lane to the ghosts' queue: the lead decided it,
                # on the coordinator's standing rules (COORDINATOR_BASIS).
                self.keep_act(card, "agent", "lead", "", "queue", body, request["request_id"])
                return self.keep_answer(request, "agent")
            if lane == "lead" and not (card["lane_now"] == "proposed" and policy.triage is not None and policy.triage.lead_enabled):
                lane = "coordinator"
            if lane == "coordinator" and (policy.triage is None or policy.triage.coordinator is None):
                return self.keep_answer(request, "no-coordinator")
            self.keep_act(card, "agent", "lead", "", lane, body, request["request_id"])
            return self.keep_answer(request, "agent")
        if verdict == "done":
            found = keeper.evidence_ref(request["evidence"])
            if found is None or found[0] not in {r["name"] for r in self.included}:
                return self.keep_answer(request, "unproven")
            try:
                pull = self.gh.pull(self.org, found[0], found[1])
            except GitHubError as error:
                if error.status in (404, 410):
                    return self.keep_answer(request, "unproven")
                self.warnings.append(f"{request['evidence']}: could not be read ({error.status}); the keeper's reading of {card['card']} waits")
                return
            merged = keeper._time(pull.get("merged_at"))
            made = keeper._time(card.get("created_at"))
            if merged is None or (made is not None and merged < made):
                return self.keep_answer(request, "unproven")
            self.keep_act(card, "done", "lead", request["evidence"], "", body, request["request_id"])
            return self.keep_answer(request, "done")
        why = keeper.line_shape(verdict, body)
        if why:
            self.warnings.append(f"{card['card']}: the keeper's line was refused ({why})")
            return self.keep_answer(request, "refused")
        if latest and latest["verdict"] == verdict and latest["line"] == keeper.clean_line(body):
            return self.keep_answer(request, "same")
        self.keep_act(card, verdict, "lead", "", "", body, request["request_id"])
        return self.keep_answer(request, verdict)

    # ------------------------------------------------------------ "Also settles"

    def keep_settles(self) -> None:
        """A ghost's receipt may say "Also settles: repo#n" (docs/lead.md,
        "Also settles"). Once its pull request is merged, each claim is
        checked by code: the card is one of the owner's open cards, not the
        pull request's own ticket, not a `never` kind (those only facts
        move), and the change plausibly covers it (keeper.settles_check: a
        file the card names, or enough of its words; merged after the card
        was made). A claim that holds settles the card, by `settles`, with
        the merge as evidence; one that does not is a note in the plan and
        the card stays. At most SETTLES_PER_TICK a tick."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        since = (self.now - timedelta(days=SETTLES_DAYS)).strftime("%Y-%m-%d")
        app = self.cfg.bot_login.removesuffix("[bot]")
        try:
            found = self.gh.get("/search/issues", q=f'org:{self.org} is:pr is:merged merged:>={since} author:app/{app} "Also settles"',
                                per_page=MAX_SETTLES_PULLS)
        except GitHubError as error:
            self.warnings.append(f"the ghosts' merged pull requests could not be searched for \"Also settles\" ({error.status}); next tick")
            return
        cards = {card["card"]: card for card in self.coordinator_cards()}
        cards.update({card["card"]: card for card in self.keep_cards()})
        moved = {a["card"]["card"] for a in self.actions if a["type"] == "keep"}
        included = {r["name"] for r in self.included}
        left = SETTLES_PER_TICK
        for entry in (found.get("items") if isinstance(found, dict) else None) or []:
            repo = str(entry.get("repository_url") or "").rsplit("/", 1)[-1]
            merged = (entry.get("pull_request") or {}).get("merged_at")
            if repo not in included or not isinstance(entry.get("number"), int) or not isinstance(merged, str) or _login(entry) != self.cfg.bot_login:
                continue
            body = str(entry.get("body") or "")
            own = {f"{repo}#{n}" for n in re.findall(r"(?im)^closes #([0-9]{1,9})\s*$", body)}
            pull = {"repo": repo, "number": entry["number"], "title": str(entry.get("title") or ""), "body": body[:4000], "merged_at": merged}
            for ref in keeper.settles_refs(body):
                card = cards.get(ref)
                if card is None or ref in moved or ref in own:
                    continue                    # not one of the owner's open cards (or its own ticket): nothing to take off his list
                if left <= 0:
                    self.warnings.append(f"{repo}#{entry['number']} also settles {ref}: it waits for the next tick")
                    return
                if keeper.never_reason(policy, card):
                    self.warnings.append(f"{repo}#{entry['number']} says it also settles {ref}, a card only a fact moves; it stays the owner's")
                    continue
                try:
                    files = [f.get("filename") for f in self.gh.pull_files(self.org, repo, entry["number"]) if isinstance(f, dict)]
                except GitHubError as error:
                    self.warnings.append(f"{repo}#{entry['number']}: its files could not be read ({error.status}); its claim on {ref} waits")
                    continue
                why = keeper.settles_check(card, pull, [f for f in files if isinstance(f, str)])
                if why:
                    self.warnings.append(f"{repo}#{entry['number']} says it also settles {ref}, but {why}; the card stays")
                    continue
                left -= 1
                moved.add(ref)
                self.keep_act(card, "done", "settles", f"{repo}#{entry['number']}", "", prompts.one_line(pull["title"], 200) or "its merged change")

    # ------------------------------------------------------------ the queue

    def keep_evidence_pulls(self, card: dict) -> list:
        """The organisation's pull requests merged in EVIDENCE_DAYS that name
        any of the card's four longest title words (one search per card: a
        busy organisation merges hundreds in that time), as {repo, number,
        title, body, merged_at}."""
        since = (self.now - timedelta(days=EVIDENCE_DAYS)).strftime("%Y-%m-%d")
        words = sorted(keeper.words_of(card.get("title")), key=lambda w: (-len(w), w))[:4]
        if not words:
            return []
        try:
            found = self.gh.get("/search/issues", q=f"org:{self.org} is:pr is:merged merged:>={since} " + " OR ".join(words),
                                per_page=MAX_EVIDENCE_PULLS)
        except GitHubError as error:
            self.warnings.append(f"merged pull requests could not be searched ({error.status}); the keeper reads its cards without them this tick")
            return []
        out = []
        for entry in (found.get("items") if isinstance(found, dict) else None) or []:
            repo = str(entry.get("repository_url") or "").rsplit("/", 1)[-1]
            merged = (entry.get("pull_request") or {}).get("merged_at")
            if repo and isinstance(entry.get("number"), int) and isinstance(merged, str):
                out.append({"repo": repo, "number": entry["number"], "title": str(entry.get("title") or "")[:200],
                            "body": " ".join(str(entry.get("body") or "").split())[:600], "merged_at": merged})
        return out

    def keep_queue(self) -> None:
        """The cards due for a reading, for the status feed's `for_keeper`:
        not read (no Keeper line) in `every_hours`, or changed since their
        last line; untouched for `stale_days` first, then never read, then
        the longest unread. Each with the merged pull requests most likely
        to have settled it. At most MAX_QUEUE."""
        rules = self.keep_policy
        if rules is None:
            return
        latest = self.keep_latest()
        moved = {a["card"]["card"] for a in self.actions if a["type"] == "keep"}
        due = []
        for card in self.keep_cards():
            if card["card"] in moved:
                continue
            last = latest.get(card["card"])
            updated = keeper._time(card.get("updated_at"))
            if last is not None and self.now - last["at"] < timedelta(hours=rules.every_hours) and not (updated and updated > last["at"]):
                continue
            untouched = updated is not None and self.now - updated >= timedelta(days=rules.stale_days)
            # One that stays the owner's but does not yet say what to do, step by
            # step, is read first: it must reach him as exact steps, never a question.
            bare = (card.get("owner_lane") or {}).get("lane") == "owner" and not card.get("steps") and not (last and last["verdict"] == "owner")
            due.append((0 if bare else 1 if untouched else 2, 0 if last is None else 1, markers.iso(last["at"]) if last else "", card["card"], card, untouched))
        if not due:
            return
        due.sort(key=lambda found: found[:4])
        when = keeper.window(self.now, rules.every_hours)
        for _a, _b, _c, _d, card, untouched in due[:MAX_QUEUE]:
            last = latest.get(card["card"])
            self.keeper_queue.append({
                "key": keeper.key(card["card"], when), "card": card["card"], "source": card["source"], "lane": card["lane_now"],
                **({"basis": card["basis"]} if card.get("basis") else {}),
                "title": card["title"], "text": card["text"], "kind": card["kind"], "labels": card["labels"][:10], "created_at": card.get("created_at"),
                "updated_at": card.get("updated_at"), "untouched": untouched,
                "may_take": not card.get("builder_handoff") and not keeper.owner_reason(self.ghost_policy.get("policy") or (self.lead or {}).get("policy"), card),
                "last": {"verdict": last["verdict"], "line": last["line"], "at": markers.iso(last["at"])} if last else None,
                "evidence": [{"ref": f"{p['repo']}#{p['number']}", "title": p["title"], "merged_at": p["merged_at"], "body": p["body"][:300]}
                             for p in keeper.evidence_for(card, self.keep_evidence_pulls(card))],
            })

    def handle_keep(self) -> None:
        """The facts, the lead's readings, the queue: in that order, so a
        card a fact moved is neither read nor queued."""
        if self.keep_policy is None:
            for request in self.keep_requests:
                self.keep_answer(request, "off")
            return
        self.keep_lane_rule()
        self.keep_facts()
        try:
            self.keep_settles()
        except GitHubError as error:
            self.warnings.append(f"\"Also settles\" could not be checked ({error.status} {error.message}); next tick")
        for request in self.keep_requests:
            self.keep_check(request)
        self.keep_queue()
