"""The synthetic memory replay (scripts/memory_replay.py): made-up
public records, one decision and its replacement, the same task before and
after, retrieval on and off, correct and stale reuse counted apart. No
network."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout

import fake_github  # noqa: F401  (sets up the import path)

import memory_replay as replay
import public_tree
from agentlib import decisions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = os.path.join(ROOT, replay.FOLDER)
BEFORE, AFTER = dict(replay.POINTS)["before"], dict(replay.POINTS)["after"]


def text_of(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def summary_of(root: str = ROOT) -> tuple[int, list[str]]:
    out = io.StringIO()
    with redirect_stdout(out), unittest.mock.patch("sys.stderr", io.StringIO()):
        code = replay.main(["--summary"], root=root)
    return code, out.getvalue().splitlines()


def refusal_of(root: str) -> tuple[int, str]:
    with redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()) as err:
        code = replay.main([], root=root)
    return code, err.getvalue()


def root_with(edits: dict[str, tuple[str, str]], skip: str = "") -> str:
    """A checkout holding only a copy of the fixture records, with `old`
    replaced by `new` in the record whose id is the key (a store marked
    otherwise than the fixtures), and without the record whose id is `skip`."""
    root = tempfile.mkdtemp()
    target = os.path.join(root, replay.FOLDER)
    os.makedirs(target)
    for name in os.listdir(FOLDER):
        if skip and name.startswith(skip + "-"):
            continue
        text = text_of(os.path.join(FOLDER, name))
        for rid, (old, new) in edits.items():
            if name.startswith(rid + "-"):
                assert old in text, (name, old)
                text = text.replace(old, new)
        with open(os.path.join(target, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    return root


UNTURNED = (f"Status: superseded by {replay.NEW} (the maintainer, 2030-03-20)", "Status: accepted (the maintainer, 2030-01-10)")
NO_SUPERSEDES = (f"Supersedes: {replay.OLD}\n", "")


class FourRuns(unittest.TestCase):
    def setUp(self):
        self.records = replay.read()
        self.found = replay.report(self.records)

    def test_four_runs_and_the_two_decisions_cited_from_their_files(self):
        self.assertEqual({(r["point"], r["retrieval"]) for r in self.found["runs"]},
                         {(p, m) for p in (BEFORE, AFTER) for m in ("on", "off")})
        self.assertEqual(len(self.found["runs"]), 4)
        cited = self.found["decisions"]
        self.assertEqual([(d["id"], d["role"]) for d in cited], [(replay.OLD, "replaced"), (replay.NEW, "replacement")])
        for d in cited:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, d["source"])), d["source"])
            self.assertTrue(text_of(os.path.join(ROOT, d["source"])).startswith(f"# {d['id']} — {d['title']}\n"))

    def test_retrieval_on_reuses_the_decision_in_force_at_each_point(self):
        on = {r["point"]: r for r in self.found["runs"] if r["retrieval"] == "on"}
        self.assertEqual(on[BEFORE]["graded_shown"], [replay.OLD])
        self.assertEqual(on[AFTER]["graded_shown"], [replay.NEW])
        self.assertEqual(self.found["retrieval"]["on"], {"runs": 2, "correct_reuse": 2, "stale_reuse": 0})

    def test_retrieval_off_shows_nothing_and_reuses_nothing(self):
        self.assertEqual(self.found["retrieval"]["off"], {"runs": 2, "correct_reuse": 0, "stale_reuse": 0})
        self.assertTrue(all(r["shown"] == 0 for r in self.found["runs"] if r["retrieval"] == "off"))

    def test_each_point_knows_only_the_records_written_by_then(self):
        self.assertEqual([r["id"] for r in replay.as_of(self.records, BEFORE)], ["20300105-090000", replay.OLD, "20300201-090000"])
        self.assertEqual([r["id"] for r in replay.as_of(self.records, AFTER)], ["20300105-090000", replay.OLD, "20300201-090000", replay.NEW])

    def test_records_about_other_files_are_not_shown(self):
        shown = decisions.route(replay.as_of(self.records, AFTER), replay.TASK["repo"], replay.TASK["paths"], replay.TASK["kind"])
        self.assertEqual([r["id"] for r in shown], [replay.NEW, "20300105-090000"])

    def test_summary_says_each_mode_on_its_own_line(self):
        code, lines = summary_of()
        self.assertEqual(code, 0)
        self.assertIn("4 runs", lines[0])
        self.assertIn("retrieval on: correct reuse 2 of 2, stale reuse 0 of 2", lines)
        self.assertIn("retrieval off: correct reuse 0 of 2, stale reuse 0 of 2", lines)


class PointInTime(unittest.TestCase):
    def test_a_later_supersession_is_not_applied_yet(self):
        records = replay.read()
        before = replay.as_of(records, BEFORE)
        self.assertEqual(next(r for r in before if r["id"] == replay.OLD)["status"], "accepted")
        self.assertIn(replay.OLD, [r["id"] for r in decisions.in_force(before)])
        after = [r["id"] for r in decisions.in_force(replay.as_of(records, AFTER))]
        self.assertIn(replay.NEW, after)
        self.assertNotIn(replay.OLD, after)


class StaleReuse(unittest.TestCase):
    def test_a_replacement_the_store_never_marked_is_reused_stale(self):
        # Neither the old record's status line nor a `Supersedes:` line says
        # it was replaced: retrieval still shows it after the change.
        root = root_with({replay.OLD: UNTURNED, replay.NEW: NO_SUPERSEDES})
        self.addCleanup(shutil.rmtree, root)
        code, lines = summary_of(root)
        self.assertEqual(code, 1)
        self.assertIn(f"after ({AFTER}) retrieval on: 3 of 4 records shown, graded ones {replay.OLD}, {replay.NEW};"
                      " correct reuse yes, stale reuse yes", lines)
        self.assertIn("retrieval on: correct reuse 2 of 2, stale reuse 1 of 2", lines)
        self.assertIn("retrieval off: correct reuse 0 of 2, stale reuse 0 of 2", lines)

    def test_either_mark_alone_keeps_the_old_record_out(self):
        for edits in ({replay.OLD: UNTURNED}, {replay.NEW: NO_SUPERSEDES}):
            root = root_with(edits)
            self.addCleanup(shutil.rmtree, root)
            code, lines = summary_of(root)
            self.assertEqual(code, 0, edits)
            self.assertIn("retrieval on: correct reuse 2 of 2, stale reuse 0 of 2", lines)

    def test_the_replacement_is_never_stale_before_it_exists(self):
        found = replay.run(replay.read(), BEFORE, True)
        self.assertEqual((found["in_force"], found["correct_reuse"], found["stale_reuse"]), (replay.OLD, True, False))


class Refusals(unittest.TestCase):
    """Anything but the fixture records, read whole, exits 2 (never 1, the
    stale-reuse status) and is never replayed."""

    def test_a_checkout_without_the_fixtures_exits_2(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn(replay.FOLDER, err)

    def test_fixtures_missing_the_replacement_exit_2(self):
        root = root_with({}, skip=replay.NEW)
        self.addCleanup(shutil.rmtree, root)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn(replay.NEW, err)

    def test_the_cli_takes_no_other_folder(self):
        with redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()), \
                self.assertRaises(SystemExit) as stop:
            replay.main(["--folder", os.path.join(ROOT, decisions.FOLDER)])
        self.assertEqual(stop.exception.code, 2)

    def test_a_symlinked_fixture_folder_exits_2(self):
        # The fixture folder is a link to a copy holding the very same records.
        root = root_with({})
        self.addCleanup(shutil.rmtree, root)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        folder = os.path.join(root, replay.FOLDER)
        os.rename(folder, os.path.join(elsewhere, "records"))
        os.symlink(os.path.join(elsewhere, "records"), folder)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn("link", err)

    def test_a_symlinked_parent_of_the_fixture_folder_exits_2(self):
        root = root_with({})
        self.addCleanup(shutil.rmtree, root)
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        parent = os.path.join(root, "tests", "fixtures")
        os.rename(parent, os.path.join(elsewhere, "fixtures"))
        os.symlink(os.path.join(elsewhere, "fixtures"), parent)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn("link", err)

    def test_a_link_with_a_name_unlike_a_record_exits_2(self):
        # A link among the fixtures is refused whatever its name, README.md too.
        root = root_with({})
        self.addCleanup(shutil.rmtree, root)
        readme = os.path.join(root, replay.FOLDER, "README.md")
        os.remove(readme)
        os.symlink(os.path.join(FOLDER, "README.md"), readme)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn("README.md", err)

    def test_a_fixture_folder_that_cannot_be_listed_exits_2(self):
        real_listdir = os.listdir

        def refuse(path="."):
            if os.path.abspath(path) == FOLDER:
                raise PermissionError(13, "Permission denied", path)
            return real_listdir(path)
        with unittest.mock.patch("os.listdir", side_effect=refuse):
            code, err = refusal_of(ROOT)
        self.assertEqual(code, 2)
        self.assertIn(replay.FOLDER, err)

    def test_a_symlinked_record_exits_2(self):
        root = root_with({})
        self.addCleanup(shutil.rmtree, root)
        name = next(n for n in os.listdir(FOLDER) if n.startswith(replay.OLD + "-"))
        path = os.path.join(root, replay.FOLDER, name)
        os.remove(path)
        os.symlink(os.path.join(FOLDER, name), path)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn(name, err)

    def test_an_unreadable_record_exits_2(self):
        name = next(n for n in os.listdir(FOLDER) if n.startswith(replay.OLD + "-"))
        real_open = open

        def refuse(path, *args, **kwargs):
            if os.path.basename(path) == name:
                raise PermissionError(13, "Permission denied", path)
            return real_open(path, *args, **kwargs)
        with unittest.mock.patch("builtins.open", side_effect=refuse):
            code, err = refusal_of(ROOT)
        self.assertEqual(code, 2)
        self.assertIn(name, err)

    def test_a_record_that_is_not_utf8_exits_2(self):
        root = root_with({})
        self.addCleanup(shutil.rmtree, root)
        name = next(n for n in os.listdir(FOLDER) if n.startswith(replay.NEW + "-"))
        with open(os.path.join(root, replay.FOLDER, name), "ab") as handle:
            handle.write(b"\xff\xfe")
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn(name, err)

    def test_a_record_that_does_not_parse_exits_2(self):
        root = root_with({replay.NEW: ("Status: accepted", "Status: maybe")})
        self.addCleanup(shutil.rmtree, root)
        code, err = refusal_of(root)
        self.assertEqual(code, 2)
        self.assertIn(replay.NEW, err)


class OnlyPublicFixtures(unittest.TestCase):
    """The replay's code, tests and records pass the public tree's privacy
    check: its fixed rules, the business's own words (business.yml) and its
    private words file where this copy has one."""

    def test_the_privacy_check_finds_nothing(self):
        # business.yml is required: without it the business's own rules are
        # not applied. Only the private words file may be absent (it is never
        # copied to the public tree); any other read failure fails the test.
        try:
            words = text_of(os.path.join(ROOT, public_tree.WORDS))
        except FileNotFoundError:
            words = ""
        rules = public_tree.rules_for(text_of(os.path.join(ROOT, "business.yml")), words)
        paths = ["scripts/memory_replay.py", "tests/test_memory_replay.py"] + \
            [os.path.join(replay.FOLDER, n) for n in sorted(os.listdir(FOLDER))]
        files = {p: text_of(os.path.join(ROOT, p)).encode("utf-8") for p in paths}
        self.assertEqual(public_tree.scan_files(files, rules), [])

    def test_the_fixtures_are_no_real_record(self):
        real = {r["id"] for r in decisions.read_folder(os.path.join(ROOT, decisions.FOLDER))}
        self.assertFalse(real & {r["id"] for r in replay.read()})


if __name__ == "__main__":
    unittest.main()
