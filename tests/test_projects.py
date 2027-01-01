"""The project registry (docs/projects.md): projects.yml parsed strictly
(agentlib/projects.py), its rules, the keeper's rota, and this business's own
file (when it has one) against its schedules."""

import ast
import contextlib
import os
import sys
import tempfile
import unittest
from unittest import mock

from fake_github import BUSINESS, own_business, own_policy, unmoved  # noqa: F401  (this repository's files, for what any business's hold)

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)
OWN = os.path.join(os.path.dirname(SCRIPTS), "projects.yml")        # the file itself: without a path the tests read it as if nothing had moved (tests/fake_github.py)

from agentlib import config, projects, schedules  # noqa: E402

GOOD = """\
projects:
  app:
    status: active
    about: "The company's web app, in TypeScript."
    visibility: private
    healthy: [ci-green, bugs-triaged, deps-current, docs-match, release-cadence]
    release_by: coordinator
    release_flow: "A `v*` tag on main runs release.yml."
    release_every_days: 30
    watched_by: [project-keeper]
    module: "Web app"
    inferred: [release_every_days]
  cli:
    status: maintained
    about: "A command-line tool, published to a package tap."
    visibility: public
    healthy: [ci-green, docs-match]
    release_by: workflow
    release_flow: "Each tag of the tool regenerates the formula here."
    public_rules: ["Never name the lab's machines."]
    keeper_day: fri
  old-site:
    status: retired
    about: "The first website, kept for its history."
    visibility: private
    note: "Retired when the new site shipped."
  upstream:
    status: fork
    about: "A fork of an upstream agent, for reference only."
    visibility: public
"""


def bad(text: str, entry: str) -> str:
    """GOOD with one project's entry replaced."""
    return "projects:\n  x:\n" + "".join(f"    {line}\n" for line in entry.strip().splitlines())


BASE = 'status: active\nabout: "A thing we keep healthy."\nvisibility: private\nhealthy: [ci-green]\n'


class Parses(unittest.TestCase):
    def test_the_shape(self):
        held = projects.parse(GOOD)
        self.assertEqual(held.names(), ["app", "cli", "old-site", "upstream"])
        app = held.get("APP")
        self.assertEqual((app.status, app.release_by, app.release_every_days, app.module, app.inferred), ("active", "coordinator", 30, "Web app", ("release_every_days",)))
        self.assertEqual(app.healthy, ("ci-green", "bugs-triaged", "deps-current", "docs-match", "release-cadence"))
        self.assertEqual(app.label(), "repo:app")
        self.assertTrue(held.get("cli").public)
        self.assertEqual(held.get("cli").public_rules, ("Never name the lab's machines.",))
        self.assertEqual([p.name for p in held.kept()], ["app", "cli"])
        self.assertIsNone(held.get("nope"))
        self.assertEqual(held.unknown_jobs(["project-keeper"]), [])
        self.assertEqual(held.unknown_jobs([]), ["app: project-keeper"])

    def test_defaults(self):
        held = projects.parse("projects:\n  x:\n" + "".join(f"    {line}\n" for line in BASE.splitlines()))
        x = held.get("x")
        self.assertEqual((x.release_by, x.release_flow, x.release_every_days, x.watched_by, x.public_rules, x.keeper_day), ("none", "", 0, (), (), ""))

    def test_refusals(self):
        cases = {
            "unknown key": BASE + "colour: red",
            "missing about": 'status: active\nvisibility: private\nhealthy: [ci-green]',
            "unknown status": BASE.replace("active", "zombie"),
            "about too short": BASE.replace("A thing we keep healthy.", "short"),
            "unknown visibility": BASE.replace("private", "internal"),
            "unknown health check": BASE.replace("[ci-green]", "[ci-green, vibes]"),
            "active without health": BASE.replace("healthy: [ci-green]\n", ""),
            "cadence without days": BASE.replace("[ci-green]", "[release-cadence]") + 'release_by: owner\nrelease_flow: "Tags by hand."',
            "days without cadence": BASE + 'release_by: owner\nrelease_flow: "Tags by hand."\nrelease_every_days: 30',
            "cadence but never releases": BASE.replace("[ci-green]", "[release-cadence]") + "release_every_days: 30",
            "release without flow": BASE + "release_by: owner",
            "unknown release_by": BASE + 'release_by: everyone\nrelease_flow: "Whoever feels like it."',
            "public rules on private": BASE + 'public_rules: ["No host names here."]',
            "bad job id": BASE + "watched_by: [Project_Keeper]",
            "bad day": BASE + "keeper_day: someday",
            "inferred names a missing key": BASE + "inferred: [module]",
            "inferred names status": BASE + "inferred: [status]",
            "listed twice": BASE.replace("[ci-green]", "[ci-green, ci-green]"),
        }
        for why, entry in cases.items():
            with self.subTest(why), self.assertRaises(projects.ProjectsError):
                projects.parse(bad(GOOD, entry))
        retired = 'status: retired\nabout: "Kept for its history."\nvisibility: private\n'
        for why, extra in {"health on retired": "healthy: [ci-green]", "watched retired": "watched_by: [project-keeper]",
                           "keeper day on retired": "keeper_day: mon"}.items():
            with self.subTest(why), self.assertRaises(projects.ProjectsError):
                projects.parse(bad(GOOD, retired + extra))
        for why, text in {"no projects": "projects:\n  {}\n", "other top key": GOOD + "extra: 1\n",
                          "twice without case": GOOD + "  APP:\n    status: fork\n    about: \"The same name again.\"\n    visibility: public\n",
                          "not a repository name": "projects:\n  \"a b\":\n" + "".join(f"    {line}\n" for line in BASE.splitlines())}.items():
            with self.subTest(why), self.assertRaises(projects.ProjectsError):
                projects.parse(text)

    def test_load_without_a_file_is_none(self):
        self.assertIsNone(projects.load(os.path.join(os.path.dirname(__file__), "no-such-projects.yml")))


