"""tests/make_copy.py runs in every copy of the engine, on that copy's own
business.yml and policy.yml, which may already say what the copy wants.
Twice on 2026-11-30 it assumed Bromigos' files and stopped another company's CI: a
second `commits:` block appended to a business.yml that had one
(the other company's control repository), and policy edits with nothing to change
(`public_repos: never`, no `schedule_filed`). On 2026-12-23 it stopped there again, on
an `environment` that business.yml doesn't have, and then on a comment after a date
in policy.yml. No network."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import make_copy  # noqa: E402
from agentlib import config, goals, miniyaml, policy  # noqa: E402

BASE = "business: Example\norg: example\n"


class AttributionOff(unittest.TestCase):
    def check(self, text, expected_rest=None):
        out = make_copy._set(text, "commits.attribution", "false")
        self.assertEqual(out.count("\ncommits:") + out.startswith("commits:"), 1, out)
        data = miniyaml.loads(out)
        self.assertIs(data["commits"]["attribution"], False)
        self.assertEqual({k: v for k, v in data["commits"].items() if k != "attribution"}, expected_rest or {})
        self.assertEqual((data["business"], data["org"]), ("Example", "example"))
        return out

    def test_a_business_yml_without_commits_gets_one_block(self):
        self.check(BASE)
        self.check(BASE.rstrip("\n"))

    def test_one_that_already_turned_attribution_off_is_left_with_one_block(self):
        """The other company's case."""
        text = BASE + "\n# Its repositories refuse AI attribution lines.\ncommits:\n  attribution: false\n\ntimezone: America/Los_Angeles\n"
        self.assertEqual(self.check(text), text)

    def test_one_that_has_it_on_is_turned_off_in_place(self):
        out = self.check(BASE + "commits:\n  attribution: true\ntimezone: UTC\n")
        self.assertIn("timezone: UTC", out)
        self.assertEqual(miniyaml.loads(out)["timezone"], "UTC")

    def test_a_commits_block_without_attribution_gains_it_inside(self):
        out = make_copy._set(BASE + "commits:\n  # nothing yet\n\nmerge_method: squash\n", "commits.attribution", "false")
        self.assertEqual(out.count("commits:"), 1)
        data = miniyaml.loads(out)
        self.assertEqual((data["commits"], data["merge_method"]), ({"attribution": False}, "squash"))


# A company's own policy.yml, which allows more than the copy does.
POLICY = """lead:
  owner: someone
  review_by: "2026-12-31"      # the founders look at it again
  public_repos: never
start_alone:
  kinds: [fix, test]
  public_repos: true
  provenance: [owner_verified, request_answer_owner, schedule_filed]
  exclude_repos: [infra]
schedule_filed:
  per_day: 3
tracker_items:
  enabled: true
split:
  enabled: true
"""
GOALS = """---
status: approved
owner: 'someone'   # who said yes
quarter: 2026-Q4
reviewed: "2026-12-17"
---
# Goals

## North star
- G1: owner: a line of the text, not a setting

## Objectives
- O1 (G1): One thing. Check: it is there.

## Non-goals

## Standing priorities
"""


def differently(data, indent=""):
    """The same settings as another hand writes them: in another order, other quotes, more blanks, lists in the other
    form, and a comment after every value with everything in it that a pattern trips on."""
    out = []
    for number, (key, value) in enumerate(reversed(list(data.items()))):
        why = f"   # why: \"{key}\", it's [ours] #{number}"
        if isinstance(value, dict):
            out += [f"{indent}{key}:{why}", f"{indent}  # {key}: no", "", *differently(value, indent + "  ")]
        elif isinstance(value, list) and value and number % 2:
            out += [f"{indent}{key}:{why}", *(f"{indent}  - {written(item, number)}{why}" for item in value)]
        elif isinstance(value, list):
            out.append(f"{indent}{key}:  [ {', '.join(written(item, number) for item in value)} ]{why}")
        else:
            out.append(f"{indent}{key}:   {written(value, number)}{why}")
    return out


def written(value, number=0):
    if not isinstance(value, str):
        return str(value).lower()
    return "'" + value.replace("'", "''") + "'" if number % 3 else '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class TheTakesMarker(unittest.TestCase):
    """Tests of the engine home's own files skip where `.engine.json` is
    (fake_github.taken_copy). Four ran in the copy a company's CI makes of
    itself, because the copy left the marker out (2026-12-17)."""

    def test_a_copy_of_a_take_is_a_take_and_a_copy_of_the_home_is_not(self):
        import engine
        for taken in (True, False):
            with self.subTest(taken=taken), tempfile.TemporaryDirectory() as root, mock.patch.object(engine, "engine_files", lambda *_: ["scripts/engine.py"]):
                for name in ("business.yml",) + ((engine.MARKER,) if taken else ()):
                    with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                        handle.write("{}")
                self.assertEqual(engine.MARKER in make_copy.carried(root), taken)


