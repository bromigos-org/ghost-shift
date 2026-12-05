"""The actor and work action shared by dispatch and planner regressions."""

import act
import fake_github as fx
from fake_github import EPOCH, FakeGitHub
from agentlib import markers

TASK = markers.task_hash("Parser crashes on empty input", "Body text.")


class ActorFixture:
    def setUp(self):
        self.write, self.control = FakeGitHub(), FakeGitHub()
        self.actor = act.Actor(fx.cfg(), self.write, self.control, "main")

    def work_action(self, **over):
        action = {"type": "work", "repo": "app", "issue": 7, "mode": "new", "pr": "", "attempt": 2, "reason": "", "runner": "acme-lab", "review_runner": "acme-lab",
                  "account": 2, "tries": 1, "timeout_minutes": 90, "label_number": 7, "epoch": EPOCH, "task_hash": TASK, "why": "ready"}
        action.update(over)
        return action
