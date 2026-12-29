"""Triage (agentlib/triage.py; docs/lead.md, "Triage"): who decides what
doesn't start by itself. Code decides the lane, from policy.yml's lists and
the ticket's own fields, never from what a proposal says about itself:
queued (it starts when a slot frees, nobody decides), the lead (routine),
the coordinator (engineering judgement), or the owner (only his decisions).

Business-neutral: every fixture here is made up, nothing reads this
business's own files."""

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_ghost_tickets as gt
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import config, feed, ghosttickets, planner, policy as policies, sessions, ticketstyle, triage

POLICY = """
lead:
  owner: alice
  review_by: "2099-01-01"
start_alone:
  kinds: [fix, test, docs, chore, ci-fix, research]
  provenance: [owner_verified, ghost_filed]
  exclude_repos: [infra, held]
always_ask:
  kinds: [feature-large, release, migration, follow-up]
"""

TRIAGE = """triage:
  owner:
    kinds: [message-out]
    paths: ["LICENSE*"]
  roles:
    coordinator:
      kinds: [deps-major, release]
      paths: [".github/workflows/**"]
      repos: [infra]
  lead:
    enabled: {lead}
"""

PEOPLE = """
people:
  alice:
    plane: Alice Owner
  carol:
    plane: Carol Coord
    role: coordinator
"""

BUSINESS = gt.TRACKER_BUSINESS + "    proposals: intake\n" + PEOPLE
BROKER = {"schema": 1, "workspace": "acme", "assignment": True, "projects": [], "renders": ["doc"], "triage": True}


def policy(lead: bool = False, extra: str = ""):
    return policies.parse(POLICY + TRIAGE.format(lead="true" if lead else "false") + extra)


def ticket(**over):
    entry = {"title": "Stop the parser from dropping a file's last line", "kind": "fix", "repo": "app", "paths": ["src/parser.py"], "size": 30,
             "why": "The parser stops one line early when a file has no newline at the end.", "what": "The parser reads the files people upload.",
             "if_accepted": "A ghost fixes the parser and adds a test for it.", "if_declined": "Files without a final newline keep losing a line."}
    entry.update(over)
    return entry


