"""The shift doctor tells the ghost whose work broke (docs/shift-doctor.md,
"Telling the ghost"): a new or changed finding about one pull request or
issue becomes a note to that work, named org/repo#n, through the run's own
session grant; the store hands it to the ghost on it. A finding about no
one's work sends nothing, and a refused note never fails the run."""

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

import schedule
from agentlib import doctor


def finding(key, facts, action="pr", title="control#12 waits on a red check", summary="Red for 3 hours."):
    return doctor.Finding(key, "stalled_pulls", "block", title, summary, ["evidence"], action, "agents", facts)


class DoctorTellsGhosts(unittest.TestCase):
    def test_a_note_per_finding_about_a_pull_request_to_that_work(self):
        changes = {"new": [finding("a", {"repo": "agents", "number": 12}), finding("b", {"repo": "lab-wide"}),
                           finding("c", {"repo": "bromigos-org/brodec", "pr": 9}, action="rerun", title="brodec#9 hit a flake")],
                   "changed": [finding("d", {"repo": "agents", "number": 12})], "cleared": [finding("e", {"repo": "agents", "number": 5})]}
        notes = doctor.ghost_notes(changes, "act", "bromigos-org")
        self.assertEqual([(n["to"], n["kind"]) for n in notes], [("example-org/control#12", "note"), ("bromigos-org/brodec#9", "note")],
                         "one per work, never one about no one's work, never a cleared one")
        self.assertTrue(notes[0]["text"].startswith("Shift Doctor here: control#12 waits on a red check. Red for 3 hours."))
        self.assertIn("a ticket that starts a ghost on the pull request", notes[0]["text"])
        self.assertIn("rerun its failed jobs once", notes[1]["text"])
        self.assertIn("observe mode", doctor.ghost_notes(changes, "observe", "bromigos-org")[0]["text"])
        many = {"new": [finding(str(n), {"repo": "agents", "number": n}) for n in range(1, 9)], "changed": []}
        self.assertEqual(len(doctor.ghost_notes(many, "act", "bromigos-org")), doctor.MAX_GHOST_NOTES)
        self.assertEqual(doctor.ghost_notes({"new": [finding("x", {"repo": "a b", "number": 1})], "changed": []}, "act", "org"), [])

    def test_through_the_grant_and_a_refusal_never_fails_the_run(self):
        changes = {"new": [finding("a", {"repo": "agents", "number": 12}), finding("b", {"repo": "agents", "number": 13})], "changed": []}
        bodies, answers = [], iter([(200, {"state": "queued"}), (404, {"error": "refused", "reason": "not_found"})])
        sent = schedule.doctor_tells_ghosts({"grant": "g"}, changes, "act", "bromigos-org", request=lambda body: bodies.append(body) or next(answers))
        self.assertEqual(sent, 1)
        self.assertEqual([b["to"] for b in bodies], ["example-org/control#12", "example-org/control#13"])
        self.assertTrue(all(set(b) == {"key", "to", "kind", "text"} for b in bodies), "no expiry: it waits for the ghost's next run")
        self.assertEqual(schedule.doctor_tells_ghosts({"grant": "g"}, changes, "act", "", request=lambda body: 1 / 0), 0, "no org: nothing")

        def broken(body):
            raise OSError("down")
        self.assertEqual(schedule.doctor_tells_ghosts({"grant": "g"}, changes, "act", "bromigos-org", request=broken), 0)


if __name__ == "__main__":
    unittest.main()
