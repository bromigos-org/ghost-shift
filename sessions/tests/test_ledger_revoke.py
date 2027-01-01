"""A ledger line taken back (docs/sessions.md, "Taking a line back").

What these tests hold:

  * Only a line of a ledger some reader held to its comment's edits, and only
    once that ledger left GitHub; one row a line, never changed or deleted.
  * A founder and VECTOR's seat by their own sign-in, a member not; the lead,
    the shift doctor and the copy by the broker's relay; nobody by another's
    name, and nobody without a reason.
  * The capped ones stop at their cap, a founder never.
  * VECTOR and the lead never a founder's line nor one about a reserved question; a
    job of schedule.yml only the engine's own lines, never an approval.
  * A reader is told every line taken back in the months it asks for, on
    every page, and nothing of another company's.
  * A comparison says which months it read with their edit times.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -v
"""

import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_choices as C  # noqa: E402
import test_feedback as F  # noqa: E402
from test_sessions import DSN, MEMBER  # noqa: E402

KEY = "st-" + "a" * 32
MONTH = datetime.now(timezone.utc).strftime("%Y-%m")
TRIAL = "example-org/trial-control"
CHECK = {"months": [MONTH], "mirror": 0, "held": 0, "missing": 0, "sent": 0, "failed": 0, "extra": 0, "differs": 0, "watermark": 0}


def ask(**change):
    return {"schema": 1, "ledger": "reviews", "key": KEY, "why": "approved the wrong commit", "by": "doctor", "who": "schedule.yml run 41", **change}