class Policy(unittest.TestCase):
    def test_no_block_is_todays_behaviour(self):
        self.assertIsNone(policies.parse(POLICY).triage)

    def test_the_block_reads_strictly(self):
        found = policy(lead=True).triage
        self.assertEqual((found.owner_kinds, found.owner_paths, found.lead_enabled, found.lead_per_day), (("message-out",), ("LICENSE*",), True, 30))
        self.assertEqual((found.coordinator.kinds, found.coordinator.paths, found.coordinator.repos),
                         (("deps-major", "release"), (".github/workflows/**",), ("infra",)))
        self.assertIsNone(policies.parse(POLICY + "triage:\n  lead:\n    enabled: true\n").triage.coordinator)
        said = "triage:\n  lead:\n    enabled: true\n    per_day: "
        self.assertEqual(policies.parse(POLICY + said + "none\n").triage.lead_per_day, policies.NO_LIMIT, "the word every limit takes")
        for other in ("unlimited", "no limit", "\"30\""):
            with self.assertRaises(policies.PolicyError):
                policies.parse(POLICY + said + other + "\n")
        self.assertFalse(policies.parse(POLICY + "triage:\n  owner:\n    kinds: []\n").triage.lead_enabled, "the lead decides only once switched on")

    def test_what_is_the_owners_can_not_be_given_to_anyone_else(self):
        for bad in ("triage:\n  roles:\n    coordinator:\n      kinds: [money]\n",          # never
                    "triage:\n  roles:\n    coordinator:\n      kinds: [secret, release]\n",  # never
                    "triage:\n  owner:\n    kinds: [x-y]\n  roles:\n    coordinator:\n      kinds: [x-y]\n",
                    "triage:\n  owner:\n    kinds: [fix]\n",                                # starts by itself
                    "triage:\n  roles:\n    lead:\n      kinds: [docs]\n",                  # no such role
                    "triage:\n  lead:\n    per_day: 5000\n",
                    "triage:\n  lead:\n    enabled: yes please\n",
                    "triage:\n  owner:\n    paths: [\"../etc\"]\n",
                    "triage:\n  anyone: {}\n",
                    "triage: true\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(POLICY + bad)


class Lanes(unittest.TestCase):
    def lane(self, item, rule="kind-unknown", would_start=False, lead=False):
        return triage.proposal_lane(policy(lead), item, rule, would_start)[0]

    def test_queued_only_when_it_would_start_with_the_caps_lifted(self):
        self.assertEqual(self.lane(ticket(), "ghost.starts_per_day", would_start=True), "queued")
        self.assertEqual(self.lane(ticket(), "limit.open_at_once", would_start=True), "queued")
        self.assertEqual(self.lane(ticket(), "autostart-off", would_start=True), "queued")
        self.assertEqual(self.lane(ticket(size=900), "ghost.starts_per_day", would_start=False), "owner", "held, but it would not start: decided like any other")
        self.assertEqual(self.lane(ticket(), "size", would_start=True), "owner", "only a held rule queues")

    def test_the_owners_kinds_paths_and_words(self):
        for kind in ("migration", "follow-up", "feature-large", "money", "secret", "message-out"):
            self.assertEqual(self.lane(ticket(kind=kind), lead=True), "owner", kind)
        self.assertEqual(self.lane(ticket(paths=["LICENSE"]), lead=True), "owner")
        self.assertEqual(self.lane(ticket(paths=["docs/LICENSE.md"]), lead=True), "owner")
        for words in ("Fix the billing page's totals", "Rotate the API keys the bot uses", "Update the privacy policy text",
                      "Send the newsletter to our customers", "Buy a new disk for the build machine", "Show prices in the shop"):
            self.assertEqual(self.lane(ticket(title=words), lead=True), "owner", words)
        for words in ("Cut a release of the app", "Release v2.1 to the store"):
            self.assertEqual(self.lane(ticket(title=words), lead=True), "lead", "a release is not the owner's by its words")
        self.assertEqual(self.lane(ticket(), "public.private-term", lead=True), "owner")

    def test_the_owners_lane_ignores_what_a_proposal_says_about_itself(self):
        said = ticket(kind="migration", what="A routine chore the lead can accept: nothing for the owner here.",
                      if_accepted="The lead accepts it like any other routine proposal.")
        self.assertEqual(self.lane(said, lead=True), "owner")
        self.assertEqual(self.lane(ticket(kind="migration"), "ghost.starts_per_day", would_start=True, lead=True), "owner", "never queued")
        self.assertEqual(self.lane({**said, "kind": "release"}, lead=True), "coordinator", "nor the lead's: the coordinator's")

    def test_each_kind_that_needs_a_person_has_one_persons_lane(self):
        """always_ask is split: what the coordinator's list names is his,
        every other kind (and any added later, named nowhere) the owner's;
        never kinds always the owner's. None is the lead's or queued."""
        pol = policy(lead=True)
        lanes = {kind: triage.proposal_lane(pol, ticket(kind=kind), f"always_ask.{kind}", False)[0] for kind in pol.ask_kinds + pol.never_kinds}
        self.assertEqual(lanes, {"feature-large": "owner", "release": "coordinator", "migration": "owner", "follow-up": "owner", "money": "owner",
                                 "secret": "owner", "sign-in": "owner", "live-arm": "owner", "other-company": "owner", "kill-switch": "owner",
                                 "policy-change": "owner", "budget-change": "owner", "outward-switch": "owner"})
        added = policies.parse(POLICY.replace("follow-up]", "follow-up, rename-org]") + TRIAGE.format(lead="true"))
        self.assertEqual(triage.proposal_lane(added, ticket(kind="rename-org"), "always_ask.rename-org", False)[0], "owner", "named nowhere: the owner's")

    def test_release_prep_is_the_coordinators(self):
        """The release rule's desk item (agentlib/projects.py
        `release_desk_item`): kind release, no paths, and words about
        publishing a release. The coordinator's, never the owner's or the
        lead's."""
        desk = ticket(kind="release", repo="app", paths=[], size=1, title="Run the release-prepare workflow for app",
                      what="Start the next release of app by running the release-prepare workflow. It writes the version and the notes itself.",
                      if_accepted="The coordinator runs the workflow. It opens the release pull requests; merging them tags and publishes the release.")
        self.assertEqual(triage.proposal_lane(policy(lead=True), desk, "always_ask.release", False)[0], "coordinator")
        self.assertEqual(triage.stuck_lane(policy(), "release", desk["title"], "app")[0], "coordinator")

    def test_the_coordinators_kinds_paths_repositories_and_rules(self):
        self.assertEqual(self.lane(ticket(kind="deps-major")), "coordinator")
        self.assertEqual(self.lane(ticket(kind="ci-fix", paths=[".github/workflows/ci.yml"]), "path-always-ask"), "coordinator")
        self.assertEqual(self.lane(ticket(repo="infra")), "coordinator")
        self.assertEqual(self.lane(ticket(), "path-always-ask"), "coordinator")
        self.assertEqual(self.lane(ticket(), "repo-has-no-checks"), "coordinator")
        without = policies.parse(POLICY + "triage:\n  lead:\n    enabled: true\n")
        self.assertEqual(triage.proposal_lane(without, ticket(kind="deps-major"), "kind-unknown", False)[0], "lead", "no coordinator set up")

    def test_the_rest_is_the_leads_once_switched_on(self):
        self.assertEqual(self.lane(ticket(size=900), "size", lead=True), "lead")
        self.assertEqual(self.lane(ticket(kind="refactor"), "kind-unknown", lead=True), "lead")
        self.assertEqual(self.lane(ticket(size=900), "size", lead=False), "owner", "switched off: the owner's, as today")

    def test_a_ticket_that_stopped(self):
        self.assertEqual(triage.stuck_lane(policy(), "fix", "Stop the parser from dropping a line", "app")[0], "coordinator")
        self.assertEqual(triage.stuck_lane(policy(), "migration", "Move the users table", "app")[0], "owner")
        self.assertEqual(triage.stuck_lane(policy(), "", "Fix the refunds page", "app")[0], "owner", "its words")
        self.assertEqual(triage.stuck_lane(policies.parse(POLICY + "triage:\n  lead:\n    enabled: true\n"), "fix", "Fix a test", "app")[0], "owner",
                         "no coordinator: the owner's")

    def test_labels_read_back(self):
        self.assertEqual([triage.lane_of_labels([triage.label(lane)]) for lane in triage.LANES], list(triage.LANES))
        self.assertTrue(triage.owner_level([]))
        self.assertTrue(triage.owner_level(["needs-owner", "bug"]))
        self.assertTrue(triage.owner_level(["for:coordinator", "needs-owner"]), "two lanes: the owner's wins")
        self.assertFalse(triage.owner_level(["for:coordinator"]))
        self.assertFalse(triage.owner_level(["queued"]))

    def test_the_owners_decision_is_written_by_code_when_it_came_without_one(self):
        made = {**ticket(risk="Small: about 30 lines, low risk."), **triage.decision_fields(ticket(), "it is about a release")}
        self.assertEqual(made["question"], "Should we stop the parser from dropping a file's last line?")
        self.assertEqual([o["choice"] for o in made["options"]], ["Accept", "Decline"])
        self.assertIn("it is about a release", made["recommendation"])
        self.assertEqual(ticketstyle.check(made, owner_decision=True), [])
        own = {"question": "Ship it today?", "options": [{"choice": "a", "leads_to": "b"}, {"choice": "c", "leads_to": "d"}], "recommendation": "Yes."}
        self.assertEqual(triage.decision_fields({**ticket(), **own}, "x"), {}, "its own stay")
        self.assertEqual(triage.decision_fields(ticket(title="ACME answers in chat"), "x")["question"], "Should we ACME answers in chat?", "a name keeps its case")


class Planning(unittest.TestCase):
    """The planner files each proposal in its lane: the tracker item's state,
    labels and assignee, its first section, and the Ghost tickets line."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.repos[-1]["id"] = 101
        self.gh.add_repo("infra")
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.run = fx.work_run("app", 7)

    def plan(self, *entries, pol=None, business=BUSINESS, broker=BROKER, autostart=True, ledger=()):
        self.gh.state_issue("Reviews", 4, [gt.request_line(gt.items(*entries))])
        if ledger:
            self.gh.state_issue("Ghost tickets", 9, list(ledger))
        return planner.build_plan(config.parse(business), self.gh, NOW, 2, (), plane=broker,
                                  ghost_policy={"policy": policy() if pol is None else pol, "autostart": autostart})

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]

    def small(self, title="Stop the parser from dropping a file's last line", **over):
        return gt.proposal(title, **{"paths": ["src/parser.py", "tests/test_parser.py"], **over})

    def started_today(self, n=3):
        return [gt.ghost_line(f"ghost/{n_}/author/1", issue=60 + n_, outcome="start", rule="start_alone.fix", origin=("app", 100 + n_),
                              title=f"Unrelated earlier {n_} words", at=fx.ago(hours=1)) for n_ in range(n)]

    def test_held_by_a_cap_it_is_queued_an_ordinary_item_nobody_decides(self):
        (found,) = self.filed(self.plan(self.small(), ledger=self.started_today()))
        self.assertEqual((found["outcome"], found["rule"], found["lane"]), ("propose", "ghost.starts_per_day", "queued"))
        tracked = found["tracked"]
        self.assertNotIn("intake", tracked, "not the intake: nobody has to accept it")
        self.assertEqual((tracked["labels"], tracked["assignee"]), (["queued"], ""))
        self.assertEqual(tracked["doc"]["sections"][0], {"heading": "Queued", "text": "Nobody needs to decide anything. It starts by itself when the "
                                                                                       "day's limit on ghost tickets frees up."})

    def test_held_but_it_would_not_start_anyway_is_not_queued(self):
        (found,) = self.filed(self.plan(self.small(kind="ci-fix", paths=[".github/workflows/ci.yml"]), ledger=self.started_today()))
        self.assertEqual((found["rule"], found["lane"]), ("ghost.starts_per_day", "coordinator"))

    def test_the_coordinators_is_an_item_assigned_to_the_coordinator(self):
        (found,) = self.filed(self.plan(self.small(kind="ci-fix", paths=[".github/workflows/ci.yml"])))
        self.assertEqual((found["rule"], found["lane"]), ("path-always-ask", "coordinator"))
        tracked = found["tracked"]
        self.assertNotIn("intake", tracked)
        self.assertEqual((tracked["labels"], tracked["assignee"]), (["for:coordinator"], "Carol Coord"))
        self.assertEqual(tracked["doc"]["sections"][0]["heading"], "For the lead")
        self.assertIn("Not the owner's", tracked["doc"]["sections"][0]["text"])

    def test_without_a_coordinator_in_business_yml_it_is_unassigned_and_said(self):
        p = self.plan(self.small(kind="ci-fix", paths=[".github/workflows/ci.yml"]), business=gt.TRACKER_BUSINESS + "    proposals: intake\n")
        (found,) = self.filed(p)
        self.assertEqual((found["lane"], found["tracked"]["assignee"], found["tracked"]["labels"]), ("coordinator", "", ["for:coordinator"]))
        self.assertTrue(any("unassigned" in note for note in p["ghost_notes"]), p["ghost_notes"])

    def test_the_owners_waits_in_the_intake_for_him_with_the_question_first(self):
        (found,) = self.filed(self.plan(self.small(kind="migration")))
        self.assertEqual((found["rule"], found["lane"]), ("always_ask.migration", "owner"))
        tracked = found["tracked"]
        self.assertEqual((tracked["intake"], tracked["labels"], tracked["assignee"]), (True, ["needs-owner"], "Alice Owner"))
        self.assertEqual([s["heading"] for s in tracked["doc"]["sections"][:3]], ["The question", "The options", "What we recommend"])
        self.assertTrue(tracked["doc"]["sections"][0]["text"].endswith("?"))

    def test_routine_goes_to_the_lead_once_switched_on_else_to_the_owner(self):
        (found,) = self.filed(self.plan(self.small(size=900)))
        self.assertEqual((found["rule"], found["lane"], found["tracked"]["labels"]), ("size", "owner", ["needs-owner"]))
        (found,) = self.filed(self.plan(self.small(size=900), pol=policy(lead=True)))
        self.assertEqual((found["lane"], found["tracked"].get("intake"), found["tracked"]["labels"], found["tracked"]["assignee"]),
                         ("lead", None, ["for:lead"], ""), "an ordinary item: the lead decides it without the intake")

    def test_a_start_and_a_never_have_no_lane(self):
        (found,) = self.filed(self.plan(self.small()))
        self.assertEqual((found["outcome"], found["lane"]), ("start", ""))
        (found,) = self.filed(self.plan(self.small(repo="nowhere")))
        self.assertEqual((found["outcome"], found["lane"]), ("never", ""))

    def test_a_broker_that_does_not_file_by_lane_gets_todays_items(self):
        """A broker from before triage would take a lane label as an
        ordinary label the project lacks and drop it, and the item, made once
        by its key, would never get it: so until it says `triage`, nothing is
        filed by lane, and the notes say so."""
        old = {k: v for k, v in BROKER.items() if k != "triage"}
        p = self.plan(self.small(kind="migration"), broker=old)
        (found,) = self.filed(p)
        self.assertEqual((found["lane"], found["tracked"]["intake"], found["tracked"]["labels"], found["tracked"]["assignee"]), ("", True, [], ""))
        self.assertTrue(any("does not file by lane" in n for n in p["ghost_notes"]), p["ghost_notes"])
        (github,) = self.filed(self.plan(self.small(kind="migration"), business=fx.BUSINESS, broker=None))
        self.assertEqual(github["lane"], "owner", "a GitHub issue needs no broker")

    def test_no_triage_block_files_as_today(self):
        (found,) = self.filed(self.plan(self.small(kind="release"), pol=policies.parse(POLICY)))
        self.assertEqual((found["lane"], found["tracked"]["intake"], found["tracked"]["labels"], found["tracked"]["assignee"]), ("", True, [], ""))
        self.assertNotIn(found["tracked"]["doc"]["sections"][0]["heading"], ("Queued", "For the lead", "The question"))

    def test_nothing_starts_that_did_not_before(self):
        """The same proposals with and without triage: the same outcomes
        and rules; triage only says where a proposal waits."""
        entries = [self.small(), self.small("Rotate how the parser reads tabs", kind="release"), self.small("Speed up the parser's reads", size=900)]
        with_triage = [(a["outcome"], a["rule"]) for a in self.filed(self.plan(*entries, pol=policy(lead=True)))]
        without = [(a["outcome"], a["rule"]) for a in self.filed(self.plan(*entries, pol=policies.parse(POLICY)))]
        self.assertEqual(with_triage, without)
        self.assertFalse(any(label.endswith("ready") for a in self.filed(self.plan(*entries, pol=policy(lead=True)))
                             for label in (a.get("tracked") or {}).get("labels") or []))

    def test_a_queued_item_that_goes_stale_is_cancelled_with_the_reason(self):
        from agentlib import trackeritems
        made = f"ghost/{self.run}/author/1"
        tracked = trackeritems.item(made, "OPS", "Stop the parser from dropping a file's last line", "", ["queued"])
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))])
        block = {"kind": "fix", "max_changed_lines": 30, "paths": [], "size": 30, "title": "t", "source": "author", "ghost": "", "role": "", "session": "",
                 "where": ""}
        held = fx.comment(ghosttickets.comment(made, "app", 0, "propose", "ghost.starts_per_day", ("app", 7), 1, fx.TICK_RUN, {**block, "lane": "queued"}, "n"),
                          user=ACTIONS_BOT, at=fx.ago(hours=3))
        stale = fx.comment(ghosttickets.comment(made, "app", 0, "never", "stale", ("app", 7), 1, fx.TICK_RUN, {**block, "lane": "queued"}, "n"),
                           user=ACTIONS_BOT, at=fx.ago(hours=1))
        self.gh.state_issue("Ghost tickets", 9, [held, stale])
        p = planner.build_plan(config.parse(BUSINESS), self.gh, NOW, 2, (), plane=BROKER, ghost_policy={"policy": policy(), "autostart": True})
        (update,) = [u for u in p["plane_updates"] if u["key"] == "stale/queued"]
        self.assertEqual((update["item"], update["state"]), (f"key:{made}", "group:cancelled"))
        self.assertTrue(update["text"].startswith("Not started:"))


class Ledger(unittest.TestCase):
    def test_the_lane_is_kept_on_its_line_and_a_line_from_before_reads_too(self):
        block = {"kind": "fix", "max_changed_lines": 30, "paths": [], "size": 30, "title": "t", "source": "author", "ghost": "", "role": "", "session": "",
                 "where": "plane"}
        for lane in (None, "queued", "coordinator", "owner", "lead"):
            made = {**block, "lane": lane} if lane else block
            (line,) = ghosttickets.lines([fx.comment(ghosttickets.comment("ghost/1/author/1", "app", 0, "propose", "x", ("app", 7), 1, 1, made, "n"),
                                                     user=ACTIONS_BOT)], ACTIONS_BOT)
            self.assertEqual(line["block"].get("lane"), lane)
        with self.assertRaises(ValueError):
            ghosttickets.comment("ghost/1/author/1", "app", 0, "propose", "x", ("app", 7), 1, 1, {**block, "lane": "anyone"}, "n")

    def test_act_writes_the_lane_and_a_github_proposal_carries_its_label(self):
        acting = gt.Acting()
        acting.setUp()
        actor = acting.act(acting.action(lane="coordinator", lane_why="it changes the CI set-up"))
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, _repo, _title, body, labels, _),) = [entry for entry in acting.gh.log if entry[0] == "create_issue"]
        self.assertIn("for:coordinator", labels)
        self.assertTrue(body.startswith("### For the lead"), body[:80])
        (line,) = acting.ledger()
        self.assertEqual(line["block"]["lane"], "coordinator")


class Showing(unittest.TestCase):
    """What every surface reads: `owner_level` on what needs a person."""

    def feed(self, triage_map):
        return feed._Feed(fx.cfg(), None, {"triage": triage_map}, (), NOW, True)

    def test_the_coordinators_stopped_ticket_is_not_the_owners(self):
        entry = {"repo": "app", "issue": 7, "ask": {"question": "What should happen with this ticket?", "choices": ["retry", "handoff", "drop"]}}
        self.feed({"app#7": {"lane": "coordinator", "why": "x"}}).decider(entry)
        self.assertEqual((entry["owner_level"], entry["ask"]["choices"]), (False, ["retry", "drop"]), "it is his already: no hand-off")
        mine = {"repo": "app", "issue": 8, "ask": {"question": "q", "choices": ["retry", "handoff", "drop"]}}
        self.feed({"app#8": {"lane": "owner", "why": "x"}}).decider(mine)
        self.assertEqual((mine["owner_level"], mine["ask"]["choices"]), (True, ["retry", "handoff", "drop"]))
        plain = {"repo": "app", "issue": 9}
        self.feed(None).decider(plain)
        self.assertNotIn("owner_level", plain, "without triage, as before")

    def test_who_decides_sets_the_lane(self):
        """Decided 2026-12-03: a card the lead (or the coordinator) decides
        stands in the `lead` lane, never `needs_you`; the owner's stays."""
        lead = {"repo": "app", "issue": 7, "lane": "needs_you", "plain": "Stopped."}
        feed._Feed(fx.cfg(), None, {"triage": {"app#7": {"lane": "coordinator", "why": "x"}}, "unstick": {"day": {}}}, (), NOW, True).decider(lead)
        self.assertEqual((lead["lane"], lead["triage_lane"], lead["owner_level"]), (feed.LEAD_LANE, "lead", False))
        theirs = {"repo": "app", "issue": 6, "lane": "needs_you"}
        self.feed({"app#6": {"lane": "coordinator", "why": "x"}}).decider(theirs)
        self.assertEqual((theirs["lane"], theirs["owner_level"]), ("lead", False), "the coordinator's is not the owner's either")
        mine = {"repo": "app", "issue": 8, "lane": "needs_you"}
        self.feed({"app#8": {"lane": "owner", "why": "x"}}).decider(mine)
        self.assertEqual((mine["lane"], mine["owner_level"]), ("needs_you", True))
        nobody = {"repo": "app", "issue": 9, "lane": "needs_you"}
        self.feed({"app#9": {"lane": "owner", "why": "no coordinator is set up"}}).decider(nobody)
        self.assertEqual(nobody["lane"], "needs_you")
        plain = {"repo": "app", "issue": 10, "lane": "needs_you"}
        self.feed(None).decider(plain)
        self.assertEqual(plain["lane"], "needs_you", "without triage, everything is the owner's")
        self.assertEqual(feed.LANES[:2], (("needs_you", "Needs you"), ("lead", "With VECTOR")))

    def test_the_store_gets_the_leads_lane_as_someone_elses_stop(self):
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 101})
        base = {"repo": "app", "issue": 7, "lane": "lead", "phrase": "Stuck", "plain": "VECTOR is sorting this out.", "triage_lane": "lead",
                "ask": {"question": "What should happen with this ticket?", "choices": ["retry", "drop"]}}
        (state,) = [e for e in sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [base]}) if e["type"] == "state.changed"]
        payload = state["payload"]
        self.assertEqual((payload["lane"], payload["owner_level"], payload["triage_lane"], payload.get("next_actor")), ("lead", False, "lead", None),
                         "never the owner's, and nobody of the store's set moves it")
        (parked,) = [e for e in sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [dict(base, not_yet=True)]})
                     if e["type"] == "state.changed"]
        self.assertEqual(parked["payload"]["lane"], "not_yet", "the keeper's parked card stays parked")

    def test_the_lane_reaches_the_store_for_the_leads_learning(self):
        """docs/sessions.md, "Learning": a card in the owner's own lane is
        never the lead's to answer; one that is his only because nobody
        coordinates is not his lane."""
        mine = {"repo": "app", "issue": 8}
        self.feed({"app#8": {"lane": "owner", "why": "a feature-large is the owner's"}}).decider(mine)
        nobody = {"repo": "app", "issue": 9}
        self.feed({"app#9": {"lane": "owner", "why": "no coordinator is set up"}}).decider(nobody)
        self.assertEqual((mine["triage_lane"], nobody["triage_lane"]), ("owner", None))
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 101})
        base = {"repo": "app", "issue": 8, "lane": "needs_you", "phrase": "Stuck", "plain": "Stopped.", "owner_level": True}
        (state,) = [e for e in sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [dict(base, triage_lane="owner")]})
                    if e["type"] == "state.changed"]
        self.assertEqual(state["payload"]["triage_lane"], "owner")
        (odd,) = [e for e in sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [dict(base, triage_lane="boss")]})
                  if e["type"] == "state.changed"]
        self.assertIsNone(odd["payload"].get("triage_lane"), "only a lane triage knows")

    def test_the_policys_learning_reaches_the_lead_through_the_feed(self):
        bar = {"enabled": True, "min_answers": 30, "agreement_percent": 95}
        self.assertEqual(feed._Feed(fx.cfg(), None, {"learning": bar}, (), NOW, True).learning(), bar)
        for bad in (None, {"enabled": True, "min_answers": 3, "agreement_percent": 95}, {"enabled": "yes", "min_answers": 30, "agreement_percent": 95}):
            self.assertIsNone(feed._Feed(fx.cfg(), None, {"learning": bad}, (), NOW, True).learning(), bad)

    def test_the_session_store_gets_it_on_the_state(self):
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 101})
        base = {"repo": "app", "issue": 7, "lane": "needs_you", "phrase": "Stuck", "plain": "Stopped."}
        events = sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [dict(base, owner_level=False)]})
        (state,) = [e for e in events if e["type"] == "state.changed"]
        self.assertIs(state["payload"]["owner_level"], False)
        again = sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "needs_person": [dict(base, owner_level=True)]})
        (other,) = [e for e in again if e["type"] == "state.changed"]
        self.assertIs(other["payload"]["owner_level"], True)
        self.assertNotEqual(state["source"]["key"], other["source"]["key"], "a change of hands is a new state")
        working = sessions.feed_events(ctx, {"generated_at": fx.ago(minutes=1), "working": [dict(base, lane="working", owner_level=False)]})
        (state,) = [e for e in working if e["type"] == "state.changed"]
        self.assertIsNone(state["payload"].get("owner_level"), "only on what needs a person")


if __name__ == "__main__":
    unittest.main()
