"""A company calendar the lab makes and shares (google_desk.py
`calendar_create`, `calendar_share`, `calendar_unshare`, `calendar_delete`;
docs/google.md, "A company calendar"): made on the business's own account,
shared only with the business's own people, whatever the founders' `outside`
switch says, each act with its undo.

A stand-in for Google's Calendar API (CalendarFake, over test_google's
FakeGoogle): no real call, no real account.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import google_desk as gd  # noqa: E402
from test_google import CONFIG, FakeGoogle, desk, write_credentials  # noqa: E402

PREFIX = "/calendar/v3/calendars"


class CalendarFake(FakeGoogle):
    """FakeGoogle, plus Calendar's calendars and access-control rules."""

    def __init__(self):
        super().__init__()
        self.calendars, self.acl, self.made_calendars = {}, {}, 0
        # A configured calendar's existing owner rule.
        self.acl["c_founders@group.calendar.google.com"] = {"user:owner@example.com": {"id": "user:owner@example.com", "role": "owner"}}

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        path = parts.path
        if parts.netloc != "www.googleapis.com" or not path.startswith(PREFIX) or url == gd.TOKEN_URL:
            return super().__call__(method, url, headers, body, timeout)
        rest = [urllib.parse.unquote(p) for p in path[len(PREFIX):].split("/") if p]
        handled = None
        if not rest and method == "POST":
            data = json.loads(body)
            self.made_calendars += 1
            calendar_id = f"c_made{self.made_calendars:03d}@group.calendar.google.com"
            self.calendars[calendar_id] = {"id": calendar_id, "summary": data["summary"], "description": data.get("description", ""),
                                           "timeZone": data["timeZone"], "etag": '"cal-1"'}
            self.acl[calendar_id] = {"user:agents@example.com": {"id": "user:agents@example.com", "role": "owner"}}
            self.events.setdefault(calendar_id, [])
            handled = self.ok(self.calendars[calendar_id])
        elif len(rest) == 1 and rest[0] in self.calendars and method == "GET":
            handled = self.ok(self.calendars[rest[0]])
        elif len(rest) == 1 and rest[0] in self.calendars and method == "DELETE":
            del self.calendars[rest[0]]
            handled = (204, {}, b"")
        elif len(rest) == 1 and method == "GET":
            # A configured calendar the lab did not make: no mark in its description.
            handled = self.ok({"id": rest[0], "summary": "Founders", "description": "Our calls", "etag": '"x"'})
        elif len(rest) == 2 and rest[1] == "acl" and method == "POST":
            data = json.loads(body)
            rule = f"{data['scope']['type']}:{data['scope']['value']}"
            self.acl.setdefault(rest[0], {})[rule] = {"id": rule, "role": data["role"], "scope": data["scope"]}
            handled = self.ok({"id": rule, "role": data["role"], "scope": data["scope"], "etag": '"acl-1"'})
        elif len(rest) == 3 and rest[1] == "acl":
            rules = self.acl.setdefault(rest[0], {})
            if rest[2] not in rules:
                handled = (404, {"Content-Type": "application/json"}, b'{"error": {"code": 404}}')
            elif method == "GET":
                handled = self.ok(rules[rest[2]])
            elif method == "DELETE":
                del rules[rest[2]]
                handled = (204, {}, b"")
        elif len(rest) == 2 and rest[1] == "events" and rest[0] in self.calendars and method == "GET":
            handled = self.ok({"items": [{"id": e["id"]} for e in self.events.get(rest[0], [])]})
        if handled is None:
            return super().__call__(method, url, headers, body, timeout)
        self.calls.append((method, url, dict(headers), body))
        return handled