RELEASED = """\
projects:
  desk:
    status: active
    about: "The desktop, released by its own release tool."
    visibility: public
    healthy: [ci-green, release-cadence]
    release_by: coordinator
    release_flow: "release-prepare opens the release PRs; merging them tags both."
    release_every_days: 30
    release_tool: desk
    release_files: [CHANGELOG.md, manual/src/whats-new.md]
  helper:
    status: active
    about: "The assistant, released together with the desktop."
    visibility: public
    healthy: [ci-green, release-cadence]
    release_by: workflow
    release_flow: "Its tags come from the desktop's release workflow."
    release_every_days: 30
    release_tool: desk
    release_files: [VERSION, CHANGELOG.md]
  app:
    status: active
    about: "An app that bumps its version by hand."
    visibility: private
    healthy: [ci-green]
    release_by: coordinator
    release_flow: "A tag on main runs release.yml."
"""


def prep(**changes) -> dict:
    """The ticket the project keeper and the roadmap planner filed for vector
    on 2026-11-30 (vector#24), in the shape."""
    base = {"title": "Get the assistant v0.1.7 ready to release", "why": "Three changes people notice are merged but not released.",
            "acceptance": "Done when VERSION reads 0.1.7 and CHANGELOG.md has a 0.1.7 section.", "kind": "chore", "repo": "helper", "size": 30,
            "evidence": ["helper#18"], "paths": ["VERSION", "CHANGELOG.md"]}
    base.update(changes)
    return base


