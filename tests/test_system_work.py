"""What a call says about the agent system itself (agentlib/systemwork.py;
docs/meetings.md, "Complaints about the system").

A replayed tenant call with both kinds of item: its product items go to the
company's own tracker as before; its complaints about the system leave it as
reports, in our own words and naming nobody; at the home they are filed in
the system's project for the lead, or a comment on the open item
they repeat. Invented test dialogue; fixture config only."""

import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_github as fx  # noqa: E402
import lead_tick  # noqa: E402
from agentlib import config, planner, systemwork, trackeritems, wrapup  # noqa: E402

RECORD_TEXT = "\n".join([
    "Founders call, 2026-11-29",
    "Dana Reyes: Our checkout page drops the coupon field on mobile.",
    "Sam Ortiz: We need the coupon field back before the sale.",
    "Dana Reyes: And the brief VECTOR sent this morning repeated last week's numbers again.",
    "Sam Ortiz: Yes, the ghosts' brief should use this week's numbers. Ask jo@customer.example why their export failed.",
    "Dana Reyes: Also the wrap-up filed the same ticket twice.",
    "Next call: 2026-12-06",
])
RECORD = {"date": "2026-11-29", "title": "Founders call", "ref": "", "url": "https://docs.example.com/document/d/rec1/edit", "text": RECORD_TEXT,
          "truncated": False, "kind": "google"}


def item(type_, quote, line, **more):
    return dict({"type": type_, "title": more.pop("title", quote[:60]), "text": more.pop("text", quote), "quote": quote, "line": line,
                 "speaker": None, "owner": None, "due": None, "qualifiers": [], "certainty": "explicit", "automation": None, "ticket": None,
                 "corrects": None, "outward": False, "done_when": None}, **more)


ITEMS = [
    item("action", "We need the coupon field back before the sale.", 3, title="Bring the coupon field back on mobile checkout", speaker="Sam Ortiz",
         about="product"),
    item("highlight", "the brief VECTOR sent this morning repeated last week's numbers again", 4, title="Make the brief use this week's numbers",
         text="Dana Reyes said the brief repeated last week's numbers; ask jo@customer.example (+1 555 010 0199) or see https://x.example/a.",
         speaker="Dana Reyes", about="system", done_when="Sam Ortiz sees this week's numbers in the next brief"),
    item("highlight", "the wrap-up filed the same ticket twice", 6, title="Stop the wrap-up filing a ticket twice",
         text="The wrap-up filed the same ticket twice.", speaker="Dana Reyes"),
]


def answer(items) -> str:
    return f"Part 1:\n```json\n{json.dumps({'items': items})}\n```"


def built():
    return wrapup.build(answer(ITEMS), RECORD_TEXT, set())


PRIVATE = ("Dana", "Reyes", "Sam", "Ortiz", "jo@customer.example", "555", "https://x.example", "repeated last week's numbers again\"")


class Tenant(unittest.TestCase):
    """Elsewhere: the replayed call's system complaints leave the company's tracker as reports."""

    def setUp(self):
        self.built = built()
        self.chosen = systemwork.sort(self.built, home=False, record_text=RECORD_TEXT)

    def test_product_items_go_to_the_companys_tracker_and_system_ones_do_not(self):
        self.assertEqual([i["line"] for i in self.chosen], [4, 6], "the model's word, and the system's own words when it gave none")
        entries = wrapup.tracker_entries(RECORD, self.built, 10, company="Acme")
        self.assertEqual([e["identity"] for e in entries], ["meeting/2026-11-29/L0003"])
        self.assertEqual(entries[0]["labels"], ["meeting:2026-11-29"])

    def test_a_report_is_in_our_own_words_and_names_nobody(self):
        reports = [systemwork.report_of(RECORD, i, "Acme", self.built["names"]) for i in self.chosen]
        self.assertEqual([r["identity"] for r in reports], ["meeting/2026-11-29/L0004", "meeting/2026-11-29/L0006"])
        for report in reports:
            self.assertEqual(systemwork.checked_report(report), report)
            for word in PRIVATE:
                self.assertNotIn(word, report["title"] + report["text"], word)
            self.assertEqual(report["link"], RECORD["url"], "the source link")
            self.assertNotIn("for:coordinator", report["text"])
            self.assertIn("Acme's call of 2026-11-29, line L000", report["text"])
        self.assertIn("someone at Acme", reports[0]["text"])
        self.assertIn("[address]", reports[0]["text"])

    def test_the_digest_says_so_and_the_block_reads_back(self):
        for i in self.chosen:
            i["reported"] = True
        digest = wrapup.render(RECORD, self.built, [])
        self.assertIn("## About the agent system", digest)
        self.assertIn("[reported]", digest)
        reports = [systemwork.report_of(RECORD, i, "Acme", self.built["names"]) for i in self.chosen]
        block = systemwork.report_block("call-wrapup", 4000002, reports)
        self.assertNotIn("--", block.split("\n", 1)[1].rsplit("\n", 1)[0])
        [(schedule_id, run, wanted)] = systemwork.reports("digest\n" + block)
        self.assertEqual((schedule_id, run, wanted), ("call-wrapup", 4000002, reports))
        bad = json.loads(json.dumps(reports))
        bad[0]["speaker"] = "Dana Reyes"
        self.assertEqual(len(systemwork.reports("x\n" + systemwork.report_block("call-wrapup", 1, bad))[0][2]), 1, "only the report's own fields")


