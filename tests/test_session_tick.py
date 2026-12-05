"""The tick's session step (scripts/session_tick.py, agentlib/sessions.py):
fake ledgers and a fake feed turned into events, every one of which the
store itself accepts (sessions/sessions.py `check_event`, imported here: it
needs nothing beyond the standard library until it touches a database), on
the right session, with stable keys; trust rules; the live window and the
backfill; batching and the broker's answers. No network."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
from agentlib import leadtickets, markers, schedcatalog, schedules, sessionids, sessions, trackers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

_spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store"] = store
_spec.loader.exec_module(store)

REQUEST = "1" * 32
INTAKE = "2" * 32
ITEM = "0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"
PROJECT = "1d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"
APP_ID, SITE_ID = 4201, 4202
TENANT = "acme"


def ledger_comment(body, cid, number, at=None, user=ACTIONS_BOT):
    out = fg.comment(body, user=user, at=at or fg.ago(hours=2), id=cid)
    out["issue_url"] = f"https://api.github.com/repos/acme/control/issues/{number}"
    out["html_url"] = f"https://github.com/acme/control/issues/{number}#issuecomment-{cid}"
    return out


def relay_writer():
    config = store.parse_config(json.dumps({"tenants": {TENANT: {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": [TENANT]}}}))
    return config.tenants[TENANT], config.writers[0]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.gh = fg.FakeGitHub()
        self.gh.add_repo("control")
        self.work = fg.work_run("app", 12)
        lead_line = leadtickets.marker("app", 12, REQUEST, "start", "start_alone.fix", INTAKE, fg.TICK_RUN) + "\n```json\n{}\n```"
        plane_line = trackers.PLANE.comment("site", 3, ITEM, PROJECT, "ACME-7", fg.TICK_RUN)
        self.gh.state_issue("Lead", 21, [ledger_comment(lead_line, 9001, 21), ledger_comment(lead_line.replace(REQUEST, "3" * 32), 9002, 21, user=fg.OWNER)])
        self.gh.state_issue("Plane", 22, [ledger_comment(plane_line, 9101, 22)])
        old = fg.ago(days=20)
        self.old_tick = fg.register(1002, "tick.yml", "tick", event="schedule", created=fg.ago(days=21), updated=fg.ago(days=19))
        self.gh.state_issue("Runs", 23, [
            ledger_comment(fg.started("app", 12)["body"], 9201, 23),
            ledger_comment(fg.started("app", 7)["body"], 9202, 23),
            ledger_comment(fg.started("app", 7)["body"], 9203, 23, user=fg.OWNER),          # not the bot: no line
            ledger_comment(fg.started("app", 7, run=777)["body"], 9204, 23),                # a run that is not ours: no line
            ledger_comment(fg.started("gone", 1)["body"], 9205, 23),                        # a repository whose number is not known
            ledger_comment(fg.started("site", 3, run=self.old_tick)["body"], 9206, 23, at=old),   # outside the live window
            ledger_comment(markers.review_start_marker("app", 13, fg.SHA, fg.TICK_RUN) + "\nnote", 9207, 23),        # its issue from a verdict
            ledger_comment(markers.review_start_marker("app", 99, "e" * 40, fg.TICK_RUN) + "\nnote", 9208, 23),     # unknown: left for later
        ])
        verdict = fg.ledger("app", 12, fg.SHA, "approve", "low", run=self.work, engine="gate")
        verdict["body"] = verdict["body"].replace(" -->", " reviewed=3 omitted=0 changed=3 complete=yes -->", 1)
        decided = fg.decisions("app", 12, 13, [{"what": "kept the API", "why": "callers", "undo": "revert"}], run=self.work)
        contract = fg.contract("app", 12, "a" * 32, "Done when the parser takes empty input.", run=self.work)
        stored = [{"name": "demo.mp4", "key": f"acme/{self.work}-1/demo.mp4", "kind": "video", "bytes": 5000, "sha256": "a" * 64},
                  {"name": "demo.srt", "key": f"acme/{self.work}-1/demo.srt", "kind": "captions", "bytes": 300, "sha256": "b" * 64},
                  {"name": "x.mp4", "key": "acme/1-1/x.mp4", "kind": "video", "bytes": 1, "sha256": "c" * 64}]   # another run's prefix: dropped
        media = markers.media_comment("app", 12, self.work, 1, "agent-media", stored)
        forged = markers.media_comment("app", 12, self.work, 1, "agent-media", stored[:1])
        self.gh.state_issue("Reviews", 24, [ledger_comment(verdict["body"], 9301, 24), ledger_comment(decided["body"], 9302, 24),
                                            ledger_comment(contract["body"], 9303, 24), ledger_comment(media, 9304, 24),
                                            ledger_comment(forged, 9305, 24, user=fg.OWNER)])
        self.plan = {
            "repos": {"included": [{"repo": "app", "id": APP_ID, "runner": "x"}, {"repo": "site", "id": SITE_ID, "runner": "x"}]},
            "accounts": {"until": {"2": "2026-11-27T23:00:00Z"}},
            "status": {"items": [
                {"repo": "app", "number": 12, "pull": False, "bot": True, "title": "Fix the parser on empty input"},
                {"repo": "app", "number": 13, "pull": True, "bot": True, "issue": 12, "title": "Fix the parser", "created_at": fg.ago(hours=1)},
            ], "merged": []},
        }
        self.feed = {"schema": 1, "generated_at": markers.iso(fg.NOW), "working": [
            {"repo": "app", "issue": 12, "pr": 13, "lane": "working", "phrase": "Reviewing", "url": "https://github.com/acme/app/pull/13", "origin": "lead"}],
            "waiting": [{"repo": "app", "issue": 7, "pr": None, "lane": "waiting", "kind": "queued", "phrase": "Queued · no Claude account is free"}],
            "recent": [{"repo": "app", "issue": 12, "pr": 13, "lane": "done", "outcome": "merged", "phrase": "Merged", "at": markers.iso(fg.NOW)}],
            "needs_person": [], "proposed": []}

    def collect(self, backfill=False, feed=True):
        cfg = fg.cfg()
        with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_SERVER_URL": "https://github.com"}.get(name, default)):
            reader = session_tick.Reader(self.gh, cfg, fg.NOW, backfill)
            return session_tick.collect(reader, self.plan, self.feed if feed else None, TENANT)


class Mapping(Fixture):
    def test_every_event_is_one_the_store_takes(self):
        events, _ctx = self.collect(backfill=True)
        tenant, writer = relay_writer()
        self.assertGreater(len(events), 10)
        for event in events:
            if event["source"]["adapter"] == "catalog" and not STORE_HAS_CATALOG:
                continue   # a store from before the job catalog: Catalog below checks these once it has it
            store.check_event(event, tenant, writer)
        keys = [(e["source"]["adapter"], e["source"]["key"]) for e in events]
        self.assertEqual(len(keys), len(set(keys)), "one key, one event")

    def test_an_owner_request_is_one_session_from_intake_to_merge(self):
        events, _ctx = self.collect()
        tid = sessionids.tenant_id(TENANT)
        lead_session = sessionids.session_id(tid, f"lead:{REQUEST}")
        mine = [e for e in events if e["session"]["id"] == lead_session]
        types = {e["type"] for e in mine}
        self.assertLessEqual({"ticket.filed", "ref.added", "attempt.started", "review.verdict", "state.changed", "pr.merged", "pr.opened",
                              "decision.recorded", "contract.recorded"}, types)
        ref = next(e for e in mine if e["type"] == "ref.added")
        self.assertEqual((ref["payload"]["native_id"], ref["payload"]["display"]), (f"{APP_ID}#12", "acme/app#12"))
        verdict = next(e for e in mine if e["type"] == "review.verdict")
        self.assertEqual(verdict["payload"]["coverage"], {"reviewed": 3, "omitted": 0, "changed": 3, "complete": "yes", "checked": 3, "total": 3})
        self.assertEqual((verdict["payload"]["reviewer"], verdict["payload"]["round"]), ("gate", 1))
        points = verdict["payload"].get("points") or []
        self.assertTrue(all(set(p) == {"status", "severity", "plain", "where", "detail"} for p in points), points)
        self.assertEqual(len(points), len([l for l in (verdict["payload"]["reasons"] or "").splitlines() if l.strip()]), "one point per reason")
        self.assertEqual(mine[0]["session"]["title"], "Fix the parser on empty input")
        self.assertEqual(mine[0]["session"]["capabilities"]["screen"]["say"], "Screen isn't recorded for fleet runs.")

    def test_stored_files_become_artifacts_with_their_checksums(self):
        events, _ctx = self.collect()
        stored = [e for e in events if e["type"] == "artifact.recorded"]
        self.assertEqual([e["source"]["key"] for e in stored], ["24/9304/media/1", "24/9304/media/2"], "the bot's line only, this run's prefix only")
        first = stored[0]
        self.assertEqual((first["payload"]["key"], first["payload"]["sha256"], first["payload"]["bucket"], first["attempt"]["native"]),
                         (f"acme/{self.work}-1/demo.mp4", "a" * 64, "agent-media", f"ghrun:{self.work}"))
        self.assertEqual(first["session"]["anchor"], f"lead:{REQUEST}")

    def test_anchors_and_trust(self):
        events, ctx = self.collect(backfill=True)
        anchors = {e["session"]["anchor"] for e in events}
        tid = sessionids.tenant_id(TENANT)
        self.assertIn(f"github:{APP_ID}#7", anchors)
        self.assertIn(f"plane:{ITEM}", anchors, "a Plane item's issue is the item's session")
        self.assertNotIn(f"lead:{'3' * 32}", anchors, "a Lead line someone else wrote counts for nothing")
        starts = [e for e in events if e["type"] == "attempt.started" and e["session"]["anchor"] == f"github:{APP_ID}#7"]
        self.assertEqual(len(starts), 1, "not the bot's line, and a run that is not ours, count for nothing")
        self.assertEqual(starts[0]["attempt"]["native"], f"ghrun:{fg.TICK_RUN}")
        self.assertEqual(ctx.skipped, 1, "the repository whose number is not known")
        self.assertTrue(all(e["session"]["id"] == sessionids.session_id(tid, e["session"]["anchor"]) for e in events))

    def test_the_live_window_and_the_backfill(self):
        live, _ = self.collect()
        backfill, _ = self.collect(backfill=True)
        older = [e for e in backfill if e["type"] == "attempt.started" and e["session"]["anchor"] == f"plane:{ITEM}"]
        self.assertEqual(len(older), 1)
        self.assertNotIn(older[0]["source"]["key"], {e["source"]["key"] for e in live})
        # The same input, the same events: a tick sends nothing new twice.
        self.assertEqual(self.collect(backfill=True)[0], backfill)
        # What the live tick sends, the backfill sends with the same keys and contents.
        by_key = {e["source"]["key"]: e for e in backfill}
        for event in live:
            if event["source"]["adapter"] == "gh-ledger":
                self.assertEqual(json.dumps(event["payload"], sort_keys=True), json.dumps(by_key[event["source"]["key"]]["payload"], sort_keys=True))

    def test_a_review_start_finds_its_issue(self):
        self.plan["status"]["items"] = [i for i in self.plan["status"]["items"] if not i.get("pull")]   # not from the plan: from the verdict
        events, _ = self.collect()
        review = [e for e in events if e["source"]["key"] == "23/9207"]
        self.assertEqual(len(review), 1)
        self.assertEqual((review[0]["session"]["anchor"], review[0]["attempt"]["mode"], review[0]["payload"]["pr"]), (f"lead:{REQUEST}", "review", 13))
        self.assertNotIn("23/9208", {e["source"]["key"] for e in events})

    def test_who_moves_next(self):
        events, _ = self.collect()
        states = {e["session"]["anchor"]: e["payload"] for e in events if e["type"] == "state.changed"}
        self.assertEqual(states[f"lead:{REQUEST}"]["next_actor"], "reviewer")
        self.assertEqual((states[f"github:{APP_ID}#7"]["next_actor"], states[f"github:{APP_ID}#7"]["until"]), ("quota", "2026-11-27T23:00:00Z"))

    def test_the_plain_words_travel_with_the_choices_spelled_out(self):
        """docs/ticket-style.md, "Beyond tickets": the feed's `plain`,
        `waiting_on` and `ask` reach the store; the store keeps each choice
        with its label and what it does."""
        self.feed["waiting"][0].update(plain="Queued: it starts when an account's usage resets.", waiting_on="account_reset")
        self.feed["needs_person"] = [{"repo": "app", "issue": 12, "pr": 13, "lane": "needs_you", "kind": "stuck", "phrase": "Stuck",
                                      "plain": "Reviewed and sent back 2 times, so it stopped for a decision.",
                                      "ask": {"question": "What should happen with this ticket?", "choices": ["retry_narrow", "drop", "launch"]}}]
        events, _ = self.collect()
        states = {e["session"]["anchor"]: e["payload"] for e in events if e["type"] == "state.changed"}
        waiting = states[f"github:{APP_ID}#7"]
        self.assertEqual((waiting["plain"], waiting["waiting_on"], waiting.get("ask")), ("Queued: it starts when an account's usage resets.", "account_reset", None))
        stuck = states[f"lead:{REQUEST}"]
        self.assertEqual(stuck["plain"], "Reviewed and sent back 2 times, so it stopped for a decision.")
        self.assertEqual([c["kind"] for c in stuck["ask"]["choices"]], ["retry_narrow", "drop"], "a kind no surface knows is left out")
        self.assertEqual(stuck["ask"]["choices"][1]["label"], "Drop it")

    def test_the_feed_state_key_is_the_store_s(self):
        events, _ = self.collect()
        state = next(e for e in events if e["type"] == "state.changed")
        self.assertRegex(state["source"]["key"], rf"^state/{state['session']['id']}/[0-9a-f]{{64}}$")


class LinearRefs(unittest.TestCase):
    def test_a_linear_tickets_session_is_found_by_its_reference(self):
        ctx = sessions.Context(TENANT, "acme", "control", "https://github.com", {"app": APP_ID})
        entry = {"repo": "app", "issue": 7, "item": ITEM, "project": PROJECT, "ref": "ENG-1911", "run": fg.TICK_RUN, "at": fg.NOW}
        events = sessions.tracker_events(ctx, "linear", [(entry, ledger_comment("x", 9101, 30))], lambda ref: f"https://linear.app/acme/issue/{ref}")
        refs = {e["payload"]["provider"]: e["payload"] for e in events if e["type"] == "ref.added"}
        self.assertEqual(set(refs), {"github", "linear"})
        self.assertEqual((refs["linear"]["native_kind"], refs["linear"]["native_id"], refs["linear"]["url"]),
                         ("ref", "ENG-1911", "https://linear.app/acme/issue/ENG-1911"))
        tenant, writer = relay_writer()
        for event in events:
            store.check_event(event, tenant, writer)
        self.assertEqual(events[0]["session"]["anchor"], f"github:{APP_ID}#7", "a Linear ticket's work keeps its GitHub anchor")


class Ghosts(Fixture):
    """Who wears each session (docs/ghosts.md), from the Runs ledger."""

    def registry(self):
        from agentlib import ghosts
        return ghosts.load(ROOT)

    def ghost_line(self, repo, issue, ghost, cid, hours, mode="new", kind="start"):
        body = markers.run_marker(kind, repo, issue, fg.EPOCH, mode, 1, run=fg.TICK_RUN if kind == "start" else self.work, ghost=ghost) + "\nnote"
        return ledger_comment(body, cid, 23, at=fg.ago(hours=hours))

    def assigned(self, events, anchor=None, seat=None):
        return [e for e in events if e["type"] == "ghost.assigned" and (anchor is None or e["session"]["anchor"] == anchor)
                and e["payload"].get("seat") == seat]

    def test_the_first_start_line_is_the_sessions_ghost_and_the_store_takes_it(self):
        runs = self.gh.comment_map[(fg.CONTROL, 23)]
        runs[:] = [self.ghost_line("app", 7, {"id": "koschei", "assigned_by": "rotation"}, 9401, 5),
                   self.ghost_line("app", 7, {"id": "redline", "assigned_by": "registry"}, 9402, 1, mode="fix")] + runs
        events, _ = self.collect(backfill=True)
        (event,) = self.assigned(events, f"github:{APP_ID}#7")
        registry = self.registry()
        self.assertEqual((event["source"]["key"], event["payload"]["id"], event["payload"]["assigned_by"]), ("23/9401/ghost", "koschei", "rotation"))
        self.assertEqual((event["payload"]["roster"], event["payload"]["identity_version"]), ("public", registry.identity_version))
        self.assertEqual(event["attempt"], {"native": f"ghrun:{fg.TICK_RUN}"})
        tenant, writer = relay_writer()
        for each in self.assigned(events) + self.assigned(events, seat="gate"):
            store.check_event(each, tenant, writer)
        self.assertEqual(self.collect(backfill=True)[0], events, "the same ledger, the same events")

    def test_a_ladder_hand_off_puts_the_new_ghost_on_and_says_whom_from(self):
        runs = self.gh.comment_map[(fg.CONTROL, 23)]
        runs[:] = [self.ghost_line("app", 7, {"id": "koschei", "assigned_by": "rotation"}, 9401, 5),
                   self.ghost_line("app", 7, {"id": "redline", "assigned_by": "handoff"}, 9402, 2, mode="fix"),
                   self.ghost_line("app", 7, {"id": "redline", "assigned_by": "handoff"}, 9403, 1, mode="fix")] + runs
        events, _ = self.collect(backfill=True)
        first, handed = self.assigned(events, f"github:{APP_ID}#7")
        self.assertEqual((first["payload"]["id"], handed["payload"]["id"], handed["payload"]["assigned_by"], handed["payload"]["from"]),
                         ("koschei", "redline", "handoff", "koschei"))
        self.assertEqual(handed["source"]["key"], "23/9402/ghost", "once: a later start of the same ghost is no new hand-off")
        tenant, writer = relay_writer()
        store.check_event(handed, tenant, writer)

    def test_a_line_older_than_the_field_gets_the_hash_only_ghost(self):
        events, _ = self.collect(backfill=True)
        registry = self.registry()
        lead = self.assigned(events, f"lead:{REQUEST}")
        self.assertEqual(len(lead), 1)
        self.assertEqual(lead[0]["payload"]["id"], registry.fleet_task(TENANT, f"lead:{REQUEST}")["id"])
        self.assertEqual(lead[0]["payload"]["assigned_by"], registry.fleet_task(TENANT, f"lead:{REQUEST}")["assigned_by"])
        plane = self.assigned(events, f"plane:{ITEM}")
        self.assertEqual(plane[0]["payload"]["id"], registry.fleet_task(TENANT, f"plane:{ITEM}")["id"])
        live, _ = self.collect()
        self.assertEqual(self.assigned(live, f"plane:{ITEM}"), [], "outside the live window: the backfill's to send")
        self.assertEqual({e["source"]["key"] for e in self.assigned(live)} - {e["source"]["key"] for e in self.assigned(events)}, set())

    def test_review_seats_and_the_verdicts_ghost(self):
        runs = self.gh.comment_map[(fg.CONTROL, 23)]
        gate, second = {"id": "tsarina", "assigned_by": "registry"}, {"id": "revolver_lynx", "assigned_by": "registry"}
        runs.append(ledger_comment(markers.review_start_marker("app", 13, fg.SHA, fg.TICK_RUN, gate=gate, second=second) + "\nnote", 9409, 23))
        events, _ = self.collect()
        (seat,) = [e for e in self.assigned(events, seat="gate") if e["source"]["key"] == "23/9409/gate"]
        self.assertEqual((seat["payload"]["id"], seat["attempt"]["mode"], seat["session"]["anchor"]), ("tsarina", "review", f"lead:{REQUEST}"))
        self.assertEqual([e for e in self.assigned(events, seat="second") if e["source"]["key"] == "23/9409/second"], [],
                         "no second reviewer gave a verdict on that commit")
        verdict = next(e for e in events if e["type"] == "review.verdict")
        self.assertEqual(verdict["payload"]["ghost"], "tsarina")
        second_verdict = fg.ledger("app", 12, fg.SHA, "approve", "low", run=self.work, engine="second")
        self.gh.comment_map[(fg.CONTROL, 24)].append(ledger_comment(second_verdict["body"], 9310, 24))
        events, _ = self.collect()
        (seat,) = [e for e in self.assigned(events, seat="second") if e["source"]["key"] == "23/9409/second"]
        self.assertEqual(seat["payload"]["id"], "revolver_lynx")
        verdicts = {e["payload"]["reviewer"]: e["payload"]["ghost"] for e in events if e["type"] == "review.verdict"}
        self.assertEqual(verdicts, {"gate": "tsarina", "second": "revolver_lynx"})

    def test_a_review_start_from_before_the_field_gets_the_resolvers_seats_never_the_author(self):
        events, _ = self.collect()
        registry = self.registry()
        (seat,) = [e for e in self.assigned(events, seat="gate") if e["source"]["key"] == "23/9207/gate"]
        author = self.assigned(self.collect(backfill=True)[0], f"lead:{REQUEST}")[0]["payload"]["id"]
        expected = registry.review(TENANT, f"lead:{REQUEST}", author)["gate"]
        self.assertEqual(seat["payload"]["id"], expected["id"])
        self.assertNotEqual(seat["payload"]["id"], author)

    def test_without_the_index_there_are_no_ghost_events_and_nothing_else_changes(self):
        from agentlib import config as config_mod
        with mock.patch.object(session_tick.ghosts, "load", side_effect=config_mod.ConfigError("no index")):
            events, _ = self.collect(backfill=True)
        self.assertEqual(self.assigned(events), [])
        self.assertGreater(len(events), 10)


class Sending(Fixture):
    def test_batches_each_with_a_new_token(self):
        events = [{"type": "x", "occurred_at": "2026-11-27T00:00:00Z", "source": {"adapter": "a", "key": str(n)}} for n in range(450)]
        tokens, bodies = iter(f"a.b.{n}" for n in range(10)), []

        def answer(request, max_bytes, timeout):
            body = json.loads(request.data)
            bodies.append((request.headers["Authorization"], len(body["events"])))
            return 200, {"receipts": [{"status": "duplicate"}] * len(body["events"])}

        with mock.patch.object(session_tick.brokerclient, "identity_token", side_effect=lambda audience: next(tokens)), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual([n for _a, n in bodies], [200, 200, 50])
        self.assertEqual(len({a for a, _n in bodies}), 3)
        self.assertEqual(counts, {"duplicate": 450})

    def test_the_ledger_lines_the_store_holds_are_not_sent_again(self):
        # docs/sessions.md, "Held lines": a line whose mapping grew since it
        # was first sent was refused (same key, other content) every tick.
        line = lambda key, **more: {"type": "review.verdict", "occurred_at": "2026-11-27T00:00:00Z", "source": {"adapter": "gh-ledger", "key": key},
                                    "session": {"anchor": "github:1#2"}, **more}
        events = [line("8/1"), line("8/2"), line("8/3", session={"anchor": "github:1#3", "origin_ref": "call:2026-11-30"}),
                  dict(line("8/4"), type="request.opened"), {"type": "state.changed", "occurred_at": "2026-11-27T00:00:00Z",
                                                             "source": {"adapter": "feed", "key": "8/1"}}]
        asked = []

        def answer(request, max_bytes, timeout):
            asked.append(json.loads(request.data))
            return 200, {"schema": 1, "held": ["8/1", "8/3", "8/4"]}

        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            kept, held, why = session_tick.not_held("http://broker:8080", events)
        self.assertEqual(asked, [{"adapter": "gh-ledger", "keys": ["8/1", "8/2"]}], "only plain ledger lines are asked about")
        self.assertEqual(([e["source"]["key"] for e in kept], held, why), (["8/2", "8/3", "8/4", "8/1"], 1, ""))
        # An older broker or store: everything goes, as before, and the line says why.
        for status, body, said in ((404, {"error": {"code": "not_found"}}, "older than this tick"), (400, {}, "older than this tick"),
                                   (503, {}, "did not answer")):
            with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                    mock.patch.object(session_tick.brokerclient, "answer", return_value=(status, body)), mock.patch.object(session_tick, "_sleep"):
                kept, held, why = session_tick.not_held("http://broker:8080", events)
            self.assertEqual((len(kept), held), (5, 0), status)
            self.assertIn(said, why)
        with mock.patch.object(session_tick.brokerclient, "identity_token", side_effect=session_tick.brokerclient.NoToken("no")), \
                mock.patch.object(session_tick, "_sleep"):
            self.assertEqual(session_tick.not_held("http://broker:8080", events)[1], 0, "no identity: everything is sent")

    def test_an_older_broker_or_a_refusal_is_a_warning_never_a_failure(self):
        for status in (404, 403, 503, 502):
            with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                    mock.patch.object(session_tick.brokerclient, "answer", return_value=(status, {})):
                with self.assertRaises(session_tick.NotSent):
                    session_tick.send("http://broker:8080", [{"type": "x", "occurred_at": "2026-11-27T00:00:00Z", "source": {"adapter": "a", "key": "1"}}])
        with mock.patch.object(session_tick, "run", side_effect=RuntimeError("boom")):
            self.assertEqual(session_tick.main(["a", "b"]), 0)
        self.assertEqual(session_tick.main([]), 0)

    def test_without_the_broker_nothing_happens(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump(self.plan, handle)
            with mock.patch.object(session_tick.config, "load", return_value=fg.cfg()), \
                    mock.patch.object(session_tick.runtime, "env", return_value=""):
                said = session_tick.run(False)
        self.assertIn("nothing goes to the session store", said)

    def test_the_tenant_is_the_broker_s_name(self):
        self.assertEqual(session_tick.broker_name("Bromigos"), "bromigos")
        self.assertEqual(session_tick.broker_name("Acme Co."), "acme-co")

    def test_batches_respect_the_byte_limit(self):
        big = [{"type": "x", "payload": "y" * 30000, "occurred_at": "t", "source": {"adapter": "a", "key": str(n)}} for n in range(40)]
        out = sessions.batches(big)
        self.assertGreater(len(out), 1)
        self.assertTrue(all(len(json.dumps(b)) <= sessions.MAX_BATCH_BYTES + 1000 for b in out))


STORE_HAS_CATALOG = hasattr(store, "CATALOG_TYPES")


class Catalog(Fixture):
    """The job catalog (agentlib/schedcatalog.py): every job in schedules/,
    every tick, metadata only. On fixture schedules (tests/fixtures/catalog),
    never this repository's own schedules/: a copy for another business has
    other jobs, and the tests must hold there unedited."""

    FIXTURES = os.path.join(ROOT, "tests", "fixtures", "catalog")

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(session_tick, "schedules_dir", return_value=self.FIXTURES)
        patcher.start()
        self.addCleanup(patcher.stop)

    def feed_with_schedules(self):
        self.feed["schedules"] = [
            {"id": "mission-control", "name": "Mission Control", "when": "weekdays 07:00", "next_at": "2026-11-30T15:00:00Z",
             "last_run_at": "2026-11-27T15:02:00Z", "last_outcome": "success", "last_run_url": "https://github.com/acme/control/actions/runs/5",
             "last_words": "filed a digest and 2 tickets", "tickets": [{"repo": "app", "issue": 1, "url": "https://github.com/acme/app/issues/1"},
                                                                       {"repo": "app", "issue": 2, "url": "https://github.com/acme/app/issues/2"}],
             "digest_url": "https://github.com/acme/control/issues/80"},
            {"id": "ci-doctor", "name": "CI doctor", "when": "daily 06:30", "last_run_at": "2026-11-28T14:31:00Z", "last_outcome": "in_progress"},
        ]

    def catalog(self, events):
        return [e for e in events if e["source"]["adapter"] == "catalog"]

    def test_every_job_every_tick_and_never_the_prompt(self):
        self.feed_with_schedules()
        events = self.catalog(self.collect()[0])
        repo_jobs = sorted(f[:-3] for f in os.listdir(self.FIXTURES) if f.endswith(".md"))
        self.assertEqual(repo_jobs, ["ci-doctor", "mission-control"])
        changed = [e for e in events if e["type"] == "schedule.changed"]
        self.assertEqual(sorted(e["payload"]["id"] for e in changed), repo_jobs)
        for event in changed:
            anchor = f"schedule:{event['payload']['id']}"
            self.assertEqual(event["session"], {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(TENANT), anchor), "kind": "schedule",
                                                "title": event["payload"]["title"], "origin": "schedule"})
            self.assertRegex(event["source"]["key"], rf"^schedule/{event['payload']['id']}/[0-9a-f]{{64}}$")
            self.assertNotIn("prompt", event["payload"])
            with open(os.path.join(self.FIXTURES, event["payload"]["id"] + ".md"), encoding="utf-8") as handle:
                body = handle.read().split("---", 2)[2].strip()
            self.assertNotIn(body[:60], json.dumps(event))
            self.assertEqual(event["payload"]["model_tier"], "subscription")
        mission = next(e for e in changed if e["payload"]["id"] == "mission-control")["payload"]
        self.assertEqual((mission["when"], mission["next_run"], mission["last_run"]["result"], mission["last_run"]["tickets"]),
                         ("weekdays 07:00", "2026-11-30T15:00:00Z", "filed", 2))
        self.assertEqual(next(e for e in changed if e["payload"]["id"] == "ci-doctor")["payload"]["last_run"]["result"], "running")
        # The same input, the same keys: the store answers what it holds `unchanged`.
        self.assertEqual([e["source"]["key"] for e in events], [e["source"]["key"] for e in self.catalog(self.collect()[0])])

    def test_a_job_whose_file_is_gone_is_removed(self):
        line = "<!-- agent-schedule-start kind=start id=retired-job account=1 run=%d -->" % fg.TICK_RUN
        self.gh.state_issue("Runs", 23, [ledger_comment(line, 9299, 23), ledger_comment(line.replace("retired-job", "forged-job"), 9298, 23, user=fg.OWNER)])
        removed = [e for e in self.catalog(self.collect()[0]) if e["type"] == "schedule.removed"]
        self.assertEqual([(e["payload"], e["source"]["key"]) for e in removed], [({"id": "retired-job"}, "schedule/retired-job/removed")])

    def test_the_jobs_model_tier_follows_schedule_model(self):
        tenant, business = "acme", "acme"
        jobs = [schedules.load_one(self.FIXTURES, "mission-control")]
        for model, tier in (("", "subscription"), ("hive", "local"), ("gpt-6.2-sol", "frontier")):
            (event,) = schedcatalog.catalog_events(tenant, business, jobs, None, None, "UTC", 3, fg.NOW, model)
            self.assertEqual((event["payload"]["model_tier"], event["payload"].get("model")), (tier, model or None), model)

    def test_with_business_yml_each_job_reads_its_own_path(self):
        """docs/schedules.md, "Which model": a local job is the lab's model,
        a frontier one Claude on the accounts (the subscription tier)."""
        import dataclasses

        tenant, business = "acme", "acme"
        jobs = [schedules.load_one(self.FIXTURES, "mission-control")]
        base = dataclasses.replace(fg.cfg(), schedule_local_model="hive")
        for schedule_model, own, expected in (("local", "", ("hive", "local")), ("", "", (None, "subscription")), ("opus", "", ("opus", "subscription")),
                                              ("local", "frontier", (None, "subscription")), ("", "local", ("hive", "local"))):
            job = dataclasses.replace(jobs[0], model=own)
            cfg = dataclasses.replace(base, schedule_model=schedule_model)
            (event,) = schedcatalog.catalog_events(tenant, business, [job], None, None, "UTC", 3, fg.NOW, schedule_model, cfg=cfg)
            self.assertEqual((event["payload"].get("model"), event["payload"]["model_tier"]), expected, (schedule_model, own))

    def test_tiers(self):
        self.assertEqual([schedcatalog.tier_of(m) for m in (None, "", "hive", "litellm/hive", "gpt-6.2-sol")],
                         ["subscription", "subscription", "local", "local", "frontier"])

    def owners_page_job(self):
        import dataclasses
        return dataclasses.replace(schedules.load_one(self.FIXTURES, "mission-control"), id="money-check", name="Money check",
                                   audience="owners", page=True)

    def page_anchors(self):
        said = []
        reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "1475084272"}):
            out = session_tick.page_anchors(reader, [self.owners_page_job()], say=said.append)
        return out, said, reader.warnings

    def test_an_owners_page_job_names_its_own_issue_like_examplecos_224(self):
        """EXAMPLECO's #224 (2026-12-03): open, titled exactly "Money check", its one label agent-state, opened by
        github-actions[bot]. Its anchor is found, said in one line, and goes on the catalog record."""
        self.gh.state_issue("Money check", 224, month=None)
        out, said, warnings = self.page_anchors()
        self.assertEqual(out, {"money-check": "github:1475084272#224"})
        self.assertEqual(said, ["page_session: money-check github:1475084272#224"])
        self.assertFalse([w for w in warnings if "money-check" in w], warnings)
        # Dated digest issues of the same job ("Money check: 2026-12-02") are not its own issue.
        self.gh.state_issue("Money check: 2026-12-02", 233, month=None)
        self.assertEqual(self.page_anchors()[0], {"money-check": "github:1475084272#224"})
        (event,) = schedcatalog.catalog_events("acme", "acme", [self.owners_page_job()], None, None, "UTC", 3, fg.NOW, "",
                                               page_anchors=out)
        self.assertEqual(event["payload"]["page_session"], "github:1475084272#224")

    def test_no_page_session_is_never_silent(self):
        # No issue with exactly its title.
        out, said, warnings = self.page_anchors()
        self.assertEqual((out, said), ({}, []))
        (line,) = [w for w in warnings if "money-check" in w]
        self.assertIn("no issue titled exactly 'Money check' carries the agent-state label", line)
        # One with its title that a person opened is not the workflow's.
        self.gh.state_issue("Money check", 225, month=None, user=fg.OWNER)
        (line,) = [w for w in self.page_anchors()[2] if "money-check" in w]
        self.assertIn(f"was not opened by the workflow ({ACTIONS_BOT}) but by {fg.OWNER}", line)

    def test_a_failed_read_says_so_per_job(self):
        self.gh.state_issue("Money check", 224, month=None)
        with mock.patch.object(session_tick.runtime, "titled_issue", side_effect=session_tick.GitHubError(502, "GET", "repos", "x")):
            out, said, warnings = self.page_anchors()
        self.assertEqual(out, {})
        (line,) = [w for w in warnings if "money-check" in w]
        self.assertIn("its issue could not be read (502)", line)

    @unittest.skipUnless(STORE_HAS_CATALOG, "the store in this checkout has no job catalog yet")
    def test_the_store_takes_every_catalog_event(self):
        self.feed_with_schedules()
        tenant, writer = relay_writer()
        events = self.catalog(self.collect()[0])
        self.assertTrue(events)
        for event in events:
            store.check_event(event, tenant, writer)


class Window(unittest.TestCase):
    def test_since(self):
        early, late = {"at": fg.NOW - timedelta(days=5)}, {"at": fg.NOW}
        self.assertEqual(sessions.since([(early, {}), (late, {})], fg.NOW - timedelta(days=1)), [(late, {})])
        self.assertEqual(len(sessions.since([(early, {}), (late, {})], None)), 2)


if __name__ == "__main__":
    unittest.main()


class Carried(unittest.TestCase):
    """docs/sessions.md, "Gone from the feed": which sessions each tick's feed
    carried, so the store can tell a card whose ticket left the feed (1 Dec
    2026: four cards stayed as "From Plane, not started")."""

    def feed(self, *issues, omitted=0):
        return {"generated_at": "2026-12-01T09:33:12Z", "omitted": {"proposed": omitted},
                "needs_person": [{"repo": "app", "issue": issues[0], "lane": "needs_you"}] if issues else [],
                "waiting": [{"repo": "app", "issue": n, "lane": "waiting"} for n in issues[1:]]}

    def test_one_event_names_every_session_the_feed_carried(self):
        ctx = sessions.Context(TENANT, "acme", "control", "https://github.com", {"app": APP_ID})
        (event,) = sessions.carried_event(ctx, self.feed(7, 8, 9))
        self.assertEqual((event["type"], event["session"]["anchor"], event["payload"]["complete"]), ("keeper.carried", "keeper:cards", True))
        self.assertEqual(len(event["payload"]["sessions"]), 3)
        self.assertRegex(event["source"]["key"], r"^keeper/carried/20261201T093312Z/[0-9a-f]{64}$")
        tenant, writer = relay_writer()
        store.check_event(event, tenant, writer)

    def test_a_feed_that_left_proposals_out_is_not_complete(self):
        ctx = sessions.Context(TENANT, "acme", "control", "https://github.com", {"app": APP_ID})
        (event,) = sessions.carried_event(ctx, self.feed(7, omitted=3))
        self.assertFalse(event["payload"]["complete"])
        self.assertEqual(sessions.carried_event(ctx, {"generated_at": "not a time"}), [])