class ReleasesByATool(unittest.TestCase):
    def setUp(self):
        self.registry = projects.parse(RELEASED)

    def test_the_keys(self):
        self.assertEqual((self.registry.get("helper").release_tool, self.registry.get("helper").release_files), ("desk", ("VERSION", "CHANGELOG.md")))
        self.assertEqual((self.registry.get("app").release_tool, self.registry.get("app").release_files), ("", ()))
        for why, entry in {"files without tool": BASE + "release_files: [VERSION]",
                           "tool without files": BASE + 'release_by: owner\nrelease_flow: "Tags by hand."\nrelease_tool: x',
                           "tool but never releases": BASE + "release_tool: x\nrelease_files: [VERSION]",
                           "a folder glob": BASE + 'release_by: owner\nrelease_flow: "Tags by hand."\nrelease_tool: x\nrelease_files: ["docs/*"]',
                           "a tool that is not in the file": BASE + 'release_by: owner\nrelease_flow: "Tags by hand."\nrelease_tool: elsewhere\nrelease_files: [VERSION]'}.items():
            with self.subTest(why), self.assertRaises(projects.ProjectsError):
                projects.parse(bad(GOOD, entry))

    def test_hand_release_prep_becomes_one_desk_item_for_the_coordinator(self):
        desk = projects.release_desk_item(prep(), self.registry)
        self.assertEqual((desk["title"], desk["kind"], desk["repo"], desk["assignee"], desk["paths"], desk["size"]),
                         ("Run the release-prepare workflow for desk", "release", "desk", "", [], 1))
        self.assertIn("desk and helper", desk["why"])
        self.assertIn("never by hand", desk["why"])
        self.assertIn("release-prepare workflow", desk["acceptance"])
        # The same release, raised for the desktop or by its text alone: the same item.
        for other in (prep(repo="desk", paths=["CHANGELOG.md"]), prep(paths=[]), prep(kind="release", paths=[], acceptance="Done when it is out.")):
            self.assertEqual(projects.release_desk_item(other, self.registry)["title"], desk["title"])

    def test_other_work_is_left_alone(self):
        for ticket in (prep(repo="app"),                                          # no release tool: a ghost may prepare it
                       prep(title="Fix the voice on a quiet microphone", why="It cuts out.", acceptance="Done when it hears a whisper.",
                            kind="fix", paths=["holo/voice.py"]),
                       prep(title="Explain the changelog's sections in the README", why="Readers ask what each heading means.",
                            acceptance="Done when the README explains them.", kind="docs", paths=["README.md"])):
            with self.subTest(ticket["title"]):
                self.assertIsNone(projects.release_desk_item(ticket, self.registry))
        self.assertIsNone(projects.release_desk_item(prep(), None), "no projects.yml: nothing to go by")


class Rota(unittest.TestCase):
    def test_pinned_first_then_least_loaded_in_name_order(self):
        entry = lambda day="": "".join(f"    {line}\n" for line in (BASE + (f"keeper_day: {day}\n" if day else "")).splitlines())  # noqa: E731
        text = "projects:\n" + "".join(f"  {name}:\n" + entry(day) for name, day in
                                       [("zeta", "mon"), ("alpha", ""), ("Beta", ""), ("gamma", ""), ("delta", ""), ("eps", ""), ("eta", ""),
                                        ("theta", ""), ("iota", "")])
        days = projects.rota(projects.parse(text))
        self.assertEqual(days["mon"], ("zeta", "iota"))
        self.assertEqual(days["tue"], ("alpha", "theta"))
        self.assertEqual(days["wed"], ("Beta",))
        self.assertEqual(days["sun"], ("gamma",))
        self.assertEqual(sum(len(v) for v in days.values()), 9)
        self.assertEqual(max(len(v) for v in days.values()) - min(len(v) for v in days.values()), 1)
        self.assertEqual(projects.rota(projects.parse(text)), days)
        self.assertEqual(projects.day_of(projects.parse(text), "theta"), "tue")

    def test_only_kept_projects_get_a_day(self):
        held = projects.parse(GOOD)
        days = projects.rota(held)
        self.assertEqual(sorted(n for names in days.values() for n in names), ["app", "cli"])
        self.assertEqual(projects.day_of(held, "cli"), "fri")
        self.assertEqual(projects.day_of(held, "old-site"), "")


class ThisBusiness(unittest.TestCase):
    """What any business's own projects.yml must hold: it loads, every job
    it names exists, and the repositories it keeps are not ones the engine
    excludes by name."""

    def test_its_projects_load_and_name_real_jobs(self):
        held = projects.load()
        if held is None:
            self.skipTest("this copy has no projects.yml")
        jobs = [s.id for s in schedules.load_all(os.path.join(config.repo_root(), "schedules"))]
        self.assertEqual(held.unknown_jobs(jobs), [])
        cfg = own_business()
        for project in held.kept():
            with self.subTest(project.name):
                reason = cfg.excluded_reason({"name": project.name, "private": not project.public, "archived": False, "fork": False})
                if project.name.lower() == cfg.control_repo.lower():
                    continue  # the control repository: kept by people, never by the keeper (docs/projects.md)
                self.assertIsNone(reason, f"{project.name} is kept but excluded: {reason}")