class Home(unittest.TestCase):
    """The home's own call: system complaints are its tracker's, for the lead."""

    def setUp(self):
        self.built = built()
        systemwork.sort(self.built, home=True, record_text=RECORD_TEXT)

    def test_its_own_complaints_are_proposals_for_the_lead(self):
        entries = wrapup.tracker_entries(RECORD, self.built, 10, company="Bromigos")
        by_line = {e["line"]: e for e in entries}
        self.assertEqual(sorted(by_line), [3, 4, 6])
        self.assertEqual(by_line[3]["labels"], ["meeting:2026-11-29"], "a product item as before")
        for line in (4, 6):
            self.assertEqual(by_line[line]["labels"], ["meeting:2026-11-29", "for:lead", "from:bromigos"])
            self.assertIn("A ghost fixes it in the system", by_line[line]["text"])
            for word in PRIVATE:
                self.assertNotIn(word, by_line[line]["text"], word)
            self.assertIsNotNone(trackeritems.item("meeting/2026-11-29/L0004", "BROMI", by_line[line]["title"], by_line[line]["text"],
                                                   by_line[line]["labels"]))

    def test_a_complaint_already_open_is_a_comment_in_our_words(self):
        snapshot = {"schema": 1, "trackers": [{"kind": "plane", "projects": [{"identifier": "BROMI", "items": [
            {"ref": "ticket 77", "title": "Stop the wrap-up filing a ticket twice", "text": "Duplicate tickets from one call.", "labels": [],
             "state": "Todo", "url": None}]}]}]}
        comments = wrapup.repeats(RECORD, self.built, snapshot, [], company="Bromigos")
        self.assertEqual([(c["ref"], c["identity"]) for c in comments], [("ticket 77", "meeting/2026-11-29/L0006")])
        self.assertTrue(comments[0]["text"].startswith("Also raised in Bromigos's call of 2026-11-29 (line 6, https://docs.example.com/"))
        self.assertNotIn("Dana", comments[0]["text"])
        self.assertEqual([i["line"] for i in self.built["uncaptured"]], [3, 4])


class Planner(unittest.TestCase):
    """The tick: elsewhere it collects its digests' reports for the broker;
    at the home it files the peers' or comments on what they repeat."""

    REPORT = {"identity": "meeting/2026-11-29/L0004", "title": "Make the brief use this week's numbers",
              "text": "### What this is\n\nThe brief repeated last week's numbers.", "link": "https://docs.example.com/document/d/rec1/edit"}

    def home(self, system_in, rows=(), lines=()):
        stub = types.SimpleNamespace(
            cfg=types.SimpleNamespace(trackers=("plane",), plane=types.SimpleNamespace(create_project="BROMI"),
                                      system_work=config.SystemWork(home=True, project="BROMI"), filing=config.parse(fx.BUSINESS).filing),
            system_in=system_in, tracker_lines=list(lines), tracker_notes=[], ticket_updates={"plane": [], "linear": []}, control="agents",
            docs={"plane": {"projects": [{"identifier": "BROMI", "backlog": list(rows), "items": []}]}}, actions=[])
        stub.hold_to_catalog = lambda kind, project, key, labels, fields: (labels, fields)
        stub.act = lambda type_, why, **fields: stub.actions.append(dict(fields, type=type_, why=why))
        stub.file_system_reports = types.MethodType(planner._Planner.file_system_reports, stub)
        stub.file_system_reports("BROMI")
        return stub

    def test_a_peers_report_is_filed_once_for_the_lead(self):
        stub = self.home([{"business": "northwind", **self.REPORT}, {"business": "northwind", **self.REPORT}])
        [action] = stub.actions
        made = action["item"]
        self.assertEqual((action["type"], action["kind"], action["source"]), ("file_tracker_item", "plane", "system:northwind"))
        self.assertEqual((made["key"], made["project"]), ("system/northwind/2026-11-29/L0004", "BROMI"))
        self.assertEqual(made["labels"], ["meeting:2026-11-29", "for:lead", "from:northwind"])
        self.assertEqual(made["link"], {"title": "northwind's call of 2026-11-29", "url": self.REPORT["link"]})
        # Written down once: the Tracker ledger's key means it is never filed again.
        again = self.home([{"business": "northwind", **self.REPORT}], lines=[{"key": made["key"], "item": made}])
        self.assertEqual(again.actions, [])

    def test_a_report_that_repeats_an_open_item_is_a_comment_on_it(self):
        row = {"sequence_id": 77, "name": "Make the brief use this week's numbers", "labels": [], "state": {"group": "backlog"}}
        stub = self.home([{"business": "northwind", **self.REPORT}], rows=[row])
        self.assertEqual(stub.actions, [])
        [update] = stub.ticket_updates["plane"]
        self.assertEqual((update["item"], update["key"]), ("ref:ticket 77", "sysrepeat/northwind.2026-11-29/L0004/ticket 77"))
        self.assertIn("Also raised in northwind's call (2026-11-29)", update["text"])

    def test_a_report_of_another_shape_is_never_filed(self):
        stub = self.home([{"business": "northwind", **self.REPORT, "identity": "schedule/x/1/1"}, {"identity": "meeting/2026-11-29/L0009"}])
        self.assertEqual(stub.actions, [])

    def test_elsewhere_the_digests_reports_go_in_the_plan(self):
        block = systemwork.report_block("call-wrapup", 4000003, [self.REPORT])
        stub = types.SimpleNamespace(
            cfg=types.SimpleNamespace(system_work=config.SystemWork()), system_reports=[], tracker_notes=[],
            schedule_list=[types.SimpleNamespace(id="call-wrapup", kind="wrapup"), types.SimpleNamespace(id="brief", kind="digest")],
            recent_digests=lambda: [{"number": 5, "created_at": "2026-11-29T20:00:00Z", "body": "digest\n" + block},
                                    {"number": 6, "created_at": "2026-11-29T21:00:00Z", "body": "x\n" + systemwork.report_block("brief", 1, [self.REPORT])}],
            run_ok=lambda run, files, match=None, at=None, finish=False: run == 4000003)
        stub.filed, stub.asked_by = None, types.MethodType(planner._Planner.asked_by, stub)
        types.MethodType(planner._Planner.handle_system_reports, stub)()
        self.assertEqual(stub.system_reports, [self.REPORT])
        self.assertTrue(any("not a wrap-up" in n for n in stub.tracker_notes))


