"""Who wears a session (docs/ghosts.md): the identity index, the strict
ghosts.yml parser, the resolver, and the planner writing `ghost=` into the
start lines, the plan, the feed and the receipt. Display data: the tests
also hold that nothing decides by it."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import fake_github as fx  # noqa: E402
from fake_github import ACTIONS_BOT, NOW, SHA, FakeGitHub  # noqa: E402

import act  # noqa: E402
import session_tick  # noqa: E402
from agentlib import config, feed, ghosts, markers, planner, receipt, schedules, sessionids, starts  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = ghosts.load(ROOT)
INDEX = REGISTRY.ghosts
CODERS = sorted(g for g, e in INDEX.items() if e["role"] == "coder")
REVIEWERS = sorted(g for g, e in INDEX.items() if e["role"] == "reviewer")
NOT_PUBLIC = "not_a_public_ghost"   # stands for any id outside the public roster


def registry(text: str = "") -> ghosts.Registry:
    return ghosts.Registry({"identity_version": REGISTRY.identity_version, "ghosts": INDEX}, config.parse_ghosts(text, INDEX))


class TheIndex(unittest.TestCase):
    def test_the_committed_index_is_the_public_roster_with_vector_as_lead(self):
        self.assertGreaterEqual(len(INDEX), 20)
        self.assertEqual(INDEX["vector"]["role"], "lead")
        self.assertRegex(REGISTRY.identity_version, r"^[0-9a-f]{40}$")
        self.assertTrue(CODERS and len(REVIEWERS) >= 2)
        with open(os.path.join(ROOT, ghosts.INDEX_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(sorted(g["id"] for g in data["ghosts"]), sorted(INDEX))

    def test_an_index_out_of_shape_is_refused_whole(self):
        good = {"identity_version": "a" * 40, "ghosts": [{"id": "deepwire", "callsign": "Deepwire", "role": "security", "specialties": [], "voice_use": []}]}
        ghosts.parse_index(json.dumps(good))
        bad = [
            {**good, "extra": 1},
            {**good, "identity_version": "main"},
            {**good, "ghosts": []},
            {**good, "ghosts": good["ghosts"] * 2},
            {**good, "ghosts": [{**good["ghosts"][0], "never": ["x"]}]},
            {**good, "ghosts": [{**good["ghosts"][0], "id": "Deep Wire"}]},
            {**good, "ghosts": [{**good["ghosts"][0], "callsign": "<b>x</b>"}]},
        ]
        for data in bad:
            with self.assertRaises(ghosts.RegistryError, msg=data):
                ghosts.parse_index(json.dumps(data))
        with self.assertRaises(ghosts.RegistryError):
            ghosts.parse_index("not json")

    def test_without_the_index_there_is_no_registry(self):
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(config.ConfigError):
                ghosts.load(empty)


class TheMapping(unittest.TestCase):
    def test_the_committed_file_parses_and_no_file_means_the_defaults(self):
        self.assertEqual((REGISTRY.settings.roster, REGISTRY.lead, REGISTRY.settings.pool), ("public", "vector", "rotate"))
        self.assertEqual(config.parse_ghosts(None, INDEX), config.GhostSettings())
        self.assertEqual(config.parse_ghosts("", INDEX), config.GhostSettings())

    def test_a_full_mapping(self):
        settings = config.parse_ghosts(
            "roster: public\nlead: vector\npins:\n  review:\n    gate: tsarina\n  schedule:\n    ci-doctor: failsafe\n"
            f"roles:\n  coder: [{CODERS[0]}, {CODERS[1]}]\nkind_roles:\n  docs: scribe\npool: pinned-only\nexclude: [{CODERS[2]}]\n", INDEX)
        self.assertEqual(settings.pins, {"review/gate": "tsarina", "schedule/ci-doctor": "failsafe"})
        self.assertEqual(settings.roles, {"coder": (CODERS[0], CODERS[1])})
        self.assertEqual((settings.kind_roles, settings.pool, settings.exclude), ({"docs": "scribe"}, "pinned-only", (CODERS[2],)))

    def test_an_id_outside_the_public_index_is_refused_wherever_it_is_named(self):
        for text in (f"lead: {NOT_PUBLIC}\n", f"pins:\n  review:\n    gate: {NOT_PUBLIC}\n", f"pins:\n  schedule:\n    ci-doctor: {NOT_PUBLIC}\n",
                     f"roles:\n  coder: [{CODERS[0]}, {NOT_PUBLIC}]\n", f"exclude: [{NOT_PUBLIC}]\n"):
            with self.assertRaises(config.ConfigError, msg=text) as caught:
                config.parse_ghosts(text, INDEX)
            self.assertIn("not in the public identity index", str(caught.exception))

    def test_everything_else_out_of_shape_is_refused(self):
        for text in ("colour: red\n", "roster: acme\n", "lead: deepwire\n", "pool: random\n", "pins:\n  work:\n    x: deepwire\n",
                     "pins:\n  review:\n    third: deepwire\n", "pins:\n  review:\n    gate: tsarina\n    second: tsarina\n",
                     "pins:\n  review:\n    gate: vector\n", "roles:\n  coder: [vector]\n", "roles:\n  lead: [deepwire]\n", "roles:\n  coder: []\n",
                     "roles:\n  coder: [deepwire, deepwire]\n", "kind_roles:\n  fix: lead\n", "exclude: [vector]\n", "exclude: deepwire\n",
                     "pins:\n  review:\n    gate: tsarina\nexclude: [tsarina]\n", f"roles:\n  coder: [{CODERS[0]}]\nexclude: [{CODERS[0]}]\n",
                     "roles: [a]\n", "pins:\n  schedule:\n    Bad_Id: deepwire\n"):
            with self.assertRaises(config.ConfigError, msg=text):
                config.parse_ghosts(text, INDEX)


class Ids(unittest.TestCase):
    def test_the_session_id_is_the_stores_own(self):
        for slug in ("bromigos", "example-co"):
            tenant = sessionids.tenant_id(slug)
            for anchor in ("github:1475073738#12", "lead:" + "a" * 32, "plane:01234567-89ab-cdef-0123-456789abcdef", "assistant:vector"):
                self.assertEqual(ghosts.session_ref(slug, anchor), sessionids.session_id(tenant, anchor))

    def test_the_tenant_is_the_brokers_name_for_the_business(self):
        for name in ("Bromigos", "Example Co", "A.B__c", "Ünï Co", "--"):
            self.assertEqual(ghosts.tenant_slug(name), session_tick.broker_name(name))

    def test_the_anchor_is_the_ticks_own(self):
        from agentlib import sessions
        ctx = sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101}, lead={("app", 7): "b" * 32},
                               plane={("app", 8): "01234567-89ab-cdef-0123-456789abcdef"})
        self.assertEqual(ghosts.fleet_anchor(101, 7, "b" * 32), ctx.anchor("app", 7))
        self.assertEqual(ghosts.fleet_anchor(101, 8, None, "01234567-89ab-cdef-0123-456789abcdef"), ctx.anchor("app", 8))
        self.assertEqual(ghosts.fleet_anchor(101, 9), ctx.anchor("app", 9))
        self.assertIsNone(ghosts.fleet_anchor(None, 9))


class TheResolver(unittest.TestCase):
    def anchors(self, n=40):
        return [f"github:101#{i}" for i in range(1, n + 1)]

    def test_the_same_facts_give_the_same_ghost_everywhere_and_always(self):
        for anchor in self.anchors():
            first = REGISTRY.fleet_task("bromigos", anchor)
            self.assertEqual(first, registry().fleet_task("bromigos", anchor))
            self.assertEqual(first["id"], registry().fleet_task("bromigos", anchor)["id"])
            self.assertIn(first["id"], CODERS)
            self.assertEqual((first["roster"], first["assigned_by"], first["identity_version"]), ("public", "registry", REGISTRY.identity_version))
        spread = {REGISTRY.fleet_task("bromigos", a)["id"] for a in self.anchors()}
        self.assertEqual(spread, set(CODERS), "every coder takes a turn")
        self.assertNotEqual([REGISTRY.fleet_task("bromigos", a)["id"] for a in self.anchors()],
                            [REGISTRY.fleet_task("other-co", a)["id"] for a in self.anchors()], "the business is in the hash")

    def test_vector_and_the_excluded_are_never_put_on_a_session(self):
        mapping = registry(f"exclude: [{CODERS[0]}]\n")
        for anchor in self.anchors(200):
            for role in ("coder", "no_such_role"):
                found = mapping.assign("bromigos", ghosts.session_ref("bromigos", anchor), role)
                self.assertNotIn(found["id"], ("vector", CODERS[0]))
        self.assertEqual(REGISTRY.assistant(), {"id": "vector", "roster": "public", "assigned_by": "pin", "identity_version": REGISTRY.identity_version})

    def test_the_order_is_pin_then_role_map_then_registry_then_rotation(self):
        mapping = registry(f"pins:\n  review:\n    gate: deepwire\nroles:\n  coder: [{CODERS[0]}]\n")
        self.assertEqual(mapping.review("bromigos", "github:101#1")["gate"]["assigned_by"], "pin")
        self.assertEqual(mapping.review("bromigos", "github:101#1")["gate"]["id"], "deepwire")
        self.assertEqual(mapping.fleet_task("bromigos", "github:101#1"), mapping.record(CODERS[0], "role"))
        unknown_role = REGISTRY.assign("bromigos", "x", "no_such_role")
        self.assertEqual(unknown_role["assigned_by"], "rotation")
        self.assertIsNone(registry("pool: pinned-only\n").fleet_task("bromigos", "github:101#1"), "pinned-only: nobody unless listed")
        self.assertEqual(registry(f"pool: pinned-only\nroles:\n  coder: [{CODERS[1]}]\n").fleet_task("bromigos", "github:101#1")["id"], CODERS[1])

    def test_a_ghost_on_another_in_flight_item_is_passed_over_while_another_is_free(self):
        anchor = "github:101#1"
        first = REGISTRY.fleet_task("bromigos", anchor)["id"]
        second = REGISTRY.fleet_task("bromigos", anchor, skip={first})
        self.assertIn(second["id"], CODERS)
        self.assertNotEqual(second["id"], first)
        everyone = REGISTRY.fleet_task("bromigos", anchor, skip=set(CODERS))
        self.assertNotIn(everyone["id"], CODERS, "every coder busy: the next step's ghost")
        allbusy = REGISTRY.fleet_task("bromigos", anchor, skip=set(INDEX))
        self.assertEqual(allbusy["id"], first, "nobody free anywhere: the first step's choice stands")

    def test_the_kind_of_a_lead_task_picks_the_role(self):
        mapping = registry("kind_roles:\n  docs: scribe\n")
        scribes = sorted(g for g, e in INDEX.items() if e["role"] == "scribe")
        self.assertIn(mapping.fleet_task("bromigos", "lead:" + "c" * 32, "docs")["id"], scribes)
        self.assertIn(mapping.fleet_task("bromigos", "lead:" + "c" * 32, "fix")["id"], CODERS)

    def test_the_seats_gate_and_second_are_two_reviewers_and_checks_has_no_face(self):
        for anchor in self.anchors():
            seats = REGISTRY.review("bromigos", anchor)
            self.assertEqual(set(seats), {"gate", "second"}, "the system's own checks never wear a face")
            self.assertIn(seats["gate"]["id"], REVIEWERS)
            self.assertIn(seats["second"]["id"], REVIEWERS)
            self.assertNotEqual(seats["gate"]["id"], seats["second"]["id"])
        pinned = registry("pins:\n  review:\n    second: tsarina\n")
        for anchor in self.anchors():
            seats = pinned.review("bromigos", anchor)
            self.assertNotEqual(seats["gate"]["id"], seats["second"]["id"], "never the gate's ghost, pinned or not")

    def test_a_reviewer_is_never_the_sessions_own_ghost(self):
        for anchor in self.anchors():
            for author in REVIEWERS:
                seats = REGISTRY.review("bromigos", anchor, author=author)
                self.assertNotIn(author, (seats["gate"]["id"], seats["second"]["id"]))

    def test_schedules_wear_their_pin_or_their_role(self):
        failsafe = [g for g, e in INDEX.items() if e["role"] == "ci_doctor"]
        self.assertIn(REGISTRY.schedule("bromigos", "ci-doctor")["id"], failsafe)
        self.assertEqual(REGISTRY.schedule("bromigos", "ci-doctor"), REGISTRY.schedule("bromigos", "ci-doctor"))
        scouts = [g for g, e in INDEX.items() if e["role"] == "scout"]
        self.assertIn(REGISTRY.schedule("bromigos", "competitor-watch", "scout")["id"], scouts)
        self.assertEqual(registry("pins:\n  schedule:\n    ci-doctor: sable\n").schedule("bromigos", "ci-doctor")["id"], "sable")

    def test_every_schedule_role_is_a_role_of_the_index(self):
        roles = {e["role"] for e in INDEX.values()}
        for schedule in schedules.load_all(os.path.join(ROOT, "schedules")):
            self.assertIn(schedule.ghost_role or ghosts.SCHEDULE_ROLE, roles, schedule.id)

    def test_a_schedule_role_out_of_shape_is_refused(self):
        text = "---\nname: X\nwhen: daily 07:00\ntools: [web]\nghost_role: {}\n---\nA prompt that is long enough to count.\n"
        self.assertEqual(schedules.parse("x", text.format("scout")).ghost_role, "scout")
        for bad in ("lead", "Scout", "a b"):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("x", text.format(bad))


class LedgerLines(unittest.TestCase):
    GHOST = {"id": "fandroid", "assigned_by": "registry"}

    def test_a_start_line_carries_the_ghost_after_the_counted_fields(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=5, ghost=self.GHOST)
        self.assertTrue(line.endswith(" run=5 ghost=fandroid ghostby=registry -->"))
        (entry,) = markers.run_entries([fx.comment(line + "\nnote", user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["account"], entry["task"], entry["run"], entry["ghost"]), ("start", 1, "d" * 32, 5, self.GHOST))
        plain = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=5)
        self.assertIsNone(markers.run_entries([fx.comment(plain, user=ACTIONS_BOT)], ACTIONS_BOT)[0]["ghost"])
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=5, ghost={"id": "Bad Id", "assigned_by": "pin"})
        with self.assertRaises(ValueError):
            markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=5, ghost={"id": "fandroid", "assigned_by": "chosen"})

    def test_a_reader_from_before_the_field_reads_the_line_as_before(self):
        # The run ledger's old reader took any key of letters; the new keys are letters only.
        import re
        old = re.compile(r"\A<!-- agent-run((?: [a-z]+=[A-Za-z0-9._-]+)+) -->")
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=5, ghost=self.GHOST)
        self.assertIsNotNone(old.match(line))

    def test_the_start_check_still_finds_and_fits_a_line_with_a_ghost(self):
        inputs = {"repo": "app", "issue": 7, "epoch": fx.EPOCH, "account": 1, "task_hash": "d" * 32, "mode": "new"}
        nonce = starts.new_nonce()
        body = starts.stamped(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=self.GHOST), "work", nonce,
                              inputs, "note")
        (record,) = starts.records([fx.comment(body, user=ACTIONS_BOT)])
        self.assertEqual((record["nonce"], record["fields"]["task"]), (nonce, "d" * 32))
        line, legacy = starts._line("work", nonce, {**inputs, "nonce": nonce}, [record], NOW)
        self.assertFalse(legacy)

    def test_a_review_start_names_both_seats_and_old_lines_still_read(self):
        gate, second = {"id": "tsarina", "assigned_by": "registry"}, {"id": "revolver_lynx", "assigned_by": "registry"}
        line = markers.review_start_marker("app", 12, SHA, 9, gate=gate, second=second)
        (entry,) = markers.review_starts([fx.comment(line + "\nnote", user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["kind"], entry["pr"], entry["run"], entry["ghost"], entry["second"]), ("start", 12, 9, gate, second))
        old = markers.review_start_marker("app", 12, SHA, 9)
        (entry,) = markers.review_starts([fx.comment(old, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["run"], entry["ghost"], entry["second"]), (9, None, None))
        cancel = markers.review_start_marker("app", 12, SHA, 9, cancel=True, gate=gate)
        self.assertNotIn("ghost=", cancel)
        nonce = starts.new_nonce()
        inputs = {"repo": "app", "pr": 12, "sha": SHA}
        (record,) = starts.records([fx.comment(starts.stamped(line, "review", nonce, inputs, "note"), user=ACTIONS_BOT)])
        self.assertEqual((record["workflow"], record["fields"], record["nonce"]), ("review", {"repo": "app", "pr": 12, "sha": SHA}, nonce))

    def test_the_first_start_line_is_the_sessions_ghost(self):
        def at(hours):
            return fx.ago(hours=hours)
        entries = markers.run_entries([
            fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, run=1), user=ACTIONS_BOT, at=at(9)),
            fx.comment(markers.run_marker("start", "app", 8, fx.EPOCH, "new", 1, run=1, ghost=self.GHOST), user=ACTIONS_BOT, at=at(8)),
            fx.comment(markers.run_marker("start", "app", 8, fx.EPOCH, "fix", 1, run=1, ghost={"id": "redline", "assigned_by": "rotation"}),
                       user=ACTIONS_BOT, at=at(1)),
        ], ACTIONS_BOT)
        self.assertEqual(markers.first_ghost(entries, "app", 8), (True, self.GHOST))
        self.assertEqual(markers.first_ghost(entries, "app", 7), (True, None), "older than the field")
        self.assertEqual(markers.first_ghost(entries, "app", 9), (False, None))


class ThePlanner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.repos[-1]["id"] = 101

    def plan(self, reg=REGISTRY, **kwargs):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghosts=reg, **kwargs)

    def works(self, p):
        return [a for a in p["actions"] if a["type"] == "work"]

    def test_a_new_task_gets_a_coder_and_the_plan_and_feed_say_so(self):
        self.gh.add_issue("app", 7)
        p = self.plan()
        (work,) = self.works(p)
        expected = REGISTRY.fleet_task(ghosts.tenant_slug(fx.cfg().business), "github:101#7")
        self.assertEqual(work["ghost"], expected)
        self.assertIn(work["ghost"]["id"], CODERS)
        self.assertEqual(p["ghosts"], {"app#7": expected})

    def test_the_feed_shows_the_ghost_of_a_task_at_work(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        self.gh.runs.append(fx.run("work app#7 new a1"))
        kept = {"id": "koschei", "assigned_by": "registry"}
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=kept) + "\nnote",
                                      user=ACTIONS_BOT))
        p = self.plan(facts=feed.collect)
        self.assertEqual(p["ghosts"]["app#7"], REGISTRY.record("koschei", "registry"))
        built = feed.build(fx.cfg(), self.gh, p, (), NOW)
        (entry,) = built["working"]
        self.assertEqual((entry["issue"], entry["ghost"]), (7, kept))

    def test_without_a_registry_nothing_changes_but_the_missing_ghost(self):
        self.gh.add_issue("app", 7)
        with_ghosts, without = self.plan(), self.plan(reg=None)
        (a,), (b,) = self.works(with_ghosts), self.works(without)
        self.assertEqual({k: v for k, v in a.items() if k != "ghost"}, b, "a ghost decides nothing")
        self.assertNotIn("ghost", b)
        self.assertEqual(without["ghosts"], {})

    def test_two_new_tasks_in_one_tick_get_two_ghosts(self):
        for number in range(1, 9):
            self.gh.add_issue("app", number)
        p = planner.build_plan(fx.cfg(max_parallel_work=8, max_new_work_per_tick=8), self.gh, NOW, 2, (), ghosts=REGISTRY)
        worn = [a["ghost"]["id"] for a in self.works(p)]
        self.assertEqual(len(worn), 8)
        self.assertEqual(len(set(worn[: len(CODERS)])), len(CODERS), "no coder doubles up while another is free")

    def test_a_fix_run_keeps_the_ghost_of_the_sessions_first_start(self):
        kept = {"id": "koschei", "assigned_by": "rotation"}
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        self.gh.items["app"][0]["labels"] = [{"name": "agent-ready"}]
        # As GitHub lists it: the working label taken off is an event too.
        self.gh.events[("app", 7)].append(dict(fx.labeled("agent-working", fx.BOT, fx.ago(minutes=5)), event="unlabeled"))
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=kept) + "\nnote",
                                      user=ACTIONS_BOT, at=fx.ago(minutes=50)))
        p = self.plan()
        (work,) = self.works(p)
        self.assertEqual((work["attempt"], work["ghost"]["id"], work["ghost"]["assigned_by"]), (2, "koschei", "rotation"))

    def test_the_work_action_names_the_session_for_the_runs_session_grant(self):
        """The anchor the run's session grant is bound to (docs/media.md, "The
        session grant"): the planner's, from the ledgers, the same one the
        ghost is computed from."""
        self.gh.add_issue("app", 7)
        (work,) = self.works(self.plan())
        self.assertEqual(work["session_anchor"], "github:101#7")
        p = planner._Planner(fx.cfg(), self.gh, NOW, 2, (), ghosts=None)
        p.included = []
        self.assertIsNone(p.session_anchor("app", 7), "a repository the plan does not know: no anchor, and the action then says \"\"")

    def test_a_session_whose_first_line_is_older_than_the_field_gets_the_backfills_hash_only_ghost(self):
        self.gh.add_issue("app", 7)
        self.gh.run_ledger(fx.started("app", 7, task="d" * 32, at=fx.ago(minutes=50)))
        (work,) = self.works(self.plan())
        self.assertEqual(work["ghost"], REGISTRY.fleet_task(ghosts.tenant_slug(fx.cfg().business), "github:101#7"))

    def test_a_line_the_planner_does_not_trust_names_no_ghost(self):
        kept = {"id": "koschei", "assigned_by": "rotation"}
        self.gh.add_issue("app", 7)
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, "20261101T000000Z", "new", 1, run=fx.TICK_RUN, ghost=kept), user="mallory",
                                      at=fx.ago(hours=5)))
        (work,) = self.works(self.plan())
        self.assertEqual(work["ghost"], REGISTRY.fleet_task(ghosts.tenant_slug(fx.cfg().business), "github:101#7"))

    def test_the_lead_request_is_the_session_and_its_kind_the_role(self):
        mapping = registry("kind_roles:\n  docs: scribe\n")
        slug = ghosts.tenant_slug(fx.cfg().business)
        p = planner._Planner(fx.cfg(), self.gh, NOW, 2, (), ghosts=mapping)
        p.included = list(self.gh.repos)
        p.lead_lines = [{"repo": "app", "issue": 7, "request": "e" * 32, "outcome": "start", "run": fx.TICK_RUN, "at": NOW, "scope": {"kind": "docs"}}]
        p.open_issues = {"app": {7: {"number": 7, "user": {"login": fx.BOT}}}}
        p.lead_line_ok = lambda line: True
        self.assertEqual(p.session_anchor("app", 7), "lead:" + "e" * 32)
        self.assertEqual(p.session_ghost("app", 7, fresh=True), mapping.fleet_task(slug, "lead:" + "e" * 32, "docs"))

    def test_a_review_names_two_reviewers_never_the_author(self):
        author = {"id": "fandroid", "assigned_by": "registry"}
        self.gh.add_issue("app", 7, labels=())
        self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=author) + "\nnote",
                                      user=ACTIONS_BOT, at=fx.ago(hours=3)))
        p = self.plan()
        (review,) = [a for a in p["actions"] if a["type"] == "review"]
        seats = review["ghosts"]
        self.assertEqual(seats, REGISTRY.review(ghosts.tenant_slug(fx.cfg().business), "github:101#7", author="fandroid"))
        self.assertNotEqual(seats["gate"]["id"], seats["second"]["id"])
        self.assertEqual(p["ghosts"]["app#7"]["id"], "fandroid")


class TheTick(unittest.TestCase):
    """act.py writes the ghost the plan names into the start line, and only
    one of the index's."""

    def actor(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        return act.Actor(fx.cfg(), gh, gh, "main", REGISTRY), gh

    def work_action(self, ghost):
        return {"type": "work", "repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 1, "reason": "", "runner": "lane", "review_runner": "lane",
                "account": 1, "tries": 1, "timeout_minutes": 90, "label_number": 7, "epoch": fx.EPOCH, "task_hash": "d" * 32, "why": "x",
                **({"ghost": ghost} if ghost is not None else {})}

    def test_the_start_line_names_the_ghost_and_the_note_its_callsign(self):
        actor, gh = self.actor()
        actor.work(self.work_action({"id": "fandroid", "assigned_by": "registry", "roster": "public", "identity_version": "x"}))
        (line,) = [entry[3] for entry in gh.log if entry[0] == "comment" and entry[1] == fx.CONTROL]
        self.assertIn(" ghost=fandroid ghostby=registry -->", line.splitlines()[0])
        self.assertIn("FANDROID on the shift", line)

    def test_a_ghost_outside_the_index_or_the_lead_is_left_out_and_the_start_still_happens(self):
        for ghost in ({"id": NOT_PUBLIC, "assigned_by": "pin"}, {"id": "vector", "assigned_by": "pin"}, {"id": "fandroid", "assigned_by": "chosen"}, "x"):
            actor, gh = self.actor()
            actor.work(self.work_action(ghost))
            (line,) = [entry[3] for entry in gh.log if entry[0] == "comment" and entry[1] == fx.CONTROL]
            self.assertNotIn("ghost=", line)
            self.assertEqual(actor.failed, 0)


class TheReceipt(unittest.TestCase):
    def test_the_footer_names_the_ghost_from_the_index(self):
        body = receipt.render({"delivered": "x"}, "", [["bundle", "passed", ""]], [], "x", ghost="DEEPWIRE")
        self.assertTrue(body.endswith("\n\n_DEEPWIRE on the shift._"))
        short = receipt.render(None, "", [], [], "x", full=False, ghost="DEEPWIRE")
        self.assertTrue(short.endswith("_DEEPWIRE on the shift._"))
        self.assertNotIn("on the shift", receipt.render({"delivered": "x"}, "", [], [], "x"))
        self.assertNotIn("on the shift", receipt.render({"delivered": "x"}, "", [], [], "x", ghost="**bold** _x_"))
        huge = receipt.render({"delivered": "y" * 2000, "why": "z" * 2000, "check_it_yourself": "w" * 800,
                               "found_not_fixed": ["q" * 300] * 10, "tried_and_rejected": ["r" * 300] * 10,
                               "decisions": [{"what": "s" * 300, "why": "t" * 300, "undo": "u" * 300}] * 10}, "", [], [], "x", ghost="DEEPWIRE")
        self.assertLessEqual(len(huge), receipt.MAX_RENDERED)
        self.assertTrue(huge.endswith("_DEEPWIRE on the shift._"))


if __name__ == "__main__":
    unittest.main()