class CompanyCalendar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = CalendarFake()
        self.desk = desk(fake=self.fake, directory=self.tmp.name)
        self.n = 0

    def act(self, op, desk_=None, **args):
        self.n += 1
        return (desk_ or self.desk).act("example", op, args, f"k{self.n}", "run-7.1")

    def refused(self, op, desk_=None, **args):
        with self.assertRaises(gd.Refusal) as caught:
            self.act(op, desk_, **args)
        return caught.exception.why

    def acl_writes(self):
        return [c for c in self.fake.calls if c[0] == "POST" and "/acl" in c[1]]

    def test_the_lab_makes_a_company_calendar_and_shares_it_with_the_team(self):
        made = self.act("calendar_create", title="Example calls", description="Every company call.")
        calendar_id = made["calendar_id"]
        self.assertEqual(made["act"], "calendar_create")
        self.assertEqual(made["undo"], "calendar_delete")
        self.assertEqual(made["time_zone"], "America/Los_Angeles", "the business's own time zone by default")
        self.assertTrue(made["url"].startswith("https://calendar.google.com/calendar/r?cid="))
        stored = self.fake.calendars[calendar_id]
        self.assertEqual(stored["summary"], "Example calls")
        self.assertTrue(stored["description"].startswith("Every company call."))
        self.assertTrue(stored["description"].endswith(gd.CALENDAR_MARK), "the mark says the lab made it")

        person = self.act("calendar_share", calendar_id=calendar_id, email="Founder@Example.com", role="writer")
        team = self.act("calendar_share", calendar_id=calendar_id, type="domain", domain="example.com")
        self.assertEqual((person["rule_id"], person["role"], person["undo"]), ("user:founder@example.com", "writer", "calendar_unshare"))
        self.assertEqual((team["rule_id"], team["role"]), ("domain:example.com", "reader"))
        rules = self.fake.acl[calendar_id]
        self.assertEqual(rules["user:founder@example.com"]["role"], "writer")
        self.assertEqual(rules["domain:example.com"]["scope"], {"type": "domain", "value": "example.com"})
        for write in self.acl_writes():
            self.assertIn("sendNotifications=false", write[1], "nobody is mailed unless the act asks")

    def test_never_outside_the_business_whatever_the_outside_switch(self):
        made = self.act("calendar_create", title="Example calls")
        data = copy.deepcopy(CONFIG)
        data["businesses"]["example"]["outside"] = True
        switched_on = desk(data, self.fake, self.tmp.name)
        for desk_ in (self.desk, switched_on):
            self.assertIn("outside the business's own domains",
                          self.refused("calendar_share", desk_, calendar_id=made["calendar_id"], email="guest@outside.example.net"))
            self.assertIn("outside the business's own domains",
                          self.refused("calendar_share", desk_, calendar_id=made["calendar_id"], type="domain", domain="outside.example.net"))
            self.assertIn("never everyone", self.refused("calendar_share", desk_, calendar_id=made["calendar_id"], type="default", email="a@example.com"))
            self.assertIn("ownership", self.refused("calendar_share", desk_, calendar_id=made["calendar_id"], email="a@example.com", role="owner"))
        self.assertEqual(self.acl_writes(), [], "a refusal never reaches Google")

    def test_a_configured_company_calendar_by_name_but_never_customers_or_a_persons_own(self):
        shared = self.act("calendar_share", calendar="founders", email="cofounder@example.com")
        self.assertEqual(shared["calendar"], "founders")
        self.assertIn("user:cofounder@example.com", self.fake.acl["c_founders@group.calendar.google.com"])
        self.assertIn("customers'", self.refused("calendar_share", calendar="sales", email="cofounder@example.com"))
        self.assertIn("own calendar", self.refused("calendar_share", calendar="main", email="cofounder@example.com"))
        self.assertIn("not a calendar the lab made",
                      self.refused("calendar_share", calendar_id="c_founders@group.calendar.google.com", email="cofounder@example.com"),
                      "by id, only a calendar the lab made")
        self.assertIn("one of them", self.refused("calendar_share", calendar="founders", calendar_id="c_x@group.calendar.google.com",
                                                  email="cofounder@example.com"))

    def test_unshare_undoes_a_share_and_never_takes_off_an_owner(self):
        made = self.act("calendar_create", title="Example calls")
        shared = self.act("calendar_share", calendar_id=made["calendar_id"], email="founder@example.com")
        undone = self.act(shared["undo"], calendar_id=made["calendar_id"], rule_id=shared["rule_id"])
        self.assertEqual(undone["rule_id"], "user:founder@example.com")
        self.assertNotIn("user:founder@example.com", self.fake.acl[made["calendar_id"]])
        self.assertIn("owner", self.refused("calendar_unshare", calendar_id=made["calendar_id"], rule_id="user:agents@example.com"))
        self.assertIn("owner", self.refused("calendar_unshare", calendar="founders", rule_id="user:owner@example.com"))
        self.assertIn("user:agents@example.com", self.fake.acl[made["calendar_id"]])

    def test_delete_undoes_a_create_only_while_the_calendar_is_empty(self):
        made = self.act("calendar_create", title="Example calls")
        kept = self.act("calendar_create", title="Busy calls")
        self.fake.events[kept["calendar_id"]].append({"id": "evtbusy0001"})
        self.assertIn("holds events", self.refused("calendar_delete", calendar_id=kept["calendar_id"]))
        self.assertIn(kept["calendar_id"], self.fake.calendars)
        self.assertIn("not a calendar the lab made", self.refused("calendar_delete", calendar_id="c_founders@group.calendar.google.com"))
        self.assertIn("not a calendar the lab made", self.refused("calendar_delete", calendar_id="primary"))
        gone = self.act(made["undo"], calendar_id=made["calendar_id"])
        self.assertEqual(gone["title"], "Example calls")
        self.assertNotIn(made["calendar_id"], self.fake.calendars)

    def test_keyed_like_every_act(self):
        first = self.desk.act("example", "calendar_create", {"title": "Example calls"}, "calls-1", "run-7.1")
        again = self.desk.act("example", "calendar_create", {"title": "Example calls"}, "calls-1", "run-7.1")
        self.assertTrue(again["repeated"])
        self.assertEqual(again["calendar_id"], first["calendar_id"])
        self.assertEqual(len(self.fake.calendars), 1, "the same key never makes a second calendar")
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "calendar_create", {"title": "Other"}, "calls-1", "run-7.1")
        self.assertIn("time zone", self.refused("calendar_create", title="X", time_zone="Mars/Olympus"))
        self.assertIn("not an argument", self.refused("calendar_create", title="X", color="red"))

    def test_a_business_that_narrows_its_acts_can_leave_them_out(self):
        data = copy.deepcopy(CONFIG)
        data["businesses"]["example"]["acts"] = ["event_create"]
        narrowed = desk(data, self.fake, self.tmp.name)
        self.assertEqual(self.refused("calendar_create", narrowed, title="Example calls"), "act_not_listed")

    def test_one_list_of_google_acts(self):
        for name in ("calendar_create", "calendar_share", "calendar_unshare", "calendar_delete"):
            self.assertIn(name, gd.ACTS)
        self.assertEqual(acts.GOOGLE_ACTS, gd.ACTS)


if __name__ == "__main__":
    unittest.main()