class Home(unittest.TestCase):
    """projects.yml `home`: where a repository's code and pull requests live."""
    BASE = "projects:\n  app:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: private\n"

    def test_github_unless_it_says_forge(self):
        for extra, home in (("", "github"), ("    home: github\n", "github"), ("    home: forge\n", "forge")):
            registry = projects.parse(self.BASE + extra)
            self.assertEqual((registry.get("app").home, projects.home(registry, "app"), projects.home(registry, "APP")), (home,) * 3)
        for bad in ("Forge", "both", "true", "[github, forge]", '""'):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(self.BASE + f"    home: {bad}\n")

    def test_nothing_to_bring_over_from_github(self):
        moved = self.BASE + "    home: forge\n"
        self.assertIsNone(projects.parse(moved).get("app").left_on_github, "not said: every open ticket moves")
        for said, found in (("[]", ()), ("[1]", (1,)), ("[41, 7, 9]", (7, 9, 41))):
            self.assertEqual(projects.parse(moved + f"    left_on_github: {said}\n").get("app").left_on_github, found)
        for bad in ("1", "true", '""', "none", '["1"]', "[true]", "[0]", "[-1]", "[100001]", "[1, 1]", "[1, 2, 3, 4]"):
            with self.assertRaisesRegex(projects.ProjectsError, "left_on_github", msg=bad):
                projects.parse(moved + f"    left_on_github: {bad}\n")
        for home in ("", "    home: github\n"):
            with self.assertRaisesRegex(projects.ProjectsError, "goes with `home: forge`"):
                projects.parse(self.BASE + home + "    left_on_github: []\n")

    def test_an_unlisted_name_is_not_known_once_anything_has_moved(self):
        for said, number in (("", 0), ("    github_id: 41\n", 41)):
            self.assertEqual(projects.parse(self.BASE + said).get("app").github_id, number)
        for bad in ("0", "-4", "true", "\"41\"", "4.0"):
            with self.assertRaises(projects.ProjectsError):
                projects.parse(self.BASE + f"    github_id: {bad}\n")
        with self.assertRaisesRegex(projects.ProjectsError, "the same `github_id`"):
            projects.parse(self.BASE + "    github_id: 41\n  lab:\n    status: paused\n    about: \"Another app for testing.\"\n    visibility: private\n    github_id: 41\n")
        moved = "  lab:\n    status: paused\n    about: \"Another app for testing.\"\n    visibility: private\n    home: forge\n"
        self.assertEqual(projects.home(projects.parse(self.BASE), "lab"), "github", "nothing moved: as before")
        registry = projects.parse(self.BASE + moved)
        self.assertEqual((projects.home(registry, "app"), projects.home(registry, "lab")), ("github", "forge"))
        self.assertIsNone(projects.home(registry, "lab-renamed"), "it could be the one that moved")

    def test_a_file_that_does_not_load_is_not_github(self):
        self.assertIsNone(projects.home(None, "app"), "not known: the caller holds that repository's work")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "projects.yml")
            self.assertEqual(projects.home(projects.load_homes(path), "app"), "github", "a business with no projects.yml never moved one")
            os.symlink(os.path.join(folder, "nowhere.yml"), path)
            for broken in (path, os.path.join(folder, "no-such-folder", "projects.yml")):
                with self.assertRaises(projects.ProjectsError):
                    projects.load_homes(broken)
            os.remove(path)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self.BASE + "    hoem: forge\n")
            with self.assertRaises(projects.ProjectsError):
                projects.load_homes(path)
            for error in (PermissionError(13, "no"), OSError(5, "io")):
                for call in ("os.lstat", "builtins.open"):
                    with mock.patch(call, side_effect=error), self.assertRaises(projects.ProjectsError):
                        projects.load_homes(path)


