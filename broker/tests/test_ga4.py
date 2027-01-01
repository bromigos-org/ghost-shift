"""A company's Google Analytics, read-only, as named reports (admin.py
`via: ga4`; docs/admin.md, "Google Analytics"): the lab fixes each
report's dimensions, metrics and days; a job names reports like any admin
read; the company's Google Cloud service account reads with the read-only
analytics scope; a row counting fewer than three people never leaves the
broker.

    python3 -m unittest discover -s broker/tests -p test_ga4.py -v
"""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402

CONFIG = {
    "token_url": "https://admin.example/oauth/token", "mcp_url": "https://admin.example/mcp", "auth": "basic", "scopes": [],
    "connections": {"analytics": {"auth": "google", "property": "412345678"}},
    "queries": [
        {"name": "ga_channels", "via": "ga4", "connection": "analytics", "any_job": True,
         "report": {"dimensions": ["date", "sessionDefaultChannelGroup"], "metrics": ["sessions", "activeUsers", "bounceRate"], "days": 7, "limit": 50}},
        {"name": "ga_pages", "via": "ga4", "connection": "analytics", "audience": "owners",
         "report": {"dimensions": ["pagePath"], "metrics": ["screenPageViews", "activeUsers"]}},
    ]}

ANSWER = {
    "dimensionHeaders": [{"name": "date"}, {"name": "sessionDefaultChannelGroup"}],
    "metricHeaders": [{"name": "sessions", "type": "TYPE_INTEGER"}, {"name": "activeUsers", "type": "TYPE_INTEGER"},
                      {"name": "bounceRate", "type": "TYPE_FLOAT"}],
    "rows": [
        {"dimensionValues": [{"value": "20261208"}, {"value": "Organic Search"}],
         "metricValues": [{"value": "41"}, {"value": "37"}, {"value": "0.4123456"}]},
        # Two people: dropped inside the broker.
        {"dimensionValues": [{"value": "20261208"}, {"value": "Referral"}],
         "metricValues": [{"value": "5"}, {"value": "2"}, {"value": "0.2"}]},
        {"dimensionValues": [{"value": "20261209"}, {"value": "Direct"}],
         "metricValues": [{"value": "1"}, {"value": "1"}, {"value": "1"}]},
    ],
    "rowCount": 3}


def parse(config):
    return admin.parse_admin_config(json.dumps({"businesses": {"acme": config}}), {"acme"})


class Config(unittest.TestCase):
    def test_a_report_becomes_a_query_with_its_own_shape(self):
        site = parse(CONFIG)["acme"]
        query = site.queries[0]
        self.assertEqual((query.via, query.tool, query.arguments), ("ga4", admin.GA4_TOOL, {}))
        self.assertEqual(query.report, {"dimensions": ["date", "sessionDefaultChannelGroup"], "metrics": ["sessions", "activeUsers", "bounceRate"],
                                        "days": 7, "limit": 50})
        self.assertEqual(query.max_items, 50)
        self.assertEqual(query.types["sessionDefaultChannelGroup"]["type"], "own_text")
        self.assertNotIn("date", query.types)
        self.assertEqual(site.connections["analytics"].property, "412345678")
        self.assertEqual(admin.source_name(site, query), "analytics.ga_channels")

    def refused(self, change):
        config = copy.deepcopy(CONFIG)
        change(config)
        with self.assertRaises(admin.AdminConfigError) as caught:
            parse(config)
        return str(caught.exception)

    def test_no_free_form_query_and_no_custom_dimension(self):
        self.assertIn("standard", self.refused(lambda c: c["queries"][0]["report"].update(dimensions=["customUser:email"])))
        self.assertIn("sets no `tool`", self.refused(lambda c: c["queries"][0].update(tool="run_report")))
        self.assertIn("sets no `arguments`", self.refused(lambda c: c["queries"][0].update(arguments={"q": "x"})))
        self.assertIn("count of people", self.refused(lambda c: c["queries"][0]["report"].update(metrics=["bounceRate"])))
        self.assertIn("days", self.refused(lambda c: c["queries"][0]["report"].update(days=400)))
        self.assertIn("unknown key", self.refused(lambda c: c["queries"][0]["report"].update(filter="x")))

    def test_the_connection_is_a_property_number_and_never_for_an_act_or_another_read(self):
        self.assertIn("Google Analytics connection", self.refused(lambda c: c["connections"]["analytics"].update(scopes=["x"])))
        self.assertIn("Google Analytics connection", self.refused(lambda c: c["connections"]["analytics"].update(property="G-ABC")))
        self.assertIn("for `via: ga4` reads alone", self.refused(lambda c: c["queries"].append(
            {"name": "other", "tool": "other", "connection": "analytics", "shape": {"keys": ["n"]}})))