class Shape(unittest.TestCase):
    def test_what_the_relay_may_ask(self):
        self.assertEqual(S.check_ledger_revoke(ask()), {k: v for k, v in ask().items() if k != "schema"})
        self.assertEqual(S.check_ledger_revoke(ask(why=" two\n lines "))["why"], "two lines")
        for bad in ({"ledger": "runs"}, {"ledger": ["reviews"]}, {"ledger": None}, {"key": "gh-0x"}, {"key": 5}, {"why": ""}, {"why": " \n"}, {"why": "x" * 301}, {"why": None},
                    {"by": "founder"}, {"by": "vector"}, {"by": "model"}, {"by": ["lead"]}, {"who": ""}, {"who": "a\nb"}, {"who": "x" * 121}, {"schema": True}, {"extra": 1}):
            self.assertIsNone(S.check_ledger_revoke(ask(**bad)), bad)

    def test_a_person_never_says_who_they_are(self):
        said = {k: v for k, v in ask().items() if k not in ("by", "who")}
        self.assertEqual(S.check_ledger_revoke(said, relayed=False), {"ledger": "reviews", "key": KEY, "why": said["why"]})
        self.assertIsNone(S.check_ledger_revoke(ask(), relayed=False))
        self.assertIsNone(S.check_ledger_revoke(said))
        # Whose line it is, only one who signs in may name: through the relay it is the company's own.
        self.assertEqual(S.check_ledger_revoke({**said, "repository": TRIAL.upper()}, relayed=False)["repository"], TRIAL)
        self.assertIsNone(S.check_ledger_revoke(ask(repository=TRIAL)))
        for bad in ("agents", "", None, 7, "a/b/c"):
            self.assertIsNone(S.check_ledger_revoke({**said, "repository": bad}, relayed=False), bad)

    REVIEW = "<!-- agent-review verdict={} risk=low sha=" + "a" * 40 + " repo=app issue=7 run=41 model=x tokens=9/9 -->\napp, issue #7, commit aaaaaaaaaaaa: {}"
    CHOICE = "<!-- agent-choice id=c1 kind={} repo=app issue=7 run=41 sha=- -->\n```json\n{}\n```"

    def test_whose_a_line_is(self):
        for body, whose in ((self.REVIEW.format("approve", "fine"), "engine"), (self.CHOICE.format("retry", '{"line":"x"}'), "founder"), (self.CHOICE.format("retry", '{"by":"vector"}'), "vector"),
                            ("<!-- agent-ghost-tickets repo=control issue=9 pr=0 run=41 source=call -->\nx", "founder"), ("<!-- agent-ghost-tickets repo=control issue=9 pr=0 run=41 source=desk -->\nx", "founder"),
                            ("<!-- agent-ghost-tickets repo=app issue=9 pr=0 run=41 source=gate -->\nsource=call", "engine"), ("<!-- agent-ghost-ticket key=ghost/41/desk/1 repo=app run=41 -->", "founder"),
                            ("<!-- agent-tracker-item key=meeting/2026-12-01/L0012 kind=plane source=wrapup run=41 -->\nx", "founder"),
                            ("<!-- agent-tracker-item key=security/0123456789abcdef kind=plane source=security run=41 -->\nkey=meeting/x", "engine"),
                            (self.CHOICE.format("retry", '{"by":"coordinator"}'), "vector"), (self.CHOICE.format("close_done", '{"by":"VECTOR, asked by Sam"}'), "founder"),
                            (self.CHOICE.format("retry", '{"by":'), "founder"), (self.CHOICE.format("retry", "[1]"), "founder"), ("<!-- agent-choice id=c1 -->", "founder"),
                            ("<!-- agent-plane-ticket repo=app issue=7 run=41 -->\n<!-- agent-call meeting/2026-12-01/L0012 -->\napp#7", "founder"),
                            ("<!-- agent-plane-ticket repo=app issue=7 run=41 -->\napp#7", "engine")):
            self.assertEqual(S.line_whose(body), whose, body)

    def test_a_founder_s_line_and_a_reserved_question_are_never_vector_s_to_undo(self):
        fine = self.REVIEW.format("approve", "the button is blue")
        for by in ("vector", "lead"):
            self.assertEqual(S.revoke_refused(by, "reviews", fine), "", by)
            self.assertEqual(S.revoke_refused(by, "choices", self.CHOICE.format("retry", '{"by":"vector","line":"the button"}')), "", by)
            self.assertEqual(S.revoke_refused(by, "choices", self.CHOICE.format("retry", '{"line":"the button"}')), "a_founders", by)
            for words in ("it changes the monthly price", "the privacy policy", "a password is read", "the sign-in page", "an e-mail to every customer", "arming live trading",
                          "who may approve a change", "who is allowed to approve", "who should approve this", "only a founder can merge it",
                          "let ghosts approve their own work", "Developers can approve their own changes", "two approvals are enough", "builders can merge their own", "nobody signs off", "the code owners file", "costs \\u20ac5"):
                self.assertEqual(S.revoke_refused(by, "reviews", self.REVIEW.format("approve", words)), "reserved", (by, words))
            self.assertEqual(S.revoke_refused(by, "grants", "<!-- agent-grant repo=app issue=7 epoch=0 path=x run=41 -->"), "reserved", by)
        for by in ("founder", "history"):
            for ledger, body in (("choices", self.CHOICE.format("retry", "{}")), ("grants", "<!-- agent-grant path=x -->"), ("reviews", self.REVIEW.format("approve", "the price"))):
                self.assertEqual(S.revoke_refused(by, ledger, body), "", by)

    def test_a_job_takes_back_only_what_the_engine_wrote_and_that_approves_nothing(self):
        for body in (self.REVIEW.format("request_changes", "x"), self.REVIEW.format("unavailable", "x"), "<!-- agent-triage key=a decision=decline request=b run=41 -->\nno",
                     "<!-- agent-lead-ticket repo=app issue=7 outcome=never rule=r run=41 -->", "<!-- agent-lane key=a lane=lead run=41 -->", "<!-- agent-keep card=app#1 verdict=done by=fact run=41 -->",
                     "<!-- agent-ghost-ticket key=ghost/41/gate/1 repo=app issue=0 outcome=never run=41 -->", "<!-- agent-ghost-message key=msg/41/1 outcome=never rule=x run=41 -->", "<!-- agent-unstick card=app#1 class=x move=rule reset=no run=41 -->", "<!-- agent-ghost-tickets repo=app run=41 source=schedule -->"):
            self.assertEqual(S.revoke_refused("doctor", "reviews", body), "", body)
        for body in (self.REVIEW.format("approve", "x"), self.REVIEW.format("unavailable verdict=approve", "x"), "<!-- agent-review run=41 -->", "<!-- agent-triage key=a decision=accept run=41 -->",
                     "<!-- agent-lead-ticket outcome=start run=41 -->", "<!-- agent-effective-scope repo=app run=41 -->", "<!-- agent-contract kind=amended run=41 -->",
                     "<!-- agent-grant path=x run=41 -->", "<!-- agent-keep card=app#1 verdict=agent by=intake run=41 -->", "<!-- agent-keep card=app#1 verdict=done run=41 -->",
                     "<!-- agent-ghost-ticket key=ghost/41/gate/1 repo=app issue=9 outcome=propose run=41 -->", "<!-- agent-ghost-message key=msg/41/1 outcome=send rule=x run=41 -->", "<!-- agent-split key=a run=41 -->", "<!-- agent-unstick card=app#1 class=x move=rule reset=yes run=41 -->",
                     "<!-- agent-lead-ticket repo=app issue=7 outcome=propose rule=r run=41 -->", "<!-- agent-tracker-item key=a kind=plane source=schedule:brief run=41 -->", "<!-- agent-ghost-tickets repo=app run=41 source=call -->",
                     "<!-- agent-plane-ticket repo=app issue=7 run=41 by=x -->", "<!-- agent-tracker-item key=a kind=plane source=vector run=41 -->", "<!-- agent-anything run=41 -->", "no marker", "", self.CHOICE.format("retry", '{"by":"vector"}')):
            self.assertIn(S.revoke_refused("doctor", "reviews", body), ("not_the_engines", "a_founders"), body)
        self.assertEqual(S.revoke_refused("doctor", "choices", self.CHOICE.format("retry", "{}")), "a_founders")

    def test_the_months_read_with_their_edits_are_among_those_compared(self):
        def check(ledger="reviews", **more):
            answer = S.check_ledger_lines({"schema": 1, "ledger": ledger, "writer": {"workflow": "sessions-tick.yml", "run": 9}, "lines": [], "check": {**CHECK, **more}})
            return answer and answer["check"]
        self.assertEqual(check(edits=[MONTH])["edits"], [MONTH])
        self.assertEqual(check(edits=[])["edits"], [])
        self.assertNotIn("edits", check())
        for bad in ({"edits": ["2020-01"]}, {"edits": MONTH}, {"edits": [1]}, {"edits": None}, {"edits": [MONTH] * (S.MAX_LEDGER_MONTHS + 1)}):
            self.assertIsNone(check(**bad), bad)
        self.assertIsNone(check(ledger="runs", edits=[MONTH]), "no reader of a machine ledger asks")

    def test_no_ledger_moves_here_before_its_writers_do(self):
        self.assertEqual(S.MOVABLE_LEDGERS & S.REVOCABLE_LEDGERS, S.REVOCABLE_LEDGERS)
        self.assertLessEqual(S.MACHINE_LEDGERS, S.MOVABLE_LEDGERS)

    def test_the_ledgers_a_line_of_can_be_taken_back_are_the_engines(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        from agentlib import ledgerstore
        self.assertEqual(S.REVOCABLE_LEDGERS, ledgerstore.EDIT_SENSITIVE)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Revoke(F.T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = C.coordinator_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original

    def setUp(self):
        self.logs.clear()
        self.seed()

    def sql(self, statement, *values, tenant="bromigos"):
        with self.pool.connection() as conn, conn.transaction():
            tenant_id = conn.execute("SELECT id FROM tenant WHERE slug = %s", (tenant,)).fetchone()[0]
            S.as_tenant(conn, tenant_id)
            cursor = conn.execute(statement, (tenant_id, *values))
            return cursor.fetchall() if cursor.description else cursor.rowcount

    def seed(self):
        """Every test's own lines: `number` counts on, so no test meets another's."""
        start = datetime.now(timezone.utc) - timedelta(days=2)
        for tenant in ("bromigos", "example-co"):
            self.sql("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) VALUES (%s, 'reviews', 'dual', %s, 9) ON CONFLICT DO NOTHING",
                     start.replace(microsecond=0, second=0, minute=0, hour=0), tenant=tenant)

    number = 1000

    def line(self, ledger="reviews", tenant="bromigos", month=MONTH, key=None, body=None):
        type(self).number += 1
        key = key or f"gh-{self.number}"
        body = body or f"<!-- agent-review verdict=unavailable run=9 -->\n{key}"
        self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, kept_at) "
                 "VALUES (%s, %s, %s, %s, '{}', %s, repeat('a', 64), 'github-actions[bot]', now(), 'sessions-tick.yml', 9, now())", ledger, key, month, body, tenant=tenant)
        return key

    def relay(self, tenant="bromigos", path="/v1/ledger/revoke", token="writer_broker", **change):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}, "192.0.2.1", json.dumps(ask(**change)).encode())[:2]

    def person(self, sub=F.OWNER, company="bromigos", scope=F.ANSWER, **change):
        body = {k: v for k, v in ask(**change).items() if k not in ("by", "who")}
        return self.reader.handle("POST", f"/v1/t/{company}/ledger/revoke", {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=scope)}"}, "192.0.2.4", json.dumps(body).encode())[:2]

    def read(self, tenant="bromigos", ledger="reviews", months=(MONTH,), **more):
        return self.writer.handle("POST", "/v1/ledger/read", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant}, "192.0.2.1",
                                  json.dumps({"schema": 1, "ledger": ledger, "months": list(months), **more}).encode())[1]

    def said(self, key, **more):
        return [r for r in self.read(**more)["revokes"] if r["key"] == key]

    def test_once_and_every_reader_of_its_month_is_told_on_every_page(self):
        key, other = self.line(), self.line()
        status, answer = self.relay(key=key)
        self.assertEqual((status, answer["result"]), (200, "revoked"))
        self.assertEqual(self.relay(key=key, by="lead", who="lead", why="again")[1]["result"], "same")
        self.assertEqual([(r["by"]) for r in self.said(key)], ["doctor"], "the first one stands")
        self.assertEqual(self.said(other), [])
        first = self.read(limit=1)
        self.assertTrue(first["more"])
        self.assertIn(key, [r["key"] for r in first["revokes"]])
        self.assertIn(key, [r["key"] for r in self.read(limit=1, after=first["next"])["revokes"]])
        self.assertIn(key, [line["key"] for line in self.read()["lines"]], "the line itself stays")
        self.assertEqual(self.read(months=("2020-01",))["revokes"], [])

    def test_no_line_no_ledger_of_ours_and_no_ledger_still_on_github(self):
        self.assertEqual(self.relay(key="gh-999999")[1]["result"], "no_such_line")
        self.assertEqual(self.relay(ledger="grants", key=self.line("grants"))[1]["result"], "on_github")
        self.assertEqual(self.relay(ledger="runs")[0], 400)
        self.assertNotIn("revokes", self.read(ledger="grants"), "a reader is told nothing of a ledger that never left GitHub")

    def test_another_company_neither_takes_it_back_nor_hears_of_it(self):
        key = self.line()
        self.assertEqual(self.relay(tenant="example-co", key=key)[1]["result"], "no_such_line")
        self.line(tenant="example-co", key=key)
        self.assertEqual(self.relay(key=key)[1]["result"], "revoked")
        self.assertEqual(self.said(key, tenant="example-co"), [])

    def test_a_founder_and_the_seat_by_their_own_sign_in_and_nobody_else(self):
        key, seats = self.line(), self.line()
        self.assertEqual(self.person(key=key)[1]["result"], "revoked")
        self.assertEqual(self.person(sub=C.COORDINATOR, key=seats)[1]["result"], "revoked")
        rows = dict((k, (by, who)) for k, by, who in self.sql("SELECT line_key, by_kind, by_who FROM ledger_revoke WHERE tenant_id = %s"))
        self.assertEqual((rows[key], rows[seats]), (("founder", F.OWNER), ("vector", C.COORDINATOR)))
        third = self.line()
        self.assertEqual(self.person(sub=MEMBER, key=third)[0], 403)
        self.assertEqual(self.person(key=third, why="")[0], 400)
        self.assertEqual(self.person(key="gh-999999")[0], 404)
        self.assertEqual(self.person(ledger="grants", key=self.line("grants"))[0], 409)
        self.assertEqual(self.said(third), [])
        self.assertTrue([f for f in self.logs if f.get("ledger") == "reviews" and f.get("key") == key], "it is in the log, by its key")

    def test_a_line_of_another_control_repository_is_taken_back_by_name_alone(self):
        key, mine, choice = "st-" + "7" * 32, self.line(), "st-" + "8" * 32
        for one, body in ((key, "<!-- agent-review verdict=approve run=9 -->\nthe button is blue"), (choice, "<!-- agent-choice id=c1 -->")):
            self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, writer_repo, kept_at) "
                     "VALUES (%s, 'reviews', %s, %s, '{}', %s, repeat('a', 64), 'github-actions[bot]', now(), 'review-report.yml', 9, 'forge', %s, now())", one, MONTH, body, TRIAL)
        self.assertEqual(self.relay(key=key, by="lead", who="the lead")[1]["result"], "no_such_line")
        self.assertEqual(self.person(key=key)[0], 404, "not named")
        self.assertEqual((self.person(key=key, repository="example-org/a-third")[0], self.person(key=mine, repository=TRIAL)[0]), (404, 404), "nor one of another's")
        self.assertEqual((self.person(sub=MEMBER, key=key, repository=TRIAL)[0], self.person(sub=C.COORDINATOR, key=choice, repository=TRIAL)[0]), (403, 403), "the same rule on who may")
        status, answer = self.person(sub=C.COORDINATOR, key=key, repository=TRIAL)
        self.assertEqual((status, answer["result"], answer["repository"]), (200, "revoked", TRIAL))
        self.assertEqual(self.person(key=key, repository=TRIAL)[1]["result"], "same")
        self.assertEqual([gone["by"] for gone in self.said(key, repository=TRIAL)], ["vector"])
        self.assertEqual(self.said(key), [], "the company's own readers hear nothing of it")
        # A ledger that is still GitHub's for the company is the store's for the other one.
        self.assertEqual(self.person(ledger="grants", key=key, repository=TRIAL)[0], 404)

    def test_the_store_asks_whose_the_line_is(self):
        approved = self.line(body="<!-- agent-review verdict=approve run=9 -->\nthe button is blue")
        priced = self.line(body="<!-- agent-review verdict=approve run=9 -->\nthe monthly price changes")
        self.assertEqual(self.relay(key=approved)[1]["result"], "not_the_engines")
        self.assertEqual(self.relay(key=priced, by="lead", who="the lead")[1]["result"], "reserved")
        status, answer = self.person(sub=C.COORDINATOR, key=priced)
        self.assertEqual((status, answer["error"]["code"]), (403, "reserved"))
        chosen = self.line(body="<!-- agent-choice id=c1 kind=retry repo=app issue=7 run=9 sha=- -->\n```json\n{\"line\": \"the button\"}\n```")
        self.assertEqual(self.person(sub=C.COORDINATOR, key=chosen)[1]["error"]["code"], "a_founders")
        self.assertEqual([self.said(key) for key in (approved, priced, chosen)], [[], [], []])
        self.assertEqual(self.person(sub=C.COORDINATOR, key=approved)[1]["result"], "revoked")
        self.assertEqual((self.person(key=priced)[1]["result"], self.person(key=chosen)[1]["result"]), ("revoked", "revoked"))
        rows = dict((k, (by, who)) for k, by, who in self.sql("SELECT line_key, by_kind, by_who FROM ledger_revoke WHERE tenant_id = %s"))
        self.assertEqual((rows[approved], rows[priced]), (("vector", C.COORDINATOR), ("founder", F.OWNER)))

    def test_no_run_s_own_token_reaches_the_relay_s_route(self):
        key = self.line()
        for token in [name for name in self.tokens if name.startswith("writer_") and name not in ("writer_broker", "writer_broker_one")]:      # the two brokers
            self.assertIn(self.relay(token=token, key=key)[0], (401, 403, 404), token)
        self.assertEqual(self.said(key), [])

    def test_a_cap_for_all_but_a_founder_and_what_github_had_edited(self):
        with mock.patch.object(S, "LEDGER_REVOKES_PER_DAY", 0):
            for by in ("lead", "doctor"):
                self.assertEqual(self.relay(key=self.line(), by=by)[1]["result"], "too_many", by)
            self.assertEqual(self.person(sub=C.COORDINATOR, key=self.line())[0], 429)
            self.assertEqual(self.relay(key=self.line(), by="history")[1]["result"], "revoked")
            self.assertEqual(self.person(key=self.line())[1]["result"], "revoked")

    def test_the_row_is_never_changed_or_deleted_and_names_a_line_there_is(self):
        import psycopg
        key = self.line()
        self.relay(key=key)
        for statement in ("UPDATE ledger_revoke SET why = 'x' WHERE tenant_id = %s", "DELETE FROM ledger_revoke WHERE tenant_id = %s"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.sql(statement)
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.sql("INSERT INTO ledger_revoke (tenant_id, ledger, line_key, by_kind, by_who, why, revoked_at) VALUES (%s, 'reviews', 'gh-1', 'doctor', 'x', 'x', now())")

    def test_too_many_to_tell_is_no_answer_never_a_part_of_them(self):
        self.relay(key=self.line())
        with mock.patch.object(S, "MAX_LEDGER_REVOKES", 0):
            status = self.writer.handle("POST", "/v1/ledger/read", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}, "192.0.2.1",
                                        json.dumps({"schema": 1, "ledger": "reviews", "months": [MONTH]}).encode())[0]
        self.assertEqual(status, 503)

    def test_a_reader_learns_which_months_were_read_with_their_edits(self):
        def compared(run, **more):
            return self.writer.handle("POST", "/v1/ledger/lines", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "example-co"}, "192.0.2.1",
                                      json.dumps({"schema": 1, "ledger": "reviews", "writer": {"workflow": "sessions-tick.yml", "run": run}, "lines": [], "check": {**CHECK, **more}}).encode())[0]
        self.assertEqual(compared(51), 200)
        self.assertNotIn("edits", self.read(tenant="example-co")["check"]["complete"])
        time.sleep(1.1)      # a comparison a second
        self.assertEqual(compared(52, edits=[MONTH]), 200)
        self.assertEqual(self.read(tenant="example-co")["check"]["complete"]["edits"], [MONTH])


if __name__ == "__main__":
    unittest.main()
