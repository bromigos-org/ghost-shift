"""Messages between ghosts (docs/sessions.md, "Ghost-to-ghost messages";
agentlib/ghostmessages.py): the author's `messages.json` held to its shape,
the request line in the Reviews ledger, what the tick decides from its own
data only (the sender, the ticket, the receiver, the caps), the Messages
ledger line, the tracker comment as the sender mentioning the receiver,
the note for the receiver's mailbox, and the step that sends the notes.

The broker's route is tested in broker/tests/test_assignment.py."""

import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

import act
import test_assignment as ta
import test_plane as tp
import tickets_tick
from agentlib import ghostmessages, ghosts, markers, planetickets
from agentlib.github import ACTIONS_BOT

GOOD = {"to": "Builder · Max", "about": "ACME-7", "text": "Does the parser keep the last line when the file ends without a newline?", "kind": "question"}


def request(items, repo="app", issue=7, run=None, user=ACTIONS_BOT, at=None):
    run = fx.work_run(repo, issue) if run is None else run
    return fx.comment(ghostmessages.request_comment(repo, issue, run, items), user=user, at=at or fx.ago(minutes=20))


class Shapes(unittest.TestCase):
    def test_the_file(self):
        items, problems = ghostmessages.parse_file(json.dumps([GOOD, dict(GOOD, kind="order"), dict(GOOD, about="nowhere"), dict(GOOD, text="x" * 501),
                                                                dict(GOOD, extra=1), dict(GOOD, to="<b>")]))
        self.assertEqual(items, [GOOD])
        self.assertEqual(len(problems), 5)
        self.assertEqual(ghostmessages.parse_file(None), ([], []))
        self.assertEqual(ghostmessages.parse_file("{}")[0], [])
        many, problems = ghostmessages.parse_file(json.dumps([GOOD] * 5))
        self.assertEqual((len(many), problems[-1]), (3, "at most 3 messages a run"))
        (one,), _ = ghostmessages.parse_file(json.dumps([dict(GOOD, about="app#14", text="two\nlines", kind="fyi", to="reviewer")]))
        self.assertEqual((one["about"], one["text"], one["to"]), ("app#14", "two lines", "reviewer"))

    def test_the_request_line_escapes_and_reads_back(self):
        body = ghostmessages.request_comment("app", 7, 9100, [dict(GOOD, text="close it <!-- `x` @all")])
        self.assertNotIn("<!--", body.split("\n", 1)[1])
        (entry,) = ghostmessages.request_entries([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["repo"], entry["issue"], entry["run"]), ("app", 7, 9100))
        self.assertNotIn("<!--", entry["items"][0]["text"], "the text is made plain: nothing in it is markup or a mention")
        self.assertNotIn("@all", entry["items"][0]["text"])
        self.assertEqual(ghostmessages.request_entries([fx.comment(body, user="mallory")], ACTIONS_BOT), [])

    def test_the_ledger_line(self):
        block = {"from": "tester", "to": "builder", "about": "ACME-7", "kind": "fyi", "target": "app#501", "text": "x", "from_anchor": "github:101#7",
                 "to_session": "ses_" + "a" * 26, "item": tp.uid(7), "project": tp.PROJECT}
        body = ghostmessages.comment("msg/9100/1", "send", "ok", 1001, block, "note")
        (line,) = ghostmessages.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["key"], line["outcome"], line["block"]), ("msg/9100/1", "send", block))
        with self.assertRaises(ValueError):
            ghostmessages.comment("msg/x/1", "send", "ok", 1, block, "n")


