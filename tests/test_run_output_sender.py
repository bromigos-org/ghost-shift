"""The shared sender (`session_tick.send`) and an older session store: a
record refused for a key newer than the store is sent again without it, at
most `again` times (production: the default, two resends after the first
send), never more. The store here is the real store's validator
(sessions/sessions.py `check_event`) with the keys and origins it did not have
yet taken out: that is what a store from before them is (the older session
shape as tests/test_thread.py records it, checked against that store's own
check_event at b2ec23c). No network."""

from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
import test_plane as tp  # noqa: E402
from agentlib import schedcatalog, schedules, sessions  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_run_output_sender", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_run_output_sender"] = store
_spec.loader.exec_module(store)

CONFIG = json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}})
CALL = "meeting/2026-11-29/L0165"
# A store from before a call's origin (tests/test_thread.py): it refuses `origin_ref` as
# `session_not_an_object` and the origin `call` as `origin_not_known`.
OLDER_SESSION_KEYS = {"anchor", "id", "kind", "title", "origin", "goal_quote", "acceptance_ref", "display", "url", "capabilities", "share_titles"}
OLDER_ORIGINS = ("owner", "lead", "plane", "schedule", "machine", "interactive", "vector", "tracker", "calendar", "accounts", "release", "connections")

JOB = """---
name: OmO lessons
when: mon,thu 07:05
tools: [tracker-read]
may_file: 2
control_digests: [own]
page: true
model: local
---
Write where each of ACME-740 and ACME-741 stands, long enough for the loader to take it as a brief.
"""
ENTRY = {"id": "omo", "next_at": "2026-12-03T15:05:00Z", "last_run_at": "2026-12-02T15:05:00Z", "last_outcome": "success",
         "last_words": "filed a digest and a ticket", "last_wrote": "local", "digest_url": "https://github.com/acme/control/issues/40",
         "tickets": [{"repo": "app", "issue": 7, "url": "https://github.com/acme/app/issues/7"}]}


def production_resends() -> int:
    """How many times production's sender sends a refused record again: the
    default every caller of `send` uses."""
    return inspect.signature(session_tick.send).parameters["again"].default


def run_record() -> dict:
    """A schedule run's record with its output: what it filed and its plan."""
    job = schedules.parse("omo", JOB)
    cfg = dataclasses.replace(fg.cfg(), schedule_local_model="hive", schedule_model="local")
    (event,) = schedcatalog.catalog_events("acme", "Acme", [job], {"schedules": [ENTRY]}, None, "America/Los_Angeles", 3, fg.NOW, "local",
                                           cfg=cfg, titles={("app", 7): "Keep the parser's last line"},
                                           page_titles={"omo": "What we take from Oh My OpenAgent"})
    return event


def call_attempt() -> dict:
    """A run's start for work a founders' call began, written by GPT: its
    session names the call and its payload the family, both newer than an
    older store."""
    ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 77}, plane={("app", 501): tp.uid(7)})
    ctx.calls = {("app", 501): CALL}
    payload = {**ctx.common("app", 501, run=2468013579), "number": 1, "mode": "new", "kind": "start", "workflow": "work", "family": "gpt"}
    return sessions._event("attempt.started", ctx.session("app", 501, origin="plane"), fg.NOW, ("planner", "tick"), "gh-ledger", "95/2468013579",
                           payload, attempt={"native": "ghrun:2468013579", "mode": "new"})


def older_payloads(kind: str, *keys: str) -> dict:
    """The real store's record for `kind` without `keys` (`last_run.<key>` for a run's)."""
    record = dict(store.PAYLOADS[kind])
    for key in keys:
        where, _, inner = key.partition(".")
        if inner:
            shape, fields = record[where]
            record[where] = (shape, {k: v for k, v in fields.items() if k != inner})
        else:
            record.pop(where, None)
    return record


def send(events: list, payloads: dict, older_session: bool, **kw) -> tuple[dict, list]:
    """`session_tick.send` against the real validator under an older schema; the
    counts and every record posted, in order."""
    config = store.parse_config(CONFIG)
    tenant, writer = config.tenants["acme"], config.writers[0]
    posted = []

    def answer(request, max_bytes, timeout):
        receipts = []
        for event in json.loads(request.data)["events"]:
            posted.append(event)
            try:
                store.check_event(event, tenant, writer)
                receipts.append({"status": "appended"})
            except store.Invalid as invalid:
                receipts.append({"status": "refused", "reason": invalid.reason})
        return 200, {"receipts": receipts}

    keys = OLDER_SESSION_KEYS if older_session else OLDER_SESSION_KEYS | {"origin_ref"}
    origins = OLDER_ORIGINS if older_session else OLDER_ORIGINS + ("call",)
    with mock.patch.dict(store.PAYLOADS, payloads), mock.patch.object(store, "_SESSION_KEYS", keys), \
            mock.patch.object(store, "ORIGINS", origins), \
            mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
            mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer), mock.patch("builtins.print"):
        counts = session_tick.send("http://broker:8080", events, **kw)
    return counts, posted


class RetryLimit(unittest.TestCase):
    def test_production_sends_a_refused_record_again_at_most_twice(self):
        self.assertEqual(production_resends(), 2)

    def test_the_current_store_takes_both_records_at_the_first_post(self):
        for event in (run_record(), call_attempt()):
            counts, posted = send([event], {}, older_session=False)
            self.assertEqual((counts, len(posted)), ({"appended": 1}, 1), event["type"])

    def test_an_older_store_takes_a_runs_record_at_the_one_resend(self):
        event = run_record()
        self.assertTrue({"filed", "plan"} <= set(event["payload"]["last_run"]))
        older = {kind: older_payloads(kind, "page", "page_title", "last_run.filed", "last_run.plan")
                 for kind in ("schedule.registered", "schedule.changed")}
        counts, posted = send([event], older, older_session=False)
        self.assertEqual(counts, {"appended": 1})
        self.assertEqual(len(posted), 2, "the first send and one resend")
        self.assertNotIn("filed", posted[1]["payload"]["last_run"])
        self.assertNotIn("plan", posted[1]["payload"]["last_run"])
        self.assertNotEqual(posted[1]["source"]["key"], event["source"]["key"], "keyed by what is left")

    def test_a_record_needing_both_resends_is_taken_at_the_third_post(self):
        # A store from before both the call's origin and `family`: the first
        # refusal is the session's, the second the payload's.
        event = call_attempt()
        older = {"attempt.started": older_payloads("attempt.started", "family", "writer")}
        counts, posted = send([event], older, older_session=True)
        self.assertEqual(counts, {"appended": 1})
        self.assertEqual(len(posted), 1 + production_resends())
        self.assertEqual(("origin_ref" in posted[1]["session"], "family" in posted[1]["payload"]), (False, True))
        self.assertEqual(("origin_ref" in posted[2]["session"], "family" in posted[2]["payload"]), (False, False))

    def test_one_resend_fewer_and_the_record_is_refused_not_sent_again(self):
        event = call_attempt()
        older = {"attempt.started": older_payloads("attempt.started", "family", "writer")}
        counts, posted = send([event], older, older_session=True, again=production_resends() - 1)
        self.assertEqual(len(posted), production_resends(), "the first send and one resend, no more")
        self.assertEqual(counts, {"refused": 1, "reasons": {"payload_key_not_allowed:family": 1}})


if __name__ == "__main__":
    unittest.main()
