"""The store as the ledgers' record (docs/sessions.md, "The store as the
ledgers' record").

What these tests hold:

  * A store-first writer (a work, review or schedule run's writer jobs, the
    desk's) writes direct lines only, of a machine ledger only, no
    comparison; each line within LEDGER_CLOCK_SECONDS of the store's time and
    of its month, kept at the store's time, naming its writer's own run
    (`run=`, or `posted=`) and no other's (`Writers`).
  * No writer writes a revocation, the tick included (`Writers`).
  * A ledger's intervals: only the tick opens one, only a machine ledger
    leaves `github`, the same source again keeps nothing, and a read gives
    them as a reader takes them (`Sources`, `SourceStore`).
  * Whose run number a writer has, GitHub's or the forge's, is kept and read
    back (migration 114; `Place`, `SourceStore`).

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ledger_writers.py -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
WORK = {"workflow": "work.yml", "run": 5101}
KEY = "st-" + "a" * 32


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def direct(body="<!-- agent-run kind=finish repo=app issue=7 run=5101 -->\napp#7: done", key=KEY, at=None, month="2026-12"):
    return {"key": key, "month": month, "body": body, "author": "github-actions[bot]", "at": at or stamp(NOW)}


def batch(lines, writer=WORK, ledger="runs", **more):
    """A store-first writer's batch says the interval it wrote under (`source`, `since`; `dual` unless the test says)."""
    source, since = more.pop("source", "dual"), more.pop("since", None)
    body = {"schema": 1, "ledger": ledger, "writer": dict(writer), "lines": lines, **more}
    if writer["workflow"] in S.STORE_FIRST_WRITERS and "interval" not in more:
        body["interval"] = {"source": source, "from": since or "2026-12-01T00:00:00Z"}
    return body


def results(data):
    checked = S.check_ledger_lines(data, now=NOW)
    return None if checked is None else [line.get("error", "ok") for line in checked["lines"]]


