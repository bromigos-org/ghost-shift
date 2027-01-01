"""The `ghosts` tool's `inbox` hands a ghost people's reactions as signals
and the company's custom emoji names (docs/sessions.md, "A ghost reads
reactions as signals"; scripts/ghosts_mcp.py).

The broker is test_ghosts_mcp's stand-in HTTP server. What it answers is the
store's own /v1/ghost/inbox answer, recorded on a real Postgres by
sessions/tests/test_reaction_signals.py (tests/fixtures/ghost-inbox-signals.json;
that test fails when the live answer's shape leaves the recording), which the
broker passes on unchanged (broker/broker.py `SessionPort.inbox`: `return 200,
raw`). Its refusal is the broker's own: a store answer that is not an inbox
becomes 502 {"error": "the session store did not answer as expected"}.
"""

import json
import os
import unittest

from test_ghosts_mcp import GRANT, Broker

import ghosts_mcp
from scratch import tearDownModule  # noqa: F401  (temp folders the module removes when it ends)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ghost-inbox-signals.json"), encoding="utf-8") as _handle:
    STORE_PAGE = json.load(_handle)["answer"]
POST = STORE_PAGE["signals"][0]["item"]["id"]


class InboxSignals(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7"}

    def test_signals_and_emoji_reach_the_model(self):
        self.broker.answers.append((200, STORE_PAGE))
        failed, text = ghosts_mcp.tool_call(self.grant, "inbox", {}, sleep=lambda s: None)
        self.assertFalse(failed)
        page = json.loads(text)
        self.assertEqual(sorted((s["item"]["id"], s["signal"], s["by"]["kind"]) for s in page["signals"]),
                         [(POST, "agreed", "person"), (POST, "done", "person")])
        self.assertEqual(page["emoji"], ["wave-ok"])
        self.assertNotIn("notes", page, "notes still reach the model through the notes hook only")
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/session/inbox?after=0&wait=0"])

    def test_the_brokers_refusal_is_said_and_nothing_is_made_up(self):
        # broker/broker.py SessionPort.inbox: a store answer without `resolutions` is 502 with these words.
        self.broker.answers += [(502, {"error": "the session store did not answer as expected"})] * 4
        failed, text = ghosts_mcp.tool_call(self.grant, "inbox", {}, sleep=lambda s: None)
        self.assertTrue(failed)
        self.assertNotIn("signals", text)
        self.assertIn("could not be reached", text)

    def test_the_tool_says_what_a_signal_means_and_that_it_starts_nothing(self):
        tool = {t["name"]: t for t in ghosts_mcp.tools_for(self.grant)}["inbox"]
        for words in ("seen (1f440)", "done (2705)", "needs_answer (2753)", "agreed (1f44d)", "starts no work", "never calls for a reaction back",
                      "`:name:`", "never as a reaction"):
            self.assertIn(words, tool["description"])
        self.assertEqual({"signals", "emoji"} - set(ghosts_mcp.TOOL_OUTPUTS["inbox"]["properties"]), set())
        # The reaction tool still offers only the four signals: never a custom emoji.
        react = {t["name"]: t for t in ghosts_mcp.CHANNEL_TOOLS}["channel_react"]
        self.assertEqual(react["inputSchema"]["properties"]["emoji"]["enum"], ["1f440", "2705", "2753", "1f44d"])


if __name__ == "__main__":
    unittest.main()