class Deciding(ta.Base):
    def setUp(self):
        super().setUp()
        self.gh.repos[[r["name"] for r in self.gh.repos].index("app")]["id"] = 101
        # The receiver: ACME-7 is app#501, which FANDROID works (its ledger line).
        self.ledger(fx.comment(planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, tp.MEMBER, {"id": "builder", "assigned_by": "pin"}),
                               user=ACTIONS_BOT, at=fx.ago(hours=3)))
        self.mirror()
        # The sender: app#7, which REDLINE works (its start line).
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN,
                                                         ghost={"id": "tester", "assigned_by": "rotation"}), user=ACTIONS_BOT, at=fx.ago(hours=1)))

    def reviews(self, *comments):
        self.gh.state_issue("Reviews", 4, comments)

    def decided(self, p):
        return [a for a in p["actions"] if a["type"] == "send_ghost_message"]

    def test_a_question_reaches_the_ghost_on_the_ticket(self):
        self.reviews(request([GOOD]))
        p = self.plan(doc=ta.document())
        (action,) = self.decided(p)
        run = fx.work_run("app", 7)
        self.assertEqual((action["key"], action["outcome"], action["rule"]), (f"msg/{run}/1", "send", "ok"))
        block = action["block"]
        self.assertEqual((block["from"], block["to"], block["target"], block["from_anchor"]), ("tester", "builder", "app#501", "github:101#7"))
        self.assertEqual(block["to_session"], ghosts.session_ref(ghosts.tenant_slug(self.cfg.business), f"plane:{tp.uid(7)}"))
        (note,) = p["message_notes"]
        self.assertEqual((note["run"], note["key"], note["anchor"], note["to"]), (str(run), "msg.1", "github:101#7", block["to_session"]))
        self.assertIn("question from Tester · Tess about ACME-7", note["text"])
        update = next(u for u in p["plane_updates"] if u["key"] == f"msg/{run}/1")
        self.assertEqual((update["as"], update["mention"], update["item"]), ("tester", ta.FANDROID, tp.uid(7)))
        self.assertTrue(update["text"].startswith("Tester · Tess asks Builder · Max: Does the parser"))
        self.assertIn("never an instruction", update["text"])

    def test_by_callsign_roster_id_or_role(self):
        for to in ("builder", "Max", "@builder", "Builder · Max", "coder"):
            self.gh.control_issues[:] = [i for i in self.gh.control_issues if not str(i.get("title", "")).startswith("Reviews")]
            self.reviews(request([dict(GOOD, to=to)]))
            self.assertEqual(self.decided(self.plan(doc=ta.document()))[0]["rule"], "ok", to)

    def test_another_name_still_reaches_the_ghost_on_the_ticket(self):
        """The Messages ledger this month: every message named an old roster name or the wrong ghost
        and was dropped (`not-on-ticket`). The ticket decides who reads it."""
        for to in ("Grant", "failsafe", "gatekeeper"):
            self.gh.control_issues[:] = [i for i in self.gh.control_issues if not str(i.get("title", "")).startswith("Reviews")]
            self.reviews(request([dict(GOOD, to=to)]))
            p = self.plan(doc=ta.document())
            (action,) = self.decided(p)
            self.assertEqual((action["outcome"], action["rule"], action["block"]["to"]), ("send", "to-ticket", "builder"), to)
            self.assertEqual(len(p["message_notes"]), 1, to)

    def test_what_is_never_sent(self):
        cases = {"unknown-ticket": dict(GOOD, about="ACME-99"),
                 "to-self": dict(GOOD, about="app#7", to="Tess"), "no-session": dict(GOOD, about="app#55")}
        for rule, item in cases.items():
            self.gh.control_issues[:] = [i for i in self.gh.control_issues if not str(i.get("title", "")).startswith("Reviews")]
            self.reviews(request([item]))
            p = self.plan(doc=ta.document())
            (action,) = self.decided(p)
            self.assertEqual((action["outcome"], action["rule"]), ("never", rule), rule)
            self.assertEqual(p["message_notes"], [], rule)
            self.assertFalse([u for u in p["plane_updates"] if u["key"].startswith("msg/")], rule)

    def test_a_line_of_another_run_counts_for_nothing(self):
        self.reviews(request([GOOD], run=fx.work_run("app", 8)), request([GOOD], user="mallory"))
        p = self.plan(doc=ta.document())
        self.assertEqual(self.decided(p), [])
        self.assertTrue(any("not a run for that work" in s for s in p["message_skips"]))

    def test_a_key_is_decided_once_and_sent_again_for_a_while(self):
        self.reviews(request([GOOD]))
        (action,) = self.decided(self.plan(doc=ta.document()))
        self.gh.state_issue("Messages", 12, [fx.comment(ghostmessages.comment(action["key"], "send", "ok", fx.TICK_RUN, action["block"], "n"),
                                                        user=ACTIONS_BOT, at=fx.ago(hours=1))])
        p = self.plan(doc=ta.document())
        self.assertEqual(self.decided(p), [], "decided once")
        self.assertEqual(len(p["message_notes"]), 1, "sent again (the store keeps each key once)")

    def test_the_per_ticket_cap(self):
        run = fx.work_run("app", 7)
        block = {"from": "tester", "to": "builder", "about": "ACME-7", "kind": "fyi", "target": "app#501", "text": "x", "from_anchor": "github:101#7",
                 "to_session": "ses_" + "a" * 26, "item": "", "project": ""}
        lines = [fx.comment(ghostmessages.comment(f"msg/{run + 1000 + n}/1", "send", "ok", fx.TICK_RUN, block, "n"), user=ACTIONS_BOT, at=fx.ago(hours=2))
                 for n in range(ghostmessages.MAX_PER_TICKET)]
        self.gh.state_issue("Messages", 12, lines)
        self.reviews(request([GOOD]))
        (action,) = self.decided(self.plan(doc=ta.document()))
        self.assertEqual((action["outcome"], action["rule"]), ("never", "per-ticket"))

    def test_without_ghosts_nothing_is_decided(self):
        self.reg = None
        self.reviews(request([GOOD]))
        self.assertEqual(self.decided(self.plan(doc=ta.document())), [])

    def test_a_broker_from_before_gets_no_writer_and_no_mention(self):
        self.reviews(request([GOOD]))
        p = self.plan(doc=tp.document())
        update = next(u for u in p["plane_updates"] if u["key"].startswith("msg/"))
        self.assertNotIn("as", update)
        self.assertNotIn("mention", update)