class Writers(unittest.TestCase):
    def test_a_store_first_writers_line_is_kept_at_the_stores_time(self):
        checked = S.check_ledger_lines(batch([direct(at=stamp(NOW - timedelta(seconds=40)))]), now=NOW)
        self.assertEqual(checked["lines"][0]["at"], NOW, "the store's own time, never the writer's")

    def test_direct_lines_of_machine_ledgers_only_and_no_comparison(self):
        copy = {"key": "gh-101", "comment_id": 101, "mirror_issue": 40, "month": "2026-12", "body": direct()["body"], "author": "github-actions[bot]",
                "at": stamp(NOW)}
        self.assertEqual(results(batch([copy])), ["direct_only"])
        for ledger in ("canaries", "ledger_refused", "nothing"):
            self.assertEqual(results(batch([direct()], ledger=ledger)), ["edit_sensitive"], ledger)
        for ledger in ("runs", "accounts", "plan_cost", "waits", "github_spend", "reviews"):
            self.assertEqual(results(batch([direct()], ledger=ledger)), ["ok"], ledger)
        check = {"months": ["2026-12"], "mirror": 0, "held": 0, "missing": 0, "sent": 0, "failed": 0, "extra": 0, "differs": 0, "watermark": 0}
        self.assertIsNone(S.check_ledger_lines(batch([direct()], check=check), now=NOW))

    def test_the_writers_own_run_only(self):
        self.assertEqual(results(batch([direct("<!-- agent-run kind=finish run=5102 -->\nx")])), ["wrong_writer"])
        self.assertEqual(results(batch([direct("<!-- agent-run kind=finish repo=app -->\nx")])), ["no_writer_field"])
        self.assertEqual(results(batch([direct("<!-- agent-run kind=start repo=app issue=7 epoch=0 --> run=5101")])), ["no_writer_field"],
                         "after the marker is no field of it")
        self.assertEqual(results(batch([direct("<!-- agent-run kind=start a b run=5101 -->\nx")])), ["no_writer_field"], "a marker not of plain pairs")
        for tabbed in ("<!-- agent-run\tkind=finish run=5101 -->\nx", "<!-- agent-run kind=finish\trun=5101 -->\nx", "<!--\tagent-run run=5101 -->",
                       "account 1 usage\trun=5101"):
            self.assertEqual(results(batch([direct(tabbed)], ledger="accounts")), ["no_writer_field"], repr(tabbed))
        for sep in ("\x80 ", "\xa0", "\u2028", "\u3000", " \u200b"):
            self.assertEqual(results(batch([direct(f"<!-- agent-run kind=finish{sep}run=5101 -->")])), ["no_writer_field"], repr(sep))
        self.assertEqual(results(batch([direct("<!-- agent-run kind=finish run=5101 -->\nnotes may be any text: caf\u00e9 \u2028")])), ["ok"])
        # A line one run posts for another (`posted=`) is the tick's, of an edit-sensitive ledger: never a writer's here, and
        # never a way to make a reader take another run's line (agents' markers.run_entries reads `run=`).
        self.assertEqual(results(batch([direct("<!-- agent-run kind=start repo=app issue=7 epoch=0 run=5102 posted=5101 -->\nx")])), ["ambiguous_writer"])
        self.assertEqual(results(batch([direct("<!-- agent-review run=5101 posted=5101 -->\nx")])), ["ambiguous_writer"])
        self.assertEqual(results(batch([direct("<!-- agent-run kind=finish run=5101 run=5102 -->\nx")])), ["wrong_writer"], "one reader takes the last")
        self.assertEqual(results(batch([direct("<!-- agent-run kind=finish run=5101x -->\nx")])), ["wrong_writer"])
        # However a field is set off, as the store's extraction (`\b`) and the readers find it.
        usage = "account 1 usage window=five_hour run=5101"
        self.assertEqual(results(batch([direct("(run=5102) run=5101\n(posted=5102)")], ledger="accounts")), ["ambiguous_writer"])
        self.assertEqual(results(batch([direct("(run=5102) run=5101")], ledger="accounts")), ["wrong_writer"])
        self.assertEqual(results(batch([direct(usage + "\nnote:run=5102")], ledger="accounts")), ["wrong_writer"])
        self.assertEqual(results(batch([direct(usage + " (posted=5101)")], ledger="accounts")), ["ambiguous_writer"])
        usage = "account 1 usage window=five_hour utilization=0.1000 resets=2026-12-22T15:00:00Z run=5101"
        self.assertEqual(results(batch([direct(usage)], ledger="accounts")), ["ok"], "a plain line's run=")
        self.assertEqual(results(batch([direct(usage.replace("5101", "51010"))], ledger="accounts")), ["wrong_writer"])
        self.assertEqual(results(batch([direct("account 1 usage window=x\nrun=5101")], ledger="accounts")), ["no_writer_field"], "the first line only")
        self.assertEqual(results(batch([direct("account 1 usage window=x\rrun=5101")], ledger="accounts")), ["no_writer_field"], "any line break")
        # A GitHub spend line whose `jobs=` is long (more than the store's 200-character field parse) still names its writer.
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import ghspend
        spend = ghspend.line(5101, 1, "work", "", {f"job{i}": "5000:12:0+1000:10:0" for i in range(10)}, NOW)
        self.assertEqual(results(batch([direct(spend)], ledger="github_spend")), ["ok"])
        self.assertEqual(results(batch([direct(spend.replace("run=5101", "run=5102"))], ledger="github_spend")), ["wrong_writer"])
        self.assertEqual(results(batch([direct(usage + " run=5102")], ledger="accounts")), ["wrong_writer"])
        # The Accounts ledger's reader takes every usage line of a body: none may name another run.
        self.assertEqual(results(batch([direct("run=5101\n" + usage.replace("5101", "5102"))], ledger="accounts")), ["wrong_writer"])
        self.assertEqual(results(batch([direct(usage + "\n" + usage)], ledger="accounts")), ["ok"], "the writer's run twice is still its own")
        self.assertEqual(results(batch([direct(usage + "\nposted=5101")], ledger="accounts")), ["ambiguous_writer"])

    def test_a_store_first_writer_says_its_interval_and_no_other_writer_does(self):
        self.assertIsNone(S.check_ledger_lines({k: v for k, v in batch([direct()]).items() if k != "interval"}, now=NOW))
        self.assertIsNone(S.check_ledger_lines(batch([direct()], source="github"), now=NOW))
        self.assertIsNone(S.check_ledger_lines(batch([direct()], interval={"source": "store"}), now=NOW))
        self.assertIsNone(S.check_ledger_lines(batch([direct()], since="yesterday"), now=NOW))
        self.assertEqual(results(batch([direct()], source="store")), ["ok"])
        tick = {"workflow": "tick.yml", "run": 777}
        # The tick writes under an interval when it names one, and is then held as every store-first writer is; the copy never.
        under = {"interval": {"source": "store", "from": stamp(NOW)}}
        self.assertEqual(results(batch([direct("<!-- agent-run run=777 -->")], writer=tick, **under)), ["ok"])
        self.assertEqual(results(batch([direct("<!-- agent-run run=5101 -->")], writer=tick, **under)), ["wrong_writer"])
        self.assertEqual(results(batch([direct("<!-- agent-run run=777 -->")], writer=tick, ledger="lead", **under)), ["ok"])
        self.assertEqual(results(batch([direct("<!-- agent-run run=777 -->")], writer=tick, ledger="canaries", **under)), ["edit_sensitive"], "a ledger the store doesn't know")
        self.assertIsNone(S.check_ledger_lines(batch([direct("<!-- agent-run run=777 -->")], writer={"workflow": "sessions-tick.yml", "run": 777}, **under), now=NOW))

    def test_the_pass_that_brought_them_in_shape_and_from_a_store_first_writer_only(self):
        good = {"place": "github", "repo": "agents", "attempt": 1}
        self.assertEqual(S.check_ledger_lines(batch([direct()], **{"pass": good}), now=NOW)["pass"], good)
        self.assertIsNone(S.check_ledger_lines(batch([direct()]), now=NOW)["pass"])
        forge = {**WORK, "place": "forge", "repository": None}
        self.assertEqual(S.check_ledger_lines(batch([direct()], writer=forge, **{"pass": dict(good, place="forge")}), now=NOW)["pass"]["place"], "forge")
        self.assertIsNone(S.check_ledger_lines(batch([direct()], writer=forge, **{"pass": good}), now=NOW), "one run, one place")
        self.assertIsNone(S.check_ledger_lines(batch([direct()], **{"pass": dict(good, place="forge")}), now=NOW))
        for bad in ({}, None, dict(good, place="lab"), dict(good, attempt=0), dict(good, attempt=True), dict(good, repo="a/b"), dict(good, run=5), {"place": "github"}):
            self.assertIsNone(S.check_ledger_lines(batch([direct()], **{"pass": bad}), now=NOW), bad)
        self.assertIsNone(S.check_ledger_lines({"schema": 1, "ledger": "runs", "writer": {"workflow": "tick.yml", "run": 777}, "lines": [direct("<!-- agent-run run=777 -->")],
                                                "pass": good}, now=NOW))

    def test_a_spend_line_claims_no_other_attempt_and_no_other_workflow(self):
        line = "<!-- agent-github-spend run=5101 attempt={} workflow={} schedule=- jobs=finish/5000:12:0 at=2026-12-22T09:00:00Z -->\nx"
        given = {"place": "github", "repo": "agents", "attempt": 1}
        for attempt, workflow, passed, said in ((1, "work", given, "ok"), (2, "work", given, "wrong_attempt"), (1, "review", given, "wrong_writer"),
                                                ("1 attempt=2", "work", given, "wrong_attempt"), (2, "work", None, "ok"), (1, "review", None, "wrong_writer")):
            self.assertEqual(results(batch([direct(line.format(attempt, workflow))], ledger="github_spend", **({"pass": passed} if passed else {}))), [said], (attempt, workflow))
        self.assertEqual(results(batch([direct("<!-- agent-run kind=start run=5101 attempt=3 -->\nx")], **{"pass": given})), ["ok"], "in another ledger it is the ticket's attempt")

    def test_a_step_of_the_forge_writes_the_spend_line_of_its_workflow(self):
        """The last step of a run there is a file of its own (schedule-file.yml), and its line says `schedule`, as at GitHub."""
        sys.path[:0] = [os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts")]
        from agentlib import ghspend
        line = "<!-- agent-github-spend run=5101 attempt=1 workflow={} schedule=- jobs=file/5000:12:0 at=2026-12-22T09:00:00Z -->\nx"
        given = {"place": "forge", "repo": "agents", "attempt": 1}
        self.assertEqual(S.FORGE_STEP_OF, {"work-finish.yml": "work.yml", "review-report.yml": "review.yml", "schedule-file.yml": "schedule.yml", "schedule-report.yml": "schedule.yml"})
        for step, workflow in S.FORGE_STEP_OF.items():
            writer = {"workflow": step, "run": 5101, "place": "forge", "repository": None}
            own = workflow.removesuffix(".yml")
            self.assertIn(own, ghspend.WORKFLOWS, "a name the line's reader takes")
            for name in (*ghspend.WORKFLOWS, step.removesuffix(".yml")):
                with self.subTest(step=step, name=name):
                    self.assertEqual(results(batch([direct(line.format(name))], ledger="github_spend", writer=writer, **{"pass": given})), ["ok" if name == own else "wrong_writer"])

    def test_a_payload_may_say_run_where_its_reader_takes_the_marker_alone(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import (actrequests, adminrequests, choices, defects, experiments, ghostmessages, ghosttickets, ghosttrials, grants, groom, keeper, leadtickets, ledgerstore, linkedholds, markers,
                              plancost, planwatch, quicktrial, schedevents, schedroute, secaccept, sizecheck, stall, trackeritems, trackers, triage, unstick)
        self.assertLess(S.MARKER_ONLY_LEDGERS, ledgerstore.MOVABLE)
        tick = {"workflow": "tick.yml", "run": 777}
        said = "\nsee ?run=5 (posted=6) run=9x"
        marker = {"acts": "agent-act key=schedule/a/1/0", "admin_proposals": "agent-admin-proposal key=schedule/a/1/0", "schedule_events": "agent-schedule-event job=a",
                  "waits": "agent-waits", "plan_cost": "agent-plan-cost", "reviews": "agent-ghost-tickets repo=a issue=1 pr=0",
                  "lead": "agent-lead-ticket repo=a issue=1", "plane": "agent-plane-ticket repo=a issue=1", "linear": "agent-linear-ticket repo=a issue=1",
                  "tracker": "agent-tracker-item key=schedule/a/1/1", "choices": "agent-choice id=cho_a", "triage": "agent-triage key=a", "lanes": "agent-lane key=a",
                  "split": "agent-split key=a", "keeper": "agent-keep card=a#1", "unstick": "agent-unstick card=a#1", "grants": "agent-grant repo=a issue=1",
                  "ghost_tickets": "agent-ghost-ticket key=ghost/1/author/1", "messages": "agent-ghost-message key=msg/1/1", "experiments": "agent-experiment repo=a",
                  "quick_trial": "agent-quick-trial event=begin", "stalls": "agent-stall card=a#1", "security_accepted": "agent-security-accepted key=security/a",
                  "planted_defects": "agent-defect case=a#1", "findings": "agent-finding key=finding/a/1", "model_trials": "agent-model-trial-briefs job=a",
                  "trials": "agent-trial what=scored key=0123456789abcdef"}
        self.assertEqual(set(marker), S.MARKER_ONLY_LEDGERS)
        for ledger, head in marker.items():
            def one(text):
                return results(batch([direct(text)], writer=tick, ledger=ledger, interval={"source": "store", "from": stamp(NOW)}))
            self.assertEqual(one(f"<!-- {head} run=777 at=20261222T090000Z -->{said}"), ["ok"], ledger)
            self.assertEqual(one(f"<!-- {head} run=778 -->\nrun=777"), ["wrong_writer"], ledger)
            self.assertEqual(one(f"<!-- {head} -->\nrun=777"), ["no_writer_field"], ledger)
            self.assertEqual(one(f"run=777\n<!-- {head} run=5 -->"), ["no_writer_field"], ledger)
            self.assertEqual(one(f"<!-- {head} run=777 posted=5 -->"), ["ambiguous_writer"], ledger)
        for pattern in (actrequests._LINE, adminrequests._LINE, schedevents._LINE, schedevents._CANCEL, markers._WAITS_HEAD, plancost._LINE,
                        defects._LINE, experiments._LINE, ghostmessages._LINE, ghosttickets._LINE, ghosttrials._LINE, grants._LINE, groom._DRAFT, keeper._LINE, leadtickets._LINE, linkedholds.MARKER_RE,
                        planwatch._LINE, quicktrial._LINE, schedroute._FINDING_LINE, secaccept._LINE, sizecheck._LINE, stall._LINE, trackeritems._LINE, trackeritems._WAITING,
                        triage._LINE, triage._LANE_LINE, triage._MOVED_LINE, unstick._LINE, *(source._line_re() for source in trackers.SOURCES)):
            self.assertTrue(pattern.pattern.startswith(r"\A<!-- agent-"), pattern.pattern[:60])
        self.assertTrue(choices._LINE.pattern.startswith("^<!-- agent-choice ") and not choices._LINE.flags & re.MULTILINE)

    def test_its_time_and_month_are_the_stores(self):
        self.assertEqual(results(batch([direct(at=stamp(NOW - timedelta(seconds=S.LEDGER_CLOCK_SECONDS + 1)))])), ["bad_time"])
        self.assertEqual(results(batch([direct(at=stamp(NOW + timedelta(seconds=S.LEDGER_CLOCK_SECONDS + 1)))])), ["bad_time"])
        self.assertEqual(results(batch([direct(month="2026-11")])), ["bad_month"])

    def test_no_writer_writes_a_revocation(self):
        revoke = "<!-- agent-revoke key=" + "st-" + "b" * 32 + " run=5101 -->\nrevoked"
        self.assertEqual(results(batch([direct(revoke)])), ["revoke"])
        tick = {"workflow": "tick.yml", "run": 777}
        self.assertEqual(results(batch([direct(revoke.replace("5101", "777"))], writer=tick)), ["revoke"])

    def test_the_tick_and_the_copy_are_as_before(self):
        tick = {"workflow": "tick.yml", "run": 777}
        old = direct("<!-- agent-run kind=start run=12 -->\nx", at="2026-01-01T00:00:00Z", month="2026-01")
        self.assertEqual(results(batch([old], writer=tick, ledger="reviews")), ["ok"], "the tick's shadow: its comment's time, any ledger")

    def test_the_machine_ledgers_are_the_engines(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import ledgerstore
        self.assertEqual(S.MACHINE_LEDGERS, ledgerstore.MACHINE)


class Sources(unittest.TestCase):
    def ask(self, **change):
        return S.check_ledger_source({"schema": 1, "ledger": "runs", "source": "store", "writer": {"workflow": "tick.yml", "run": 9}, **change})

    def test_only_the_tick_moves_one_and_only_a_ledger_the_engine_writes_here(self):
        self.assertIsNotNone(self.ask())
        self.assertIsNone(self.ask(writer={"workflow": "work.yml", "run": 9}))
        self.assertIsNotNone(self.ask(ledger="grants"))
        self.assertIsNone(self.ask(ledger="canaries"))
        self.assertIsNotNone(self.ask(ledger="canaries", source="github"))
        self.assertIsNone(self.ask(source="lab"))
        self.assertIsNone(self.ask(extra=1))

    def test_intervals_as_a_reader_takes_them(self):
        a, b, c = NOW - timedelta(days=3), NOW - timedelta(days=2), NOW - timedelta(days=1)
        self.assertEqual(S.ledger_intervals([]), [])
        self.assertEqual(S.ledger_intervals([("github", a)]), [], "github alone is no interval")
        self.assertEqual(S.ledger_intervals([("dual", a), ("dual", b), ("store", c)]),
                         [{"source": "github", "from": None, "to": stamp(a)}, {"source": "dual", "from": stamp(a), "to": stamp(c)},
                          {"source": "store", "from": stamp(c), "to": None}])
        self.assertEqual(S.ledger_intervals([("store", a), ("github", b)])[-1], {"source": "github", "from": stamp(b), "to": None})


class Place(unittest.TestCase):
    def test_github_s_unless_the_broker_says_the_forge_s(self):
        for said, kept in (({}, "github"), ({"place": "github"}, "github"), ({"place": "forge", "repository": None}, "forge")):
            self.assertEqual(S.check_ledger_lines(batch([direct()], writer={**WORK, **said}), now=NOW)["writer"], {**WORK, "place": kept})
            tick = {"workflow": "tick.yml", "run": 9}
            self.assertEqual(S.check_ledger_source({"schema": 1, "ledger": "waits", "source": "dual", "writer": {**tick, **said}})["writer"], {**tick, "place": kept})

    def test_no_other_place_and_no_other_field(self):
        for said in ({"place": "lab"}, {"place": ""}, {"place": None}, {"place": ["forge"]}, {"place": True}, {"host": "x"}, {"place": "forge", "host": "x"}):
            self.assertIsNone(S.check_ledger_lines(batch([direct()], writer={**WORK, **said}), now=NOW), said)
            self.assertIsNone(S.check_ledger_source({"schema": 1, "ledger": "waits", "source": "dual", "writer": {"workflow": "tick.yml", "run": 9, **said}}), said)
        self.assertIsNone(S.check_ledger_lines(batch([direct()], writer={"workflow": "work.yml", "place": "forge"}), now=NOW))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SourceStore(T.DatabaseCase):
    def post(self, path, body, tenant="bromigos"):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant},
                                  "192.0.2.1", json.dumps(body).encode())[:2]

    def test_open_read_and_append_only(self):
        tick = {"workflow": "tick.yml", "run": 9}
        status, answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "waits", "source": "github", "writer": tick})
        self.assertEqual((status, answer["result"], answer["sources"]), (200, "same", []))
        status, answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "waits", "source": "dual", "writer": tick})
        self.assertEqual((status, answer["result"], [s["source"] for s in answer["sources"]]), (200, "opened", ["github", "dual"]))
        self.assertEqual(self.post("/v1/ledger/source", {"schema": 1, "ledger": "waits", "source": "dual", "writer": tick})[1]["result"], "same")
        self.assertEqual(self.post("/v1/ledger/source", {"schema": 1, "ledger": "canaries", "source": "dual", "writer": tick})[0], 400)
        status, read = self.post("/v1/ledger/read", {"schema": 1, "ledger": "waits", "months": ["2026-12"]})
        self.assertEqual((status, [s["source"] for s in read["sources"]]), (200, ["github", "dual"]))
        self.assertNotIn("sources", self.post("/v1/ledger/read", {"schema": 1, "ledger": "runs", "months": ["2026-12"]})[1], "none while all github")

    def earlier(self, ledger, *sources, tenant="bromigos"):
        """Boundaries already kept, an hour apart and the last more than a day ago (as the tick opened them then)."""
        start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=len(sources) + 24)
        with self.pool.connection() as conn, conn.transaction():
            tenant_id = conn.execute("SELECT id FROM tenant WHERE slug = %s", (tenant,)).fetchone()[0]
            S.as_tenant(conn, tenant_id)
            for n, source in enumerate(sources):
                conn.execute("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) VALUES (%s, %s, %s, %s, %s)",
                             (tenant_id, ledger, source, start + timedelta(hours=n), 9))

    def test_what_a_forge_run_was_started_for_comes_with_its_lines(self):
        """The run chain's row (migration 115), of that number and that workflow file, and for the forge's runs alone."""
        with self.pool.connection() as conn, conn.transaction():
            for tenant, run, workflow in (("example-co", "51", "sessions-tick.yml"), ("example-co", "52", "review.yml"), ("bromigos", "53", "sessions-tick.yml")):
                tenant_id = S.ids.tenant_id(tenant)
                S.as_tenant(conn, tenant_id)
                conn.execute("INSERT INTO run_chain_run (tenant_id, run_id, repository, workflow, start_key, step, try, name, about, proved, at) "
                             "VALUES (%s, %s, 'org/control', %s, %s, 'finish', 1, 'work app#7 new a3', %s::jsonb, 'answer', now())",
                             (tenant_id, run, workflow, "st-" + "c" * 32, '{"repo": "app", "issue": "7"}'))
        cases = [(51, "forge", True), (51, "github", False), (52, "forge", False), (53, "forge", False), (54, "forge", False)]
        for n, (run, place, _known) in enumerate(cases):
            line = {"key": f"gh-{201 + n}", "comment_id": 201 + n, "mirror_issue": 40, "month": "2026-12", "body": f"line {n} run={run}", "author": "github-actions[bot]", "at": stamp(NOW)}
            self.assertEqual(self.post("/v1/ledger/lines", {"schema": 1, "ledger": "admin_proposals", "writer": {"workflow": "sessions-tick.yml", "run": run, "place": place, **({"repository": None} if place == "forge" else {})}, "lines": [line]},
                                       tenant="example-co")[1]["results"][0]["result"], "kept")
        lines = self.post("/v1/ledger/read", {"schema": 1, "ledger": "admin_proposals", "months": ["2026-12"]}, tenant="example-co")[1]["lines"]
        self.assertEqual(len(lines), len(cases), "a run with no row keeps its line")
        said = {"name": "work app#7 new a3", "about": {"repo": "app", "issue": "7"}, "repository": "org/control"}
        self.assertEqual([line["writer"].get("started") for line in lines], [said if known else None for _run, _place, known in cases])
        self.assertEqual(self.post("/v1/ledger/read", {"schema": 1, "ledger": "admin_proposals", "months": ["2026-12"], "keys_only": True}, tenant="example-co")[0], 200)

    def test_whose_run_a_line_a_comparison_and_an_interval_name(self):
        """The same number on GitHub and on the forge is two runs."""
        check = {"months": ["2026-12"], "mirror": 0, "held": 0, "missing": 0, "sent": 0, "failed": 0, "extra": 0, "differs": 0, "watermark": 0}
        for n, place in enumerate(({}, {"place": "github"}, {"place": "forge", "repository": None})):
            line = {"key": f"gh-{101 + n}", "comment_id": 101 + n, "mirror_issue": 40, "month": "2026-12", "body": f"line {n} run=41", "author": "github-actions[bot]", "at": stamp(NOW)}
            body = {"schema": 1, "ledger": "acts", "writer": {"workflow": "sessions-tick.yml", "run": 41, **place}, "lines": [line]}
            self.assertEqual(self.post("/v1/ledger/lines", body, tenant="example-co")[1]["results"][0]["result"], "kept")
            self.assertEqual(self.post("/v1/ledger/lines", body, tenant="example-co")[1]["results"][0]["result"], "duplicate")
        lines = self.post("/v1/ledger/read", {"schema": 1, "ledger": "acts", "months": ["2026-12"]}, tenant="example-co")[1]["lines"]
        writer = {"workflow": "sessions-tick.yml", "run": 41}
        self.assertEqual([line["writer"] for line in lines], [writer, writer, {**writer, "place": "forge"}])
        self.post("/v1/ledger/lines", {"schema": 1, "ledger": "acts", "writer": {**writer, "place": "forge", "repository": None}, "lines": [], "check": check}, tenant="example-co")
        self.assertEqual(self.post("/v1/ledger/source", {"schema": 1, "ledger": "acts", "source": "dual", "writer": {"workflow": "tick.yml", "run": 41, "place": "forge", "repository": None}}, tenant="example-co")[1]["result"], "opened")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, conn.execute("SELECT id FROM tenant WHERE slug = %s", ("example-co",)).fetchone()[0])
            for table in ("ledger_check", "ledger_source"):
                self.assertEqual(conn.execute(f"SELECT writer_run, writer_place FROM {table} WHERE ledger = 'acts' AND writer_run = 41").fetchall(), [(41, "forge")], table)
            again = "INSERT INTO ledger_check (tenant_id, ledger, checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark, writer_run{}) " \
                    "SELECT tenant_id, ledger, checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark, writer_run{} FROM ledger_check ON CONFLICT DO NOTHING"
            self.assertEqual((conn.execute(again.format("", "")).rowcount, conn.execute(again.format(", writer_place", ", writer_place")).rowcount), (1, 0),
                             "GitHub's run of that number in the same second is another comparison; the same one again is not")
            conn.execute("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) SELECT tenant_id, 'github_spend', source, from_at, 9 FROM ledger_source WHERE ledger = 'acts'")
            self.assertEqual(conn.execute("SELECT writer_place FROM ledger_source WHERE ledger = 'github_spend'").fetchone()[0], "github", "as every row before it")

    def test_no_third_place_in_any_of_the_three(self):
        import psycopg
        for table in ("ledger_line", "ledger_check", "ledger_source"):
            with self.assertRaises(psycopg.errors.CheckViolation, msg=table), self.pool.connection() as conn, conn.transaction():
                tenant = conn.execute("SELECT id FROM tenant WHERE slug = %s", ("example-co",)).fetchone()[0]
                S.as_tenant(conn, tenant)
                values = {"ledger_line": ("(tenant_id, ledger, line_key, month, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, kept_at, writer_place)",
                                          "%s, 'waits', 'gh-9', '2026-12', '{}', 'x', repeat('a', 64), 'x', now(), 'tick.yml', 9, now(), 'lab'"),
                          "ledger_check": ("(tenant_id, ledger, checked_at, months, mirror, held, missing, sent, failed, extra, differs, watermark, writer_run, writer_place)",
                                           "%s, 'waits', now(), '{2026-12}', 0, 0, 0, 0, 0, 0, 0, 0, 9, 'lab'"),
                          "ledger_source": ("(tenant_id, ledger, source, from_at, writer_run, writer_place)", "%s, 'waits', 'dual', now(), 9, 'lab'")}[table]
                conn.execute(f"INSERT INTO {table} {values[0]} VALUES ({values[1]})", (tenant,))

    def test_a_pass_is_refused_once_its_run_is_known_to_be_over(self):
        there = {"tenant": "example-co"}
        self.earlier("acts", "dual", "store", **there)
        since = self.post("/v1/ledger/read", {"schema": 1, "ledger": "acts", "months": [stamp(datetime.now(timezone.utc))[:7]]}, **there)[1]["sources"][-1]["from"]
        ended = lambda minutes: datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=minutes)
        with self.pool.connection() as conn, conn.transaction():
            for tenant, repo, run, attempt, at in (("example-co", "agents", 5101, 1, ended(16)), ("example-co", "agents", 5102, 1, ended(14)),
                                                   ("example-co", "other", 5103, 1, ended(60)), ("example-co", "Agents", 5105, 1, ended(60))):
                tenant_id = conn.execute("SELECT id FROM tenant WHERE slug = %s", (tenant,)).fetchone()[0]
                S.as_tenant(conn, tenant_id)
                conn.execute("INSERT INTO run_record (tenant_id, repo, run_id, run_attempt, updated_at, record, created_at, kept_at) VALUES (%s, %s, %s, %s, %s, '{}', %s, %s)",
                             (tenant_id, repo, run, attempt, at, at, at))
        keys = iter(range(100, 200))

        def write(run, given, key=None):
            now = datetime.now(timezone.utc)
            line = {"key": key or f"st-{next(keys):032x}", "month": stamp(now)[:7], "author": "github-actions[bot]", "at": stamp(now), "body": f"<!-- agent-act run={run} -->\nx"}
            body = {"schema": 1, "ledger": "acts", "writer": {"workflow": "work.yml", "run": run, **({"place": "forge", "repository": None} if (given or {}).get("place") == "forge" else {})}, "lines": [line],
                    "interval": {"source": "store", "from": since}}
            status, answer = self.post("/v1/ledger/lines", {**body, **({"pass": given} if given else {})}, **there)
            self.assertEqual(status, 200, answer)
            return answer["results"][0].get("why") or answer["results"][0]["result"]

        github = {"place": "github", "repo": "agents", "attempt": 1}
        self.assertEqual(write(5101, github), "run_over", "it ended 16 minutes ago")
        self.assertEqual(write(5101, dict(github, attempt=2)), "kept", "its second attempt is still going")
        self.assertEqual(write(5101, None), "kept", "an identity token is its job's own: that job is running")
        self.assertEqual(write(5102, github), "kept", "a margin for its last lines")
        self.assertEqual(write(5103, github), "kept", "another repository's run of that number")
        self.assertEqual(write(5101, dict(github, place="forge")), "kept", "the forge counts its runs apart")
        self.assertEqual(write(5105, github), "run_over", "GitHub's names are the same in any case")
        self.assertEqual(write(5104, github), "kept", "a run the store knows nothing of: the pass's own time ends it")

    def test_a_boundary_at_the_stores_time_never_moved_and_not_too_soon(self):
        tick = {"workflow": "tick.yml", "run": 9}
        status, answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "acts", "source": "dual", "writer": tick})
        self.assertEqual(answer["result"], "opened")
        status, answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "acts", "source": "store", "writer": tick})
        self.assertEqual((answer["result"], [s["source"] for s in answer["sources"]]), ("too_soon", ["github", "dual"]),
                         "a second boundary within LEDGER_SOURCE_GAP keeps nothing: no interval begins in the future")
        self.earlier("schedule_events", "dual")
        before = datetime.now(timezone.utc).replace(microsecond=0)
        answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "schedule_events", "source": "store", "writer": tick})[1]
        self.assertEqual(answer["result"], "opened")
        opened = datetime.strptime(answer["sources"][-1]["from"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertTrue(before < opened <= datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=1),
                        "the store's next whole second: after every line kept before it, never later")

    def test_a_dual_twin_after_the_cutover_to_store_is_refused_and_the_comment_stands(self):
        # Astra on slice b: a writer posts its comment under `dual`, the ledger moves to `store`, then its twin arrives.
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import ledgerdirect, ledgersource
        self.earlier("accounts", "dual")
        now = datetime.now(timezone.utc)
        month = now.strftime("%Y-%m")
        comment = dict(direct(at=stamp(now), month=month), key="gh-123", comment_id=123, mirror_issue=40)
        self.assertEqual(self.post("/v1/ledger/lines", batch([comment], writer={"workflow": "sessions-tick.yml", "run": 123}, ledger="accounts"))[1]["results"][0]["result"],
                         "kept")
        moved = self.post("/v1/ledger/source", {"schema": 1, "ledger": "accounts", "source": "store", "writer": {"workflow": "tick.yml", "run": 9}})[1]
        self.assertEqual(moved["result"], "opened")
        store_from = moved["sources"][-1]["from"]
        twin = direct(key=ledgerdirect.direct_key(123), at=stamp(now), month=month)
        answer = self.post("/v1/ledger/lines", batch([twin], ledger="accounts", source="dual", since=moved["sources"][-2]["from"]))[1]
        self.assertEqual((answer["results"][0]["result"], answer["results"][0].get("why")), ("refused", "source_moved"))
        read = self.post("/v1/ledger/read", {"schema": 1, "ledger": "accounts", "months": [month], "direct": "include"})[1]
        self.assertEqual([l["key"] for l in ledgersource.union(read["lines"], ledgersource.intervals(read))], ["gh-123"])
        self.assertEqual(self.post("/v1/ledger/lines", batch([direct(key="st-" + "e" * 32, at=stamp(now), month=month)], ledger="accounts", source="store", since=store_from))[1]
                         ["results"][0]["result"], "kept", "a store line under `store`")

    def test_a_writer_asks_where_the_ledger_is_written_and_every_answer_says(self):
        # The other company's, as below: the tests above open intervals of this one's.
        there = {"tenant": "example-co"}
        def ask(ledger, writer=WORK):
            status, answer = self.post("/v1/ledger/lines", {"schema": 1, "ledger": ledger, "writer": writer, "lines": [], "interval": None}, **there)
            return status, answer.get("interval"), answer.get("results")
        self.assertEqual(ask("admin_proposals"), (200, {"source": "github", "from": None}, []))
        self.assertEqual(ask("admin_proposals", {"workflow": "tick.yml", "run": 9})[1]["source"], "github", "the tick asks too")
        self.assertEqual(ask("admin_proposals", {"workflow": "sessions-tick.yml", "run": 9})[0], 400, "the copy has no interval")
        self.earlier("admin_proposals", "dual", "store", **there)
        said = ask("admin_proposals")[1]
        self.assertEqual(said["source"], "store")
        now = datetime.now(timezone.utc)
        line = direct("<!-- agent-admin run=9 -->\nx", key="st-" + "9" * 32, at=stamp(now), month=now.strftime("%Y-%m"))
        kept = self.post("/v1/ledger/lines", batch([line], ledger="admin_proposals", writer={"workflow": "tick.yml", "run": 9}, interval=said), **there)[1]
        self.assertEqual((kept["results"][0]["result"], kept["interval"]), ("kept", said), "the tick, under the interval it names")
        late = self.post("/v1/ledger/lines", batch([dict(line, key="st-" + "8" * 32)], ledger="admin_proposals", writer={"workflow": "tick.yml", "run": 9},
                                                   interval={"source": "dual", "from": said["from"]}), **there)[1]
        self.assertEqual((late["results"][0]["why"], late["interval"]), ("source_moved", said), "refused, and told where to")

    def test_a_kept_line_sent_again_after_the_ledger_moved_is_that_line(self):
        # Kept, its answer lost, the ledger moves, the writer sends it again: never told to write it a second time.
        there = {"tenant": "example-co"}
        self.earlier("plan_cost", "dual", **there)
        now = datetime.now(timezone.utc)
        said = self.post("/v1/ledger/lines", {"schema": 1, "ledger": "plan_cost", "writer": WORK, "lines": [], "interval": None}, **there)[1]["interval"]
        line = direct("<!-- agent-plan-cost run=5101 -->\nx", key="st-" + "7" * 32, at=stamp(now), month=now.strftime("%Y-%m"))
        send = lambda one: self.post("/v1/ledger/lines", batch([one], ledger="plan_cost", interval=said), **there)[1]["results"][0]["result"]
        self.assertEqual(send(line), "kept")
        moved = self.post("/v1/ledger/source", {"schema": 1, "ledger": "plan_cost", "source": "github", "writer": {"workflow": "tick.yml", "run": 9}}, **there)[1]
        self.assertEqual(moved["result"], "opened")
        self.assertEqual(send(line), "duplicate")
        self.assertEqual(send(dict(line, body=line["body"] + " more")), "differs")
        self.assertEqual(send(dict(line, key="st-" + "6" * 32)), "refused", "one never kept is refused as before")

    def test_the_same_kind_of_interval_again_is_another_interval(self):
        # Astra on slice b: a batch written under one `store` interval, delayed across `dual` and a second `store`.
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            # The other company's: no other test of this class writes its intervals.
            tenant = conn.execute("SELECT id FROM tenant WHERE slug = %s", ("example-co",)).fetchone()[0]
            S.as_tenant(conn, tenant)
            for source, ago in (("store", 240), ("dual", 150), ("store", 60)):
                conn.execute("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) VALUES (%s, %s, %s, %s, %s)",
                             (tenant, "waits", source, now - timedelta(seconds=ago), 9))
        line = direct("<!-- agent-wait run=5101 -->\nwaited", key="st-" + "f" * 32, at=stamp(now), month=now.strftime("%Y-%m"))
        stale = self.post("/v1/ledger/lines", batch([line], ledger="waits", source="store", since=stamp(now - timedelta(seconds=240))), tenant="example-co")[1]
        self.assertEqual((stale["results"][0]["result"], stale["results"][0].get("why")), ("refused", "source_moved"))
        fresh = self.post("/v1/ledger/lines", batch([line], ledger="waits", source="store", since=stamp(now - timedelta(seconds=60))), tenant="example-co")[1]
        self.assertEqual(fresh["results"][0]["result"], "kept", fresh)

    def test_a_line_clamped_into_its_interval_takes_that_moments_month(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        nxt = (now.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0)
        with self.pool.connection() as conn, conn.transaction():
            tenant = conn.execute("SELECT id FROM tenant WHERE slug = %s", ("bromigos",)).fetchone()[0]
            S.as_tenant(conn, tenant)
            # A cutover at midnight at the month's end, kept the moment before it (the store's next whole second).
            conn.execute("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) VALUES (%s, %s, %s, %s, %s)",
                         (tenant, "github_spend", "dual", nxt, 9))
        line = direct("<!-- agent-github-spend run=5101 jobs=x -->\nspent", key="st-" + "d" * 32, at=stamp(now), month=now.strftime("%Y-%m"))
        self.assertEqual(self.post("/v1/ledger/lines", batch([line], ledger="github_spend", since=stamp(nxt)))[1]["results"][0]["result"], "kept")
        read = self.post("/v1/ledger/read", {"schema": 1, "ledger": "github_spend", "months": [nxt.strftime("%Y-%m")], "direct": "only"})[1]
        self.assertEqual([(l["key"], l["at"], l["month"]) for l in read["lines"]], [("st-" + "d" * 32, stamp(nxt), nxt.strftime("%Y-%m"))])

    def test_at_most_max_ledger_sources_boundaries(self):
        tick = {"workflow": "tick.yml", "run": 9}
        self.earlier("admin_proposals", *(["dual", "github"] * (S.MAX_LEDGER_SOURCES // 2)))
        answer = self.post("/v1/ledger/source", {"schema": 1, "ledger": "admin_proposals", "source": "dual", "writer": tick})[1]
        self.assertEqual(answer["result"], "too_many")
        self.assertEqual(len(answer["sources"]), S.MAX_LEDGER_SOURCES + 1)

    def test_the_limits_fit_a_reader(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import ledgersource
        self.assertLess(S.MAX_LEDGER_SOURCES + 1, ledgersource.MAX_INTERVALS)

    def test_a_store_first_writers_line_kept_only_in_its_interval(self):
        now = datetime.now(timezone.utc)
        line = direct("<!-- agent-run kind=finish repo=app issue=7 run=5101 -->\napp#7: done", key="st-" + "c" * 32,
                      at=stamp(now), month=now.strftime("%Y-%m"))
        status, answer = self.post("/v1/ledger/lines", batch([line], ledger="plan_cost"))
        self.assertEqual((status, answer["results"][0]["result"], answer["results"][0].get("why")), (200, "refused", "not_store_first"),
                         "a ledger still written as comments takes no line first")
        opened = self.post("/v1/ledger/source", {"schema": 1, "ledger": "plan_cost", "source": "dual", "writer": {"workflow": "tick.yml", "run": 9}})[1]
        boundary = opened["sources"][-1]["from"]
        status, answer = self.post("/v1/ledger/lines", batch([line], ledger="plan_cost", since=boundary))
        self.assertEqual((status, answer["results"][0]["result"]), (200, "kept"), answer)
        read = self.post("/v1/ledger/read", {"schema": 1, "ledger": "plan_cost", "months": [now.strftime("%Y-%m")], "direct": "only"})[1]
        self.assertEqual([(l["key"], l["writer"]) for l in read["lines"]], [("st-" + "c" * 32, WORK)])
        self.assertGreaterEqual(read["lines"][0]["at"], boundary, "never stamped before the interval it was written in began")


if __name__ == "__main__":
    unittest.main()
