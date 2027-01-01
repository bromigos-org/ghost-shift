"""A company that has no forge: nothing changes for it.

Every company's broker runs one image (lab-infra helm/agent-broker), so what
is built for the company whose repositories move to the lab's own forge is in
the others' brokers too. Theirs name no `forge`, no `tick`, no room and no
chain in their configuration, and their engine may be an older copy, which
never says where its repositories live (homes.py). For such a company:

  * its tick, its session run and its work run get what they got on
    21 December 2026, before the first piece of the move: THEN was read from
    that day's code (commit 19468e74) by this file's own `answers`;
  * a token a forge signed is nobody's, on every route;
  * a run's grant is that day's, whether its tick never said where its
    repositories live or says they are all at GitHub.

A route added since is not in THEN, and may answer whatever it likes. A route
of THEN that answers otherwise fails here: if that is meant, say in the
change what an older engine gets, then change the line.

Run: python3 -m unittest discover -s broker/tests -p 'test_no_forge.py' -v
"""

import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
import test_egress  # noqa: E402
from test_broker import AUDIENCE, KEYS, NOW, claims, sessions_claims, sign, tick_claims  # noqa: E402

FORGE = "https://forge.example.invalid/api/actions"
WHO = {"tick": tick_claims, "session run": sessions_claims, "work run": claims}
# {route: "<tick>/<session run>/<work run>"}: the status of an empty POST, or of a GET where the route takes no POST.
THEN = {"/v1/admin/act": "400/403/403", "/v1/admin/fingerprint": "400/403/403", "/v1/admin/propose": "400/403/403", "/v1/admin/read": "403/403/403",
        "/v1/admin/spend": "400/403/403", "/v1/cache/commit": "404/404/404", "/v1/cache/lookup": "404/404/404", "/v1/cache/status": "404/404/404",
        "/v1/cache/upload": "404/404/404", "/v1/capabilities": "403/403/403", "/v1/controller/token": "404/404/404", "/v1/desk/call": "404/404/404",
        "/v1/desk/end": "404/404/404", "/v1/desk/finished": "404/404/404", "/v1/desk/lease": "404/404/404", "/v1/desk/offer": "404/404/404", "/v1/desk/profile": "404/404/404",
        "/v1/desk/prepared": "404/404/404", "/v1/desk/renew": "404/404/404", "/v1/desk/results": "400/403/403", "/v1/desk/state": "404/404/404",
        "/v1/desk/tickets": "200/403/403", "/v1/events/results": "400/403/403", "/v1/events/tickets": "200/403/403", "/v1/feed": "400/403/403",
        "/v1/forge/checks": "404/404/404", "/v1/forge/pull": "404/404/404", "/v1/google/calendar": "404/404/403", "/v1/google/read": "403/403/403",
        "/v1/holds": "400/403/403", "/v1/hub/mirror": "404/403/403", "/v1/lab-pins/token": "404/404/404", "/v1/lead/pending": "200/403/403",
        "/v1/lead/ready": "400/403/403", "/v1/lead/results": "400/403/403", "/v1/linear/create": "404/403/403", "/v1/linear/index": "404/404/403",
        "/v1/linear/items": "404/403/403", "/v1/linear/meeting": "403/403/403", "/v1/linear/snapshot": "403/403/403",
        "/v1/linear/updates": "404/403/403", "/v1/meet/calls": "200/403/403", "/v1/meet/results": "400/403/403", "/v1/observe": "404/404/404",
        "/v1/plane/create": "404/403/403", "/v1/plane/index": "404/404/403", "/v1/plane/item": "404/403/403", "/v1/plane/items": "404/403/403",
        "/v1/plane/known": "404/403/403", "/v1/plane/meeting": "403/403/403", "/v1/plane/snapshot": "403/403/403",
        "/v1/plane/updates": "404/403/403", "/v1/redeem": "403/403/403", "/v1/schedule/digest": "403/403/403",
        "/v1/schedule/feedback": "403/403/403", "/v1/schedule/ticket": "403/403/403", "/v1/schedule/token": "403/403/403",
        "/v1/sessions/bus/checks": "404/404/404", "/v1/sessions/bus/pull-requests": "404/404/404", "/v1/sessions/choices": "404/404/404",
        "/v1/sessions/choices/outcome": "404/404/404", "/v1/sessions/diffs": "404/404/404", "/v1/sessions/edges": "404/404/404",
        "/v1/sessions/events": "404/404/404", "/v1/sessions/held": "404/404/404", "/v1/sessions/improving/read": "404/404/404",
        "/v1/sessions/job-posts": "404/404/404", "/v1/sessions/ledger": "404/404/404", "/v1/sessions/ledger/read": "404/404/404",
        "/v1/sessions/links": "404/404/404", "/v1/sessions/notes": "404/404/404", "/v1/sessions/plan-answers": "404/404/404",
        "/v1/sessions/plan-answers/read": "404/404/404", "/v1/sessions/questions": "404/404/404", "/v1/sessions/runs": "404/404/404",
        "/v1/sessions/runs/read": "404/404/404", "/v1/sessions/steers": "404/404/404", "/v1/sessions/work-posts": "404/404/404",
        "/v1/system/pending": "200/403/403", "/v1/system/reports": "400/403/403", "/v1/ticket": "403/403/403", "/v1/traces/costs": "403/403/403",
        "/v1/traces/scores": "403/403/403", "/v1/usage/outside": "403/403/403", "/v1/usage/paying": "403/403/403"}