class Tick(unittest.TestCase):
    """scripts/lead_tick.py: elsewhere it sends the plan's reports; at the
    home it fetches the peers' for the plan."""

    def setUp(self):
        self.calls = []
        self._call, self._identity = lead_tick._call, lead_tick._identity
        self.addCleanup(setattr, lead_tick, "_call", self._call)
        self.addCleanup(setattr, lead_tick, "_identity", self._identity)
        lead_tick._identity = lambda broker: "token"

    def test_elsewhere_the_reports_are_left_with_the_broker(self):
        lead_tick._call = lambda broker, method, path, identity, body=None, max_bytes=0: (self.calls.append((method, path, body)) or (200, {}))
        cfg = types.SimpleNamespace(system_work=config.SystemWork())
        said = lead_tick.system_report(cfg, "http://broker", {"system_reports": [Planner.REPORT, {"identity": "bad"}]})
        [(method, path, body)] = self.calls
        self.assertEqual((method, path, json.loads(body)), ("POST", "/v1/system/reports", {"schema": 1, "reports": [Planner.REPORT]}))
        self.assertIn("1 report(s) about the agent system", said)
        home = types.SimpleNamespace(system_work=config.SystemWork(home=True, project="BROMI"))
        self.assertEqual(lead_tick.system_report(home, "http://broker", {"system_reports": [Planner.REPORT]}), "")

    def test_at_the_home_the_peers_reports_are_fetched_for_the_plan(self):
        lead_tick._call = lambda broker, method, path, identity, body=None, max_bytes=0: (
            200, {"schema": 1, "reports": [{"business": "northwind", **Planner.REPORT}, {"business": "x", "identity": "bad"}]})
        with tempfile.TemporaryDirectory() as folder:
            beside = os.path.join(folder, "lead.json")
            cfg = types.SimpleNamespace(system_work=config.SystemWork(home=True, project="BROMI"))
            self.assertIn("1 report(s)", lead_tick.system_fetch(cfg, "http://broker", beside))
            import plan  # noqa: E402
            self.assertEqual(plan.system_inputs(cfg, beside), [{"business": "northwind", **Planner.REPORT}])
            elsewhere = types.SimpleNamespace(system_work=config.SystemWork())
            self.assertIsNone(plan.system_inputs(elsewhere, beside))
            self.assertEqual(lead_tick.system_fetch(elsewhere, "http://broker", beside), "")


class Config(unittest.TestCase):
    def test_the_home_needs_its_plane_project_and_another_company_needs_nothing(self):
        self.assertEqual(config.parse(fx.BUSINESS).system_work, config.SystemWork())
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "\nsystem_work:\n  home: true\n  project: NOPE\n")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "\nsystem_work:\n  sends: everything\n")
        cfg = config.parse(fx.BUSINESS + "\nsystem_work:\n  words: [the funnel bot]\n")
        self.assertEqual(cfg.system_work.words, ("the funnel bot",))
        self.assertTrue(systemwork.is_system({"title": "Fix the funnel bot", "text": "", "quote": ""}, cfg.system_work.words))
        self.assertFalse(systemwork.is_system({"title": "Fix the funnel bot", "text": "", "quote": "", "about": "product"}, cfg.system_work.words))


if __name__ == "__main__":
    unittest.main()
