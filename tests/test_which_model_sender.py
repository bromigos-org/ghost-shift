"""The tick says which model writes and reviews each run (docs/sessions.md,
"Which model"): a start's `writer` from the Runs line's family, `plan=` and
`why=` and the company's model names; a verdict's `model` from the Reviews
line. A store from before them takes the record without them."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT

from agentlib import markers, sessions

import session_tick


class Sender(unittest.TestCase):
    def test_a_start_line_becomes_a_writer_in_names(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, mode="new", account=2, run=555, family="gpt", why="second_try", plan="chatgpt-plan")
        (entry,) = markers.run_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["why"], entry["plan"]), ("second_try", "chatgpt-plan"))
        ctx = sessions.Context.__new__(sessions.Context)
        ctx.models = {"gpt": "gpt-6.2-sol", "lab": "hive"}
        self.assertEqual(sessions.writer_of(ctx, entry), {"family": "gpt", "model": "gpt-6.2-sol", "harness": "Codex", "plan": "chatgpt-plan",
                                                          "why": "second_try"})
        self.assertEqual(sessions.writer_of(ctx, {"family": "claude", "plan": "claude-account-2"})["model"], "Claude")

    def test_an_older_store_takes_the_record_without_them(self):
        event = {"type": "attempt.started", "payload": {"repo": "app", "issue": 7, "writer": {"family": "gpt"}}, "source": {"adapter": "gh-ledger", "key": "1/2"},
                 "session": {"anchor": "github:1#7"}}
        with mock.patch.object(session_tick, "trackerindex"):
            copy = session_tick.older_store_copy(event, "payload_key_not_allowed:writer")
        self.assertNotIn("writer", copy["payload"])


if __name__ == "__main__":
    unittest.main()
