"""The shift doctor's `homes`: a repository's move to our own forge done by
halves is one blocking ticket (docs/security.md, "A moved repository's runs")."""

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import doctor

GITHUB = {"taken_at": "2026-12-22T10:00:00Z", "control_repo": "agents"}


def found(**block):
    return doctor.check_homes(GITHUB, {"homes": {"schema": 1, **block}})


class Homes(unittest.TestCase):
    def test_nothing_to_say(self):
        for block in ({"told": False, "homeless": []}, {"told": True, "known": True, "at": 1, "moved": ["app"], "homeless": []},
                      {"told": True, "known": False, "at": 1, "moved": [], "homeless": []}):
            self.assertEqual(found(**block), [], block)
        self.assertEqual(doctor.check_homes(GITHUB, None), [])
        self.assertEqual(doctor.check_homes(GITHUB, {"homes": {"schema": 2, "homeless": [{}]}}), [])

    def test_a_run_given_neither_place_is_one_blocking_ticket(self):
        [finding] = found(told=True, known=True, moved=["app"], homeless=[{"at": 1798000000, "why": "home_without_forge", "run": "777.1", "repository": "example-org/app"},
                                                                         {"at": 1798000000, "why": "`x`", "run": "1.1", "repository": "a/b"}])
        self.assertEqual((finding.severity, finding.key), ("block", "homes:2026-12-22"))
        self.assertIn("run 777.1 for `example-org/app`: it has moved, and the broker has no forge for it", finding.ticket_body)
        self.assertNotIn("`x`", finding.ticket_body)

    def test_moved_and_not_known_now(self):
        [finding] = found(told=True, known=False, moved=["app"], homeless=[])
        self.assertIn("`app`", finding.ticket_body)


if __name__ == "__main__":
    unittest.main()
