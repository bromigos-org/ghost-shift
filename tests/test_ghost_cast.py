"""The ghost cast (docs/ghosts.md): every ghost is "Job · Name", every path that
makes work names one, and nothing says "a ghost".

Decided 2026-12-06: the old lore roster's callsigns were hard to read; every
ghost is now its job and one short, normal name ("Builder · Max"), called by
its job (`@builder`)."""

import glob
import io
import json
import os
import re
import sys
import tokenize
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import config, doctor, ghosts, groom, schedules, sessions as sessions_mod  # noqa: E402

CAST_FILE = os.path.join(ROOT, "ghosts", "cast.json")
MIGRATION = os.path.join(ROOT, "sessions", "migrations", "083_ghost_cast.sql")
DOT = "·"


def cast() -> dict:
    with open(CAST_FILE, encoding="utf-8") as handle:
        return json.load(handle)


def schedule_roles() -> dict:
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "schedules", "*.md"))):
        with open(path, encoding="utf-8") as handle:
            found = re.search(r"^ghost_role:\s*(\S+)", handle.read(), re.M)
        out[os.path.basename(path)[:-3]] = found.group(1) if found else ghosts.SCHEDULE_ROLE
    return out


class TheCast(unittest.TestCase):
    def setUp(self):
        # The cast with ghosts.yml's defaults: a business's own `names` (Bromigos's "Lead · Sam") is
        # tests/test_this_business.py's to check, so a copy for another business reads the same here.
        with open(CAST_FILE, encoding="utf-8") as handle:
            index = ghosts.parse_index(handle.read())
        self.registry = ghosts.Registry(index, config.parse_ghosts(None, index["ghosts"]))
        self.data = cast()

    def test_every_ghost_is_job_and_name(self):
        names = set()
        for entry in self.data["ghosts"]:
            self.assertEqual(entry["display"], f"{entry['job']} {DOT} {entry['name']}")
            self.assertEqual(self.registry.callsign(entry["id"]), entry["display"])
            self.assertRegex(entry["handle"], r"^@[a-z-]+$")
            self.assertNotIn(entry["name"], names)
            names.add(entry["name"])
        self.assertEqual(self.registry.callsign("builder"), f"Builder {DOT} Max")

    def test_no_lore_callsign_is_a_ghost(self):
        old = set(self.data["legacy"])
        self.assertGreaterEqual(len(old), 29)
        for entry in self.data["ghosts"]:
            self.assertNotIn(entry["id"], old)
            self.assertNotIn(entry["name"].lower().replace(" ", "_"), old)

    def test_the_names_are_balanced(self):
        genders = [e["gender"] for e in self.data["ghosts"] if e["gender"] in ("m", "f")]
        self.assertLessEqual(abs(genders.count("m") - genders.count("f")), 2)

    def test_an_old_id_reads_as_its_new_ghost(self):
        for old, new in self.data["legacy"].items():
            self.assertFalse(self.registry.known(old))
            self.assertEqual(self.registry.resolve(old), new)
            self.assertEqual(self.registry.callsign(old), self.registry.callsign(new))

    def test_a_tenant_may_rename_a_character(self):
        settings = config.parse_ghosts("names:\n  builder: Maxine\n", self.registry.ghosts)
        renamed = ghosts.Registry({"identity_version": "0" * 40, "ghosts": self.registry.ghosts, "kinds": {}, "legacy": {}}, settings)
        self.assertEqual(renamed.callsign("builder"), f"Builder {DOT} Maxine")
        with self.assertRaises(config.ConfigError):
            config.parse_ghosts("names:\n  builder: Ruth\n", self.registry.ghosts)   # the Reviewer's
        with self.assertRaises(config.ConfigError):
            config.parse_ghosts("names:\n  fandroid: Max\n", self.registry.ghosts)  # not of the cast

    def test_the_file_refuses_two_ghosts_with_one_role(self):
        bad = cast()
        bad["ghosts"][2]["roles"] = bad["ghosts"][2]["roles"] + ["coder"]
        with self.assertRaises(ghosts.RegistryError):
            ghosts.parse_index(json.dumps(bad))


