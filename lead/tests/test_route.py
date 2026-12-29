"""Routing a turn of the owner's thread to a space (lead/route.py; docs/lead.md,
"Routing a turn"; orchestrator design P1-3): explicit wins with no model call,
two readings compared by code, a split or an unsure turn asks.

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
import route  # noqa: E402
from test_lead import INTAKE_TOKEN, HttpCase  # noqa: E402

ROUTE = {
    "spaces": [
        {"key": "bromigos", "name": "Bromigos", "aliases": ["bromigos-org"],
         "projects": [{"name": "bromigOS", "words": ["hyprland", "wallpaper", "iso"]}, {"name": "brodec", "words": ["messenger", "watch"]},
                      "lab-infra"],
         "repos": ["agents", "platform"], "people": ["Nick", "Louie"]},
        {"key": "northwind", "name": "NORTHWIND", "aliases": ["northwind.ai"], "projects": [{"name": "site", "words": ["trial", "pricing", "signup"]}],
         "people": ["Nick"]},
        {"key": "personal", "name": "Personal", "projects": ["Ideas"]},
    ],
}


def reading(space, confidence=0.9, kind="request", project=None, why="it names it"):
    return json.dumps({"space": space, "project": project, "kind": kind, "confidence": confidence, "why": why})


class FakeGateway:
    """The two models: `answers[text] = (local, frontier)`; None is no answer."""

    def __init__(self):
        self.answers, self.calls = {}, []

    def _text(self, user):
        return user.split("-----\n", 1)[1].rsplit("\n-----", 1)[0]

    def chat(self, model, system, user, max_tokens=1200):
        self.calls.append(("local", system, user))
        return self.answers.get(self._text(user), (None, None))[0]

    def respond(self, instructions, user, *, intake_id="", purpose=""):
        self.calls.append(("frontier", instructions, user))
        return self.answers.get(self._text(user), (None, None))[1]

    def chat_answered(self):
        return "hive"

    def answered(self):
        # The stand-in's frontier is another family than the local model's (lead.Gateway.answered, families.py).
        return ("gpt-6.2-sol", "chatgpt/gpt-6.2-sol")


def router(gateway, config=None):
    return route.Router(route.parse_config(config or ROUTE), gateway, "hive", lead, prompt="Spaces: @SPACES@ Keys: @KEYS@")


# (what he wrote, the local reading, the frontier reading, where it goes or "ask", kind, intake)
LABELLED = [
    ("NORTHWIND: the trial email says 'freee'", None, None, "northwind", "request", True),
    ("bromigos, ship the watch face", None, None, "bromigos", "request", True),
    ("for personal: book the dentist on Friday", None, None, "personal", "request", True),
    ("Northwind - the pricing page is slow", None, None, "northwind", "request", True),
    ("the trial email says 'freee'", reading("northwind", 0.9, project="site"), reading("northwind", 0.85, project="site"), "northwind", "request", True),
    ("fix the hyprland wallpaper flicker", reading("bromigos", project="bromigOS"), reading("bromigos", 0.95, project="bromigOS"), "bromigos",
     "request", True),
    ("the watch app crashes when it starts", reading("bromigos", 0.8, project="brodec"), reading("bromigos", 0.9, project="brodec"), "bromigos",
     "request", True),
    ("remind me to renew my passport", reading("personal", 0.8), reading("personal", 0.9), "personal", "request", True),
    ("how is the trial funnel doing?", reading("northwind", 0.9, kind="question"), reading("northwind", 0.9, kind="question"), "northwind", "question", False),
    ("what if ghosts painted their own avatars someday", reading("bromigos", 0.6, kind="idea"), reading("personal", 0.5, kind="idea"), "personal",
     "idea", True),
    ("add a dark mode to the signup page", reading("northwind", 0.8, kind="statement"), reading("northwind", 0.9), "northwind", "request", True),
    ("the desktop ISO build is red again", reading("bromigos", 0.9, project="bromigOS"), reading("bromigos", 0.9), "bromigos", "request", True),
    ("Louie says the onboarding copy reads oddly", reading("northwind", 0.75), reading("northwind", 0.8, project="site"), "northwind", "request", True),
    ("roll the new CI node playbook out", reading("bromigos", 0.8, project="lab-infra"), reading("bromigos", 0.9, project="lab-infra"), "bromigos",
     "request", True),
    ("renew the car registration before March", reading("personal", 0.9), reading("personal", 0.95), "personal", "request", True),
    ("how is work flowing this week on the desktop?", reading("bromigos", 0.9, kind="question"), reading("bromigos", 0.8, kind="question"),
     "bromigos", "question", False),
    ("the price toggle hides below the fold", reading("northwind", 0.9, project="site"), reading("northwind", 0.9, project="pricing page"), "northwind",
     "request", True),
    ("port that fix over to the other one", reading("bromigos", 0.8), reading("northwind", 0.8), "ask", None, None),
    ("fix the footer", reading("northwind", 0.5), reading("northwind", 0.9), "ask", None, None),
    ("and the header too", reading("bromigos", 0.9), None, "ask", None, None),
]


class Labelled(unittest.TestCase):
    def test_twenty_labelled_phrases_route_right_or_ask(self):
        gateway = FakeGateway()
        for text, local, frontier, _want, _kind, _intake in LABELLED:
            gateway.answers[text] = (local, frontier)
        r = router(gateway)
        right = asked = 0
        for text, _local, _frontier, want, kind, intake in LABELLED:
            got = r.route(text)
            if want == "ask":
                self.assertEqual(got["decision"], "ask", text)
                asked += 1
                continue
            self.assertEqual((got["decision"], got["space"], got["kind"], got["intake"]), ("route", want, kind, intake), text)
            self.assertEqual(got["line"], f"Routed to {got['name']}: {got['why']} (/company to change)")
            right += 1
        self.assertEqual(len(LABELLED), 20)
        self.assertGreaterEqual(right, 17)
        self.assertEqual(right + asked, 20, "every phrase routed right or asked")

    def test_a_prefix_wins_with_no_model_call(self):
        gateway = FakeGateway()
        r = router(gateway)
        for text, want in (("NORTHWIND: copy the bromigos footer", "northwind"), ("northwind.ai, fix it", "northwind"), ("For Bromigos - the build", "bromigos"),
                           ("bromigos-org: the runners", "bromigos"), ("\n  Personal: the dentist", "personal")):
            got = r.route(text)
            self.assertEqual((got["space"], got["by"]), (want, "prefix"), text)
        self.assertEqual(gateway.calls, [], "explicit words need no reading")
        # Not a prefix: the name inside a word, or later in the line.
        self.assertIsNone(route.prefixed("northwindbot: is down", route.parse_config(ROUTE).spaces))
        self.assertIsNone(route.prefixed("tell NORTHWIND: hi", route.parse_config(ROUTE).spaces))

    def test_a_pinned_thread_wins_too(self):
        gateway = FakeGateway()
        got = router(gateway).route("whatever he writes", pinned="northwind")
        self.assertEqual((got["space"], got["by"]), ("northwind", "pinned"))
        self.assertEqual(gateway.calls, [])

    def test_a_split_turn_asks_with_the_spaces_as_choices(self):
        gateway = FakeGateway()
        gateway.answers["port it"] = (reading("bromigos", project="bromigOS"), reading("northwind", project="site"))
        got = router(gateway).route("port it")
        self.assertEqual(got["decision"], "ask")
        self.assertEqual([c["label"] for c in got["choices"]], ["Bromigos · bromigOS", "NORTHWIND · site", "Personal"])
        self.assertEqual(got["question"], "Which is this for: (1) Bromigos · bromigOS (2) NORTHWIND · site (3) Personal?")

    def test_only_the_spaces_he_belongs_to_are_candidates(self):
        gateway = FakeGateway()
        gateway.answers["the trial email"] = (reading("northwind"), reading("northwind"))
        got = router(gateway).route("the trial email", spaces=["bromigos", "personal"])
        # A reading that names a space outside the list is no reading: asked, among the two.
        self.assertEqual((got["decision"], [c["space"] for c in got["choices"]]), ("ask", ["bromigos", "personal"]))
        self.assertNotIn("northwind", gateway.calls[0][1], "a space he isn't in is not described to the models")
        got = router(gateway).route("NORTHWIND: the trial email", spaces=["bromigos"])
        self.assertEqual((got["space"], got["by"]), ("bromigos", "only"))
        self.assertEqual(router(gateway).route("x", spaces=["acme"])["decision"], "none")

    def test_the_readings_get_configuration_only_and_the_text_as_data(self):
        gateway = FakeGateway()
        secret = "gh" + "p_" + "A1b2C3d4" * 5
        router(gateway).route(f"fix it with {secret}")
        (_, system, user), _ = gateway.calls
        self.assertIn('"name": "bromigOS"', system)
        self.assertIn("hyprland", system)
        self.assertNotIn(secret, user, "redacted before a model sees it")
        self.assertIn("BEGIN OWNER MESSAGE", user)

    def test_strict_readings(self):
        spaces = route.parse_config(ROUTE).spaces
        for bad in ('{"space": "northwind"}', reading("acme"), reading("northwind", 1.5), reading("northwind", kind="order"),
                    '<think>x</think>' + reading("northwind"), reading("northwind") + " sure", json.dumps({"space": "northwind", "project": None, "kind": "request",
                                                                                                  "confidence": True, "why": "x"})):
            self.assertIsNone(route.parse_reading(bad, spaces, lead), bad)
        self.assertEqual(route.parse_reading(reading("northwind", project="nope"), spaces, lead)["project"], None)
        self.assertEqual(route.parse_reading(reading("northwind", project="SITE"), spaces, lead)["project"], "site")

    def test_the_config_is_strict(self):
        for bad in ({}, {"spaces": []}, {"spaces": [{"key": "Bad Key", "name": "x"}]}, {"spaces": [{"key": "a", "name": "A", "extra": 1}]},
                    {"spaces": [{"key": "a", "name": "A"}, {"key": "b", "name": "a"}]}, {"spaces": [{"key": "a", "name": "A"}], "seconds": 600},
                    {"spaces": [{"key": "a", "name": "A", "projects": [{"name": 3}]}]}):
            with self.assertRaises(route.ConfigError, msg=bad):
                route.parse_config(bad)


class Http(HttpCase):
    def setUp(self):
        super().setUp()

    def settings_dict(self, **changes):
        return super().settings_dict(route=ROUTE, **changes)

    def test_the_route_answers_with_the_bridges_token(self):
        self.frontier = lambda model, body: (200, reading("northwind", project="site"))
        self.local = lambda body: (200, reading("northwind", 0.8))
        status, answer = self.call("POST", "/v1/route", {"text": "the trial email says freee", "spaces": ["bromigos", "northwind"]})
        self.assertEqual(status, 200)
        self.assertEqual((answer["schema"], answer["decision"], answer["space"], answer["intake"]), (1, "route", "northwind", True))
        self.assertEqual(self.taken, [], "routing files nothing")
        self.assertEqual(self.call("POST", "/v1/route", {"text": "NORTHWIND: x"}, token="wrong-" + "w" * 40), (403, {"error": "forbidden"}))
        for bad in ({"text": ""}, {"text": "x", "extra": 1}, {"text": "x", "spaces": ["Bad"]}, b"not json"):
            self.assertEqual(self.call("POST", "/v1/route", bad)[0], 400, bad)
        self.assertEqual(self.call("POST", "/v1/route", length=route.MAX_BODY_BYTES + 1)[0], 413)
        self.assertTrue(any(e.get("event") == "route" for e in map(json.loads, self.lines)))

    def test_no_route_without_its_settings(self):
        plain = self.make(lead.parse_settings(json.dumps(HttpCase.settings_dict(self))))
        self.assertIsNone(plain.router)


class NoRouteHere(HttpCase):
    def test_a_lead_without_spaces_has_no_route(self):
        self.assertEqual(self.call("POST", "/v1/route", {"text": "NORTHWIND: x"})[0], 404)
        self.assertEqual(INTAKE_TOKEN[:6], "intake")


if __name__ == "__main__":
    unittest.main()