class Setting(unittest.TestCase):
    """`_set`: in its place, or added where it belongs."""

    def test_a_block_that_is_not_there_is_added_and_nothing_else_changes(self):
        for tail in ("", "\n# environment: not set here\n"):
            out = make_copy._set(BASE + tail, "environment.lacks", "[gpu]")
            self.assertEqual(miniyaml.loads(out), {"business": "Example", "org": "example", "environment": {"lacks": ["gpu"]}})

    def test_a_list_and_a_block_are_replaced_whole_however_they_were_written(self):
        for written in ("exclude_repos: [a, b]\n", "exclude_repos:     # ours\n  - a\n# and\n\n  - b\n", "exclude_repos: []\n", ""):
            with self.subTest(written):
                out = make_copy._set(BASE + written + "\n# Next\ntimezone: UTC\n", "exclude_repos", "\n  - c")
                self.assertEqual(miniyaml.loads(out), {"business": "Example", "org": "example", "exclude_repos": ["c"], "timezone": "UTC"})
                self.assertIn("\n# Next\ntimezone: UTC\n", out)

    def test_every_value_the_copy_sets_goes_in_however_it_was_written(self):
        """2026-12-23: `review_by: "2027-02-27"      # comment` stopped another company's CI."""
        for name, value in {**make_copy.OWN, **make_copy.OWN_POLICY}.items():
            block, _, key = name.rpartition(".")
            indent, head = ("  ", f"{block}:   # a block\n  before: 1\n") if block else ("", "")
            want = said(make_copy._set(BASE, name, value), name)
            for shape in ("old", '"old"', "'it''s old'", '"a # and \\" in it"', "3", "true", "[]", '[a, "b, c"]', "\n{i}  - a   # one\n\n{i}# out\n{i}  - 'b'", "\n{i}  deep:\n{i}    er: 1"):
                for blanks, comment in ((" ", ""), ("    ", "   # what: it's [ours] \"here\"")):
                    with self.subTest(name, shape=shape, comment=comment):
                        old = shape.replace("{i}", indent)
                        line = f"{indent}{key}:{comment}{old}\n" if old.startswith("\n") else f"{indent}{key}:{blanks}{old}{comment}\n"
                        text = f"{BASE.replace('business', 'one').replace('org', 'two')}{head}{line}{indent}after: 2   # stays\n\n# Next\nlast: x\n"
                        before, out = miniyaml.loads(text), make_copy._set(text, name, value)
                        self.assertEqual(said(out, name), want)
                        self.assertIn(comment, next(row for row in out.splitlines() if row.startswith(f"{indent}{key}:")), "the comment stays")
                        after = miniyaml.loads(out)
                        for data in (before, after):
                            (data[block] if block else data).pop(key)
                        self.assertEqual(after, before, "nothing else changes")
                        self.assertIn(f"\n{indent}after: 2   # stays\n\n# Next\nlast: x\n", out)

    def test_a_name_in_another_block_or_deeper_is_not_it(self):
        text = BASE + "a:\n  merge: x\n  deep:\n    merge: y\nwork_gpt:\n  model: m\n"
        self.assertEqual(miniyaml.loads(make_copy._set(text, "work_gpt.merge", "z")),
                         {"business": "Example", "org": "example", "a": {"merge": "x", "deep": {"merge": "y"}}, "work_gpt": {"model": "m", "merge": "z"}})


def said(text, name):
    found = miniyaml.loads(text)
    for part in name.split("."):
        found = found[part]
    return found


def own_file():
    with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
        return handle.read()