class EveryPathNamesAGhost(unittest.TestCase):
    """Every creation path supplies a ghost of the cast, the same one for the same job."""

    def setUp(self):
        self.registry = ghosts.load(ROOT)

    def test_every_role_the_engine_uses_has_a_ghost(self):
        used = {ghosts.DEFAULT_ROLE, ghosts.REVIEW_ROLE, ghosts.GATE_ROLE, ghosts.SCHEDULE_ROLE, *config.GHOST_WORK_ROLES,
                *schedule_roles().values()}
        for role in used:
            self.assertIsNotNone(self.registry.for_role(role), role)

    def test_a_fleet_task_is_the_builder_every_time(self):
        for anchor in ("github:1#2", "plane:abc", "lead:0123", "github:99#4000"):
            self.assertEqual(self.registry.fleet_task("bromigos", anchor)["id"], "builder")
            self.assertEqual(self.registry.fleet_task("northwind", anchor)["id"], "builder")

    def test_the_review_seats(self):
        seats = self.registry.review("bromigos", "github:1#2", "builder")
        self.assertEqual((seats["gate"]["id"], seats["second"]["id"]), ("gatekeeper", "reviewer"))

    def test_a_verdict_given_inside_the_work_run_names_its_seats_ghost(self):
        # Since 2026-12-03 the gate runs inside the work run and writes no review start line, so a verdict's seat ghost
        # comes from the resolver: Gatekeeper · Grant gives the gate's and its stand-ins check's, Reviewer · Ruth the
        # second's; the system's own checks never wear a face.
        from datetime import datetime, timezone
        from agentlib import markers
        context = sessions_mod.Context("bromigos", "bromigos-org", "agents", "https://github.com", {"app": 42})
        comment = {"issue_url": "https://api.github.com/repos/example-org/control/issues/9", "id": 1, "created_at": "2026-12-15T10:00:00Z"}
        found = {}
        for n, engine in enumerate(("gate", "standins", "second", "checks"), 1):
            entry = markers.ReviewEntry("app", 7, f"{n:040x}", "request_changes", "medium", at=datetime(2026, 12, 15, tzinfo=timezone.utc),
                                        run=n, engine=engine)
            (event,) = sessions_mod.review_events(context, [(entry, {**comment, "id": n}, {})], registry=self.registry)
            found[engine] = (event["payload"].get("ghost"), event["actor"]["id"])
        self.assertEqual(found, {"gate": ("gatekeeper", "gatekeeper"), "standins": ("gatekeeper", "gatekeeper"), "second": ("reviewer", "reviewer"),
                                 "checks": (None, "checks")}, "the event's actor is the seat's ghost, so every screen names it")
        (event,) = sessions_mod.review_events(context, [(markers.ReviewEntry("app", 7, "e" * 40, "approve", "low", run=5, engine="gate",
                                                                             at=datetime(2026, 12, 15, tzinfo=timezone.utc)), comment, {})])
        self.assertIsNone(event["payload"].get("ghost"), "without the registry, as before")
        # The second look at infrastructure, or at a change rated high risk, is Risk Reviewer · Zoe's (2026-12-16).
        context.repo_ids["lab-infra"] = 43
        for repo, risk, ghost in (("lab-infra", "medium", "risk_reviewer"), ("app", "high", "risk_reviewer"), ("app", "medium", "reviewer")):
            entry = markers.ReviewEntry(repo, 7, "f" * 40, "approve", risk, at=datetime(2026, 12, 15, tzinfo=timezone.utc), run=9, engine="second")
            (event,) = sessions_mod.review_events(context, [(entry, {**comment, "id": 99}, {})], registry=self.registry)
            self.assertEqual(event["payload"].get("ghost"), ghost, (repo, risk))

    def test_each_schedule_wears_its_jobs_ghost(self):
        for schedule_id, role in schedule_roles().items():
            ghost = self.registry.schedule("bromigos", schedule_id, role)
            self.assertIsNotNone(ghost, schedule_id)
            self.assertIn(role, self.registry.ghosts[ghost["id"]]["roles"], schedule_id)
        roles = schedule_roles()
        if "shift-doctor" in roles:          # this business's jobs; a copy (tests/make_copy.py) has no shift doctor
            self.assertEqual(self.registry.schedule("bromigos", "shift-doctor", roles["shift-doctor"])["id"], "shift_doctor")

    def test_the_lead(self):
        self.assertEqual(self.registry.assistant()["id"], "vector")
        # The cast's own name; a business may name its lead (Bromigos: tests/test_this_business.py).
        with open(CAST_FILE, encoding="utf-8") as handle:
            index = ghosts.parse_index(handle.read())
        self.assertEqual(ghosts.Registry(index, config.parse_ghosts(None, index["ghosts"])).callsign("vector"), f"Lead {DOT} VECTOR")
        renamed = ghosts.Registry(index, config.parse_ghosts("names:\n  vector: Sam\n", index["ghosts"]))
        self.assertEqual((renamed.callsign("vector"), renamed.lead), (f"Lead {DOT} Sam", "vector"))

    def test_a_handoff_keeps_the_builder(self):
        # One Builder: no other ghost of the role to hand to, so the work keeps its ghost.
        self.assertIsNone(self.registry.assign("bromigos", "ses_x/handoff/gpt", "coder", never={"builder", "vector"}))

    def test_every_standing_kind_has_a_ghost(self):
        for kind, ghost in cast()["kinds"].items():
            self.assertEqual(self.registry.for_kind(kind), ghost)
        for kind in ("line", "interactive", "machine_job"):
            self.assertIsNone(self.registry.for_kind(kind))

    def test_a_ghosts_proposal_names_its_seat(self):
        self.assertEqual(groom.origin_words("ghost/12/gate/1", {}), f"Gatekeeper {DOT} Grant")
        self.assertEqual(groom.origin_words("ghost/12/second/1", {}), f"Reviewer {DOT} Ruth")
        self.assertEqual(groom.origin_words("ghost/12/writer/1", {}), f"Builder {DOT} Max")

    def test_a_missing_ghost_reads_as_its_role(self):
        self.assertEqual(ghosts.unnamed("review.second"), "Reviewer")
        self.assertEqual(ghosts.unnamed(None), "Builder")
        self.assertEqual(ghosts.unnamed("scribe"), "Writer")


