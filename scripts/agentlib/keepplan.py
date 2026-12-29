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
    keep_queue     the cards due for a reading (never read, changed, or not
                   read in `every_hours`; untouched `stale_days` first), with the merged pull
                   requests most likely to have settled each, for the
                   status feed's `for_keeper`, which the lead reads
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import ghosttickets, homes, keeper, markers, ownerlane, ownermerge, policy as policies, prompts, secaccept, splitparts, statetable, triage
from .github import ACTIONS_BOT, GitHubError

# A card on the coordinator's lane this long without a change goes to the
# lead's reading, with the coordinator's standing rules as its basis.
COORDINATOR_QUIET = timedelta(hours=24)
COORDINATOR_BASIS = ("the coordinator's standing rules: docs/decisions in the control repository (and each project's own decisions folder, "
                     "projects.yml `decisions`)")
RULE_PER_TICK = 20                # cards the owner's-lane rule moves in one tick
FACTS_PER_TICK = 10               # cards moved by a fact in one tick (a closed tracker item, a person who took it)
MAX_QUEUE = 8                     # cards the feed asks the lead to read at once: each is one GitHub search for what may have settled it
OWN_WORDS = timedelta(minutes=30) # the keeper's own comment on an item changes its time, up to this long after the ledger's line: no news
SPLITS = 3                        # readings of one card's same words that decided nothing, after which it waits `stale_days`, not `every_hours`
ASK_AGAIN = timedelta(hours=6)    # a question whose post may have failed is sent again for this long
UNREAD_HOURS = 1                  # a model that gave no answer: read again after this, twice as long each time, up to `every_hours`
EVIDENCE_DAYS = 14                # merged pull requests offered as what may have settled a card
MAX_EVIDENCE_PULLS = 50
TEXT = 1200
SETTLES_DAYS = 3                  # the ghosts' pull requests merged this recently are read for "Also settles"
SETTLES_PER_TICK = 5              # cards settled by those claims in one tick
MAX_SETTLES_PULLS = 30
MAX_NOT_OWNERS = 30               # cards `owner_list` names that are not the owner's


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
        self.keep_reads: list[dict] = []
        self.keep_requests: list[dict] = []
        self.keeper_queue: list[dict] = []
        self._keep_cards: list[dict] | None = None
        # Intake proposals VECTOR accepted by code this tick (`accept_intake`).
        self.intake_taken: set = set()
        self._intake_accepted: dict | None = None

    @property
    def keep_policy(self):
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        return policy.keep if policy is not None else None

    def keep_latest(self) -> dict:
        """{card: its newest line that checks out}."""
        return keeper.latest([line for line in self.keep_lines if self.lead_line_ok(line)])

    def keep_reads_of(self) -> dict:
        """{card: its readings that changed nothing, oldest first}."""
        out: dict = {}
        for line in self.keep_reads:
            if self.lead_line_ok(line):
                out.setdefault(line["card"], []).append(line)
        return out

    def keep_state(self, card: dict, last: dict | None, reads: list) -> dict:
        """Where one card's readings stand: {due, at (the last one), splits
        (how many differed since anything was decided, of the words the card
        has now), settle (the next that differ are the lead's best model's
        to decide: once for the same words)}."""
        rules, words = self.keep_policy, keeper.words_read(card)
        reads = [line for line in reads if last is None or line["at"] > last["at"]]
        newest = reads[-1] if reads else None
        at = newest["at"] if newest else last["at"] if last else None
        # What was not decided since: from the last reading both models agreed on (`same`, `refused`) or the card's words changed.
        open_reads: list = []
        for line in reads:
            open_reads = open_reads + [line] if line["outcome"] in ("split", "unread") and line["read"] == words else []
        splits = len([line for line in open_reads if line["outcome"] == "split"])
        settled = bool(last and last.get("settled") == words)
        if at is None:
            return {"due": True, "at": None, "splits": 0, "settle": False}
        if newest:
            changed = newest["read"] != words
        elif last.get("settled"):
            changed = not settled
        else:
            updated = keeper._time(card.get("updated_at"))
            changed = bool(updated and updated > last["at"] + (OWN_WORDS if card["source"] == "plane" else timedelta(0)))
        wait = timedelta(hours=rules.every_hours)
        if settled or splits >= SPLITS:
            wait = max(wait, timedelta(days=rules.stale_days))
        elif newest and newest["outcome"] == "unread":
            unread = len(open_reads) - splits
            wait = min(wait, timedelta(hours=UNREAD_HOURS) * 2 ** (min(max(unread, 1), 10) - 1))
        return {"due": changed or self.now - at >= wait, "at": at, "splits": splits, "settle": splits > 0 and not settled}

    def keep_readings(self) -> dict:
        """The keeper's readings of the last seven days, for VECTOR and the
        shift doctor (the feed's `keeper_readings`): {days: {day: {outcome:
        n}}, sided: {own|other|neither: n}, undecided: [the owner's cards whose last reading decided nothing:
        {card, times, since, line}]}. {} while the keeper is off."""
        if self.keep_policy is None:
            return {}
        days: dict = {}
        lines = [(line["at"], "settled" if line["settled"] else line["verdict"]) for line in self.keep_lines if line["by"] == "lead" and self.lead_line_ok(line)]
        for at, outcome in lines + [(line["at"], line["outcome"]) for line in self.keep_reads if self.lead_line_ok(line)]:
            if self.now - at < timedelta(days=7):
                day = days.setdefault(at.strftime("%Y-%m-%d"), {})
                day[outcome] = day.get(outcome, 0) + 1
        sided: dict = {}
        for line in self.keep_lines:
            if line.get("sided") and self.now - line["at"] < timedelta(days=7) and self.lead_line_ok(line):
                sided[line["sided"]] = sided.get(line["sided"], 0) + 1
        latest, reads, undecided = self.keep_latest(), self.keep_reads_of(), []
        for card in self.keep_cards():
            mine = [line for line in reads.get(card["card"], []) if card["card"] not in latest or line["at"] > latest[card["card"]]["at"]]
            week = [line for line in mine if self.now - line["at"] < timedelta(days=7)]
            if week and week[-1]["outcome"] in ("split", "unread"):
                undecided.append({"card": card["card"], "times": len(week), "since": markers.iso(week[0]["at"]), "line": week[-1]["line"]})
        undecided.sort(key=lambda found: (-found["times"], found["since"]))
        return {"days": days, "sided": sided, "undecided": undecided[:20]}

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
        # A ticket off the ghosts' queue for a builder (`agent-builder`) is the builders': its
        # builder's ticket waits on the coordinator's lane, so it is no one's yes to give.
        moving = {cfg.label(k) for k in ("ready", "working", "stuck", "blocked", "builder")}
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
                    lane = triage.lane_of_labels(labels)
                    if lane == triage.COORDINATOR and self.proposal_timed_out(item):
                        lane_now = "coordinator"
                    elif lane not in ("", triage.OWNER):
                        continue
                else:
                    continue
                last = latest.get(card)
                if last and last["verdict"] == "agent" and not (lane_now == "coordinator" and last.get("lane") == "coordinator"):
                    continue                # handed on; one only moved onto the coordinator's lane is still read past its timeout
                out.append({**({"basis": COORDINATOR_BASIS} if lane_now == "coordinator" else {}),
                            "card": card, "source": "github", "repo": repo, "issue": number, "title": str(item.get("title") or "")[:200],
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
                    if ownermerge.is_question(row.get("key")):
                        continue                     # only the owner lands what it is about: no reading hands it on (agentlib/ownermerge.py)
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
                                **({"key": row["key"]} if isinstance(row.get("key"), str) else {}),
                                "why": ownerlane.why_lines(plain), "steps": ownerlane.has_steps(plain),
                                "owners": splitparts.owners_part(row.get("key"), {}, plain),
                                "title": str(row.get("name") or "")[:200], "text": text[:TEXT], "text_read": isinstance(html, str),
                                "kind": next((l for l in labels if policy is not None and l in policy.never_kinds), ""), "labels": sorted(labels),
                                "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
                                "lane_now": "proposed" if row.get("intake") is True else "needs_you",
                                "assignees": [a.get("id") for a in row.get("assignees") or [] if isinstance(a, dict) and not a.get("bot")]})
        # The coordinator's lane, a day quiet (the coordinator, 2026-12-02: what
        # waits on the coordinator for more than a day goes to VECTOR, with the
        # coordinator's standing rules as its basis). The lead reads each like
        # an owner's card; its `agent` hands it to the ghosts' queue.
        # One parked on a file that is not open to ghosts is code's to ask about every tick (planner.groom), not a reading's.
        from . import groom as groom_mod
        # So is a builder's hand-off parked until its ticket closes, or whose ticket is still to be read.
        waits = {w["ref"] for w in self.waiting_on} | self.handoffs_unread
        seen = {card["card"] for card in out} | {w["ref"] for w in self.waiting_on if set(w["waits"]) & set(groom_mod.FILE_WAITS)}
        for card in self.coordinator_cards():
            updated = keeper._time(card.get("updated_at"))
            last = latest.get(card["card"])
            if card["card"] in seen or card.get("builder_handoff") and card["card"] in waits or (last and last["verdict"] == "agent" and not card.get("builder_handoff")) \
                    or updated is None or self.now - updated < COORDINATOR_QUIET:
                continue
            out.append({**card, "basis": COORDINATOR_BASIS})
        self._keep_cards = out
        return out

    def proposal_timed_out(self, item: dict) -> bool:
        """Has a GitHub proposal on the coordinator's lane waited, since it was
        filed, past the `issue:proposal` timeout (agentlib/statetable.py)? Then it is
        VECTOR's reading, with the coordinator's standing rules as its basis,
        as a tracker item on that lane is (`coordinator_cards`). Until
        2026-12-27 nothing read such an issue: the keeper skipped every lane
        but the owner's, `coordinator_cards` reads Plane alone, and the lead's
        triage only its fresh proposals, so it waited for good (control#6953).
        Counted from its filing, not its last change: the system's own syncs
        touch such issues every day (control#5822, #6474 and #6498 all at
        02:54 on 2026-12-27), so a change time never ages. An issue whose
        filing time cannot be read waits."""
        filed = keeper._time(item.get("created_at"))
        return filed is not None and self.now - filed >= timedelta(hours=statetable.ISSUE["proposal"].hours)

    def owner_list(self) -> dict:
        """What waits in the owner's Needs you and how much of it is not his,
        for the status feed's `owner_list` and the shift doctor's
        `owner_list` check (docs/shift-doctor.md): {count, not_owners
        ([{card, title, why}], at most MAX_NOT_OWNERS), not_owners_count}.

        A card is the owner's when policy.yml makes it his
        (keeper.owner_reason: money, a purchase, a secret, legal terms, an
        outward send, a kind only he decides). Two kinds are not, whatever
        their words: one with no such reason, and a security rotate card
        whose finding is in the Security accepted ledger already (he
        declined rotating them on 2026-12-07; agentlib/secaccept.py): it
        should have been closed. On 2026-12-14 the Needs you held 94 cards,
        90 of them such rotate cards, kept his by the lead's re-readings for
        a week, and nothing counted them."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        recorded = {line["key"] for line in getattr(self, "security_accepted_lines", None) or []}
        cards = [card for card in self.keep_cards() if card.get("lane_now") in ("needs_you", "proposed")]
        not_owners = []
        for card in cards:
            if card.get("key") in recorded:
                why = "its finding was accepted as it is (the owner declined rotating, 2026-12-07); it should have closed"
            elif keeper.owner_reason(policy, card):
                continue
            else:
                why = "no reason only the owner can give (money, a purchase, a secret, legal terms, an outward send, his kind)"
            not_owners.append({"card": card["card"], "title": prompts.one_line(card.get("title") or "", 120), "why": why})
        return {"count": len(cards), "not_owners": not_owners[:MAX_NOT_OWNERS], "not_owners_count": len(not_owners)}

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

    def keep_act(self, card: dict, verdict: str, by: str, evidence: str, lane: str, line: str, request_id: str = "", was: str = "",
                 settled: str = "", sided: str = "") -> None:
        fields = {k: card.get(k) for k in ("card", "source", "repo", "issue", "item", "project", "intake", "title")}
        self.act("keep", f"the keeper: {verdict} ({by})", repo=card.get("repo") or self.control, card=fields, verdict=verdict, by=by, evidence=evidence,
                 lane=lane, line=keeper.clean_line(line), request_id=request_id, lead=(self.ghosts.lead if self.ghosts is not None else "") or "",
                 **({"was": was} if was else {}), **({"settled": settled} if settled else {}), **({"sided": sided} if settled and sided else {}))

    def security_declines(self) -> None:
        """A security rotate card the owner cancelled (docs/security-ghost.md,
        "When the owner declines"): its fingerprints are written to the
        Security accepted ledger, once per card, so the scan never files or
        counts them again. Only a card the tick itself filed (its Tracker
        ledger line checks out as a tick run's) and only the fingerprints
        its own text names (agentlib/secaccept.py `decide`)."""
        doc = self.docs.get("plane") or {}
        if not isinstance(doc, dict) or doc.get("keep") is not True:
            return
        closed = [row for project in doc.get("projects") or [] if isinstance(project, dict)
                  for row in ((project.get("keep") or {}).get("closed") or []) if isinstance(row, dict)]
        if not any(str(row.get("key") or "").startswith("security/") for row in closed):
            return
        recorded = {line["key"] for line in getattr(self, "security_accepted_lines", None) or []}
        for found in secaccept.decide(closed, self.tracker_lines, recorded):
            line = next((t for t in self.tracker_lines if t["key"] == found["key"]), None)
            try:
                ok = line is not None and self.run_ok(line["run"], ("tick.yml",), at=line["at"])
            except GitHubError as error:
                self.warnings.append(f"the security card {found['ref']} was cancelled, but its Tracker line could not be checked ({error.status}); next tick")
                continue
            if not ok:
                continue
            self.act("security_accept", f"the owner cancelled the security card {found['ref']}: its {len(found['fingerprints'])} finding(s) are "
                     "accepted as they are", repo=self.control, issue=0, key=found["key"], ref=found["ref"], fingerprints=found["fingerprints"])

    def security_legacy(self) -> None:
        """The old one-finding rotate cards still open in the owner's lane or
        intake (docs/security-ghost.md, "The old one-finding cards"), before
        the keeper's other moves, which then leave them alone: the
        owner declined rotating them all on 2026-12-07, so each is closed as
        declined, and the first time its fingerprints are written to the
        Security accepted ledger, as if he had cancelled it
        (agentlib/secaccept.py `legacy`). Only a card the tick itself filed
        (its Tracker ledger line checks out as a tick run's); at most
        secaccept.MAX_PER_TICK new ones a tick. One written down already and
        still open is closed again (the broker keeps its comment once)."""
        from . import trackers
        doc = self.docs.get("plane") or {}
        if not isinstance(doc, dict) or doc.get("keep") is not True or "plane" not in getattr(self, "ticket_updates", {}):
            return
        open_refs = {}
        for project in doc.get("projects") or []:
            if not isinstance(project, dict) or not isinstance(project.get("id"), str):
                continue
            pairs = list((project.get("intake_refs") or {}).items())
            pairs += [(row.get("key"), row.get("ref")) for row in ((project.get("keep") or {}).get("cards") or []) if isinstance(row, dict)]
            for key, ref in pairs:
                if isinstance(key, str) and key.startswith("security/") and isinstance(ref, str):
                    open_refs[key] = ref
        if not open_refs:
            return
        recorded = {line["key"] for line in getattr(self, "security_accepted_lines", None) or []}
        new, again = secaccept.legacy(open_refs, self.tracker_lines, recorded)
        closed = set()
        for found in new + again:
            line = next((t for t in self.tracker_lines if t["key"] == found["key"]), None)
            try:
                ok = line is not None and self.run_ok(line["run"], ("tick.yml",), at=line["at"])
            except GitHubError as error:
                self.warnings.append(f"the old security card {found['ref']} could not be closed: its Tracker line could not be checked ({error.status}); next tick")
                continue
            if not ok:
                continue
            if "fingerprints" in found:
                self.act("security_accept", f"the owner declined the old security card {found['ref']} on 2026-12-07: its "
                         f"{len(found['fingerprints'])} finding(s) are accepted as they are", repo=self.control, issue=0, key=found["key"],
                         ref=found["ref"], fingerprints=found["fingerprints"], legacy=True)
            # An item by its number (`ref:<PROJ-n>`) names its project by
            # identifier, as the broker takes it (broker.py
            # `parse_plane_updates`); by its id it refused the whole batch
            # (2026-12-14: 10 of these held 33 lead decisions back).
            self.ticket_updates["plane"].append(trackers.update(f"ref:{found['ref']}", found["ref"].rsplit("-", 1)[0], "secaccept/legacy",
                                                                secaccept.LEGACY_WORDS, (), "group:cancelled", lane="none", intake="decline"))
            closed.add(found["ref"])
        if closed:
            # Closed this tick: no other move of the keeper's on them.
            self._keep_cards = [card for card in self.keep_cards() if card["card"] not in closed]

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

    def lead_decides_issue(self, repo: str, issue: int) -> bool:
        """Can the lead's triage decide this GitHub issue? Only a ghost's
        proposal in its triage feed (planner `triage_queue`): a Ghost
        tickets line for exactly this issue with outcome `propose`, filed in
        the last GHOST_REQUEST_DAYS, not decided yet. A split parent, a
        size-check duplicate, a ticket handed to a builder, the lead's own
        or a person's proposal is not one (docs/lead.md, "The lead's lane")."""
        from .planner import GHOST_REQUEST_DAYS
        decided = {line["key"] for line in getattr(self, "triage_lines", None) or []}
        since = self.now - timedelta(days=GHOST_REQUEST_DAYS)
        return any(line["repo"] == repo and line["issue"] == issue and line["outcome"] == "propose" and line["key"] not in decided
                   and line["at"] >= since for line in getattr(self, "ghost_lines", None) or [])

    def keep_off_lead_lane(self) -> None:
        """An open GitHub issue labelled `for:lead` that the lead cannot
        decide (`lead_decides_issue`) moves to the coordinator's lane, by
        rule, with why on the issue (Keeper line `by=rule`). On 2026-12-15
        43 issues waited there, up to 15 days, while the lead decided none
        of them and every screen said a builder takes them: the keeper had
        handed every not-started GitHub card to the lead. At most
        RULE_PER_TICK a tick."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        if policy is None or policy.triage is None or policy.triage.coordinator is None:
            return
        lead = triage.label(triage.LEAD)
        latest = self.keep_latest()
        left = RULE_PER_TICK
        for repo in sorted(self.open_issues):
            for number, item in sorted(self.open_issues[repo].items()):
                card = f"{repo}#{number}"
                if lead not in _labels(item) or self.lead_decides_issue(repo, number):
                    continue
                last = latest.get(card)
                if last and last["verdict"] == "agent" and last["lane"] == "coordinator":
                    continue                # moved already; the label comes off with it (act.keep)
                if left <= 0:
                    self.warnings.append(f"the lead's lane: more GitHub issues to move than {RULE_PER_TICK} a tick; the rest next tick")
                    return
                left -= 1
                self.keep_act({"card": card, "source": "github", "repo": repo, "issue": number, "title": str(item.get("title") or "")[:200]},
                              "agent", "rule", "", "coordinator",
                              "the lead decides only ghosts' proposals in its triage feed, and this issue is not one: the coordinator's builders "
                              "take it, start it through the tracker, or close it", was="lead")

    def owners_card(self, card: dict, filed: dict | None = None) -> str:
        """Why only the owner may let what this card is about start
        (splitparts.owners_part), or ''."""
        filed = splitparts.owners_parts(self.tracker_lines) if filed is None else filed
        return filed.get(card.get("key"), "") or card.get("owners", "")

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
        triage while it can. At most RULE_PER_TICK a tick."""
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        rules = getattr(policy, "owner_lane", None)
        if rules is None:
            return
        doc = self.docs.get("plane") or {}
        # Triage decides a ghost's fresh proposal again only while it has its request's fields (`recheck_lanes`).
        # One whose fields are gone is decided here, from its own text: until 2026-12-17 neither rule took it.
        kept = {ghosttickets.key(entry["run"], entry["source"], n) for entry in ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
                if entry["at"] >= self.now - timedelta(days=14) for n, item in enumerate(entry["items"], 1) if item}
        recent = {line["key"] for line in self.ghost_lines if line["at"] >= self.now - timedelta(days=14)} & kept
        by_triage = {ref for project in doc.get("projects") or [] if isinstance(project, dict)
                     for key, ref in (project.get("intake_refs") or {}).items() if key in recent}
        lead_decides = policy.triage is not None and policy.triage.lead_enabled
        left, only_owner = RULE_PER_TICK, splitparts.owners_parts(self.tracker_lines)
        for card in self.keep_cards():
            if left <= 0:
                self.warnings.append(f"the owner's lane: more cards to move than {RULE_PER_TICK} a tick; the rest next tick")
                break
            if card["card"] in self.intake_taken:
                continue                    # accepted out of the intake by code this tick
            if card.get("item") and self.asked_back(card["item"]):
                continue                    # the lead's no to what a person asked for: it waits for their word
            if not card.get("text_read", True) or card["card"] in by_triage or card.get("lane_now") == "coordinator":
                continue                    # the coordinator's lane is the lead's to read, never moved by the owner's rule
            if self.owners_card(card, only_owner):
                continue                    # filed as one only the owner may let start
            decision = ownerlane.decide(card, rules.logins, lead_decides)
            card["owner_lane"] = decision
            if decision["lane"] == "owner":
                continue
            if decision["lane"] == "lead" and card["source"] == "github" and not self.lead_decides_issue(card["repo"], card["issue"]):
                decision["lane"] = "coordinator"
            if decision["lane"] == "coordinator" and (policy.triage is None or policy.triage.coordinator is None):
                continue                    # nobody else is set up: it stays his
            left -= 1
            self.keep_act(card, "agent", "rule", "", decision["lane"], decision["why"])

    # ------------------------------------------------------------ the lead's readings

    def keep_moved(self, card: str) -> bool:
        """Did this tick already move the card, or write down a reading of it?"""
        return any((a["type"] == "keep" and a["card"]["card"] == card) or (a["type"] == "keep_read" and a["card"] == card) for a in self.actions)

    def keep_answer(self, request: dict, rule: str) -> None:
        if not request.get("_answered"):
            request["_answered"] = True
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": f"keep.{rule}", "repo": "", "issue": 0})

    def keep_unmoved(self, request: dict, card: dict, rule: str, stale: bool = False) -> None:
        """A reading that changes nothing: written down with why, and
        answered. Until 2026-12-22 only the lead's own log knew of it, so
        the card came back an hour later as one never read."""
        outcome = rule if rule in keeper.READ_OUTCOMES else "refused"
        said = request["body"] if outcome in ("split", "unread") else f"{request['decision']}: {request['body']}" if outcome == "same" \
            else f"{request['decision']}, not taken ({rule}): {request['body']}"
        decided, updated = keeper._time(request.get("decided_at")), keeper._time(card.get("updated_at"))
        read = "" if stale or (decided and updated and updated > decided) else keeper.words_read(card)     # changed after it was read: read again at once
        self.act("keep_read", f"the keeper read {card['card']}: {rule}", repo=self.control, card=card["card"], outcome=outcome, read=read,
                 request_id=request["request_id"], line=keeper.clean_line(said))
        self.keep_answer(request, rule)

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
        if self.keep_moved(card["card"]):
            return self.keep_answer(request, "moved")
        latest = self.keep_latest().get(card["card"])
        if any(line["request"] == request["request_id"] for line in self.keep_lines + self.keep_reads):
            return self.keep_answer(request, "recorded")
        lead_today = len([line for line in [*(l for l in self.keep_lines if l["by"] == "lead"), *self.keep_reads] if self.now - line["at"] < timedelta(days=1)])
        this_tick = len([a for a in self.actions if a["type"] == "keep_read" or (a["type"] == "keep" and a["by"] == "lead")])
        if this_tick >= rules.per_tick or lead_today + this_tick >= rules.per_day:
            self.warnings.append(f"the keeper's reading of {card['card']} waits: {rules.per_tick} a tick, {policies.said(rules.per_day)} a day")
            return                              # no answer: it is decided by a later tick
        verdict, body = request["decision"], request["body"]
        if verdict in policies.KEEP_READ:
            return self.keep_unmoved(request, card, verdict, stale=request.get("read", keeper.words_read(card)) != keeper.words_read(card))
        # The two readings differed twice on the same words, and the lead's best model decided: its verdict is held to the same checks.
        settled = ""
        if request.get("agreement") == "split":
            state = self.keep_state(card, latest, self.keep_reads_of().get(card["card"], []))
            if request.get("read") != keeper.words_read(card):
                return self.keep_unmoved(request, card, "split", stale=True)     # its words changed since: read again at once
            if not state["settle"]:
                return self.keep_unmoved(request, card, "split")     # one model alone decides nothing before they differed on these words
            settled = keeper.words_read(card)
        never = keeper.never_reason(policy, card) or self.owners_card(card)
        if verdict in ("done", "agent", "not_yet") and never:
            # Never taken from the owner, parked or resolved by a reading.
            return self.keep_unmoved(request, card, "never-kind")
        if verdict == "agent":
            if card.get("builder_handoff"):
                return self.keep_unmoved(request, card, "builder")
            why = keeper.owner_reason(policy, card)
            if why:
                return self.keep_unmoved(request, card, "owners")
            lane = request["lane"]
            if card.get("lane_now") == "coordinator":
                # Off the coordinator's lane to the ghosts' queue: the lead decided it,
                # on the coordinator's standing rules (COORDINATOR_BASIS).
                self.keep_act(card, "agent", "lead", "", "queue", body, request["request_id"], settled=settled, sided=request.get("sided") or "")
                return self.keep_answer(request, "agent")
            if lane == "lead" and not (card["lane_now"] == "proposed" and policy.triage is not None and policy.triage.lead_enabled
                                       and (card["source"] != "github" or self.lead_decides_issue(card["repo"], card["issue"]))):
                lane = "coordinator"
            if lane == "coordinator" and (policy.triage is None or policy.triage.coordinator is None):
                return self.keep_unmoved(request, card, "no-coordinator")
            self.keep_act(card, "agent", "lead", "", lane, body, request["request_id"], settled=settled, sided=request.get("sided") or "")
            return self.keep_answer(request, "agent")
        if verdict == "done":
            found = keeper.evidence_ref(request["evidence"])
            if self.list_cut and found is not None and self.unread(found[0]):
                self.warnings.append(f"{request['evidence']}: GitHub is away; the keeper's reading of {card['card']} waits")
                return
            if found is None or found[0] not in {r["name"] for r in self.included}:
                return self.keep_unmoved(request, card, "unproven")
            try:
                pull = self.gh.pull(self.org, found[0], found[1])
            except GitHubError as error:
                if error.status in (404, 410):
                    return self.keep_unmoved(request, card, "unproven")
                self.warnings.append(f"{request['evidence']}: could not be read ({error.status}); the keeper's reading of {card['card']} waits")
                return
            merged = keeper._time(pull.get("merged_at"))
            made = keeper._time(card.get("created_at"))
            if merged is None or (made is not None and merged < made):
                return self.keep_unmoved(request, card, "unproven")
            self.keep_act(card, "done", "lead", request["evidence"], "", body, request["request_id"], settled=settled, sided=request.get("sided") or "")
            return self.keep_answer(request, "done")
        why = keeper.line_shape(verdict, body)
        if why:
            self.warnings.append(f"{card['card']}: the keeper's line was refused ({why})")
            return self.keep_unmoved(request, card, "refused")
        if latest and latest["verdict"] == verdict and latest["line"] == keeper.clean_line(body) and not settled:
            return self.keep_unmoved(request, card, "same")
        self.keep_act(card, verdict, "lead", "", "", body, request["request_id"], settled=settled, sided=request.get("sided") or "")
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
        query = f'org:{self.org} is:pr is:merged merged:>={since} author:app/{app} "Also settles"'
        try:
            found = self.gh.get("/search/issues", q=query, per_page=MAX_SETTLES_PULLS)
        except GitHubError as error:
            there = homes.forge_hits(self.gh, error, query)
            self.warnings.append(f"the ghosts' merged pull requests could not be searched for \"Also settles\" ({error.status}); next tick"
                                 + (", but for the forge's" if there is not None else ""))
            if there is None:
                return
            found = {"items": there[:MAX_SETTLES_PULLS]}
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
        query = f"org:{self.org} is:pr is:merged merged:>={since} " + " OR ".join(words)
        try:
            found = self.gh.get("/search/issues", q=query, per_page=MAX_EVIDENCE_PULLS)
        except GitHubError as error:
            there = homes.forge_hits(self.gh, error, query)
            self.warnings.append(f"merged pull requests could not be searched ({error.status}); the keeper reads its cards "
                                 + ("without them" if there is None else "with the forge's alone") + " this tick")
            if there is None:
                return []
            found = {"items": there[:MAX_EVIDENCE_PULLS]}
        out = []
        for entry in (found.get("items") if isinstance(found, dict) else None) or []:
            repo = str(entry.get("repository_url") or "").rsplit("/", 1)[-1]
            merged = (entry.get("pull_request") or {}).get("merged_at")
            if repo and isinstance(entry.get("number"), int) and isinstance(merged, str):
                out.append({"repo": repo, "number": entry["number"], "title": str(entry.get("title") or "")[:200],
                            "body": " ".join(str(entry.get("body") or "").split())[:600], "merged_at": merged})
        return out

    def keep_ask_again(self) -> None:
        """A tracker item's one question whose comment may not have arrived:
        sent again with the same key, which the broker posts once. The post
        goes out after the ledger line, so a tracker that was down then left
        a question nobody saw. For six hours, whatever else changes on the item."""
        from . import trackers
        cards = {card["card"]: card for card in self.keep_cards() if card["source"] == "plane"}
        for ref, line in self.keep_latest().items():
            card = cards.get(ref)
            if card is None or not keeper.asks_a_fact(line["verdict"], line["line"]) or self.now - line["at"] > ASK_AGAIN:
                continue
            self.ticket_updates["plane"].append(trackers.update(card["item"], card["project"], keeper.item_key(line["verdict"], line["at"]),
                                                                keeper.card_line(line["verdict"], line["line"], keeper.MAX_LINE)))

    def keep_queue(self) -> None:
        """The cards due for a reading, for the status feed's `for_keeper`:
        never read, changed since, or not read in `every_hours` (longer for
        one whose readings settle nothing: `keep_state`), and none of its
        readings still waiting to be decided; untouched for `stale_days`
        first, then never read, then the longest unread. Each with the
        merged pull requests most likely to have settled it. At most
        MAX_QUEUE."""
        rules = self.keep_policy
        if rules is None:
            return
        latest, reads = self.keep_latest(), self.keep_reads_of()
        # A reading left for a later tick is not asked for again: 349 of 1,059 readings, 15 to 22 December, were of such a card.
        asked = {found.group(1) for request in self.keep_requests if not request.get("_answered") and (found := keeper.KEY_RE.fullmatch(request["key"]))}
        due, states = [], {}
        for card in self.keep_cards():
            if card["card"] in asked or self.keep_moved(card["card"]):
                continue
            last = latest.get(card["card"])
            state = states[card["card"]] = self.keep_state(card, last, reads.get(card["card"], []))
            if not state["due"]:
                continue
            updated = keeper._time(card.get("updated_at"))
            untouched = updated is not None and self.now - updated >= timedelta(days=rules.stale_days)
            # One that stays the owner's but does not yet say what to do, step by
            # step, is read first: it must reach the owner as exact steps, never a question.
            bare = (card.get("owner_lane") or {}).get("lane") == "owner" and not card.get("steps") and not (last and last["verdict"] == "owner")
            due.append((0 if bare else 1 if untouched else 2, 0 if state["at"] is None else 1,
                        markers.iso(state["at"]) if state["at"] else "", card["card"], card, untouched))
        if not due:
            return
        due.sort(key=lambda found: found[:4])
        when = keeper.window(self.now, 1)      # a card that changed is read again in the same day: `every_hours` is keep_state's
        for _a, _b, _c, _d, card, untouched in due[:MAX_QUEUE]:
            last = latest.get(card["card"])
            self.keeper_queue.append({
                "key": keeper.key(card["card"], when), "card": card["card"], "source": card["source"], "lane": card["lane_now"],
                **({"basis": card["basis"]} if card.get("basis") else {}),
                "title": card["title"], "text": card["text"], "kind": card["kind"], "labels": card["labels"][:10], "created_at": card.get("created_at"),
                "updated_at": card.get("updated_at"), "untouched": untouched,
                "may_take": not card.get("builder_handoff") and not keeper.owner_reason(self.ghost_policy.get("policy") or (self.lead or {}).get("policy"), card),
                "last": {"verdict": last["verdict"], "line": last["line"], "at": markers.iso(last["at"])} if last else None,
                "read": keeper.words_read(card),
                # The last readings of these very words differed: if these two do as well, the lead's best model decides (lead/keeping.py).
                **({"settle": "owner" if keeper.never_reason(self.ghost_policy.get("policy") or (self.lead or {}).get("policy"), card) else "any"}
                   if states[card["card"]]["settle"] else {}),
                "evidence": [{"ref": f"{p['repo']}#{p['number']}", "title": p["title"], "merged_at": p["merged_at"], "body": p["body"][:300]}
                             for p in keeper.evidence_for(card, self.keep_evidence_pulls(card))],
            })

    # ------------------------------------------------------------ intake by code

    def intake_accepted(self) -> dict:
        """{ref: when} of the intake proposals VECTOR accepted by code (their
        Keeper lines, `by=intake`, that check out), once a tick."""
        if self._intake_accepted is None:
            self._intake_accepted = {line["card"]: line["at"] for line in self.keep_lines
                                     if line["by"] == "intake" and line["verdict"] == "agent" and self.lead_line_ok(line)}
        return self._intake_accepted

    def intake_check(self, row: dict, project: dict) -> str:
        """Why a member's intake proposal is not one VECTOR accepts by code
        ('' when it is): every check grooming makes of an item, from the
        tick's grooming (`groom_context`), with the item's own text. The
        lead's own fixes (the ticket standard's structure) are left to
        grooming once it is accepted."""
        from . import groom as groom_mod, trackers
        context = self.groom_context or {}
        policy = context.get("policy")
        html = row.get("description_html")
        if not isinstance(html, str) or row.get("truncated"):
            return "not read whole"
        name = str(row.get("name") or "")
        fields = groom_mod.parse_text(name, html, self.lab_repos())
        plain = fields.get("plain") or ""
        if groom_mod.system_guard(name, plain):
            return "a founders' matter or the engine's guards"
        lines = ownerlane.why_lines(_plain(html))
        logins = getattr(getattr(policy, "owner_lane", None), "logins", ())
        if ownerlane.reserved_reason(lines, logins, ""):
            return "a reason only a founder can give"
        waits = groom_mod.waits_on(plain)
        if waits and self.waits_met(waits, context.get("open_refs") or set(), bool(context.get("every_listed")))[1]:
            return "its waits-on lines do not hold"
        included, workable = context.get("included") or {}, context.get("workable") or []
        plane = context.get("plane")
        found, rule = trackers.repo_choice({"labels": row.get("labels") or []}, plane.project(project.get("identifier")) if plane is not None else None)
        if rule == "repo-missing":
            found, rule = groom_mod.guess_repo(fields, workable, self.groom_has_path, context.get("repo_words") or {})
        if rule or not found:
            return "its repository is not settled"
        if found.casefold() == self.control.casefold():
            return "engine work in the repository that runs the ghosts"
        if groom_mod.builders(row, context.get("works") or (lambda ghost: True)) or groom_mod.builder_why(fields, found, self.control):
            return "a builder's"
        if groom_mod.other_repo_commands(fields, found, self.control):
            return "its Done when runs another repository's command"
        repo = included.get(found) if found not in self.unlisted else None
        reasons = groom_mod.reasons(fields, dict(row, written_by=[{"role": 15}]), found, repo, policy, context.get("open_refs") or set(),
                                    trackers.MAX_TEXT_CHARS)
        # A public repository's item goes the public way, with its own guard and
        # allowance: a founder accepts it, as before.
        reasons = [r for r in reasons if r != "style"]           # the lead adds the structure in grooming
        return ", ".join(groom_mod.REASON_WORDS.get(r, r) for r in reasons)

    def accept_intake(self) -> None:
        """Intake proposals a company member filed in the app (the broker's
        `by_member`) that pass every grooming check: VECTOR accepts each by
        code (docs/lead.md, "Intake proposals accepted by code"; decided
        2026-12-11) out of the intake into the queue, with a note a founder
        undoes in one click. At most the work slots free this tick and
        business.yml `limits.intake_accept_per_day` in any 24 hours; never
        with the start switch off, nor before grooming ran. An outsider's
        proposal (a guest, a form, a mail) stays with the founders."""
        cap = self.cfg.limit("intake_accept_per_day")
        context = self.groom_context
        doc = self.docs.get("plane") or {}
        if not cap or context is None or not context.get("gap") or doc.get("keep") is not True:
            return
        today = len([line for line in self.keep_lines if line["by"] == "intake" and line["at"] >= self.now - timedelta(days=1)
                     and self.lead_line_ok(line)])
        left = min(context["gap"], cap - today)
        cards = {card["card"]: card for card in self.keep_cards() if card.get("intake")}
        held: dict = {}
        for project in doc.get("projects") or []:
            found = project.get("keep") if isinstance(project, dict) else None
            for row in (found.get("cards") or []) if isinstance(found, dict) else []:
                if not isinstance(row, dict) or row.get("intake") is not True or row.get("by_member") is not True or row.get("ref") not in cards:
                    continue
                if left <= 0:
                    held["the day's or the tick's room"] = held.get("the day's or the tick's room", 0) + 1
                    continue
                why = self.intake_check(row, project)
                if why:
                    held[why] = held.get(why, 0) + 1
                    continue
                left -= 1
                self.intake_taken.add(row["ref"])
                self.keep_act(cards[row["ref"]], "agent", "intake", "", "queue",
                              "a company member's proposal that passes every grooming check; grooming promotes it next")
        if self.intake_taken or held:
            self.groom_report.append(f"Intake accepted by code: {len(self.intake_taken)} ({', '.join(sorted(self.intake_taken)) or 'none'})"
                                     + ("; left with the founders: " + "; ".join(f"{n} {why}" for why, n in sorted(held.items())) if held else "") + ".")

    def handle_keep(self) -> None:
        """The facts, the lead's readings, the queue: in that order, so a
        card a fact moved is neither read nor queued. First, the members'
        intake proposals VECTOR accepts by code (`accept_intake`)."""
        if self.keep_policy is None:
            for request in self.keep_requests:
                self.keep_answer(request, "off")
            return
        self.security_legacy()
        self.accept_intake()
        self.keep_lane_rule()
        self.keep_off_lead_lane()
        self.keep_facts()
        self.security_declines()
        try:
            self.keep_settles()
        except GitHubError as error:
            self.warnings.append(f"\"Also settles\" could not be checked ({error.status} {error.message}); next tick")
        self.keep_ask_again()
        for request in self.keep_requests:
            self.keep_check(request)
        self.keep_queue()