class AnyBusiness(unittest.TestCase):
    """The copy's business.yml, from a business that set everything, one that set little and one that set nothing it may leave out."""

    def holds(self, text):
        for name, value in make_copy.OWN.items():
            with self.subTest(name):
                self.assertEqual(said(text, name), said(make_copy._set(BASE, name, value), name))
        config.parse(text)

    def test_the_copys_own_values_whatever_the_business_wrote(self):
        bare = make_copy._without_options(own_file(), "business.yml")
        for name, text in (("this one's", own_file()), ("only what it must", bare), ("the fixtures'", fx.BUSINESS),
                           ("only what the fixtures' must", make_copy._without_options(fx.BUSINESS, "business.yml")),
                           ("this one's, differently", "\n".join(differently(miniyaml.loads(own_file())))),
                           ("only what it must, differently", "\n".join(differently(miniyaml.loads(bare))))):
            with self.subTest(name):
                out = make_copy._business(text, "business.yml")
                self.holds(out)
                self.assertEqual(miniyaml.loads(make_copy._business(out, "business.yml")), miniyaml.loads(out), "a copy's copy says the same")
        self.assertNotIn("environment", miniyaml.loads(bare))

    def test_what_the_engine_can_do_without_goes_and_what_it_needs_stays(self):
        text = fx.BUSINESS.replace("review:\n", "review:\n  second_skips_docs_and_new_tests: true\n", 1) + "\ncaches:\n  git_mirror: http://git-mirror.git-mirror-acme.svc:8080\n"
        self.assertTrue(config.parse(text).review_second_skips_plain and config.parse(text).git_mirror)
        out = make_copy._without_options(text, "business.yml")
        self.assertFalse(config.parse(out).review_second_skips_plain or config.parse(out).git_mirror)
        self.assertEqual((config.parse(out).org, config.parse(out).review_gate_model), (config.parse(text).org, config.parse(text).review_gate_model))
        self.assertEqual(make_copy._without_options(out, "business.yml"), out, "nothing more can go")

    def test_a_file_the_engine_refuses_stops_the_copy(self):
        for make in (make_copy._without_options, make_copy._business):
            with self.assertRaisesRegex(SystemExit, "the engine refuses it.*missing"):
                make(BASE, "business.yml")

    def test_a_company_that_writes_only_what_it_must_in_its_own_way_makes_its_copy_and_so_does_the_copy(self):
        """As its CI does: its own tests/make_copy.py, run on its own files (2026-12-23: it stopped before any test, three times)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        company, copy, again = (os.path.join(folder, name) for name in ("company", "copy", "again"))
        make_copy.make(company)
        bare = differently(miniyaml.loads(make_copy._without_options(own_file(), "business.yml")))
        for name, text in (("business.yml", "\n".join(bare)), ("policy.yml", "\n".join(differently({"lead": {"owner": "someone", "review_by": "2027-02-27"}}))), ("goals.md", GOALS)):
            with open(os.path.join(company, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        for root, target in ((company, copy), (copy, again)):
            done = subprocess.run([sys.executable, "-B", os.path.join(root, "tests", "make_copy.py"), target], capture_output=True, text=True, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr)
            with open(os.path.join(target, "business.yml"), encoding="utf-8") as handle:
                self.holds(handle.read())
            with open(os.path.join(target, "policy.yml"), encoding="utf-8") as handle:
                self.assertEqual(policy.parse(handle.read()).owner, make_copy.OWNER)
            with open(os.path.join(target, "goals.md"), encoding="utf-8") as handle:
                self.assertEqual(goals.parse(handle.read()).owner, make_copy.OWNER)
            self.assertTrue(os.path.isfile(os.path.join(target, "tests", "make_copy.py")))


class Policy(unittest.TestCase):
    def test_the_copys_own_policy_whatever_the_company_wrote(self):
        with open(os.path.join(ROOT, "policy.yml"), encoding="utf-8") as handle:
            own = handle.read()
        for name, text in (("this one's", own), ("one that allows more", POLICY), ("only what it must", "lead:\n  review_by: none # not set\n  owner: 'someone'"),
                           ("this one's, differently", "\n".join(differently(miniyaml.loads(own))))):
            with self.subTest(name):
                out = make_copy._policy(text, "policy.yml")
                for setting, value in make_copy.OWN_POLICY.items():
                    self.assertEqual(said(out, setting), said(make_copy._set(BASE, setting, value), setting), setting)
                found = policy.parse(out)
                self.assertEqual((found.owner, str(found.review_by), found.exclude_repos, found.public_starts, found.tracker_enabled, found.public_repos),
                                 (make_copy.OWNER, "2027-06-30", (), False, False, "never"))
                self.assertNotIn("schedule_filed", found.provenance)
                self.assertFalse({"schedule_filed", "split"} & set(miniyaml.loads(out)))

    def test_only_what_the_engine_requires_stops_it_and_is_named(self):
        for line, name in (("  owner: someone\n", "lead.owner"), ('  review_by: "2026-12-31"      # the founders look at it again\n', "lead.review_by")):
            with self.subTest(name), self.assertRaisesRegex(SystemExit, name):
                make_copy._policy(POLICY.replace(line, ""), "policy.yml")


class Goals(unittest.TestCase):
    def test_the_owner_changes_in_the_front_matter_alone_and_nothing_stops_it(self):
        out = make_copy._goals(GOALS)
        self.assertEqual(out, GOALS.replace("owner: 'someone'  ", f"owner: {make_copy.OWNER}  "))
        for text in ("# Goals\n\nowner: x\n", "", "---\nstatus: draft\n"):
            self.assertEqual(make_copy._goals(text), text, "no front matter")
        added = make_copy._goals("---\nstatus: draft\n---\n# Goals\n")
        self.assertEqual(miniyaml.split_front_matter(added), ({"status": "draft", "owner": make_copy.OWNER}, "# Goals\n"))


if __name__ == "__main__":
    unittest.main()
