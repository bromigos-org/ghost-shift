"""Who is told of a ghost's question (docs/sessions.md, "When a session
notifies"): the lead looks first, and a person hears of it only once the lead
passed it on, or left it for half an hour. Reserved questions, the lead's own,
and a company with no lead tell at once. Who may answer is unchanged throughout.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from test_requests import RESERVED_OPTIONS, RequestCase, ask, pass_on, tenant_of  # noqa: E402
from test_sessions import COFOUNDER, MEMBER, OWNER  # noqa: E402


class LeadsQuestion(unittest.TestCase):
    """The one rule both sides use; no database."""

    def test_what_the_lead_looks_at_first(self):
        ghost = {"kind": "ghost", "id": "run-1.1"}
        for category in ("direction", "clarify", "priority", "design"):
            self.assertTrue(S.leads_question(ghost, category, None, {"roles": ["owner"], "subs": []}, None), category)
        for category in S.RESERVED:
            self.assertFalse(S.leads_question(ghost, category, None, None, None), category)
        self.assertFalse(S.leads_question({"kind": "lead"}, "direction", None, None, None), "the lead's own is for a person")
        self.assertFalse(S.leads_question(ghost, "direction", {"amount_minor": 1}, None, None), "it costs something")
        self.assertFalse(S.leads_question(ghost, "direction", None, {"subs": ["x"]}, None), "it names a person")
        self.assertFalse(S.leads_question(ghost, "direction", None, None, "deploy"), "an order")
        self.assertFalse(S.leads_question(None, "direction", None, None, None))


class WorkPosts(unittest.TestCase):
    def test_a_ghosts_work_post_in_a_line_tells_nobody(self):
        self.assertIn("line.posted", S.EVENT_TYPES)
        self.assertNotIn("line.posted", S.NoticeMaker.TYPES)


class ToldAfterTheLead(RequestCase):
    def setUp(self):
        super().setUp()
        self.tenant = tenant_of(self.config)
        self.maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None)
        self.maker.process(self.tenant)

    def later(self, **after):
        """The notifier's thread, with its clock moved on."""
        return S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(**after))

    def told(self, request, maker=None):
        """Every card asking for an answer to this question so far, [(sub, action)]
        (the lead's own answer makes a quiet `lead_decided` card, another kind)."""
        (maker or self.maker).process(self.tenant)
        page = self.store.notices([self.tenant], {OWNER, COFOUNDER, MEMBER}, 0, limit=100000)
        return sorted((n["sub"], n["action"]) for n in page["notices"] if n["request_id"] == request["request_id"] and n["priority"] == "request")

    def test_a_question_the_lead_answers_tells_nobody(self):
        for n, category in enumerate(("direction", "clarify", "priority")):
            asked = self.open_request(f"told-a{n}", anchor=f"github:42#{6100 + n}", category=category)
            self.assertEqual(self.told(asked), [])
            self.assertEqual(self.store.request(self.tenant, asked["request_id"])["state"], "open", "in Needs you all the while")
            pass_on(self, asked, "answer", choice="house", basis=[{"kind": "issue", "ref": "app#7"}])
            self.assertEqual(self.told(asked), [])

    def test_one_it_passes_on_tells_everyone_who_may_answer_once(self):
        asked = self.open_request("told-b", anchor="github:42#6110")
        self.assertEqual(self.told(asked), [])
        pass_on(self, asked, "sorting")
        self.assertEqual(self.told(asked), [], "VECTOR is still on it")
        pass_on(self, asked, "for_a_person")
        everyone = sorted((sub, "show") for sub in (OWNER, COFOUNDER, MEMBER))
        self.assertEqual(self.told(asked), everyone)
        self.assertEqual(self.told(asked), everyone, "and once")

    def test_one_nobody_settled_in_half_an_hour_tells_everyone_once(self):
        everyone = sorted((sub, "show") for sub in (OWNER, COFOUNDER, MEMBER))
        for n, note in enumerate((None, "sorting", "no_basis")):
            asked = self.open_request(f"told-c{n}", anchor=f"github:42#{6120 + n}")
            if note:
                pass_on(self, asked, note)
            self.assertEqual(self.told(asked), [], note)
            self.assertEqual(self.told(asked, self.later(minutes=29)), [], note)
            self.assertEqual(self.told(asked, self.later(minutes=31)), everyone, note)
            self.assertEqual(self.told(asked, self.later(minutes=45)), everyone, "once")
            self.answer(asked["short_id"])
            self.assertEqual({a for _, a in self.told(asked, self.later(minutes=46))}, {"show", "retract"}, "and taken back when answered")

    def test_one_that_expires_sooner_is_told_at_half_its_life(self):
        asked = self.open_request("told-j", anchor="github:42#6190", expires_in=20 * 60)
        self.assertEqual(self.told(asked, self.later(minutes=9)), [])
        self.assertEqual(self.told(asked, self.later(minutes=11)), sorted((sub, "show") for sub in (OWNER, COFOUNDER, MEMBER)))

    def test_the_databases_rule_is_the_same_rule(self):
        """`LEADS_QUESTION_SQL` picks what the clock looks at: it must not leave out one `leads_question` keeps."""
        orders, costs = (None, "stop"), (None, {"amount_minor": 1, "currency": "USD"})
        people = ({"roles": ["owner"], "subs": []}, {"roles": ["owner"]}, {"roles": ["owner"], "subs": None}, {"roles": [], "subs": [OWNER]})
        with self.pool.connection() as conn, conn.transaction():
            for kind, category, cost, eligible, order in itertools.product(("ghost", "lead", "service"), S.CATEGORIES, costs, people, orders):
                said = conn.execute(f"SELECT {S.LEADS_QUESTION_SQL} FROM (SELECT %(who)s::jsonb AS requester, %(category)s::text AS category, "
                                    "%(cost)s::jsonb AS cost, %(eligible)s::jsonb AS eligible, %(order)s::text AS order_kind) r",
                                    {"lead": list(S.LEAD_CATEGORIES), "who": json.dumps({"kind": kind}), "category": category, "order": order,
                                     "cost": json.dumps(cost) if cost else None, "eligible": json.dumps(eligible)}).fetchone()[0]
                self.assertIs(said, S.leads_question({"kind": kind}, category, cost, eligible, order), (kind, category, cost, eligible, order))

    def test_a_hundred_everybody_has_seen_hide_no_newer_one(self):
        """Questions that never get a card (their people saw the session) stay open and without one: they must not crowd out the next."""
        seen = [self.open_request(f"told-k{n}", anchor=f"github:42#{7000 + n}") for n in range(101)]
        subs = [sub for sub, _ in self.tenant.members]
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("INSERT INTO reader_cursor (tenant_id, sub, session_id, seen_seq) SELECT r.tenant_id, m.sub, r.session_id, r.opened_seq FROM request r, "
                         "unnest(%s::text[]) m (sub) WHERE r.tenant_id = %s AND r.id = ANY(%s)", (subs, self.tenant.id, [q["request_id"] for q in seen]))
        newer = self.open_request("told-l", anchor="github:42#7200")
        later = self.later(minutes=31)
        self.assertEqual(self.told(newer, later), sorted((sub, "show") for sub in (OWNER, COFOUNDER, MEMBER)))
        self.assertEqual([self.told(q, later) for q in (seen[0], seen[-1])], [[], []], "they saw it: no card, as when it was asked")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            self.assertEqual(later._overdue(conn, self.tenant, later.clock()), 0, "and nothing is left to read on the next pass")

    def test_an_answer_before_the_half_hour_is_never_overtaken(self):
        """The thread was behind: the answer is in the log, unread, when the half hour is up."""
        asked = self.open_request("told-g", anchor="github:42#6160")
        pass_on(self, asked, "answer", choice="house", basis=[{"kind": "issue", "ref": "app#7"}])
        self.assertEqual(self.told(asked, self.later(minutes=31)), [])

    def test_a_change_after_it_was_told_updates_the_card(self):
        asked = self.open_request("told-h", anchor="github:42#6170")
        self.told(asked, self.later(minutes=31))
        revised = ask(key="told-h-2", anchor="github:42#6170")
        revised["type"], revised["payload"] = "request.revised", {"request_id": asked["request_id"], "question": "Which one, now?"}
        self.ghost_post([revised], anchor="github:42#6170")
        self.assertIn((OWNER, "update"), self.told(asked, self.later(minutes=32)))

    def test_one_told_by_the_clock_is_not_told_again_when_passed_on(self):
        asked = self.open_request("told-i", anchor="github:42#6180")
        told = self.told(asked, self.later(minutes=31))
        pass_on(self, asked)
        self.assertEqual(self.told(asked, self.later(minutes=32)), told)

    def test_reserved_ones_tell_the_owners_at_once(self):
        for n, category in enumerate(S.RESERVED):
            asked = self.open_request(f"told-d{n}", anchor=f"github:42#{6130 + n}", category=category, options=RESERVED_OPTIONS)
            self.assertEqual(self.told(asked), sorted([(OWNER, "show"), (COFOUNDER, "show")]), category)

    def test_a_cost_or_a_named_person_tells_at_once(self):
        cost = self.open_request("told-e1", anchor="github:42#6140", cost={"amount_minor": 100, "currency": "USD"})
        self.assertIn((OWNER, "show"), self.told(cost))
        named = self.open_request("told-e2", anchor="github:42#6141", eligible={"roles": ["owner"], "subs": [OWNER]})
        self.assertIn((OWNER, "show"), self.told(named))

    def test_a_company_with_no_lead_is_told_at_once(self):
        alone = dataclasses.replace(self.config, writers=tuple(w for w in self.config.writers if w.profile != "lead"))
        asked = self.open_request("told-f", anchor="github:42#6150")
        self.assertIn((OWNER, "show"), self.told(asked, S.NoticeMaker(alone, self.pool, log=lambda **f: None)))


if __name__ == "__main__":
    unittest.main()
