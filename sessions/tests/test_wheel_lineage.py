"""Taking the wheel opens a session of its own, a child of the ghost's
(docs/sessions.md, "The wheel", "Lineage"): its parent lookup
(the detail's `parent_session_id`) is the ghost's session, the ghost's
session's child lookup (the detail's `children`) lists it, and it closes when
the wheel ends, at a store restart too.

Needs a Postgres (SESSIONS_TEST_DSN); with SESSIONS_REQUIRE_DB=1 a run
without one fails instead of skipping."""

from __future__ import annotations

import hashlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from test_sessions import DSN, REQUIRE_DB  # noqa: E402
from test_wheel import WheelCase  # noqa: E402
import wheels  # noqa: E402,I100
import sessions as S  # noqa: E402,I100
from agentlib import feed as feedmod  # noqa: E402,I100
from test_requests import tenant_of  # noqa: E402,I100
from test_sessions import OWNER, fleet_event  # noqa: E402,I100


class Lineage(WheelCase):
    def detail(self, session):
        status, body = self.call("GET", f"/v1/t/bromigos/sessions/{session}")
        self.assertEqual(status, 200, body)
        return body

    def child_of(self, session):
        children = self.detail(session)["children"]
        self.assertEqual(len(children), 1, children)
        return children[0]

    def test_a_take_opens_a_child_of_the_ghost_session(self):
        anchor, ghost = self.work(6301)
        self.assertEqual(self.detail(ghost)["children"], [], "no wheel taken, no child")
        self.ready(anchor)
        key = "a" * 32
        self.assertEqual(self.take(ghost, key=key)[1]["status"], "requested")
        child = self.child_of(ghost)
        self.assertNotEqual(child["session_id"], ghost)
        self.assertEqual((child["kind"], child["closed_at"]), ("interactive", None))
        self.assertRegex(child["short_id"], r"^GS-[0-9]+$")
        # The parent lookup, from the child.
        mine = self.detail(child["session_id"])
        self.assertEqual(mine["parent_session_id"], ghost)
        self.assertEqual(mine["kind"], "interactive")
        self.assertIsNone(mine["closed_at"])
        self.assertEqual(mine["children"], [])
        # A take repeated with the same key is the same take: still one child.
        self.assertEqual(self.take(ghost, key=key)[1]["status"], "duplicate")
        self.assertEqual(self.child_of(ghost)["session_id"], child["session_id"])

    def test_the_child_closes_when_the_wheel_goes_back(self):
        anchor, ghost, epoch = self.held(6302)
        self.assertEqual(self.handback(ghost, epoch)[0], 202)
        self.assertEqual(self.run_state(anchor, epoch, "returned")[0], 200)
        child = self.child_of(ghost)
        self.assertIsNotNone(child["closed_at"])
        self.assertIsNotNone(self.detail(child["session_id"])["closed_at"])
        self.assertEqual(self.detail(child["session_id"])["parent_session_id"], ghost)
        # Taken again: a second child, the first one kept.
        self.ready(anchor)
        self.assertEqual(self.take(ghost)[1]["epoch"], epoch + 1)
        children = self.detail(ghost)["children"]
        self.assertEqual(len(children), 2, children)
        self.assertEqual([c["closed_at"] is None for c in children], [False, True])
        self.assertEqual({self.detail(c["session_id"])["parent_session_id"] for c in children}, {ghost})

    def test_a_store_restart_closes_the_child(self):
        anchor, ghost, epoch = self.held(6303)
        before = self.store.wheels
        try:
            self.store.wheels = wheels.Wheels()
            self.assertGreaterEqual(self.store.expire_all_wheels(), 1)
        finally:
            self.store.wheels = before
        self.assertIsNotNone(self.child_of(ghost)["closed_at"])

    def test_a_refused_take_opens_nothing(self):
        anchor, ghost = self.work(6304)
        self.assertEqual(self.take(ghost)[0], 409, "no run is ready: refused")
        self.assertEqual(self.detail(ghost)["children"], [])


class StopCardsDuringAWheel(WheelCase):
    """The take's session is the ghost's child, but the ghost's session does
    not wait on it the way a parent waits on a session it started
    (attention.waits_on_own_child): a stop the ghost's session reports while
    the wheel is open still reaches the owners as its card."""

    def stop(self, anchor, ghost, n):
        words = feedmod.plain_words("needs_you", "stuck", "the reviewer turned it down 2 times", phrase="Stuck")
        payload = {"repo": "app", "issue": n, "lane": "needs_you", "phrase": "Stuck", "plain": words["plain"] or None,
                   "waiting_on": words["waiting_on"], "ask": feedmod.expand_ask(words["ask"]), "next_actor": "owner", "owner_level": None}
        event = fleet_event(type_="state.changed", key=f"{n}/stop", anchor=anchor, payload=payload)
        event["source"] = {"adapter": "feed", "key": f"state/{ghost}/{hashlib.sha256(f'stop/{n}'.encode()).hexdigest()}"}
        status, answer = self.post([event])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)

    def failure_cards(self, ghost, start):
        tenant = tenant_of(self.config)
        S.NoticeMaker(self.config, self.pool, log=lambda **f: None).process(tenant)
        notices = self.store.notices([tenant], {OWNER}, start, limit=100000)["notices"]
        return [n for n in notices if n["session_id"] == ghost and n["priority"] == "failure" and n["action"] in ("show", "update")]

    def test_a_ghost_that_needs_an_owner_during_a_wheel_still_raises_its_card(self):
        self.put("/v1/me/notify", {"tenants": {"bromigos": {}}})
        tenant = tenant_of(self.config)
        S.NoticeMaker(self.config, self.pool, log=lambda **f: None).process(tenant)
        before = self.store.notices([tenant], {OWNER}, 0, limit=100000)["notices"]
        start = before[-1]["notice_seq"] if before else 0
        anchor, ghost, epoch = self.held(6311)
        self.assertIsNone(self.detail_children(ghost)[0]["closed_at"], "the wheel's session is open")
        self.stop(anchor, ghost, 6311)
        self.assertEqual(len(self.failure_cards(ghost, start)), 1, "the owner decision the ghost needs reaches the owner")

    def detail_children(self, session):
        return self.call("GET", f"/v1/t/bromigos/sessions/{session}")[1]["children"]


class TheDatabaseRan(unittest.TestCase):
    def test_not_skipped_when_required(self):
        if REQUIRE_DB and not DSN:
            self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the lineage tests did not run")


if __name__ == "__main__":
    unittest.main()