class Moving(unittest.TestCase):
    """A repository gets `home: forge` here once everything that works on it asks where it lives. One reader that
    doesn't would go on with the copy at GitHub, or be refused by agentlib/moved.py. READERS names each by the
    functions its clients are made in, and what they ask agentlib/homes.py (each reader's own tests show what it
    does with the answer; tests/test_client_makers.py finds a client made anywhere else)."""
    READERS = {
        "the planner": ("plan.py", ("main",), ("by_home",)),
        "Act": ("act.py", ("main",), ("by_home",)),
        "Status": ("status.py", ("update",), ("by_home",)),
        "a work run": ("work.py", ("prepare", "reads", "verify", "finish", "kept"), ("by_pass",)),
        "a review run": ("review.py", ("fetch", "report"), ("by_pass",)),
        "a scheduled run": ("schedule.py", ("prepare", "plan_tickets", "filer"), ("by_pass",)),
        "the shift doctor": ("doctor.py", ("Collector",), ("code_side", "engine_side")),
    }
    # {repository: {reader: the pull request that brings it}}: what may still be missing for that one alone.
    # The day a reader is here its entry goes (`test_an_exception_ends`).
    EXCEPTIONS: dict = {}

    @staticmethod
    def asks(text: str, where, how) -> bool:
        """Does each function (or class) named in `where` call each of agentlib/homes.py's `how`?"""
        found = {name: set() for name in where}
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in found:
                found[node.name] |= {c.func.attr for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and getattr(c.func.value, "id", "") == "homes"}
        return all(set(how) <= asked for asked in found.values())

    def missing(self) -> set:
        """The readers that don't ask yet."""
        out = set()
        for reader, (name, where, how) in self.READERS.items():
            with open(os.path.join(SCRIPTS, name), encoding="utf-8") as handle:
                if not self.asks(handle.read(), where, how):
                    out.add(reader)
        return out

    def refused(self, moved, missing) -> dict:
        """{a moved repository: the readers it still waits for}."""
        left = {name: sorted(missing - set(self.EXCEPTIONS.get(name, {}))) for name in moved}
        return {name: readers for name, readers in left.items() if readers}

    def test_nothing_has_moved_before_every_reader_asks_where_it_lives(self):
        self.assertEqual(self.refused([p.name for p in projects.load_homes(OWN).projects if p.home != "github"], self.missing()), {},
                         "these would still be read at GitHub, or not at all")

    def test_the_other_tests_read_a_list_where_nothing_has_moved(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "projects.yml"), "w", encoding="utf-8") as handle:
                handle.write(Home.BASE + "    home: forge\n")
            with mock.patch.object(projects, "repo_root", return_value=folder):
                self.assertEqual([projects.home(projects.load_homes(), name) for name in ("app", "made-up")], ["github", "github"])
                own = projects.load_homes(os.path.join(folder, "projects.yml"))
                self.assertEqual([projects.home(own, name) for name in ("app", "made-up")], ["forge", None], "the file by its path is read as it is")
        self.assertEqual([p.name for p in unmoved(own).projects], ["app"])

    def test_a_business_file_is_held_to_where_its_own_control_repository_lives(self):
        text = BUSINESS.replace("control_repo: control", "control_repo: {}") + "ledger_sources:\n  reviews: store\n"
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(projects, "repo_root", return_value=folder):
            for home, taken in (("forge", True), ("github", False)):
                with open(os.path.join(folder, "projects.yml"), "w", encoding="utf-8") as handle:
                    handle.write(Home.BASE + f"    home: {home}\n")
                with self.subTest(home=home), contextlib.nullcontext() if taken else self.assertRaisesRegex(config.ConfigError, "can't be store yet"):
                    self.assertEqual(config.parse(text.format("app")).ledger_sources, {"reviews": "store"})
                with self.subTest(home=home, control="made up"), self.assertRaisesRegex(config.ConfigError, "can't be store yet"):
                    config.parse(text.format("control"))
                self.assertEqual(projects.home(projects.load_homes(), "app"), "github", "and afterwards nothing has moved again")

    def test_the_other_tests_read_settings_where_no_ledger_has_moved(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(config, "repo_root", return_value=folder):
            own = os.path.join(folder, "business.yml")
            with open(own, "w", encoding="utf-8") as handle:
                handle.write(BUSINESS + "ledger_sources:\n  runs: store\n")
            for_tests = own_business()
            self.assertEqual((for_tests.ledger_sources, config.load(own).ledger_sources), ({}, {"runs": "store"}))
            self.assertEqual(for_tests.org, "acme", "and the rest is the file's")

    def test_an_exception_ends(self):
        self.assertEqual([f"{reader} asks now (#{number}): take its exception for {name} out"
                          for name, readers in self.EXCEPTIONS.items() for reader, number in readers.items() if reader not in self.missing()], [])

    def test_an_exception_is_for_one_repository_and_one_reader(self):
        late = {"the shift doctor"}
        with mock.patch.object(Moving, "EXCEPTIONS", {"sandbox-work": {"the shift doctor": 1}}):
            self.assertEqual(self.refused(["sandbox-work"], late), {})
            self.assertEqual(self.refused(["sandbox-control", "agents"], late), {"sandbox-control": sorted(late), "agents": sorted(late)})
            for reader in set(self.READERS) - late:
                self.assertEqual(self.refused(["sandbox-work"], {reader}), {"sandbox-work": [reader]}, "no exception for any other")
            with mock.patch.object(Moving, "missing", return_value=set()), self.assertRaisesRegex(AssertionError, "take its exception for sandbox-work out"):
                self.test_an_exception_ends()
        self.assertEqual(self.refused(["sandbox-work"], late), {"sandbox-work": sorted(late)}, "without an exception it waits too")

    def test_one_place_that_does_not_ask_is_a_reader_that_does_not(self):
        two = "def a():\n    gh = homes.by_pass(client(), cfg)\ndef b():\n    gh = {}\n"
        self.assertTrue(self.asks(two.format("other(homes.by_pass(client(), cfg))"), ("a", "b"), ("by_pass",)))
        for text in (two.format("client()"), two.format("homes.by_home(client(), cfg)"), "def a():\n    gh = homes.by_pass(client(), cfg)\n"):
            self.assertFalse(self.asks(text, ("a", "b"), ("by_pass",)), text)


class TestCommand(unittest.TestCase):
    """projects.yml `test` (docs/how-it-works.md, "Tests before the gate")."""

    def parse(self, extra):
        return projects.parse("projects:\n  app:\n    status: paused\n    about: \"The app, for its tests.\"\n    visibility: private\n    note: \"Paused for the test.\"\n" + extra)

    def test_one_line_with_its_minutes(self):
        registry = self.parse('    test: "npm test"\n    test_minutes: 20\n')
        self.assertEqual(registry.test("app"), ("npm test", 20))
        self.assertEqual(self.parse('    test: "pytest -q"\n').test("app"), ("pytest -q", 15))
        self.assertEqual(self.parse("").test("app"), ("", 0))
        self.assertEqual(self.parse("").test("other"), ("", 0))

    def test_refused_shapes(self):
        for extra in ('    test_minutes: 10\n', '    test: "x"\n    test_minutes: 0\n', '    test: "x"\n    test_minutes: 61\n',
                      '    test: "' + "x" * 501 + '"\n', '    test: 5\n'):
            with self.assertRaises(projects.ProjectsError, msg=extra):
                self.parse(extra)


class QaProfiles(unittest.TestCase):
    def test_only_fixed_profiles_and_immutable_images_are_accepted(self):
        text = GOOD.replace('    status: active', '    qa_profile: board\n    qa_image: ghcr.io/acme/qa@sha256:' + 'a' * 64 + '\n    status: active', 1)
        project = projects.parse(text).get('app')
        self.assertEqual(project.qa_profile, 'board')
        self.assertTrue(project.qa_image.endswith('a' * 64))
        for bad_text in (text.replace('qa_profile: board', 'qa_profile: arbitrary-shell'),
                         text.replace('@sha256:' + 'a' * 64, ':latest'),
                         text.replace('    qa_profile: board\n', '')):
            with self.assertRaises(projects.ProjectsError):
                projects.parse(bad_text)


if __name__ == "__main__":
    unittest.main()
