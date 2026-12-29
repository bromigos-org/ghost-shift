"""Grants per verb (acts.py `verb_grants`; docs/tools.md, "Grants per verb"): each connection does only the verbs a business lists for it,
for scheduled jobs and for ghosts separately, below the product's own
scopes. An act of a verb not granted is refused before anything is reserved
or sent: the stand-in product never hears of it.

    python3 -m unittest discover -s broker/tests -p test_verb_grants.py -v
"""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import test_acts  # noqa: E402
from test_acts import BOOST, PROMPT, config  # noqa: E402

DELETE = {
    "name": "delete_asset", "tool": "delete_asset", "connection": "studio",
    "fields": {"asset_id": {"type": "id", "required": True}},
    "answer": {"keys": [], "types": {"asset_id": {"type": "id"}}},
    "result": {"id": "asset_id"},
    "cost": {"per_call": 0},
}
GHOST = "ghost/412.1"
JOB = "schedule/trend-watch/101"


def setUpModule():
    test_acts.setUpModule()


def granted(grants, **changes) -> dict:
    data = config(outward_switch="on", verb_grants=grants, **changes)
    data["businesses"]["example"]["acts"].append(copy.deepcopy(DELETE))
    return data


class Studio(test_acts.FakeStudio):
    """The stand-in product, which also deletes an asset."""

    def __call__(self, method, url, headers, body, timeout):
        sent = json.loads(body)
        if sent.get("method") == "tools/call" and sent["params"]["name"] == "delete_asset":
            self.calls.append((url, dict(headers), body))
            answer = {"asset_id": sent["params"]["arguments"]["asset_id"]}
            return self.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(answer)}], "structuredContent": answer})
        return super().__call__(method, url, headers, body, timeout)


class Grants(unittest.TestCase):
    """The acts tests' desk and ledger (test_acts.Desk's helpers, not its tests)."""
    make, act, ledger_text = test_acts.Desk.make, test_acts.Desk.act, test_acts.Desk.ledger_text

    def setUp(self):
        test_acts.Desk.setUp(self)
        self.studio = Studio()
        self.desk = self.make(config())

    def act_as(self, who, name="make_video", n=1, **arguments):
        return self.act(name=name, key=f"{who}/{n}", who=who, **(arguments or {"prompt": PROMPT, "aspect": "9:16"}))

    def test_a_verb_not_granted_is_refused_and_never_reaches_the_product(self):
        self.desk = self.make(granted({"studio": ["read", "create"], "cli": ["create"]}))
        refused = self.act_as(JOB, name="delete_asset", asset_id="9001")
        self.assertEqual((refused["result"], refused["why"]), ("refused", "verb_not_granted:studio:delete"))
        boost = self.act_as(JOB, name="boost_post", n=2, post_id="77")
        self.assertEqual(boost["why"], "verb_not_granted:studio:send", "the outward switch is on; the verb is still not granted")
        self.assertEqual(self.studio.tools(), [], "nothing was sent")
        self.assertNotIn('"t":"reserve"', self.ledger_text(), "nothing was held")
        self.assertIn('"why":"verb_not_granted"', self.ledger_text(), "each refusal is in the ledger")
        made = self.act_as(JOB, n=3)
        self.assertEqual(made["result"], "made", "a granted verb runs as before")
        self.assertEqual(self.studio.tools(), ["generate_video"])

    def test_jobs_and_ghosts_are_granted_apart(self):
        self.desk = self.make(granted({"studio": {"jobs": ["create", "delete"], "ghosts": ["create"]}}))
        self.assertEqual(self.act_as(GHOST, name="delete_asset", asset_id="9001")["why"], "verb_not_granted:studio:delete")
        self.assertEqual(self.act_as(GHOST, n=2)["result"], "made")
        self.assertEqual(self.act_as(JOB, name="delete_asset", n=3, asset_id="9001")["result"], "made")
        self.assertEqual(self.studio.tools(), ["generate_video", "delete_asset"])

    def test_a_connection_the_map_does_not_name_does_nothing(self):
        self.desk = self.make(granted({"studio": ["create"]}))
        image = self.act_as(JOB, name="make_image", prompt=PROMPT)
        self.assertEqual(image["why"], "verb_not_granted:cli:create")
        self.assertFalse([url for url, _h, _b in self.studio.calls if url.startswith(test_acts.STUDIO_API)], "not even the quote")

    def test_without_the_map_every_listed_act_runs_as_before_and_the_catalog_says_each_verb(self):
        data = config(outward_switch="on")
        data["businesses"]["example"]["acts"].append(copy.deepcopy(DELETE))
        self.desk = self.make(data)
        self.assertEqual(self.act_as(JOB, name="delete_asset", asset_id="9001")["result"], "made")
        listed = {entry["act"]: entry["verb"] for entry in self.desk.catalog("example")["acts"]}
        self.assertEqual(listed, {"make_video": "create", "make_image": "create", "draft_in_calendar": "create", "boost_post": "send",
                                  "delete_asset": "delete"})
        self.assertNotIn("verb_grants", self.desk.catalog("example"))

    def test_the_catalog_shows_the_grants(self):
        self.desk = self.make(granted({"studio": {"jobs": ["create", "read"], "ghosts": ["read"]}}))
        self.assertEqual(self.desk.catalog("example")["verb_grants"], {"studio": {"jobs": ["read", "create"], "ghosts": ["read"]}})

    def test_a_google_act_is_held_to_its_verb_and_an_outward_share_is_a_send(self):
        data = granted({"google": ["create", "update"]}, connection_switches={"google": "on", "studio": "on", "cli": "on"})
        data["businesses"]["example"]["acts"] += [{"name": "file_trash", "via": "google"}, {"name": "doc_create", "via": "google"},
                                                  {"name": "share", "via": "google"}]
        self.desk = self.make(data)
        performed = []

        def perform():
            performed.append(1)
            return "doc1", None, "ok"
        trash = self.desk.external("example", "file_trash", "ghost/412.1/t1", GHOST, False, perform)
        self.assertEqual(trash["why"], "verb_not_granted:google:delete")
        share = self.desk.external("example", "share", "ghost/412.1/t2", GHOST, True, perform)
        self.assertEqual(share["why"], "verb_not_granted:google:send")
        self.assertEqual(performed, [], "neither was carried out")
        self.assertEqual(self.desk.external("example", "doc_create", "ghost/412.1/t3", GHOST, False, perform)["result"], "made")