def setUpModule():
    test_egress.setUpModule()
    if "forge" not in KEYS:
        KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)


def every_route() -> list:
    """Every route the broker's main port answers, read from its router."""
    with open(broker.__file__, encoding="utf-8") as handle:
        text = handle.read()
    start = text.index("    def handle(self, method", text.index("\nclass Broker:"))
    router = text[start:text.index("\n    def ", start + 10)]
    found = set(re.findall(r'"(/v1/[a-z/-]+)"', router))
    for name in re.findall(r"target (?:==|in) ((?:[a-z_]+\.)?[A-Z][A-Z_]+)", router):
        value = eval("broker." + name)  # noqa: S307  (a constant's name from our own source)
        found |= {value} if isinstance(value, str) else set(value)
    return sorted(found)


class NoForge(test_egress.EgressCase):
    def call(self, route, token) -> tuple:
        for method in ("POST", "GET"):
            answer = self.broker.handle(method, route, {"authorization": f"Bearer {token()}"}, "192.0.2.40", b"{}")
            if answer[0] != 405:
                return answer
        self.fail(f"{route} takes neither")

    def answers(self) -> dict:
        return {route: "/".join(str(self.call(route, lambda: sign(who()))[0]) for who in WHO.values()) for route in every_route()}

    def test_the_configuration_has_nothing_of_a_forge(self):
        example = self.settings.businesses[0]
        self.assertIsNone(getattr(example, "forge", None))
        self.assertEqual(getattr(getattr(example, "tick", None), "side", "github"), "github")
        self.assertIsNone(getattr(self.broker, "run_chain", None))
        self.assertEqual(getattr(self.broker, "forge_keys", {}), {})

    def test_every_route_answers_as_before_the_move(self):
        now = self.answers()
        self.assertGreater(len(THEN), 60)
        self.assertEqual({route: now.get(route, "gone") for route in THEN}, THEN)

    def test_a_forge_s_token_is_nobody_s(self):
        def token(issuer):
            return lambda: sign({**tick_claims(), "iss": issuer, "aud": AUDIENCE, "exp": NOW + 3595, "actor": "example-engine"}, key="forge", kid="forge-1")
        for route in every_route():
            got = self.call(route, token(FORGE))
            self.assertEqual(got, self.call(route, token("https://elsewhere.example.invalid")), route)
            self.assertFalse(200 <= got[0] < 300, route)

    def test_a_run_s_grant_is_as_before_the_move(self):
        self.broker.egress.homes = getattr(self.broker, "homes", None)
        for number, said in enumerate((None, {"app": "github", "site": "github"}), 1):
            if said is not None:
                if self.broker.egress.homes is None:
                    self.skipTest("this broker keeps no homes")
                self.assertIsNotNone(self.broker.homes.replace("example", said, 5, self.now))
            job = self.grant(run_id=f"77700{number}", repository="example-org/app", issue=12)["egress"]
            self.assertEqual(sorted(job), ["expires_at", "grant", "proxy"], said)
            status, run = self.resolve(job["grant"])
            self.assertEqual((status, sorted(run)), (200, ["attempt", "branches", "business", "expires_at", "github_token", "purpose", "push", "repository", "run", "token_expires_at"]), said)
            self.assertEqual((run["repository"], len(self.github.calls)), ("example-org/app", number), "GitHub's own token, asked for as ever")


if __name__ == "__main__":
    unittest.main()
