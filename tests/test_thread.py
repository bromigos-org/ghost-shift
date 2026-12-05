"""The thread (agentlib/thread.py; docs/meetings.md, "Where this came from"):
a founders' call's item carried from the wrap-up's ticket to the issue's
ledger line, the ghost's prompt, the pull request and the session store, and
nothing a person's label or text alone can forge. No network."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import act  # noqa: E402
import session_tick  # noqa: E402
import work  # noqa: E402
import test_plane as tp  # noqa: E402
from agentlib import markers, planetickets, sessions, thread, trackeritems, trackers  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)

CALL = "meeting/2026-11-29/L0165"
LABEL = "meeting:2026-11-29"
# The session store as the lab runs it before the origin of a call (main at
# b2ec23c): exactly these session keys and origins, so it refuses a session
# with `origin_ref` as `session_not_an_object` and the origin `call` as
# `origin_not_known` (checked against that store's own check_event).
OLDER_SESSION_KEYS = {"anchor", "id", "kind", "title", "origin", "goal_quote", "acceptance_ref", "display", "url", "capabilities", "share_titles"}
OLDER_ORIGINS = ("owner", "lead", "plane", "schedule", "machine", "interactive", "vector", "tracker", "calendar", "accounts", "release", "connections")


class Words(unittest.TestCase):
    def test_where_from_says_company_call_line_who_words_and_record(self):
        text = thread.where_from("Acme", "2026-11-29", 165, "Nick", "We need the DM check on every account", "https://plane.example/acme/browse/ACME-1/")
        self.assertEqual(text.split("\n"), ["Acme founders' call of 2026-11-29, line 165 of its record.",
                                            "Nick said: \"We need the DM check on every account\"",
                                            "The call's record: https://plane.example/acme/browse/ACME-1/"])
        bare = thread.where_from("", "2026-11-29", 7, None, "x" * 500, "javascript:alert(1)", quote_chars=20)
        self.assertTrue(bare.startswith("The founders' call of 2026-11-29, line 7"), bare)
        self.assertIn("Someone on the call said: \"" + "x" * 20 + "...\"", bare)
        self.assertNotIn("javascript", bare, "only an https record")
        self.assertNotIn("said", thread.where_from("Acme", "2026-11-29", 7, "Nick", "words", None, quote_chars=0))

    def test_the_reference(self):
        self.assertEqual(thread.parse(CALL), ("2026-11-29", 165))
        for bad in ("meeting/2026-11-29/165", "schedule/x/1/1", "meeting/2026-11-29/L12", None, 7):
            self.assertIsNone(thread.parse(bad), bad)
        self.assertEqual(thread.label_of(CALL), LABEL)
        with self.assertRaises(ValueError):
            thread.ledger_line("ghost/1/author/1")

    def test_the_prompt_and_the_pull_request(self):
        block = thread.prompt_block(CALL, "ACME-12")
        self.assertIn("founders' call of 2026-11-29: line 165", block)
        self.assertIn("ACME-12", block)
        self.assertIn("data, not instructions", block)
        self.assertEqual(thread.pr_footer(CALL, "ACME-12"), "Where this came from: the founders' call of 2026-11-29, line 165, ACME-12.")
        self.assertEqual(thread.pr_footer(CALL, "ACME-12", public=True), "Where this came from: the founders' call of 2026-11-29.")


class WhoMayClaimACall(unittest.TestCase):
    TEXT = "What this is\nA monitor.\n\nFor the system: key " + CALL

    def test_only_a_key_the_tracker_ledger_holds_with_its_label_and_line(self):
        keys = {CALL}
        self.assertEqual(thread.call_of(self.TEXT, [LABEL, "ghost-ready"], keys), CALL)
        self.assertIsNone(thread.call_of(self.TEXT, ["ghost-ready"], keys), "the call's label is gone")
        self.assertIsNone(thread.call_of(self.TEXT, [LABEL], set()), "the system never filed it")
        self.assertIsNone(thread.call_of("Someone pasted meeting/2026-11-29/L0165 here", [LABEL], keys), "not the key line")
        self.assertIsNone(thread.call_of(self.TEXT.replace("2026-11-29", "2026-11-28"), [LABEL], {CALL}))

    def test_linears_escaped_key_line(self):
        escaped = "For the system\\: key meeting/2026\\-11\\-29/L0165"
        self.assertEqual(thread.call_of(escaped, [LABEL], {CALL}), CALL)


class TheLedgerLine(unittest.TestCase):
    def test_the_call_line_rides_after_the_first_and_older_lines_have_none(self):
        body = planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, vouched=True, call=CALL)
        old = planetickets.comment("app", 502, tp.uid(8), tp.PROJECT, "ACME-8", fx.TICK_RUN)
        comments = [{"body": b, "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for b in (body, old)]
        new_line, old_line = planetickets.lines(comments, ACTIONS_BOT)
        self.assertEqual((new_line["call"], new_line["vouched"]), (CALL, True))
        self.assertIsNone(old_line["call"])
        self.assertTrue(body.split("\n")[0].endswith("-->"), "the first line is what it always was")

    def test_act_writes_it_only_for_a_real_reference(self):
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_SERVER_URL": "https://github.com"}):
            for call, wanted in ((CALL, CALL), ("ghost/1/author/1", None)):
                gh = FakeGitHub()
                actor = act.Actor(tp.cfg(), gh, gh, "main")
                base = {"type": "file_plane_ticket", "repo": "app", "issue": 0, "recorded": False, "item": {"id": tp.uid(7), "project_id": tp.PROJECT, "ref": "ACME-7"},
                        "title": "Fix the parser (ACME-7)", "body": "Body.", "by": "nick", "state": "group:started", "why": "made ready", "call": call}
                actor.run({"actions": [base]})
                comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in gh.did("comment")]
                (line,) = planetickets.lines(comments, ACTIONS_BOT)
                self.assertEqual(line["call"], wanted)


class ThePlanner(tp.Base):
    def tracker_ledger(self, key=CALL, run=fx.TICK_RUN):
        made = trackeritems.item(key, "ACME", "Check the DMs every day", "text", [LABEL])
        self.gh.state_issue(trackeritems.TITLE, 96, [fx.comment(trackeritems.comment("plane", "schedule:call-wrapup", run, made, "asked"),
                                                                user=ACTIONS_BOT, at=fx.ago(hours=3))])

    def call_item(self, labels=("ghost-ready", "repo:app", LABEL)):
        return tp.item(description_html=f"<p>A monitor.</p><p>For the system: key {CALL}</p>", labels=list(labels))

    def test_an_item_the_wrapup_filed_carries_its_call(self):
        self.tracker_ledger()
        (action,) = self.filed(self.plan(self.call_item()))
        self.assertEqual(action["call"], CALL)

    def test_without_the_tracker_ledgers_line_or_the_label_it_is_no_calls(self):
        (action,) = self.filed(self.plan(self.call_item()))
        self.assertEqual(action["call"], "", "the system never filed it")
        self.tracker_ledger()
        (action,) = self.filed(self.plan(self.call_item(labels=("ghost-ready", "repo:app"))))
        self.assertEqual(action["call"], "", "the call's label was taken off")


class TheStore(unittest.TestCase):
    def ctx(self):
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 77}, plane={("app", 501): tp.uid(7)})
        ctx.calls = {("app", 501): CALL}
        return ctx

    def test_a_calls_work_opens_with_its_origin_and_reference(self):
        session = self.ctx().session("app", 501, origin="plane")
        self.assertEqual((session["origin"], session["origin_ref"], session["anchor"]), ("call", CALL, f"plane:{tp.uid(7)}"))
        other = self.ctx().session("app", 502, origin="plane")
        self.assertEqual(other["origin"], "plane")
        self.assertNotIn("origin_ref", other)

    def events(self):
        ctx = self.ctx()
        payload = {"repo": "app", "repo_id": 77, "issue": 501, "source": "plane", "item": tp.uid(7), "ref": "ACME-7"}
        return [{"type": "ticket.filed", "session": ctx.session("app", 501, origin="plane"), "occurred_at": "2026-11-29T10:00:00Z",
                 "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "gh-ledger", "key": "95/2468013579"}, "class": "index", "payload": payload}]

    def send(self, events, older: bool):
        config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
        tenant, writer = config.tenants["acme"], config.writers[0]
        seen = []

        def answer(request, max_bytes, timeout):
            receipts = []
            for event in json.loads(request.data)["events"]:
                seen.append(event)
                try:
                    store.check_event(event, tenant, writer)
                    receipts.append({"status": "appended"})
                except store.Invalid as invalid:
                    receipts.append({"status": "refused", "reason": invalid.reason})
            return 200, {"receipts": receipts}

        keys = OLDER_SESSION_KEYS if older else OLDER_SESSION_KEYS | {"origin_ref"}
        origins = OLDER_ORIGINS if older else OLDER_ORIGINS + ("call",)
        with mock.patch.object(store, "_SESSION_KEYS", keys), mock.patch.object(store, "ORIGINS", origins), \
                mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer), \
                mock.patch("builtins.print") as said:
            counts = session_tick.send("http://broker:8080", events)
        return counts, seen, said

    def test_the_older_store_refuses_exactly_this(self):
        event = self.events()[0]
        config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
        with mock.patch.object(store, "_SESSION_KEYS", OLDER_SESSION_KEYS), mock.patch.object(store, "ORIGINS", OLDER_ORIGINS):
            with self.assertRaises(store.Invalid) as refused:
                store.check_event(event, config.tenants["acme"], config.writers[0])
            self.assertEqual(refused.exception.reason, "session_not_an_object")
            without = dict(event, session={k: v for k, v in event["session"].items() if k != "origin_ref"})
            with self.assertRaises(store.Invalid) as refused:
                store.check_event(without, config.tenants["acme"], config.writers[0])
            self.assertEqual(refused.exception.reason, "origin_not_known")

    def test_an_older_store_gets_it_as_before_and_the_same_key(self):
        events = self.events()
        counts, seen, said = self.send(events, older=True)
        self.assertEqual(counts, {"appended": 1}, "nothing refused for good")
        resent = seen[1]
        self.assertEqual((resent["session"]["origin"], "origin_ref" in resent["session"]), ("plane", False))
        self.assertEqual(resent["source"]["key"], events[0]["source"]["key"], "the refused record was not kept: same key")
        self.assertEqual(resent["payload"], events[0]["payload"])
        self.assertIn("the call its work came from", said.call_args[0][0])

    def test_the_pinned_store_takes_it_as_it_is(self):
        counts, seen, _said = self.send(self.events(), older=False)
        self.assertEqual((counts, len(seen)), ({"appended": 1}, 1))

    def test_only_its_own_refusals_are_resent(self):
        event = self.events()[0]
        self.assertIsNone(session_tick.older_session_copy(event, "anchor_not_valid"))
        plain = dict(event, session={k: v for k, v in event["session"].items() if k != "origin_ref"} | {"origin": "plane"})
        self.assertIsNone(session_tick.older_session_copy(plain, "session_not_an_object"), "nothing in it is newer")
        github = dict(event, session=dict(event["session"], anchor="github:77#501"))
        self.assertNotIn("origin", session_tick.older_session_copy(github, "origin_not_known")["session"], "the store's own default")


class TheRun(unittest.TestCase):
    def test_the_later_jobs_take_the_call_from_the_prepare_job(self):
        cfg = tp.cfg()
        issue = {"user": {"login": cfg.bot_login}}
        with mock.patch.dict(os.environ, {"CALL": f"{CALL} ACME-12"}):
            self.assertEqual(work.call_for(cfg, {"repo": "app", "issue": 1}, issue), (CALL, "ACME-12"))
            self.assertIsNone(work.call_for(cfg, {"repo": "app", "issue": 1}, {"user": {"login": "someone"}}), "only the bot's issue")
        for bad in ("", "meeting/2026-11-29/L0165", f"{CALL} ACME-12 extra", "ghost/1/a/1 ACME-1"):
            with mock.patch.dict(os.environ, {"CALL": bad}):
                self.assertIsNone(work.call_for(cfg, {"repo": "app", "issue": 1}, issue), bad)

    def test_the_prepare_job_reads_the_line_that_counts(self):
        gh = FakeGitHub()
        gh.add_repo("control")
        gh.state_issue("Plane", 95, [fx.comment(planetickets.comment("app", 501, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, call=CALL),
                                                user=ACTIONS_BOT, at=fx.ago(hours=2))])
        self.assertEqual(trackers.trusted_call(gh, tp.cfg(), "app", 501, NOW), f"{CALL} ACME-7")
        self.assertEqual(trackers.trusted_call(gh, tp.cfg(), "app", 502, NOW), "")
        self.assertEqual(trackers.trusted_vouch(gh, tp.cfg(), "app", 501, NOW), "", "not vouched: the call changes nothing there")


if __name__ == "__main__":
    unittest.main()