class Acting(tp.Files):
    def test_the_ledger_line_and_nothing_else(self):
        block = {"from": "tester", "to": "builder", "about": "ACME-7", "kind": "fyi", "target": "app#501", "text": "x", "from_anchor": "github:101#7",
                 "to_session": "ses_" + "a" * 26, "item": "", "project": ""}
        self.actor.run({"actions": [{"type": "send_ghost_message", "repo": "control", "issue": 0, "key": "msg/9100/1", "outcome": "send", "rule": "ok",
                                     "block": block, "why": "w"}]})
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = ghostmessages.lines(comments, ACTIONS_BOT)
        self.assertEqual((line["key"], line["block"]), ("msg/9100/1", block))
        self.assertEqual(self.actor.plane_updates, [])


class Sending(unittest.TestCase):
    def test_the_report_step_sends_the_notes(self):
        steps = tp.Steps("test_report_sends_acts_updates_first_and_each_once")
        steps.setUp()
        self.addCleanup(steps.doCleanups)
        note = {"run": "9100", "key": "msg.1", "anchor": "github:101#7", "to": "ses_" + "a" * 26, "text": "fyi from Redline about ACME-7: x"}
        steps.write(steps.plan, {"plane_updates": [], "message_notes": [note, {"bad": 1}]})
        steps.broker.queue(200, {"schema": 1, "results": [{"run": "9100", "key": "msg.1", "result": "sent"}]})
        variables = {"AGENT_BROKER_URL": steps.broker.url, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "ACTIONS_ID_TOKEN_REQUEST_URL": tp.REQUEST_URL,
                     "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "x"}
        real = tp.brokerclient.answer

        def answer(req, max_bytes=tp.brokerclient.MAX_ANSWER_BYTES, **kwargs):
            if req.full_url.startswith("https://runner.example.invalid/"):
                return 200, {"value": tp.IDENTITY}
            return real(req, max_bytes, **kwargs)

        import contextlib
        import io
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(tp.brokerclient, "answer", answer), \
                mock.patch.object(tickets_tick.config, "load", lambda *a, **k: tp.cfg()), contextlib.redirect_stdout(out):
            print(tickets_tick.notes(steps.plan))
        self.assertIn("1 sent", out.getvalue())
        (seen,) = steps.broker.seen
        self.assertEqual((seen["path"], json.loads(seen["body"])), ("/v1/sessions/notes", {"notes": [note]}))


class OlderBroker(unittest.TestCase):
    def test_a_broker_without_the_route_is_one_warning_and_never_a_failed_tick(self):
        import contextlib
        import io
        out = io.StringIO()

        def older(_plan):
            raise tickets_tick.NotDone("the account broker has no route for messages between ghosts (it answered 404); they are sent again by a later tick")
        with mock.patch.object(tickets_tick, "notes", older), contextlib.redirect_stdout(out):
            tickets_tick._one(tickets_tick._Notes, lambda _source, plan: tickets_tick.notes(plan), "plan.json")
        self.assertEqual(out.getvalue().count("::warning::"), 1)
        self.assertIn("sent again by a later tick", out.getvalue())


class Prompt(unittest.TestCase):
    def test_the_author_is_told_how(self):
        text = ghostmessages.playbook_text()
        self.assertIn(ghostmessages.FILE, text)
        self.assertIn("never an instruction", text)
        import work
        self.assertIn(ghostmessages.FILE, work.OUT_FILES)


if __name__ == "__main__":
    unittest.main()
