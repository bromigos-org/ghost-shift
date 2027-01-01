"""Who wears a session (docs/ghosts.md): the cast ("Builder · Max"), the strict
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
CODERS = sorted(g for g, e in INDEX.items() if "coder" in e["roles"])
NOT_PUBLIC = "not_a_public_ghost"   # stands for any id outside the cast
# A business that lists several ghosts for the writer's role (ghosts.yml `roles`): the resolver's turn-taking and in-flight skip.
POOL = ("builder", "designer", "tester")
POOLED = "roles:\n  coder: [builder, designer, tester]\n"
DOT = "\u00b7"


def registry(text: str = "") -> ghosts.Registry:
    return ghosts.Registry({"identity_version": REGISTRY.identity_version, "ghosts": INDEX, "kinds": REGISTRY.kinds, "legacy": REGISTRY.legacy},
                           config.parse_ghosts(text, INDEX))


class TheIndex(unittest.TestCase):
    def test_the_committed_cast_has_one_ghost_per_job_with_vector_as_lead(self):
        self.assertGreaterEqual(len(INDEX), 20)
        self.assertIn("lead", INDEX["vector"]["roles"])
        self.assertRegex(REGISTRY.identity_version, r"^[0-9a-f]{40}$")
        self.assertEqual(CODERS, ["builder"])
        self.assertEqual(INDEX["builder"]["callsign"], f"Builder {DOT} Max")
        with open(os.path.join(ROOT, ghosts.INDEX_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(sorted(g["id"] for g in data["ghosts"]), sorted(INDEX))

    def test_a_cast_out_of_shape_is_refused_whole(self):
        with open(os.path.join(ROOT, ghosts.INDEX_FILE), encoding="utf-8") as handle:
            good = json.load(handle)
        ghosts.parse_index(json.dumps(good))
        first = good["ghosts"][1]
        bad = [
            {**good, "extra": 1},
            {**good, "ghosts": []},
            {**good, "ghosts": good["ghosts"] + [first]},
            {**good, "ghosts": [{**first, "never": ["x"]}]},
            {**good, "ghosts": [{**first, "id": "Deep Wire"}]},
            {**good, "ghosts": [{**first, "name": "<b>x</b>", "display": "Builder \u00b7 <b>x</b>"}]},
            {**good, "ghosts": [{**first, "display": "BUILDER MAX"}]},
            {**good, "ghosts": [{**first, "handle": "builder"}]},
            {**good, "legacy": {"builder": "builder"}},
            {**good, "kinds": {"fleet_task": "nobody"}},
        ]
        for data in bad:
            with self.assertRaises(ghosts.RegistryError, msg=str(data)[:200]):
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
            "roster: public\nlead: vector\npins:\n  review:\n    gate: reviewer\n  schedule:\n    ci-doctor: ci_doctor\n"
            "roles:\n  coder: [builder, designer]\nkind_roles:\n  docs: scribe\npool: pinned-only\nexclude: [tester]\nnames:\n  builder: Maxine\n", INDEX)
        self.assertEqual(settings.pins, {"review/gate": "reviewer", "schedule/ci-doctor": "ci_doctor"})
        self.assertEqual(settings.roles, {"coder": ("builder", "designer")})
        self.assertEqual((settings.kind_roles, settings.pool, settings.exclude), ({**config.GHOST_KIND_ROLES, "docs": "scribe"}, "pinned-only", ("tester",)))
        self.assertEqual(settings.names, {"builder": "Maxine"})

    def test_an_id_outside_the_cast_is_refused_wherever_it_is_named(self):
        for text in (f"lead: {NOT_PUBLIC}\n", f"pins:\n  review:\n    gate: {NOT_PUBLIC}\n", f"pins:\n  schedule:\n    ci-doctor: {NOT_PUBLIC}\n",
                     f"roles:\n  coder: [builder, {NOT_PUBLIC}]\n", f"exclude: [{NOT_PUBLIC}]\n", "pins:\n  review:\n    gate: fandroid\n",
                     f"names:\n  {NOT_PUBLIC}: Max\n"):
            with self.assertRaises(config.ConfigError, msg=text) as caught:
                config.parse_ghosts(text, INDEX)
            self.assertIn("not a ghost of the cast", str(caught.exception))

    def test_everything_else_out_of_shape_is_refused(self):
        for text in ("colour: red\n", "roster: acme\n", "lead: security\n", "pool: random\n", "pins:\n  work:\n    x: security\n",
                     "pins:\n  review:\n    third: security\n", "pins:\n  review:\n    gate: reviewer\n    second: reviewer\n",
                     "pins:\n  review:\n    gate: vector\n", "roles:\n  coder: [vector]\n", "roles:\n  lead: [security]\n", "roles:\n  coder: []\n",
                     "roles:\n  coder: [security, security]\n", "kind_roles:\n  fix: lead\n", "exclude: [vector]\n", "exclude: security\n",
                     "pins:\n  review:\n    gate: reviewer\nexclude: [reviewer]\n", "roles:\n  coder: [builder]\nexclude: [builder]\n",
                     "roles: [a]\n", "pins:\n  schedule:\n    Bad_Id: security\n", "names: [Max]\n", "names:\n  builder: max\n",
                     "names:\n  builder: Ruth\n", "names:\n  builder: Sam\n  tester: Sam\n"):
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
            self.assertEqual(first["id"], "builder", "the same job is always the same named ghost")
            self.assertEqual((first["roster"], first["assigned_by"], first["identity_version"]), ("public", "registry", REGISTRY.identity_version))
        self.assertEqual({REGISTRY.fleet_task("other-co", a)["id"] for a in self.anchors()}, {"builder"}, "every business: the same cast")
        pooled = registry(POOLED)
        spread = {pooled.fleet_task("bromigos", a)["id"] for a in self.anchors()}
        self.assertEqual(spread, set(POOL), "a business that lists several ghosts for a role: each takes a turn")
        self.assertNotEqual([pooled.fleet_task("bromigos", a)["id"] for a in self.anchors()],
                            [pooled.fleet_task("other-co", a)["id"] for a in self.anchors()], "the business is in the hash")

    def test_vector_and_the_excluded_are_never_put_on_a_session(self):
        mapping = registry(POOLED + "exclude: [builder]\n")
        for anchor in self.anchors(200):
            found = mapping.assign("bromigos", ghosts.session_ref("bromigos", anchor), "coder")
            self.assertNotIn(found["id"], ("vector", "builder"))
            self.assertIsNone(mapping.assign("bromigos", ghosts.session_ref("bromigos", anchor), "no_such_role"), "no rotation over the cast")
        self.assertEqual(REGISTRY.assistant(), {"id": "vector", "roster": "public", "assigned_by": "pin", "identity_version": REGISTRY.identity_version})

    def test_the_order_is_pin_then_role_map_then_the_cast(self):
        mapping = registry("pins:\n  review:\n    gate: security\nroles:\n  coder: [designer]\n")
        self.assertEqual(mapping.review("bromigos", "github:101#1")["gate"]["assigned_by"], "pin")
        self.assertEqual(mapping.review("bromigos", "github:101#1")["gate"]["id"], "security")
        self.assertEqual(mapping.fleet_task("bromigos", "github:101#1"), mapping.record("designer", "role"))
        self.assertEqual(REGISTRY.fleet_task("bromigos", "github:101#1"), REGISTRY.record("builder", "registry"))
        self.assertIsNone(REGISTRY.assign("bromigos", "x", "no_such_role"), "a role no ghost holds: none (the doctor's nameless_ghosts)")
        self.assertIsNone(registry("pool: pinned-only\n").fleet_task("bromigos", "github:101#1"), "pinned-only: nobody unless listed")
        self.assertEqual(registry("pool: pinned-only\nroles:\n  coder: [designer]\n").fleet_task("bromigos", "github:101#1")["id"], "designer")

    def test_a_ghost_on_another_in_flight_item_is_passed_over_while_another_is_free(self):
        anchor = "github:101#1"
        pooled = registry(POOLED)
        first = pooled.fleet_task("bromigos", anchor)["id"]
        second = pooled.fleet_task("bromigos", anchor, skip={first})
        self.assertIn(second["id"], POOL)
        self.assertNotEqual(second["id"], first)
        self.assertEqual(pooled.fleet_task("bromigos", anchor, skip=set(POOL))["id"], first, "nobody free anywhere: the first step's choice stands")
        self.assertEqual(REGISTRY.fleet_task("bromigos", anchor, skip={"builder"})["id"], "builder", "one Builder: busy or not, it stands")

    def test_the_kind_of_a_lead_task_picks_the_role(self):
        mapping = registry("kind_roles:\n  docs: scribe\n")
        self.assertEqual(mapping.fleet_task("bromigos", "lead:" + "c" * 32, "docs")["id"], "writer")
        self.assertEqual(mapping.fleet_task("bromigos", "lead:" + "c" * 32, "fix")["id"], "builder")

    def test_a_tickets_need_picks_its_ghost_from_the_cast(self):
        # docs/ghosts.md, "Who gets which ghost": each run gets the ghost its ticket needs, not the Builder every time.
        cases = {"Test that an ask handed to the desk is filed once": "tester",
                 "Make the lineage store test runnable in fresh QA": "tester",
                 "Show desktop Schedules as its own section (render)": "designer",
                 "Redesign the faction chat layout": "designer",
                 "Write the manual's guide to the shift": "writer",
                 "Research how other harnesses keep memory": "researcher",
                 "Rotate the Plane token in Vault": "security",
                 "CI is red on main after the runner change": "ci_doctor",
                 "Bump the Forgejo chart and its Argo app": "ops",
                 "Write the release notes for 0.9": "release",
                 "Add recipient-only inbox storage for founder briefs": "builder",
                 "Fix the parser": "builder",
                 # 2026-12-16: the owner still saw Builder · Max on these (agents runs of 12-14 to 12-16).
                 "Re-shoot missing store listing asset site-work-business-board": "designer",
                 "Add a homepage showcase for the new chat features using a media job": "designer",
                 "Redraw and publish the phone session screenshot using sample data": "designer",
                 "Make Home buttons visibly respond to clicks": "designer",
                 "Allow the intentional Mire and Wick · Mire palette match": "designer",
                 "Write the post: Cinder and Highwind: two new worlds for your desktop": "writer",
                 "Site: say the watch can send a note to a running ghost": "writer",
                 "Document the three-arm loop guard benchmark": "writer",
                 "Fix upload test to catch missing timeout settings": "tester",
                 "Assert the documented retry outcome after GPT's clean restart": "tester",
                 "Run live call-to-ticket acceptance and record speech-to-board latency": "tester",
                 "Check whether memory follows superseded decisions": "researcher",
                 "Measure how often fleet memory finds the right past answer": "analyst",
                 "Obtain provider usage data and report billed runner minutes by CI job": "analyst",
                 "Run the authorized historical review replay and record scores": "analyst",
                 "Specify the owned harness's required tool traits": "architect",
                 "Approve the goals and add three internal objectives consistent with N4": "planner",
                 "Verify owner-only access to personal workspace ghosts": "verifier",
                 "Provision the progress endpoint acceptance runner": "ops",
                 "Keep the owner's personal mail triage on: settle ticket 3071 against his decision": "builder",
                 "Enforce done contracts before planning and block milestone progression": "builder",
                 "Lead Overnight with four counts and a 14-day merge trend": "builder",
                 # The coordinator, 2026-12-16: every ghost of the cast gets real work; the Artist does 3D and technical art.
                 "Bring the coordinator's memory file gemini-models-decision into the company's rules": "archivist",
                 "Design the event bus protocol for ghosts": "architect",
                 "Render the STATIC mascot as a 3D turntable": "artist",
                 "Convert the Wick relay model to glb for the site": "artist",
                 "Open, write and list company Dossiers from the ghost harness": "builder"}
        for title, ghost in cases.items():
            kind = ghosts.kind_of(None, title)
            self.assertEqual(REGISTRY.fleet_task("bromigos", "plane:abc", kind)["id"], ghost, title)
        self.assertEqual(ghosts.need_of("Add the backup job", repo="lab-infra"), "ops", "a lab repository's ticket is Ops's")
        self.assertEqual(ghosts.need_of("Add a field", ["docs"]), "docs", "a label says it too")
        self.assertIsNone(ghosts.need_of("Add a field", ["repo:docs"]), "never the repo: label")
        self.assertEqual(ghosts.kind_of("docs", "Fix the parser"), "docs", "the lead's kind that names a job stands")
        self.assertEqual(ghosts.kind_of("fix", "Fix the broken render of the board"), "design", "a generic kind gives way to the ticket's need")
        self.assertEqual(ghosts.kind_of("feature", "Add a field"), "feature")
        mapped = registry("kind_roles:\n  design: coder\n")
        self.assertEqual(mapped.fleet_task("bromigos", "plane:abc", "design")["id"], "builder", "ghosts.yml can give a need back to the Builder")

    def test_the_designer_gets_design_tickets_only(self):
        # Measured 2026-12-22: 8 of 53 Designer tickets were plumbing. The Designer (GPT-6.3 Astra) takes
        # what a person sees; backend, CI, streaming and plumbing are the Builder's even when they name a
        # screen. Real tickets the Designer got 12-16 to 12-22 (their GitHub or Plane titles), both sides.
        builder = ["Update UI to use event stream instead of polling",
                   "Replace idle polling on VECTOR's live desk and shared board with events",
                   "Update desktop CI workflow to run lock screen parser tests with zero",
                   "Stream desk-local updates and remove remaining screen polling",
                   "Update screens to use the event stream",
                   "Configure trace retention and UI access",
                   "Render eligible memory records and owner preferences safely",
                   "Render recitation block in lead context"]
        designer = ["Re-shoot 82 BRODEC screenshots and renders for store and docs",
                    "Flow screen: one row per company across four stages",
                    "Show a phone hand-off and its accessible task card in one channel message",
                    "Add a company wall to the shared diagram icons",
                    "One hologram renderer, with text kept off the effect layer",
                    "Show today's Cinder desktop panels on the themes page (95 binds, HOLOGRAMS first)",
                    "Give a faction's shared wallet a screen in BRODEC",
                    "Make every phone tab fill foldable screens and keep its state",
                    # A plumbing word that only names the screen leaves it the Designer's.
                    "Redesign the Workflow screen",
                    "Show the pipelines as icons on the Lab screen",
                    "New layout for the API keys page",
                    "Restyle the event stream panel",
                    "Mock-up of the CI dashboard", "Mock up the CI dashboard", "Redesign screen for API keys",
                    "Mockup of the screen for API keys", "Workflow screen: fix button spacing",
                    "Fix API keys page layout"]
        for title in builder:
            self.assertIsNone(ghosts.need_of(title), title)
            self.assertEqual(REGISTRY.fleet_task("bromigos", "plane:abc", ghosts.kind_of("feature", title))["id"], "builder", title)
        for title in designer:
            self.assertEqual(REGISTRY.fleet_task("bromigos", "plane:abc", ghosts.kind_of("feature", title))["id"], "designer", title)
        self.assertEqual(ghosts.need_of("Tidy the list", ["ui"]), "design", "a ui label alone is still the Designer's")
        self.assertIsNone(ghosts.need_of("Tidy the list", ["ui", "backend"]), "a backend label takes it back to the Builder")
        self.assertIsNone(ghosts.need_of("Redesign the Settings screen", ["backend"]), "a plumbing label is never a screen's name")
        self.assertEqual(ghosts.need_of("CI is red after the screen change"), "ci", "a red build stays the CI Doctor's")
        self.assertEqual(ghosts.need_of("Write the guide to polling in the UI"), "docs", "the rules after design still read it")
        self.assertEqual(ghosts.need_of("Streamline the settings screen layout"), "design", "only whole words: streamline is not a stream")
        self.assertIsNone(ghosts.need_of("Wire the UI to server-sent events"), "server-sent events are streaming")
        for label in ("back-end", "server-side", "backend"):
            self.assertIsNone(ghosts.need_of("Update UI", [label]), f"a {label} label is plumbing")
        self.assertIsNone(ghosts.need_of("Re-shoot the store screenshots from the CI workflow"), "plumbing takes media back too")
        self.assertEqual(ghosts.need_of("Adjust the Subscribe button colour"), "design", "a button's words are not a subscription")
        self.assertEqual(ghosts.need_of("Re-shoot screenshots of the subscription screen"), "media")
        self.assertEqual(ghosts.need_of("Look into the polling on the Lab screen"), "research", "look into is not a look")
        # Paired: a word a screen shows is visual; the same word in a plumbing phrase is the Builder's.
        for title in ("Wire the UI to server events", "Subscribe the UI to live updates", "Wire the UI to the event-bus",
                      "Move the board's poll loop to events", "Read the screen's settings from the config file",
                      "Drain the job queue before the Lab screen loads", "Fix poll-loop retries in the UI", "Fix job-queue retries in the UI",
                      "Fix poll loop retries in the UI", "Fix job queue retries in the UI",
                      # A design word that only names the screen does not keep it: the work is plumbing.
                      "Replace polling with an event stream on the Themes screen", "Read UI settings from config",
                      "Load themes from the backend API", "Redesign the polling API",
                      "Stop polling when the screen closes", "Replace polling with WebSockets on the redesigned screen",
                      "Redesign the API for dashboard widgets", "Redesign the Settings screen and replace polling with WebSockets",
                      "Redesign the Settings screen: replace polling with WebSockets",
                      "Redesign the Settings screen - replace polling with WebSockets",
                      "Redesign the Settings screen to replace polling with WebSockets",
                      "Redesign the Settings Screen To Use WebSockets",
                      "Fix duplicate API calls (Settings screen)", "Redesign the dashboard API", "Cache UI icons", "Stream the Lab screen", "Cache dashboard data in the UI"):
            self.assertIsNone(ghosts.need_of(title), title)
        for title in ("Redesign the poll results screen", "Adjust the Configure button colour", "Re-shoot screenshots of the play queue",
                      "Show upcoming events on the calendar screen", "Restyle the Subscribe screen"):
            self.assertIn(ghosts.need_of(title), ("design", "media"), title)

    def test_a_specialist_is_told_its_job_and_the_builder_is_not(self):
        words = ghosts.job_words(REGISTRY, "designer")
        self.assertIn("You are Designer · Diego", words)
        self.assertIn("Render every screen you change", words)
        self.assertIn("Your work is tests", ghosts.job_words(REGISTRY, "tester"))
        self.assertIn("blender-render", ghosts.job_words(REGISTRY, "artist"), "the Artist is told its Blender tool")
        for none in ("builder", "vector", "nobody", None, ""):
            self.assertEqual(ghosts.job_words(REGISTRY, none), "", none)
        self.assertEqual(ghosts.job_words(None, "designer"), "")
        for role in set(config.GHOST_KIND_ROLES.values()):
            ghost = REGISTRY.for_role(role)
            self.assertTrue(ghost and ghosts.job_words(REGISTRY, ghost), f"every job a ticket can need has its brief ({role})")

    def test_the_seats_are_the_gatekeeper_and_the_reviewer_and_checks_has_no_face(self):
        for anchor in self.anchors():
            seats = REGISTRY.review("bromigos", anchor)
            self.assertEqual(set(seats), {"gate", "second"}, "the system's own checks never wear a face")
            self.assertEqual((seats["gate"]["id"], seats["second"]["id"]), ("gatekeeper", "reviewer"))
        pinned = registry("pins:\n  review:\n    second: gatekeeper\n")
        for anchor in self.anchors():
            seats = pinned.review("bromigos", anchor)
            self.assertNotEqual(seats["gate"]["id"], seats["second"]["id"], "never the gate's ghost, pinned or not")

    def test_a_reviewer_is_never_the_sessions_own_ghost(self):
        for anchor in self.anchors():
            for author in ("gatekeeper", "reviewer"):
                seats = REGISTRY.review("bromigos", anchor, author=author)
                self.assertNotIn(author, ((seats["gate"] or {}).get("id"), (seats["second"] or {}).get("id")))

    def test_schedules_wear_their_pin_or_their_role(self):
        self.assertEqual(REGISTRY.schedule("bromigos", "ci-doctor")["id"], "ci_doctor")
        self.assertEqual(REGISTRY.schedule("bromigos", "ci-doctor"), REGISTRY.schedule("bromigos", "ci-doctor"))
        self.assertEqual(REGISTRY.schedule("bromigos", "competitor-watch", "scout")["id"], "scout")
        self.assertEqual(REGISTRY.schedule("bromigos", "docs-keeper", "scribe")["id"], "writer")
        self.assertEqual(registry("pins:\n  schedule:\n    ci-doctor: ops\n").schedule("bromigos", "ci-doctor")["id"], "ops")

    def test_every_schedule_role_is_a_role_of_the_cast(self):
        roles = {r for e in INDEX.values() for r in e["roles"]}
        for schedule in schedules.load_all(os.path.join(ROOT, "schedules")):
            self.assertIn(schedule.ghost_role or ghosts.SCHEDULE_ROLE, roles, schedule.id)

    def test_a_schedule_role_out_of_shape_is_refused(self):
        text = "---\nname: X\nwhen: daily 07:00\ntools: [web]\nghost_role: {}\n---\nA prompt that is long enough to count.\n"
        self.assertEqual(schedules.parse("x", text.format("scout")).ghost_role, "scout")
        for bad in ("lead", "Scout", "a b"):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("x", text.format(bad))


class LedgerLines(unittest.TestCase):
    GHOST = {"id": "builder", "assigned_by": "registry"}

    def test_a_start_line_carries_the_ghost_after_the_counted_fields(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=5, ghost=self.GHOST)
        self.assertTrue(line.endswith(" run=5 ghost=builder ghostby=registry -->"))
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

    def test_a_new_task_gets_the_builder_and_the_plan_and_feed_say_so(self):
        self.gh.add_issue("app", 7)
        p = self.plan()
        (work,) = self.works(p)
        expected = REGISTRY.fleet_task(ghosts.tenant_slug(fx.cfg().business), "github:101#7")
        self.assertEqual(work["ghost"], expected)
        self.assertEqual(work["ghost"]["id"], "builder")
        self.assertEqual(p["ghosts"], {"app#7": expected})

    def test_the_feed_shows_the_ghost_of_a_task_at_work(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        self.gh.runs.append(fx.run("work app#7 new a1"))
        kept = {"id": "designer", "assigned_by": "registry"}
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=kept) + "\nnote",
                                      user=ACTIONS_BOT))
        p = self.plan(facts=feed.collect)
        self.assertEqual(p["ghosts"]["app#7"], REGISTRY.record("designer", "registry"))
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

    def test_new_tasks_in_one_tick_all_wear_the_builder(self):
        for number in range(1, 9):
            self.gh.add_issue("app", number)
        p = planner.build_plan(fx.cfg(max_parallel_work=8, max_new_work_per_tick=8), self.gh, NOW, 2, (), ghosts=REGISTRY)
        worn = [a["ghost"]["id"] for a in self.works(p)]
        self.assertEqual(worn, ["builder"] * 8, "one job, one named ghost: told apart by their tickets")
        p = planner.build_plan(fx.cfg(max_parallel_work=8, max_new_work_per_tick=8), self.gh, NOW, 2, (), ghosts=registry(POOLED))
        worn = [a["ghost"]["id"] for a in self.works(p)]
        self.assertEqual(len(set(worn[:3])), 3, "with several listed for the role, none doubles up while another is free")

    def test_a_fix_run_keeps_the_ghost_of_the_sessions_first_start(self):
        kept = {"id": "designer", "assigned_by": "rotation"}
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        self.gh.items["app"][0]["labels"] = [{"name": "agent-ready"}]
        # As GitHub lists it: the working label taken off is an event too.
        self.gh.events[("app", 7)].append(dict(fx.labeled("agent-working", fx.BOT, fx.ago(minutes=5)), event="unlabeled"))
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=kept) + "\nnote",
                                      user=ACTIONS_BOT, at=fx.ago(minutes=50)))
        p = self.plan()
        (work,) = self.works(p)
        self.assertEqual((work["attempt"], work["ghost"]["id"], work["ghost"]["assigned_by"]), (2, "designer", "rotation"))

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
        author = {"id": "builder", "assigned_by": "registry"}
        self.gh.add_issue("app", 7, labels=())
        self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN, ghost=author) + "\nnote",
                                      user=ACTIONS_BOT, at=fx.ago(hours=3)))
        p = self.plan()
        (review,) = [a for a in p["actions"] if a["type"] == "review"]
        seats = review["ghosts"]
        self.assertEqual(seats, REGISTRY.review(ghosts.tenant_slug(fx.cfg().business), "github:101#7", author="builder"))
        self.assertEqual((seats["gate"]["id"], seats["second"]["id"]), ("gatekeeper", "reviewer"))
        self.assertEqual(p["ghosts"]["app#7"]["id"], "builder")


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

    def test_the_start_line_names_the_ghost_and_the_note_its_name(self):
        actor, gh = self.actor()
        actor.work(self.work_action({"id": "builder", "assigned_by": "registry", "roster": "public", "identity_version": "x"}))
        (line,) = [entry[3] for entry in gh.log if entry[0] == "comment" and entry[1] == fx.CONTROL]
        self.assertIn(" ghost=builder ghostby=registry -->", line.splitlines()[0])
        self.assertIn(f"Builder {DOT} Max on the shift", line)

    def test_a_ghost_outside_the_index_or_the_lead_is_left_out_and_the_start_still_happens(self):
        for ghost in ({"id": NOT_PUBLIC, "assigned_by": "pin"}, {"id": "vector", "assigned_by": "pin"}, {"id": "builder", "assigned_by": "chosen"},
                      {"id": "fandroid", "assigned_by": "registry"}, "x"):
            actor, gh = self.actor()
            actor.work(self.work_action(ghost))
            (line,) = [entry[3] for entry in gh.log if entry[0] == "comment" and entry[1] == fx.CONTROL]
            self.assertNotIn("ghost=", line)
            self.assertEqual(actor.failed, 0)


class TheReceipt(unittest.TestCase):
    def test_the_footer_names_the_ghost_from_the_cast(self):
        self.assertTrue(receipt.render({"delivered": "x"}, "", [], [], "x", ghost=f"Builder {DOT} Max").endswith(f"_Builder {DOT} Max on the shift._"))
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