class Reading(unittest.TestCase):
    def setUp(self):
        self.calls, self.scopes, self.answer, self.status = [], [], ANSWER, 200
        self.desk = admin.AdminDesk(parse(CONFIG), "", send=self.send)
        self.desk.google_token = self.token

    def token(self, business, scope):
        self.scopes.append((business, scope))
        return "ya29.opaque"

    def send(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), json.loads(body)))
        return self.status, {}, json.dumps(self.answer).encode()

    def test_a_job_that_names_none_reads_the_reports_for_every_job_and_small_rows_never_leave(self):
        result = self.desk.read("acme")
        self.assertEqual(list(result), ["ga_channels"], "the owners' report is never read for a job that names none")
        data = result["ga_channels"]["data"]
        self.assertEqual(result["ga_channels"]["status"], "ok")
        self.assertEqual(data["rows"], [{"date": "2026-12-08", "sessionDefaultChannelGroup": "Organic Search", "sessions": 41, "activeUsers": 37,
                                         "bounceRate": 0.4123}])
        self.assertEqual((data["dropped_rows"], data["row_count"], data["days"]), (2, 3, 7))
        (method, url, headers, body), = self.calls
        self.assertEqual((method, url), ("POST", "https://analyticsdata.googleapis.com/v1beta/properties/412345678:runReport"))
        self.assertEqual(body["dimensions"], [{"name": "date"}, {"name": "sessionDefaultChannelGroup"}])
        self.assertEqual(body["dateRanges"], [{"startDate": "7daysAgo", "endDate": "yesterday"}])
        self.assertEqual(body["limit"], "50")
        self.assertEqual(self.scopes, [("acme", "https://www.googleapis.com/auth/analytics.readonly")])

    def test_named_like_any_read_and_owners_reports_for_owners_jobs_alone(self):
        self.assertEqual(self.desk.read("acme", ["ga_pages"])["ga_pages"]["status"], "not_allowed")
        self.assertEqual(self.calls, [])
        self.answer = {"dimensionHeaders": [{"name": "pagePath"}], "metricHeaders": [{"name": "screenPageViews"}, {"name": "activeUsers"}],
                       "rows": [{"dimensionValues": [{"value": "/pricing"}], "metricValues": [{"value": "120"}, {"value": "88"}]}]}
        result = self.desk.read("acme", ["ga_pages"], owners=True)["ga_pages"]
        self.assertEqual(result["data"]["rows"], [{"pagePath": "/pricing", "screenPageViews": 120, "activeUsers": 88}])

    def test_what_fails_says_why_in_a_code(self):
        self.status = 403
        self.assertEqual(self.desk.read("acme")["ga_channels"], {"status": "failed", "why": "http_403"})
        self.status, self.answer = 200, dict(ANSWER, dimensionHeaders=[{"name": "city"}, {"name": "x"}])
        self.assertEqual(self.desk.read("acme")["ga_channels"], {"status": "failed", "why": "ga4_headers"})
        self.desk.google_token = None
        self.assertEqual(self.desk.read("acme")["ga_channels"], {"status": "failed", "why": "no_google_identity"})

        class Refused(Exception):
            reason = "impersonation_refused"

        def refuse(business, scope):
            raise Refused()
        self.desk.google_token = refuse
        self.assertEqual(self.desk.read("acme")["ga_channels"], {"status": "failed", "why": "google_identity:impersonation_refused"})

    def test_a_dimension_value_with_a_control_character_refuses_the_report(self):
        self.answer = copy.deepcopy(ANSWER)
        self.answer["rows"][0]["dimensionValues"][1]["value"] = "Organic\x07"
        self.assertEqual(self.desk.read("acme")["ga_channels"]["status"], "refused")


if __name__ == "__main__":
    unittest.main()
