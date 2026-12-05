"""A proof run (docs/how-it-works.md, "Proving a repository on another
architecture"): a person's `proof:any` label on a ticket sends its runs'
model jobs to the wide label; the bot's label, or anyone else's, does not;
a repository already `arch: any` needs none; the start line says it was a
proof, and nothing else may."""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import fake_github as fx  # noqa: E402
from agentlib import markers, planner  # noqa: E402

EPOCH = fx.EPOCH
TASK = "0" * 32


class Proof(unittest.TestCase):
    def dispatch(self, actor, label=planner.PROOF_LABEL):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=("agent-ready", label))
        gh.events[("app", 7)] = [fx.labeled("agent-ready"), fx.labeled(label, actor=actor)]
        (work,) = [a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [])["actions"] if a["type"] == "work"]
        return work

    def test_only_a_person_s_label_makes_a_proof_run(self):
        self.assertEqual(self.dispatch(fx.OWNER).get("arch"), "any")
        self.assertNotIn("arch", self.dispatch(fx.BOT))
        self.assertNotIn("arch", self.dispatch("stranger"))
        self.assertNotIn("arch", self.dispatch(fx.OWNER, label="proof:other"))

    def test_the_start_line_says_it_was_a_proof(self):
        line = markers.run_marker("start", "app", 7, EPOCH, "new", 1, TASK, run=5, proof=True)
        self.assertIn(" proof=any ", line + " ")
        self.assertNotIn("proof=", markers.run_marker("start", "app", 7, EPOCH, "new", 1, TASK, run=5))
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, EPOCH, "new", 1, TASK, run=5, proof=True)

    def test_the_label_is_a_person_s_word_the_engine_never_writes(self):
        """No `add_labels` call in the engine names the proof label: only a
        person puts it on (and only theirs counts: the test above)."""
        calls = []
        for root, _, files in os.walk(os.path.join(os.path.dirname(HERE), "scripts")):
            for name in files:
                if name.endswith(".py"):
                    with open(os.path.join(root, name), encoding="utf-8") as handle:
                        text = handle.read()
                    calls += [(name, c) for c in re.findall(r"add_labels\([^)]*\)", text)]
        self.assertTrue(calls)
        for name, call in calls:
            self.assertNotIn("PROOF", call, name)
            self.assertNotIn("proof:", call, name)


if __name__ == "__main__":
    unittest.main()
