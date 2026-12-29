"""Direct fleet controls through the people port and the read-only service feed."""

import json
import os

from test_sessions import MEMBER, OUTSIDER, VIEWER, fleet_event
from test_orders import CONTROL_ON
from test_talk import STEER_ON, TalkCase


class DirectControls(TalkCase):
    def running_work(self, number):
        anchor = f"github:42#{number}"
        event = fleet_event(key=f"{number}/1", anchor=anchor)
        event["session"]["capabilities"] = {**STEER_ON, **CONTROL_ON}
        _, answer = self.post([event])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[0], 200)
        return anchor, f"/v1/t/bromigos/sessions/{receipt['session_id']}"

    def bodies(self):
        return {
            "steer": {"schema": 1, "key": os.urandom(16).hex(), "text": "Handle the API first."},
            "stop": {"schema": 1, "key": os.urandom(16).hex(), "device": {"surface": "phone", "id": "test"}},
        }

    def inbox(self, anchor):
        status, page = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")
        self.assertEqual(status, 200, page)
        return page["notes"]

    def orders(self, anchor):
        status, page = self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")
        self.assertEqual(status, 200, page)
        return page["orders"]

    def test_owner_can_steer(self):
        anchor, path = self.running_work(43841)
        body = self.bodies()["steer"]
        status, answer = self.call("POST", f"{path}/steer", body)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["delivery"]["when"], "now")
        notes = self.inbox(anchor)
        self.assertEqual([(n["message_id"], n["kind"], n["text"]) for n in notes],
                         [(answer["message_id"], "steer", body["text"])])
        self.assertEqual(self.call("POST", f"{path}/steer", body)[1]["status"], "duplicate")

    def test_owner_can_stop(self):
        anchor, path = self.running_work(43842)
        body = self.bodies()["stop"]
        status, answer = self.call("POST", f"{path}/stop", body)
        self.assertEqual(status, 202, answer)
        self.assertEqual((answer["status"], answer["live"]), ("queued", True))
        self.assertEqual([(o["order_id"], o["order"]) for o in self.orders(anchor)], [(answer["order_id"], "stop")])
        self.assertEqual(self.call("POST", f"{path}/stop", body)[1]["status"], "duplicate")

    def test_nonowners_cannot_change_the_run(self):
        anchor, path = self.running_work(43843)
        _, before = self.call("GET", f"{path}/events")
        for action, body in self.bodies().items():
            for sub, expected in ((MEMBER, 403), (VIEWER, 403), (OUTSIDER, 404)):
                with self.subTest(action=action, sub=sub):
                    status, answer = self.call("POST", f"{path}/{action}", body, sub=sub)
                    self.assertEqual(status, expected, answer)
        self.assertEqual(self.call("GET", f"{path}/events"), (200, before))
        self.assertEqual(self.inbox(anchor), [])
        self.assertEqual(self.orders(anchor), [])

    def test_service_feed_is_read_only(self):
        anchor, path = self.running_work(43844)
        headers = {"authorization": f"Bearer {self.tokens['reader_board']}"}
        feed = "/v1/svc/command"
        self.assertEqual(self.service.handle("GET", feed, headers, "x")[0], 200)
        self.assertEqual(self.service.handle("POST", feed, headers, "x", b"{}")[0], 405)
        self.assertEqual(self.call("POST", feed.replace("/svc", ""), {})[0], 405)
        for action, body in self.bodies().items():
            with self.subTest(action=action):
                target = f"{path}/{action}"
                self.assertEqual(self.service.handle("POST", target, headers, "x", json.dumps(body).encode())[0], 405)
                self.assertEqual(self.reader.handle("POST", target, headers, "x", json.dumps(body).encode())[0], 401)
        self.assertEqual(self.inbox(anchor), [])
        self.assertEqual(self.orders(anchor), [])

    def test_direct_controls_validate_scope_and_payload(self):
        anchor, path = self.running_work(43845)
        bodies = self.bodies()
        for action, body in bodies.items():
            with self.subTest(action=action):
                target = f"{path}/{action}"
                self.assertEqual(self.call("GET", target)[0], 405)
                status, answer = self.call("POST", target, body, scopes=("lab:read", "ghosts:send"))
                self.assertEqual((status, answer["error"]["code"]), (403, "scope_missing"))
                self.assertEqual(self.call("POST", target, {**body, "schema": True})[0], 400)
        self.assertEqual(self.call("POST", f"{path}/steer", {**bodies["steer"], "kind": "note"})[0], 400)
        self.assertEqual(self.call("POST", f"{path}/steer", {**bodies["steer"], "text": " "})[0], 400)
        self.assertEqual(self.call("POST", f"{path}/stop", {**bodies["stop"], "order": "pause"})[0], 400)
        self.assertEqual(self.call("POST", f"{path}/stop", {**bodies["stop"], "device": {"id": "test"}})[0], 400)
        self.assertEqual(self.inbox(anchor), [])
        self.assertEqual(self.orders(anchor), [])
