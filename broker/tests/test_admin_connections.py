"""A second connection to a business's admin system (admin.py, docs/admin.md "More than one
connection"): its own client and scopes, its own login and MCP session, the queries that name it.
And a company's funnel_health through it: aggregates only (counts, rates, flags, page and source
names), a small count as "<3", a company's own explanations dropped inside the broker, anything
row-level or personal refused whole. A stand-in admin server; nothing real is called.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import test_admin  # noqa: E402
import test_broker  # noqa: E402
from test_admin import MCP_URL, TOKEN_URL  # noqa: E402
from test_broker import Case, sign  # noqa: E402
from test_observe import observe_claims  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "funnel_health_query.json"), encoding="utf-8") as _f:
    FUNNEL = json.load(_f)
CONFIG = copy.deepcopy(test_admin.CONFIG)
CONFIG["businesses"]["example"]["connections"] = {"funnel": {"scopes": ["marketing.view", "analytics.funnel_health.view"]}}
CONFIG["businesses"]["example"]["queries"].append(dict(FUNNEL, any_job=True))
MAIN, SECOND = ("client-id-main", "secret-main-" + "m" * 30), ("client-id-funnel", "secret-funnel-" + "f" * 30)


def answer() -> dict:
    """funnel_health's answer as a company's admin MCP gives it (src/lib/marketing/funnel-health.ts)."""
    url = "https://admin.acme.example/marketing/funnels?window=7"
    cells = {"signUps": 41, "firstCreations": 12, "trials": "<3", "paid": 0, "madeSomethingPct": 29.3, "paidPct": None}
    return {
        "window": {"days": 7, "current": {"from": "2026-11-23", "to": "2026-11-29"}, "previous": {"from": "2026-11-16", "to": "2026-11-22"},
                   "timeZone": "America/Los_Angeles", "means": "funnel: full Pacific days ending yesterday ..."},
        "excluded": "Sign-ups ... are acme-api's real customers ...", "privacy": "Counts and rates only ...",
        "funnel": {"steps": [{"step": "visits", "label": "Site visits", "value": 9120, "ofStepBeforePct": None, "previous": 8800,
                              "previousOfStepBeforePct": None, "change": {"absolute": 320, "pct": 3.6}},
                             {"step": "paid", "label": "Paid (new paying customers)", "value": 2, "ofStepBeforePct": 4.9, "previous": 5,
                              "previousOfStepBeforePct": 9.1, "change": {"absolute": -3, "pct": -60.0}}],
                   "visitToPaidPct": {"current": 0.02, "previous": 0.06}, "trialsStarted": {"current": 7, "previous": None},
                   "sources": {"visits": "Google Analytics sessions ...", "paid": "the same as sign-ups ..."},
                   "stepsMean": "Each step counts its own moment ...", "notes": ["Visits cover 6 of the 7 days ..."], "asOf": "2026-11-30T18:00:00.000Z", "url": url},
        "segments": {
            "landingPages": {"window": {"from": "2026-11-24", "to": "2026-11-30", "means": "The 7 days ending today ..."}, "source": "Analytics > Traffic's landing report",
                             "pagesWithVisits": 87, "rows": [{"page": "/pricing", "visitors": 640, "sessions": 702, "signUps": "<3", "firstCreations": 0,
                                                              "trials": 0, "purchases": 0, "signUpsPerVisitorPct": None},
                                                             {"page": "(other)", "visitors": "<3", "sessions": "<3", "signUps": 0, "firstCreations": 0,
                                                              "trials": 0, "purchases": 0, "signUpsPerVisitorPct": None}],
                             "cut": "Google Analytics returned 50 of 87 landing pages.", "url": url},
            "bySource": {"window": {"cohorts": {"from": "2026-11-24", "to": "2026-11-30", "computedAt": "2026-11-30T17:00:00Z"}, "visits": None},
                         "means": "Sign-ups ... by the first and the last tagged link ...", "rows": [{"source": "instagram", "visits": 2100, "firstTouch": cells, "lastTouch": cells}],
                         "noRecordedTouch": {"signUps": 9, "paid": 0}, "url": url},
            "instagram": {"byMedium": [{"medium": "comment_dm", "visits": 300, "firstTouch": cells, "lastTouch": cells}],
                          "byCampaign": [{"campaign": "(not set)", "visits": None, "firstTouch": cells, "lastTouch": cells}], "means": "Instagram only ..."},
            "commentToDm": {"window": {"sendsAndVisits": {"from": "2026-11-24", "to": "2026-11-30"}, "signUps": None}, "means": "dmsSent: private replies ...",
                            "rows": [{"rule": "Free preset", "utmCampaign": "free_preset", "on": True, "dmsSent": 120, "visits": 0,
                                      "visitsNote": "The link goes to a page Google Analytics may not see ...", "signUps": 0, "madeSomething": 0, "paid": 0}],
                            "url": url}},
        "clickHealth": {"window": {"from": "2026-11-24", "to": "2026-11-30", "means": "The 7 days ending today ..."},
                        "ctas": [{"cta": "pricing_plans", "label": "Pricing page plan buttons (plan-cta-*)", "reported": True, "seen": 410, "clicked": 0,
                                  "peopleAtMost": 380, "clickRatePct": 0.0, "buttons": [{"button": "plan-cta-pro", "seen": 200, "clicked": 0, "clickRatePct": 0.0}]}],
                        "ctasMean": "seen: times the button came into view ...", "pricingPageViews": {"views": 702, "window": {"from": "2026-11-24", "to": "2026-11-30"},
                                                                                                         "source": "Analytics > Traffic's pages report"},
                        "prompts": [{"prompt": "Trial offer", "id": "trial_offer", "shown": 300, "people": 250, "taken": 0, "closed": 120,
                                     "takeRatePct": 0.0, "closeRatePct": 40.0, "tooFewToRead": False}], "url": url},
        "flags": [{"id": "cta_zero_clicks:pricing_plans", "severity": "alert", "message": "Pricing page plan buttons were seen 410 times and clicked 0 times.",
                   "evidence": {"views": 410, "clicks": 0}, "threshold": {"minViews": 30}, "url": url},
                  {"id": "landing_no_signups:/pricing", "severity": "warn", "message": "/pricing had 640 visitors and 0 sign-ups.",
                   "evidence": {"page": "/pricing", "visitors": 640, "signUps": 0}, "threshold": {"minVisitors": 100}, "url": url}],
        "thresholds": {"stepDropWarn": 0.3, "stepDropAlert": 0.5, "stepDropMinPrevious": 10, "ctaMinViews": 30, "pricingMinPageViews": 30,
                       "landingMinVisitors": 100, "instagramMinSessions": 50, "dmMinSent": 10, "promptMinShown": 100, "paidZeroMinSignUps": 10, "staleHours": 26},
        "unavailable": [{"section": "segments.bySource", "source": "acme-api's campaign cohorts", "reason": "could not be read (timeout)"}],
        "asOf": "2026-11-30T18:54:12.345Z", "url": url,
    }


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FunnelAdmin(test_admin.FakeAdmin):
    """The stand-in, with a token per client (so a test can tell which connection called what) and
    funnel_health."""

    def __init__(self):
        super().__init__()
        self.answers["funnel_health"] = answer()
        self.tokens = {}

    def __call__(self, method, url, headers, body, timeout):
        if url == TOKEN_URL:
            self.calls.append((method, url, dict(headers), body))
            self.issued += 1
            client = base64.b64decode(headers["Authorization"].split(" ", 1)[1]).decode().split(":", 1)[0]
            if self.token_status != 200 or client not in self.allowed:
                return 401, {}, b'{"error": "invalid_client"}'
            token = f"opaque-token-{client}-" + "t" * 20
            self.tokens[token] = client
            return 200, {"Content-Type": "application/json"}, json.dumps({"access_token": token, "expires_in": 1800}).encode()
        sent = json.loads(body) if body else {}
        if sent.get("method") == "tools/call":
            # The client that called it: funnel_health only through the funnel client.
            client = self.tokens[headers["Authorization"].split(" ", 1)[1]]
            self.by_client.append((client, sent["params"]["name"]))
        return super().__call__(method, url, headers, body, timeout)


class Connections(Case):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for folder, (cid, secret) in (("example", MAIN), ("example@funnel", SECOND)):
            os.makedirs(os.path.join(self.tmp.name, folder))
            for name, value in (("client_id", cid), ("client_secret", secret)):
                with open(os.path.join(self.tmp.name, folder, name), "w") as handle:
                    handle.write(value + "\n")
        self.fake = FunnelAdmin()
        self.fake.allowed, self.fake.by_client = {MAIN[0], SECOND[0]}, []
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(CONFIG), {"example", "empty"}), self.tmp.name, send=self.fake,
                                            monotonic=lambda: self.mono)

    def read(self, body=b'{"schema": 1}'):
        self.now += 1
        token = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        status, payload = self.broker.handle("POST", "/v1/admin/read", {"authorization": f"Bearer {token}"}, "192.0.2.50", body)
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_each_connection_logs_in_with_its_own_client_and_scopes(self):
        status, got = self.read()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual({name: r["status"] for name, r in got["results"].items()}, {"comment_trends": "ok", "dm_rules": "ok", "funnel_health": "ok"})
        self.assertEqual(sorted(self.fake.by_client), [("client-id-funnel", "funnel_health"), ("client-id-main", "get_comment_trends"),
                                                       ("client-id-main", "list_dm_rules")])
        scopes = sorted(body.decode() for _m, url, _h, body in self.fake.calls if url == TOKEN_URL)
        self.assertEqual(scopes, ["grant_type=client_credentials&scope=marketing.view",
                                  "grant_type=client_credentials&scope=marketing.view+analytics.funnel_health.view"])
        self.assertNotIn(SECOND[1], json.dumps(self.lines))

    def test_a_connection_no_named_read_uses_is_never_logged_into(self):
        """A job that names `dm_rules` alone: the funnel client never logs in
        and funnel_health is never called."""
        status, got = self.read(b'{"schema": 1, "queries": ["dm_rules"]}')
        self.assertEqual((status, list(got["results"])), (200, ["dm_rules"]))
        self.assertEqual(self.fake.by_client, [("client-id-main", "list_dm_rules")])
        scopes = [body.decode() for _m, url, _h, body in self.fake.calls if url == TOKEN_URL]
        self.assertEqual(scopes, ["grant_type=client_credentials&scope=marketing.view"])
        # Named alone, funnel_health logs in with its own client only.
        self.broker.admin._tokens.clear()
        self.fake.calls.clear()
        self.fake.by_client.clear()
        status, got = self.read(b'{"schema": 1, "queries": ["funnel_health"]}')
        self.assertEqual(got["results"]["funnel_health"]["status"], "ok")
        self.assertEqual(self.fake.by_client, [("client-id-funnel", "funnel_health")])
        self.assertEqual(len([c for c in self.fake.calls if c[1] == TOKEN_URL]), 1)

    def test_a_connection_that_cannot_log_in_fails_its_own_queries_only(self):
        self.fake.allowed = {MAIN[0]}
        status, got = self.read()
        self.assertEqual(status, 200)
        self.assertEqual(got["results"]["funnel_health"], {"status": "failed", "why": "token_refused"})
        self.assertEqual(got["results"]["comment_trends"]["status"], "ok")
        os.remove(os.path.join(self.tmp.name, "example@funnel", "client_secret"))
        self.broker.admin._tokens.clear()
        self.assertEqual(self.read()[1]["results"]["funnel_health"], {"status": "failed", "why": "no_credentials"})

    def test_funnel_health_passes_as_aggregates_and_the_explanations_stay_in_the_broker(self):
        data = self.read()[1]["results"]["funnel_health"]["data"]
        text = json.dumps(data)
        for dropped in ("means", "excluded", "privacy", "stepsMean", "notes", "cut", "ctasMean", "visitsNote", "reason", '"sources"'):
            self.assertNotIn(dropped, text, dropped)
        self.assertEqual(data["funnel"]["steps"][1]["value"], 2)
        self.assertEqual(data["segments"]["landingPages"]["rows"][0]["signUps"], "<3", "a small count stays a small count")
        self.assertEqual([f["id"] for f in data["flags"]], ["cta_zero_clicks:pricing_plans", "landing_no_signups:/pricing"])
        self.assertEqual(data["unavailable"], [{"section": "segments.bySource", "source": "acme-api's campaign cohorts"}])

    def test_anything_row_level_or_personal_refuses_the_whole_answer(self):
        cases = [
            (["segments", "landingPages", "rows", 0], "email", "jane@example.com"),                      # a field it does not name
            (["segments", "landingPages", "rows", 0], "visitors", "two"),                                 # a cell that is not a count or "<3"
            (["clickHealth", "ctas", 0], "label", "x" * 201),                                            # longer than a company's own label
            (["flags", 0], "url", "https://evil.example/track?u=jane"),                                  # a link off the console
            (["segments", "bySource", "rows", 0], "source", "jane " * 90),                                  # longer than a source name may be
            (["unavailable", 0], "row", {"email": "jane@example.com"}),                                  # a row it does not name
            (["funnel", "steps", 0], "step", "jane"),                                                    # a step it does not know
        ]
        for path, key, value in cases:
            bad = answer()
            node = bad
            for p in path:
                node = node[p]
            node[key] = value
            self.fake.answers["funnel_health"] = bad
            got = self.read()[1]["results"]["funnel_health"]
            self.assertEqual(got["status"], "refused", (key, value))
            self.assertNotIn("jane", json.dumps(got).lower())
            self.assertNotIn("jane", json.dumps(self.lines).lower(), "the log has the path, never the value")

    def test_the_configuration_is_strict_about_connections(self):
        for change in ({"connections": {"Funnel": {"scopes": ["x"]}}}, {"connections": {"funnel": {"scopes": []}}},
                       {"connections": {"funnel": {"scopes": ["x"], "token_url": "https://other"}}},
                       {"connections": {"funnel": {"scopes": ["x"], "password": "x"}}}, {"connections": {"funnel": {"auth": "cookie", "scopes": ["x"]}}},
                       {"connections": {"funnel": {"scopes": ["x"], "mcp_url": "http://elsewhere.example/mcp"}}}):
            cfg = copy.deepcopy(CONFIG)
            cfg["businesses"]["example"].update(change)
            with self.assertRaises(admin.AdminConfigError, msg=change):
                admin.parse_admin_config(json.dumps(cfg), {"example"})
        cfg = copy.deepcopy(CONFIG)
        cfg["businesses"]["example"]["queries"][-1]["connection"] = "nope"
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(cfg), {"example"})


if __name__ == "__main__":
    unittest.main()
