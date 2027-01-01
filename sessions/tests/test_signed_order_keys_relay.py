"""The run's supervisor gets the store's verification keys through the
broker: the store's `/v1/ghost/orders` answer carries `keys`
(test_signed_order_delivery.py), and the broker's grant port must pass them
on beside the orders, as it passes the orders themselves.

This fails until the ready patch for broker/broker.py (`SessionPort.orders`)
lands: broker/broker.py is closed to ghosts, so a person lands it.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from test_signed_order_delivery import Delivery  # noqa: E402
# SESSIONS_REQUIRE_DB=1 without a database fails here too, never only skips (test_sessions.py).
from test_sessions import DatabaseRequired  # noqa: E402,F401


class TheSupervisorsKeys(Delivery):
    def test_the_run_gets_the_current_and_previous_keys(self):
        anchor, session = self.work(9321)
        supervisor = self.supervisor(anchor, 9321)
        order = self.order(session, "stop")[1]
        record, sig = self.kept(order["order_id"])
        status, page = supervisor.call("GET", "/v1/session/orders?wait=0")
        self.assertEqual(status, 200, page)
        keys = self.published()
        self.assertEqual(len(keys), 2, "the current key and the one before it, during a rotation")
        self.assertEqual(page.get("keys"), keys, "the store's keys, passed on by the broker as they are")
        (got,) = page["orders"]
        self.assertEqual(got["order_id"], order["order_id"])
        self.assertEqual((got["record"], got["sig"]), (record, sig))
        self.assertTrue(S.verify_resolution(got["record"], got["sig"], page["keys"], S.ORDER_DOMAIN))


if __name__ == "__main__":
    unittest.main()
