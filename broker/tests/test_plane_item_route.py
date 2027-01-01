"""One Plane item by its reference (docs/plane.md, "Starting from the item";
architecture P4b): `POST /v1/plane/item` answers the item as it reads now, in
the shape `/v1/plane/items` answers, with who made it ready and who wrote it
from Plane's activity log. The tick may ask, and a work, review or schedule
run's `ledgers` job (identity only, environment `agents`); nothing else.

Run: python3 -m unittest discover -s broker/tests -p test_plane_item_route.py
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import ITEM_A, ITEM_C, ITEM_D, GUEST, MEMBER, PROJECT, REPO, TICK, PlaneCase, claims, sign, tick_claims  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def ledgers_claims(workflow="work.yml", **more):
    ref = f"{REPO}/.github/workflows/{workflow}@refs/heads/main"
    return sign(claims(**{"sub": f"repo:{REPO}:environment:agents", "environment": "agents", "workflow_ref": ref, "job_workflow_ref": ref, **more}))


class PlaneItem(PlaneCase):
    def one(self, ref="ACME-7", token=None, **more):
        body = json.dumps({"ref": ref, "label": "ghost-ready", **more}).encode()
        return self.broker.handle("POST", "/v1/plane/item", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def test_the_item_as_it_reads_now(self):
        status, raw = self.one()
        self.assertEqual(status, 200, self.lines[-1])
        document = json.loads(raw)
        self.assertEqual((document["schema"], document["workspace"]), (1, "acme"))
        [project] = document["projects"]
        self.assertEqual((project["identifier"], project["id"], project["label"]), ("ACME", PROJECT, True))
        [item] = project["items"]
        self.assertEqual((item["id"], item["sequence_id"], item["name"]), (ITEM_A, 7, "Fix the parser"))
        self.assertEqual(item["description_html"], "<p>It crashes on <b>empty</b> input.</p>")
        self.assertEqual((item["ready_by"]["id"], item["ready_by"]["role"]), (MEMBER, 20))
        self.assertEqual(item["written_by"], [{"id": MEMBER, "name": "nick", "role": 20}])
        self.assertNotIn("_bot_edit", item)
        line = self.last_plane("plane_item")
        self.assertEqual((line["decision"], line["business"], line["items"], line["workflow"]), ("served", "example", 1, TICK))
        # Read now: an edit in Plane is in the next answer, never a copy's.
        self.fake.descriptions[ITEM_A] = "<p>It crashes on a lone quote too.</p>"
        self.assertEqual(json.loads(self.one()[1])["projects"][0]["items"][0]["description_html"], "<p>It crashes on a lone quote too.</p>")

    def test_who_filed_it_is_said_when_it_is_ready_too(self):
        """A person who marks a seat's ticket ready takes it off the backlog list, and its words are still no proof of who asked."""
        item = json.loads(self.one()[1])["projects"][0]["items"][0]
        self.assertEqual((item["system"], item["key"]), (False, None))
        self.fake.items[0].update(external_id="seat/" + "a" * 32, external_source="ghosts")
        item = json.loads(self.one()[1])["projects"][0]["items"][0]
        self.assertEqual((item["system"], item["key"]), (True, "seat/" + "a" * 32))
        listed = {i["id"]: i for i in self.document()["projects"][0]["items"]}[ITEM_A]
        self.assertEqual((listed["system"], listed["key"]), (True, "seat/" + "a" * 32), "in the tick's list, with no backlog asked for")
        lists = [call[1] for call in self.fake.calls if "per_page=500" in call[1] and "updated_at,priority" in call[1]]
        self.assertTrue(lists and all("external_source,external_id" in url for url in lists), lists)

    def test_the_description_alone_for_the_seat(self):
        """VECTOR's seat's read of one ticket (seatreads.py): the words, as plain
        text; a person named in it is a mark without text, and nothing else is read."""
        self.fake.descriptions[ITEM_A] = ('<h2>Why</h2><p>It crashes, <mention-component entity_identifier="%s" entity_name="user_mention"></mention-component>'
                                          ' &amp; often.</p><ul><li>one</li><li>two</li></ul>' % MEMBER)
        before = len(self.fake.calls)
        text, cut = self.broker.plane.describe("example", "ACME", ITEM_A, "ACME-7")
        self.assertEqual((text, cut), ("Why\nIt crashes, & often.\none\ntwo", False))
        asked = [url for _method, url, _headers, _body in self.fake.calls[before:]]
        self.assertTrue(asked and not any(word in url for url in asked for word in ("comments", "members", "activities")), asked)
        self.fake.descriptions[ITEM_A] = "<p>" + "x" * (broker.MAX_PLANE_HTML_CHARS + 10) + "</p>"
        text, cut = self.broker.plane.describe("example", "ACME", ITEM_A, "ACME-7")
        self.assertEqual((len(text), cut), (broker.MAX_PLANE_HTML_CHARS, True))
        self.assertIsNone(self.broker.plane.describe("example", "NOPE", ITEM_A, "NOPE-7"))
        self.assertIsNone(self.broker.plane.describe("example", "ACME", "66666666-6666-4666-8666-66666666dead", "ACME-99"))

    def test_the_item_is_read_by_its_number_never_by_the_projects_list(self):
        """2026-12-17: each work run listed the whole project (3,283 items, 7 pages) to find its
        one item, and 13 of 61 asks in an hour ended in a timeout."""
        self.assertEqual(self.one()[0], 200)
        asked = [url for _method, url, _headers, _body in self.fake.calls]
        self.assertTrue(any("/work-items/ACME-7/" in url for url in asked))
        self.assertFalse([url for url in asked if f"projects/{PROJECT}/work-items/?" in url])
        self.assertEqual(json.loads(self.one("ACME-999")[1])["projects"][0]["items"], [])

    def test_a_guest_s_label_is_said_as_it_is(self):
        [item] = json.loads(self.one("ACME-10")[1])["projects"][0]["items"]
        self.assertEqual((item["id"], item["ready_by"]["id"], item["ready_by"]["role"]), (ITEM_D, GUEST, 5))

    def test_done_missing_or_another_project_is_no_item(self):
        for ref in ("ACME-9", "ACME-99"):
            with self.subTest(ref=ref):
                self.assertEqual(json.loads(self.one(ref)[1])["projects"][0]["items"], [])
        self.assertIsNone(json.loads(self.one("OTHER-1")[1])["projects"][0]["id"])
        self.assertNotIn(ITEM_C, json.dumps(json.loads(self.one("ACME-9")[1])))

    def test_strict_request(self):
        for body in ({"ref": "acme-7", "label": "ghost-ready"}, {"ref": "ACME-0", "label": "ghost-ready"}, {"ref": "ACME-7"},
                     {"ref": "ACME-7", "label": "ghost-ready", "projects": ["ACME"]}, {"ref": "ACME-7", "label": "ghost-ready", "start": ["max"]}):
            with self.subTest(body=body):
                status, _ = self.broker.handle("POST", "/v1/plane/item", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11",
                                               json.dumps(body).encode())
                self.assertEqual(status, 400)
        self.assertEqual(self.broker.handle("GET", "/v1/plane/item", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11", b"")[0], 405)

    def test_a_ledgers_job_may_read_it_and_nothing_else_may(self):
        for workflow in ("work.yml", "review.yml", "schedule.yml"):
            self.assertEqual(self.one(token=ledgers_claims(workflow))[0], 200, workflow)
        refused = {"an account's environment": sign(claims()), "another workflow": ledgers_claims("heartbeat.yml"),
                   "a push": ledgers_claims(event_name="push"), "a hosted runner": ledgers_claims(runner_environment="github-hosted")}
        for why, token in refused.items():
            with self.subTest(why=why):
                self.assertEqual(self.one(token=token)[0], 403)
        # A ledgers job reads; it never writes to Plane.
        body = json.dumps({"updates": [test_broker.plane_update()]}).encode()
        self.assertEqual(self.broker.handle("POST", "/v1/plane/updates", {"authorization": f"Bearer {ledgers_claims()}"}, "192.0.2.11", body)[0], 403)

    def test_no_plane_for_the_business(self):
        self.broker.plane = broker.PlaneDesk({}, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.assertEqual(self.one()[0], 404)


if __name__ == "__main__":
    unittest.main()
