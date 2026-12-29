"""A scheduled job's validated proposals queued for filing, with declines
that last across runs (ticket 3065; agentlib/proposalfiling.py).

The run's evidence comes from the real collector (proposalgate.Evidence.from_run
over a folder shaped like the prepare job's archive) and every proposal goes
through the real gate (proposalgate.eligible); nothing here is a stand-in for
either. The state is written to and read back from a real file. scripts/schedule.py
is not involved: its hookup is tracked separately. Business-neutral: every
fixture is made up."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fake_github  # noqa: F401  (puts scripts/ on sys.path)

from agentlib import proposalfiling, proposalgate

CONTROL = "agents"
NIGHT_ONE = proposalgate.Job(schedule="nightly-review", run=4711, ok=True)
NIGHT_TWO = proposalgate.Job(schedule="nightly-review", run=4712, ok=True)
WHEN = "2026-12-17T08:00:00+00:00"


def proposal(title: str, **over) -> dict:
    entry = {"title": title, "why": "The nightly digest lists findings without the line they came from, so a reader must look them up.",
             "acceptance": "Done when the digest shows each finding's source line.", "kind": "feature", "repo": CONTROL, "size": 40,
             "evidence": [f"{CONTROL}#12"], "paths": ["docs/schedules.md"]}
    entry.update(over)
    return entry


SOURCE_LINES = proposal("Show each finding's source line in the nightly digest")
RETRY_GUIDE = proposal("Link the retry guide from the nightly digest")


class ProposalFilingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = os.path.join(tmp.name, "data")
        os.mkdir(data)
        # The prepare job's snapshot: the control repository's open issue #12.
        with open(os.path.join(data, "_control.json"), "w", encoding="utf-8") as handle:
            json.dump({"repository": "ignored", "open_issues": [{"number": 12, "title": "Digest lines lack their source"}]}, handle)
        self.evidence = proposalgate.Evidence.from_run(data, org="acme", control_repo=CONTROL)
        self.path = os.path.join(tmp.name, "filing.json")

    def file(self, proposals, job=NIGHT_ONE):
        return proposalfiling.file_run(self.path, proposals, job, self.evidence, CONTROL)

    def test_eligible_proposal_is_queued_and_saved(self):
        # Nothing is queued before the run, and no state file exists yet.
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(proposalfiling.load(self.path).queued, [])
        # What the real gate makes eligible on its own, the reference for what must be queued.
        gated, _ = proposalgate.eligible([SOURCE_LINES], NIGHT_ONE, self.evidence, CONTROL)
        self.assertEqual(len(gated), 1)

        # One eligible and one the gate rejects, in the same call: only the eligible one is queued.
        protected = proposal("Retry the nightly workflow when it times out", paths=[".github/workflows/schedule.yml"])
        result = self.file([protected, SOURCE_LINES])
        self.assertEqual(result["queued"], [{"key": gated[0]["key"], "ticket": gated[0]["ticket"]}])
        self.assertEqual([(s["title"], s["reason"]) for s in result["skipped"]], [(protected["title"], "protected")])

        # It was saved: the file now exists, and a fresh load from disk returns the
        # same entry, the ticket whole (not only its title), and no decline.
        self.assertTrue(os.path.exists(self.path))
        with open(self.path, encoding="utf-8") as handle:
            on_disk = json.load(handle)
        self.assertEqual(on_disk["queued"], [{"key": gated[0]["key"], "ticket": gated[0]["ticket"]}])
        state = proposalfiling.load(self.path)
        self.assertEqual(state.queued, [{"key": gated[0]["key"], "ticket": gated[0]["ticket"]}])
        self.assertEqual(state.declined, [])

    def test_declined_proposal_stays_out_after_reload(self):
        self.file([SOURCE_LINES])
        state = proposalfiling.load(self.path)
        record = proposalfiling.decline(state, "schedule/nightly-review/4711/1", "The digest already links its sources.", WHEN)
        self.assertEqual(record["title"], SOURCE_LINES["title"])
        proposalfiling.save(self.path, state)

        # A later night proposes it again, in the same words and in others,
        # next to an eligible new idea: the helper reloads its state from disk.
        reworded = proposal("Show the source line of each finding in the nightly digest")
        result = self.file([SOURCE_LINES, reworded, RETRY_GUIDE], job=NIGHT_TWO)
        self.assertEqual([q["ticket"]["title"] for q in result["queued"]], [RETRY_GUIDE["title"]])
        self.assertEqual([(s["title"], s["reason"]) for s in result["skipped"]],
                         [(SOURCE_LINES["title"], "declined"), (reworded["title"], "declined")])
        self.assertIn("schedule/nightly-review/4711/1", result["skipped"][0]["why"])

        state = proposalfiling.load(self.path)
        self.assertEqual([q["ticket"]["title"] for q in state.queued], [RETRY_GUIDE["title"]])
        self.assertEqual([d["key"] for d in state.declined], ["schedule/nightly-review/4711/1"])
        self.assertEqual(state.declined[0]["reason"], "The digest already links its sources.")

    def test_the_same_idea_is_queued_once(self):
        self.file([SOURCE_LINES])
        result = self.file([SOURCE_LINES], job=NIGHT_TWO)
        self.assertEqual(result["queued"], [])
        self.assertEqual([s["reason"] for s in result["skipped"]], ["queued"])
        self.assertEqual(len(proposalfiling.load(self.path).queued), 1)

    def test_filing_cannot_overwrite_an_intervening_decline(self):
        key = self.file([SOURCE_LINES])["queued"][0]["key"]
        # Inject a real decline and save at the point where filing already
        # holds a snapshot. The gate and both writers still run their own code.
        real_eligible = proposalgate.eligible

        def save_decline_then_validate(*args, **kwargs):
            state = proposalfiling.load(self.path)
            proposalfiling.decline(state, key, "Already addressed.", WHEN)
            proposalfiling.save(self.path, state)
            return real_eligible(*args, **kwargs)

        with patch.object(proposalgate, "eligible", side_effect=save_decline_then_validate):
            with self.assertRaises(proposalfiling.StateError):
                self.file([RETRY_GUIDE], job=NIGHT_TWO)

        result = self.file([SOURCE_LINES, RETRY_GUIDE], job=NIGHT_TWO)
        self.assertEqual([q["ticket"]["title"] for q in result["queued"]], [RETRY_GUIDE["title"]])
        self.assertEqual([s["reason"] for s in result["skipped"]], ["declined"])
        state = proposalfiling.load(self.path)
        self.assertEqual([q["ticket"]["title"] for q in state.queued], [RETRY_GUIDE["title"]])
        self.assertEqual([d["key"] for d in state.declined], [key])

    def test_duplicate_json_fields_are_refused_without_writing(self):
        key = self.file([SOURCE_LINES])["queued"][0]["key"]
        state = proposalfiling.load(self.path)
        proposalfiling.decline(state, key, "Already addressed.", WHEN)
        original = json.dumps(state.as_json())
        path = Path(self.path)
        for malformed in (original[:-1] + ', "declined": []}',
                          original.replace('"reason":', '"reason": "Another reason.", "reason":')):
            with self.subTest(malformed=malformed):
                damaged = malformed.encode("utf-8")
                path.write_bytes(damaged)
                with self.assertRaises(proposalfiling.StateError):
                    self.file([SOURCE_LINES], job=NIGHT_TWO)
                self.assertEqual(path.read_bytes(), damaged)

    def test_replay_skips_reused_declined_key_and_queues_other_entries(self):
        key = self.file([SOURCE_LINES])["queued"][0]["key"]
        state = proposalfiling.load(self.path)
        proposalfiling.decline(state, key, "Already addressed.", WHEN)
        proposalfiling.save(self.path, state)

        new_idea = proposal("Add an index to the schedule manual")
        result = self.file([RETRY_GUIDE, SOURCE_LINES, new_idea])
        self.assertEqual([q["ticket"]["title"] for q in result["queued"]], [new_idea["title"]])
        self.assertEqual([(s["title"], s["reason"]) for s in result["skipped"]],
                         [(RETRY_GUIDE["title"], "declined_key"), (SOURCE_LINES["title"], "declined")])
        state = proposalfiling.load(self.path)
        self.assertEqual([q["ticket"]["title"] for q in state.queued], [new_idea["title"]])
        self.assertEqual([d["key"] for d in state.declined], [key])

    def test_what_the_gate_rejects_is_never_queued(self):
        protected = proposal("Retry the nightly workflow when it times out", paths=[".github/workflows/schedule.yml"])
        unverified = proposal("Cite the digest guide in the nightly digest", evidence=["https://example.org/never-read"])
        result = self.file([protected, unverified, SOURCE_LINES])
        self.assertEqual([s["reason"] for s in result["skipped"]], ["protected", "unverified"])
        self.assertEqual([q["ticket"]["title"] for q in result["queued"]], [SOURCE_LINES["title"]])

        failed = proposalgate.Job(schedule="nightly-review", run=4713, ok=False)
        result = self.file([RETRY_GUIDE], job=failed)
        self.assertEqual(result["queued"], [])
        self.assertEqual([s["reason"] for s in result["skipped"]], ["job"])
        self.assertEqual([q["ticket"]["title"] for q in proposalfiling.load(self.path).queued], [SOURCE_LINES["title"]])

    def test_a_damaged_state_is_refused_not_read_as_empty(self):
        self.file([SOURCE_LINES])
        state = proposalfiling.load(self.path)
        proposalfiling.decline(state, "schedule/nightly-review/4711/1", "Not wanted.", WHEN)
        proposalfiling.save(self.path, state)
        with open(self.path, encoding="utf-8") as handle:
            whole = handle.read()
        for broken in (whole[: len(whole) // 2], json.dumps({"version": 2, "queued": [], "declined": []}),
                       json.dumps({"version": 1, "queued": [], "declined": [{"key": "schedule/x/1/1", "title": "t"}]}), "[]"):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(broken)
            with self.subTest(broken=broken[:40]), self.assertRaises(proposalfiling.StateError):
                self.file([SOURCE_LINES], job=NIGHT_TWO)
            # Nothing was queued or overwritten.
            with open(self.path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), broken)

    def test_a_decline_needs_a_queued_key_a_reason_and_a_time(self):
        self.file([SOURCE_LINES])
        state = proposalfiling.load(self.path)
        for key, reason, when in (("schedule/nightly-review/9999/1", "No.", WHEN), ("schedule/nightly-review/4711/1", "  ", WHEN),
                                  ("schedule/nightly-review/4711/1", "No.", "last night")):
            with self.subTest(key=key, reason=reason, when=when), self.assertRaises(ValueError):
                proposalfiling.decline(state, key, reason, when)
        self.assertEqual(len(state.queued), 1)
        self.assertEqual(state.declined, [])


if __name__ == "__main__":
    unittest.main()
