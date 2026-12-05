"""A founders' call's asks are decided like the rest of the backlog
(docs/meetings.md, "What starts by itself"): the lead promotes one that is
decision-ready, within every cap, and says on the item how to overrule it;
one about money, a secret, a sign-in, legal terms or a message sent outside
in the company's name, said in its title or on the call, goes on the
owner's list; a founder's own action and anything a person wrote to look
like a call's ask stay where they were. Fixtures only."""

from __future__ import annotations

import os
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT

import act
import test_groom as tg
import test_plane as tp
from agentlib import planetickets, markers, trackeritems

CALL = "meeting/2026-11-26/L0042"
LABEL = "meeting:2026-11-26"
BOT_WRITER = [{"id": tp.MEMBER, "role": 15}]


def call_text(quote="We should stop the parser dropping the last line.", key=CALL) -> str:
    return (tg.GOOD + "<h3>Where this came from</h3><p>Acme founders' call of 2026-11-26, line 42 of its record.</p>"
            f"<p>Nick said: \"{quote}\"</p><p>For the system: key {key}</p>")


class CallAsks(tp.Base):
    def tracker_ledger(self, key=CALL):
        made = trackeritems.item(key, "ACME", "Stop the parser from dropping a file's last line", "text", [LABEL])
        self.gh.state_issue(trackeritems.TITLE, 96, [fx.comment(trackeritems.comment("plane", "schedule:call-wrapup", fx.TICK_RUN, made, "asked"),
                                                                user=ACTIONS_BOT, at=fx.ago(hours=3))])

    def plan(self, *rows):
        return tg.Planned.plan(self, *rows)

    def call_row(self, **over):
        return tg.row(**{"labels": [LABEL, "agent-filed"], "system": True, "description_html": call_text(), "written_by": BOT_WRITER, **over})

    def test_a_decision_ready_ask_starts_and_carries_its_call(self):
        self.tracker_ledger()
        (action,) = self.filed(self.plan(self.call_row()))
        self.assertEqual((action["how"], action["item"]["ref"], action["call"]), ("lead", "ACME-21", CALL))

    def test_without_the_systems_own_filing_it_is_the_systems_proposal_as_before(self):
        p = self.plan(self.call_row())
        self.assertEqual(self.filed(p), [])
        self.assertIn("is the system's own proposal", tg.Planned.note(self, p))
        self.tracker_ledger("meeting/2026-11-26/L0043")
        self.assertEqual(self.filed(self.plan(self.call_row())), [], "another line's key")

    def test_money_said_on_the_call_keeps_it_the_owners(self):
        self.tracker_ledger()
        p = self.plan(self.call_row(description_html=call_text("Buy the parser licence for $400 and ship it.")))
        self.assertEqual(self.filed(p), [])
        owner = next(u for u in p["plane_updates"] if u["item"] == tp.uid(21))
        self.assertEqual(owner["lane"], "needs-owner")

    def test_a_founders_own_action_stays_theirs(self):
        self.tracker_ledger()
        p = self.plan(self.call_row(assignees=[{"id": tp.MEMBER, "ghost": None, "bot": False}]))
        self.assertEqual(self.filed(p), [])

    def test_the_item_says_how_to_overrule_the_start(self):
        gh = fx.FakeGitHub()
        actor = act.Actor(tp.cfg(), gh, gh, "main")
        action = {"type": "file_plane_ticket", "repo": "app", "issue": 0, "recorded": False, "item": {"id": tp.uid(21), "project_id": tp.PROJECT,
                  "ref": "ACME-21"}, "title": "Stop the parser (ACME-21)", "body": "Body.", "by": "the lead", "how": "lead", "state": "group:started",
                  "why": "promoted", "call": CALL}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_SERVER_URL": "https://github.com"}):
            actor.run({"actions": [action]})
        (update,) = actor.plane_updates
        self.assertIn("Promoted from the backlog by the lead", update["text"])
        self.assertIn("founders' call of 2026-11-26 (line 42)", update["text"])
        self.assertIn("stop it from its card", update["text"])
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(fx.NOW)} for e in gh.did("comment")]
        self.assertEqual(planetickets.lines(comments, ACTIONS_BOT)[0]["call"], CALL)