class Configuration(unittest.TestCase):
    def parse(self, data):
        return admin.parse_admin_config(json.dumps(data), {"example"})

    def test_the_map_is_held_to_its_shape(self):
        for grants, said in (({"studio": ["read", "erase"]}, "verbs, once each"),
                             ({"studio": ["read", "read"]}, "verbs, once each"),
                             ({"nowhere": ["read"]}, "is not one of"),
                             ({"studio": {"jobs": ["read"], "people": ["read"]}}, "a list of verbs, or"),
                             (["studio"], "maps each of")):
            with self.subTest(grants=grants):
                with self.assertRaisesRegex(admin.AdminConfigError, said):
                    self.parse(config(verb_grants=grants))

    def test_an_act_says_its_verb_and_cannot_hide_a_send_or_a_read(self):
        data = config(verb_grants={"studio": ["create"]})
        data["businesses"]["example"]["acts"].append({**copy.deepcopy(DELETE), "name": "frobnicate", "tool": "frobnicate"})
        with self.assertRaisesRegex(admin.AdminConfigError, "does not say what it does"):
            self.parse(data)
        data["businesses"]["example"]["acts"][-1]["verb"] = "update"
        self.assertEqual(self.parse(data)["example"].acts.acts["frobnicate"].verb, "update")
        data["businesses"]["example"]["acts"][-1]["verb"] = "smash"
        with self.assertRaisesRegex(admin.AdminConfigError, "verb` is one of"):
            self.parse(data)
        data = config()
        data["businesses"]["example"]["acts"][3] = {**copy.deepcopy(BOOST), "verb": "create"}
        with self.assertRaisesRegex(admin.AdminConfigError, "goes outward: its verb is send"):
            self.parse(data)

    def test_names_say_their_verbs(self):
        for tool, verb in (("generate_video", "create"), ("draft_post", "create"), ("delete_asset", "delete"), ("remove_tag", "delete"),
                           ("label_thread", "label"), ("archive_thread", "archive"), ("get_lifecycle_message", "read"),
                           ("update_deal", "update"), ("hold_email", "update"), ("frobnicate", "")):
            self.assertEqual(acts.verb_of(tool), verb, tool)
        self.assertEqual(acts.verb_of("publish_post", outward=True), "send")
        self.assertEqual(acts.verb_of("delete_preview", read_only=True), "read")


if __name__ == "__main__":
    unittest.main()