class NeverAGhost(unittest.TestCase):
    """No surface of the engine says "a ghost" for a name."""

    BARE = {"a ghost", "an unknown ghost", "unknown ghost", "ghost"}
    WHERE = ("scripts", "sessions", "deskview", "desk", "lead", "broker", "shell")

    def files(self, ext):
        for where in self.WHERE:
            for path in glob.glob(os.path.join(ROOT, where, "**", f"*.{ext}"), recursive=True):
                if f"{os.sep}tests{os.sep}" not in path and "node_modules" not in path:
                    yield path

    def test_no_python_string_is_a_bare_ghost(self):
        found = []
        for path in self.files("py"):
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            try:
                tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            except (tokenize.TokenError, SyntaxError):
                continue
            for token in tokens:
                if token.type == tokenize.STRING and re.fullmatch(r"[rbuRBU]?(['\"])(.*)\1", token.string, re.S):
                    value = token.string.lstrip("rbuRBU")[1:-1]
                    if value.lower() in self.BARE - {"ghost"}:
                        found.append(f"{os.path.relpath(path, ROOT)}:{token.start[0]}")
        self.assertEqual(found, [], "a name fallback says 'a ghost': name the ghost, or its role (ghosts.unnamed)")

    def test_no_script_says_a_ghost(self):
        found = []
        for path in self.files("js"):
            with open(path, encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if re.search(r"([\"'])[Aa] ghost\1", line):
                        found.append(f"{os.path.relpath(path, ROOT)}:{number}")
        self.assertEqual(found, [])

JOINED_AFTER_083 = ("artist",)


class TheMigration(unittest.TestCase):
    """083_ghost_cast.sql's maps are ghosts/cast.json's and the schedules' at this commit."""

    def setUp(self):
        with open(MIGRATION, encoding="utf-8") as handle:
            self.sql = handle.read()

    def values(self, table):
        block = re.search(rf"INSERT INTO {table} VALUES\n(.*?);\n", self.sql, re.S).group(1)
        return dict(re.findall(r"\('([^']*)', '([^']*)'\)", block))

    def test_the_maps(self):
        data = cast()
        # 083 named the cast as it was then; a ghost who joined later (Artist · Iris, 092) had no records to move.
        now = {g["id"]: g["display"] for g in data["ghosts"]}
        self.assertEqual(self.values("cast_ghost"), {k: v for k, v in now.items() if k not in JOINED_AFTER_083})
        self.assertEqual(self.values("cast_legacy"), data["legacy"])
        self.assertEqual(self.values("cast_kind"), {k: v for k, v in data["kinds"].items() if k not in ("fleet_task", "schedule")})
        registry = ghosts.load(ROOT)
        mapped, wanted = self.values("cast_schedule"), {s: registry.for_role(r) for s, r in schedule_roles().items()}
        self.assertLessEqual(set(mapped.values()), {g["id"] for g in data["ghosts"]})
        # The migration moved this business's jobs' records once, as they
        # were at 083 (it is never edited): each job it names that is still
        # here has its job's ghost. A job added later gets its ghost when it
        # runs; a copy (tests/make_copy.py) has other jobs, some of the same
        # name with another role.
        if os.path.isfile(os.path.join(ROOT, "schedules", "shift-doctor.md")):
            self.assertGreaterEqual(len(mapped.keys() & wanted.keys()), 50)
            for job in mapped.keys() & wanted.keys():
                self.assertEqual(mapped[job], wanted[job], job)

    def test_the_version(self):
        # 083 is applied and never edited; each later cast change re-stamps in
        # its own migration, from the version before it to the file's.
        stamps = sorted(glob.glob(os.path.join(ROOT, "sessions", "migrations", "*_ghost_cast*.sql")))
        self.assertEqual(os.path.basename(stamps[0]), "083_ghost_cast.sql")
        with open(stamps[-1], encoding="utf-8") as handle:
            self.assertIn(f"'{ghosts.load(ROOT).identity_version}'", handle.read())
        for before, after in zip(stamps, stamps[1:]):
            with open(before, encoding="utf-8") as one, open(after, encoding="utf-8") as two:
                old = re.findall(r"(?:'identity_version', |to_jsonb\()'([0-9a-f]{40})'", one.read())
                self.assertIn(f"'{old[-1]}'", two.read(), after)


class TheDoctor(unittest.TestCase):
    def test_a_start_with_no_ghost_of_the_cast_is_a_finding(self):
        lines = [{"repo": "app", "issue": 3, "run": 9, "kind": "start", "ghost": "fandroid"}]
        found = doctor.check_nameless_ghosts({"nameless_ghosts": lines, "taken_at": "2026-12-09T10:00:00Z", "control_repo": "agents"})
        self.assertEqual([f.check for f in found], ["nameless_ghosts"])
        self.assertEqual(doctor.check_nameless_ghosts({"nameless_ghosts": []}), [])
        self.assertIn("nameless_ghosts", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
