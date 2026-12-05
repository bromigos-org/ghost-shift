"""tests/make_copy.py runs in every copy of the engine, on that copy's own
business.yml and policy.yml, which may already say what the copy wants.
Twice on 2026-11-30 it assumed Bromigos' files and stopped another company's CI: a
second `commits:` block appended to a business.yml that had one
(the other company's control repository), and policy edits with nothing to change
(`public_repos: never`, no `schedule_filed`). No network."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import make_copy  # noqa: E402
from agentlib import miniyaml  # noqa: E402

BASE = "business: Example\norg: example\n"


class AttributionOff(unittest.TestCase):
    def check(self, text, expected_rest=None):
        out = make_copy._attribution_off(text)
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
        out = make_copy._attribution_off(BASE + "commits:\n  # nothing yet\n\nmerge_method: squash\n")
        self.assertEqual(out.count("commits:"), 1)
        data = miniyaml.loads(out)
        self.assertEqual((data["commits"], data["merge_method"]), ({"attribution": False}, "squash"))


# The parts of policy.yml the copy edits, as each business writes them.
BROMIGOS_SHAPED = """starts:
  owner: someone
  review_by: "2026-12-31"
  public_repos: true
  provenance: [owner_verified, request_answer_owner, schedule_filed]
  exclude_repos: [infra]

schedule_filed:
  per_day: 3

tracker_items:
  enabled: true

lead:
  public_repos: true
"""
OTHER_SHAPED = """starts:
  owner: someone
  review_by: "2026-12-31"
  public_repos: never
  provenance: [owner_verified, request_answer_owner]
  exclude_repos: [infra]

tracker_items:
  enabled: false
  provenance: [owner_verified]
"""


class WriterLanes(unittest.TestCase):
    def test_lanes_only_leave_a_loadable_business_using_default_shares(self):
        for tail in ("", "\n", "\n# Next setting\ntimezone: UTC\n"):
            with self.subTest(tail=tail):
                text = BASE + "writers:\n  # Local fallback\n  lanes:\n    quick:\n      families: [gpt, lab]\n" + tail
                data = miniyaml.loads(make_copy._drop_lanes(text))
                self.assertNotIn("writers", data)
                self.assertEqual(data["org"], "example")
                if "timezone" in tail:
                    self.assertEqual(data["timezone"], "UTC")

    def test_explicit_shares_and_other_writer_settings_survive(self):
        lanes = "  lanes:\n    quick:\n      families: [gpt, lab]\n"
        settings = "  weights:\n    claude: 7\n    gpt: 3\n  schedules_on_claude: false\n"
        for body in (settings + lanes, lanes + settings):
            with self.subTest(body=body):
                data = miniyaml.loads(make_copy._drop_lanes(BASE + "writers:\n" + body))
                self.assertEqual(data["writers"], {"weights": {"claude": 7, "gpt": 3}, "schedules_on_claude": False})

    def test_a_business_without_lanes_is_unchanged(self):
        for text in (BASE, BASE + "writers:\n  weights:\n    claude: 1\n    gpt: 0\n"):
            self.assertEqual(make_copy._drop_lanes(text), text)

    def test_unindented_comments_do_not_hide_retained_settings(self):
        text = BASE + "writers:\n# Keep explicit shares\n  weights:\n    claude: 7\n    gpt: 3\n  lanes:\n    quick:\n      families: [gpt, lab]\n"
        self.assertEqual(miniyaml.loads(make_copy._drop_lanes(text))["writers"], {"weights": {"claude": 7, "gpt": 3}})


class Policy(unittest.TestCase):
    def test_a_policy_that_allows_more_is_narrowed(self):
        out = make_copy._policy(BROMIGOS_SHAPED, "policy.yml")
        data = miniyaml.loads(out)
        self.assertEqual((data["starts"]["public_repos"], data["starts"]["provenance"], data["starts"]["exclude_repos"]),
                         (False, ["owner_verified", "request_answer_owner"], []))
        self.assertNotIn("schedule_filed", data)
        self.assertIs(data["tracker_items"]["enabled"], False)
        self.assertIs(data["lead"]["public_repos"], False, "every `public_repos: true`, not only the first section's")
        mixed = make_copy._policy(OTHER_SHAPED + "\nlead:\n  public_repos: true\n", "policy.yml")
        self.assertEqual([miniyaml.loads(mixed)[k]["public_repos"] for k in ("starts", "lead")], ["never", False], "one section already never, another true")

    def test_a_policy_that_already_has_the_end_state_is_left_so(self):
        """The other company's: `public_repos: never`, no schedule_filed, no tracker items."""
        out = make_copy._policy(OTHER_SHAPED, "policy.yml")
        data = miniyaml.loads(out)
        self.assertEqual((data["starts"]["public_repos"], data["starts"]["provenance"]), ("never", ["owner_verified", "request_answer_owner"]))
        self.assertEqual(data["starts"]["owner"], make_copy.OWNER, "the edits that always differ still happen")
        self.assertEqual(data["tracker_items"], {"enabled": False, "provenance": ["owner_verified"]})

    def test_an_edit_that_must_differ_still_stops_the_copy_when_it_matches_nothing(self):
        """Only an edit with an end state (nothing left to narrow) is
        skipped; the owner, the review date and the excluded repositories
        must always differ, so a file the copy cannot change there still
        stops it rather than leave the copy the same."""
        with self.assertRaises(SystemExit):
            make_copy._policy(OTHER_SHAPED.replace('  review_by: "2026-12-31"\n', ""), "policy.yml")


if __name__ == "__main__":
    unittest.main()
