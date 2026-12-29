"""The standards watch (agentlib/standards.py; docs/schedules.md, "The
standards watch"; the owner, 2026-12-09: keeping up with the standards and
platforms we build on is the system's own research, not someone's memory).

  * the watch list is a file the system owns, checked on load; a business
    without its own watches the engine's example (templates/standards.json);
    this business's own list is held in tests/test_this_business.py;
  * each run covers the daily items and the weekly items of its weekday,
    their feeds read by code (daily first);
  * known changes become decision-ready tickets once each, every one (no
    count of our own: the tick pages through them), routed: system
    work to the builders while the fleet is unhealthy, product work to the
    ghosts, deadlines to the lead; never the owner;
  * deadline reminders at 90, 30 and 7 days, worded the same within a step;
  * a pin of an upstream artifact that answers 404 or 410 is a ticket;
  * the lab's model writes Change: lines, one subscription-model call
    weighs the impact; the page "Standards we build on" is built by code.
Every test uses the fixture list (tests/fixtures/standards/standards.json)
and the engine's template job and page (templates/), so it holds in a copy
for another business. No network.
"""

import contextlib
import copy
import dataclasses
import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import date
from unittest import mock

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import schedule  # noqa: E402
from agentlib import pagefile, schedroute, scheduledraft, schedules, standards, trackeritems  # noqa: E402

DAY = date(2026, 12, 9)   # a Wednesday
FIXTURE = "tests/fixtures/standards/standards.json"
TEMPLATES = os.path.join(ROOT, "templates")


def shipped() -> dict:
    """The fixture list: what a business's watch list holds, in made-up form."""
    return standards.load(ROOT, FIXTURE)


def template_job():
    return schedules.load_one(os.path.join(TEMPLATES, "schedules"), "standards-watch")


def by_id(data, item_id):
    return next(i for i in data["items"] if i["id"] == item_id)


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TheWatchList(unittest.TestCase):
    def test_the_business_list_else_the_engines_example(self):
        self.assertEqual(standards.path_of(ROOT), standards.FILE if os.path.isfile(os.path.join(ROOT, standards.FILE)) else standards.EXAMPLE)
        example = standards.load(ROOT, standards.EXAMPLE)
        for item in example["items"]:
            self.assertTrue(item["ours"]["version"] and item["ours"]["where"] and item["sources"], item["id"])
        self.assertTrue(standards.load(ROOT)["items"], "this tree's watch list loads, its own or the example")

    def test_the_fixture_loads_with_its_changes_and_pin(self):
        data = shipped()
        mcp = {c["id"]: c for c in by_id(data, "mcp")["changes"]}
        self.assertEqual(mcp["mcp-2026-07-28-deprecations"]["deadline"], "2027-07-28")
        self.assertEqual(mcp["mcp-http-sse-removal"]["deadline"], "2027-03-30")
        push = by_id(data, "calendar-api")["changes"][0]
        self.assertEqual((push["id"], push["deadline"]), ("calendar-push-shutdown", "2027-01-15"))
        shim = by_id(data, "boot-shim")
        self.assertEqual(shim["changes"][0]["id"], "shim-pin-deleted")
        self.assertTrue(shim["pins"][0]["url"].startswith("https://"))

    def test_pins_and_change_lines_have_no_count_of_ours(self):
        data = shipped()
        shim = by_id(data, "boot-shim")
        shim["pins"] = [dict(shim["pins"][0], url=f"https://downloads.example.org/p/{n}") for n in range(15)]
        self.assertEqual(len(standards.check(data)["items"]), len(shipped()["items"]))
        digest = "\n".join(f"Change: mcp | 2027-01-0{n % 9 + 1} | change {n} | release, no date [src: https://x.example.com/{n}]" for n in range(50))
        self.assertEqual(len(standards.change_lines(digest)), 50)

    def test_a_bad_list_is_refused_naming_the_problem(self):
        good = shipped()
        cases = [
            (lambda d: d["items"].append(copy.deepcopy(d["items"][0])), "used twice"),
            (lambda d: d["items"][0]["sources"].__setitem__(0, "http://example.com/x"), "https"),
            (lambda d: d["items"][0].__setitem__("day", "mon"), "weekly item"),
            (lambda d: d["items"][0]["ours"].__setitem__("where", ["no-colon"]), "repo:path"),
            (lambda d: d["items"][0].__setitem__("lane", "owner"), "system or product"),
            (lambda d: by_id(d, "mcp")["changes"][0].__setitem__("deadline", "2027-02-30"), ""),
            (lambda d: by_id(d, "mcp")["changes"][0]["work"][0].__setitem__("title", "short"), "8 characters"),
        ]
        for change, words in cases:
            data = copy.deepcopy(good)
            change(data)
            with self.assertRaises(ValueError) as caught:
                standards.check(data)
            self.assertIn(words, str(caught.exception))


class WhichItems(unittest.TestCase):
    def test_daily_every_day_weekly_on_its_day(self):
        data = shipped()
        daily = {i["id"] for i in data["items"] if i["cadence"] == "daily"}
        self.assertEqual(daily, {"mcp", "coding-cli", "gateway"})
        seen = set()
        for offset in range(7):
            day = date(2026, 12, 7 + offset)
            due = {i["id"] for i in standards.due(data, day)}
            self.assertTrue(daily <= due)
            seen |= due - daily
        self.assertEqual(seen, {i["id"] for i in data["items"]} - daily, "every weekly item once a week")

    def test_feeds_keep_the_jobs_own_and_daily_first(self):
        items = [{"cadence": "weekly", "feeds": ["https://w.example.com/a"]}, {"cadence": "daily", "feeds": ["https://d.example.com/a"]}]
        self.assertEqual(standards.feeds(items, ["https://own.example.com/f"]),
                         ["https://own.example.com/f", "https://d.example.com/a", "https://w.example.com/a"])
        self.assertEqual(len(standards.feeds([{"cadence": "daily", "feeds": [f"https://x.example.com/{n}"]} for n in range(20)])), 10)

    def test_the_prompt_names_ours_and_what_is_known(self):
        data = shipped()
        text = standards.prompt_section(standards.due(data, DAY), DAY, False)
        self.assertIn("mcp 2.3.0", text)
        self.assertIn("control:scripts/mcp_server.py", text)
        self.assertIn("Deadline 2027-07-28", text)
        self.assertIn("The fleet is healthy", text)


class Tickets(unittest.TestCase):
    def test_known_changes_are_tickets_routed_and_keyed_once(self):
        data = shipped()
        healthy = standards.code_findings(data, DAY, False, "control", "Standards watch")
        titles = {e["title"]: e for e in healthy}
        lead = [e for e in healthy if e["title"].startswith("Deadline ")]
        self.assertEqual(len(lead), 3)
        self.assertTrue(all(e["labels"] == ["for:lead"] for e in lead), "deadlines are the lead's")
        app = titles["Move the app's MCP server to the MCP 2.x SDK, or retire it"]
        self.assertEqual(app["labels"], ["queued", "board:todo", "repo:app"], "product work to the ghosts")
        push = titles["Confirm nothing of ours uses the Calendar push API before it shuts down"]
        self.assertIn("2027-01-15", push["text"])
        self.assertIn("## Done when", push["text"])
        self.assertIn("Watch every pinned upstream download, not only the shim", titles)
        for entry in healthy:
            self.assertNotIn("needs-owner", entry["labels"])
            self.assertTrue(schedroute.IDENTITY_RE.fullmatch(entry["identity"]))
        # The same keys on a later day: one ticket ever.
        later = standards.code_findings(data, date(2026, 12, 20), False, "control", "Standards watch")
        self.assertEqual([e["identity"] for e in later], [e["identity"] for e in healthy])
        # Past the fresh window, nothing.
        self.assertEqual(standards.code_findings(data, date(2027, 1, 30), False, "control", "Standards watch"), [])

    def test_system_work_goes_to_the_lead_while_the_fleet_is_unhealthy(self):
        data = shipped()
        item = by_id(data, "mcp")
        item["changes"][0]["work"].append({"repo": "lab", "title": "Turn a lab setting for the new spec", "do": "Do it.", "paths": [],
                                           "size": "Small.", "done_when": "Done when it is live."})
        healthy = {e["title"]: e for e in standards.code_findings(data, DAY, False, "control", "W")}
        sick = {e["title"]: e for e in standards.code_findings(data, DAY, True, "control", "W")}
        self.assertEqual(healthy["Turn a lab setting for the new spec"]["labels"][0], "queued")
        self.assertEqual(sick["Turn a lab setting for the new spec"]["labels"][0], "for:lead")
        self.assertEqual(sick["Move the app's MCP server to the MCP 2.x SDK, or retire it"]["labels"][0], "queued", "product work stays the ghosts'")

    def test_fleet_health_from_the_shift_doctors_state(self):
        self.assertFalse(standards.fleet_unhealthy({}))
        self.assertFalse(standards.fleet_unhealthy({"findings": {"spend:x": {"check": "spend"}}}))
        self.assertTrue(standards.fleet_unhealthy({"findings": {"a": {"check": "stuck"}}}))
        self.assertTrue(standards.fleet_unhealthy({"findings": {"tick_gaps:x": {}}}))

    def test_reminders_at_90_30_and_7_days_worded_the_same_within_a_step(self):
        data = shipped()
        push = by_id(data, "calendar-api")["changes"][0]
        key = standards.deadline_key(by_id(data, "calendar-api"), push)

        def said(day):
            return [r for r in standards.reminders(data, day) if r["key"] == key]

        self.assertEqual(said(date(2026, 10, 1)), [])
        self.assertIn("90 days or fewer", said(date(2026, 12, 9))[0]["text"])
        self.assertEqual(said(date(2026, 12, 9)), said(date(2026, 12, 15)))
        self.assertIn("30 days or fewer", said(date(2026, 12, 16))[0]["text"])
        self.assertIn("7 days or fewer", said(date(2027, 1, 9))[0]["text"])
        self.assertEqual(said(date(2027, 1, 16)), [])
        self.assertFalse(said(date(2026, 12, 16))[0]["close"])
        # The update block carries it to the tick.
        block = schedroute.update_block("standards-watch", 7, said(date(2026, 12, 16)))
        self.assertEqual(schedroute.updates(block)[0][2][0]["key"], key)


class Pins(unittest.TestCase):
    def opener(self, code):
        def call(request, timeout=0):
            if code:
                raise urllib.error.HTTPError(request.full_url, code, "no", {}, None)
            return Response(b"x")
        return call

    def test_a_gone_pin_is_a_ticket_an_answering_one_is_not(self):
        data = shipped()
        self.assertEqual({p["status"] for p in standards.check_pins(data, self.opener(0))}, {"ok"})
        gone = standards.check_pins(data, self.opener(404))
        self.assertEqual({p["status"] for p in gone}, {"gone"})
        filed = standards.pin_findings(data, gone, DAY, False, "control", "Standards watch")
        self.assertEqual(len(filed), 1)
        self.assertIn("Pinned upstream artifact is gone", filed[0]["title"])
        self.assertIn("repo:os", filed[0]["labels"])
        self.assertEqual(standards.check_pins(data, self.opener(500))[0]["status"], "unknown")
        # A pin the watch list does not name is ignored.
        self.assertEqual(standards.pin_findings(data, [dict(gone[0], url="https://evil.example.com/x")], DAY, False, "control", "W"), [])


class Impact(unittest.TestCase):
    DIGEST = ("# Standards watch\n\nChange: mcp | 2027-01-02 | The old HTTP+SSE transport's removal is decided for 2027-03-30 | deprecation, "
              "2027-03-30 [src: https://modelcontextprotocol.io/specification/2026-07-28/deprecated]\nlitellm: nothing new [src: https://x.example.com]\n"
              "\n```json\n[{\"title\": \"The lab model's own ticket\", \"body\": \"x\"}]\n```\n")
    ITEM = {"title": "Confirm nothing of ours speaks MCP's old HTTP+SSE transport", "why": "Deadline: 2027-03-30.", "acceptance": "Done when checked.",
            "kind": "chore", "repo": "control", "size": 10, "evidence": ["https://modelcontextprotocol.io/specification/2026-07-28/deprecated"],
            "paths": ["scripts/mcp_server.py"]}

    def cfg(self, model="gpt-6.2-sol"):
        return dataclasses.replace(fx.cfg(), schedule_structure_model=model, review_gateway_url="http://gateway.example:4000")

    def job(self):
        return template_job()

    def test_change_lines_and_the_prompt(self):
        self.assertEqual(len(standards.change_lines(self.DIGEST)), 1)
        self.assertEqual(standards.impact_prompt("nothing here", [], "shape"), "")
        prompt = standards.impact_prompt(self.DIGEST, standards.due(shipped(), DAY), "shape")
        self.assertIn("HTTP+SSE", prompt)
        self.assertIn("control:scripts/mcp_server.py", prompt)
        self.assertNotIn("At most", prompt, "every change that affects us is a ticket")

    def test_one_call_replaces_the_lab_models_block(self):
        bodies = []

        def gateway(request, timeout=0):
            bodies.append(json.loads(request.data))
            return Response(json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps([self.ITEM]) + "\n```"}}]}).encode())

        answer, how = schedule.standards_impact(self.cfg(), self.job(), self.DIGEST, "k" * 20, standards.due(shipped(), DAY), gateway)
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0]["model"], "gpt-6.2-sol")
        self.assertNotIn("tools", bodies[0])
        _digest, raw, _notes = schedule.tickets.split_answer(answer)
        self.assertEqual([r["title"] for r in raw], [self.ITEM["title"]])
        self.assertIn("1 affect us", how)

    def test_every_ticket_the_impact_found_is_kept(self):
        many = [dict(self.ITEM, title=f"{self.ITEM['title']} ({n})") for n in range(self.job().may_file + 5)]

        def gateway(request, timeout=0):
            return Response(json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(many) + "\n```"}}]}).encode())

        answer, how = schedule.standards_impact(self.cfg(), self.job(), self.DIGEST, "k" * 20, standards.due(shipped(), DAY), gateway)
        _digest, raw, _notes = schedule.tickets.split_answer(answer)
        self.assertEqual(len(raw), len(many))
        self.assertIn(f"{len(many)} affect us", how)

    def test_no_model_or_no_change_leaves_the_answer(self):
        self.assertEqual(schedule.standards_impact(self.cfg(""), self.job(), self.DIGEST, "k" * 20, [])[0], self.DIGEST)
        self.assertEqual(schedule.standards_impact(self.cfg(), self.job(), "nothing", "k" * 20, [])[0], "nothing")

    def test_the_lab_model_is_not_asked_for_a_block(self):
        self.assertIsNone(schedule.proposals_follow_up(self.job()))

    def test_model_items_are_routed_by_their_repository(self):
        items = [{"title": self.ITEM["title"], "text": "x", "labels": ["agent-filed"], "assignee": ""}]
        routed = standards.route_items(items, [self.ITEM], shipped(), False, "control")
        self.assertIn("for:lead", routed[0]["labels"])
        routed = standards.route_items(items, [dict(self.ITEM, repo="app")], shipped(), True, "control")
        self.assertIn("queued", routed[0]["labels"])


class TheFileStep(unittest.TestCase):
    def run_file(self, model_items, code=None, ledger=()):
        cfg = dataclasses.replace(fx.cfg(), timezone="America/Los_Angeles")
        job = template_job()
        patches = [mock.patch.object(schedule.runtime, "now", return_value=fx.NOW.replace(year=2026, month=12, day=9, hour=20)),
                   mock.patch.object(schedule.handoff, "unpack_verified", return_value=False),
                   mock.patch.object(schedule.runtime, "github_from_env", return_value=None),
                   mock.patch.object(schedule.runtime, "ledger_comments", return_value=[]),
                   mock.patch.object(schedule.trackeritems, "lines", return_value=list(ledger)),
                   mock.patch.object(schedule.standards_mod, "load", return_value=shipped())]
        if code is not None:
            patches.append(mock.patch.object(schedule.standards_mod, "code_findings", return_value=code))
        notes = []
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            items, updates = schedule.standards_file(cfg, job, [{"title": m["title"], "repo": "app"} for m in model_items], model_items,
                                                     {"ok": True, "standards": {"pins": []}}, notes)
        return job, items, updates, notes

    def test_code_first_then_every_impact_ticket_and_known_ones_skipped(self):
        cfg = fx.cfg()
        job = template_job()
        code = standards.code_findings(shipped(), DAY, False, cfg.control_repo, job.name)
        first = code[0]
        model = [{"title": f"Upgrade something we use ({n})", "text": "x", "labels": [], "assignee": "",
                  "identity": f"finding/{n:016x}/20261209"} for n in range(job.may_file + 3)]
        _job, items, updates, notes = self.run_file(model, ledger=[{"key": first["identity"]}])
        keys = [e["identity"] for e in items]
        self.assertNotIn(first["identity"], keys, "already filed: not asked again")
        self.assertEqual(keys, [e["identity"] for e in code[1:]] + [m["identity"] for m in model], "the code's first, then every one of the impact's")
        self.assertGreater(len(items), job.may_file, "no count of our own")
        self.assertFalse([n for n in notes if "dropped" in n])
        self.assertTrue(any("90 days or fewer" in u["text"] for u in updates))

    def test_only_githubs_issue_size_makes_one_wait_for_the_next_run(self):
        big = [{"title": f"A large ticket ({n})", "text": "y" * 7000, "labels": [], "assignee": "", "identity": f"finding/{n:016x}/20261209"}
               for n in range(12)]
        _job, items, _updates, notes = self.run_file([], code=big)
        self.assertLess(len(items), len(big))
        self.assertEqual([e["identity"] for e in items], [e["identity"] for e in big[:len(items)]], "the first ones, in order")
        self.assertTrue(all("waits for the next run" in n for n in notes if "A large ticket" in n))
        block = trackeritems.block("standards-watch", 7, items)
        self.assertLess(len(block), schedule.actrequests.GITHUB_MAX_CHARS - schedule.MIN_PROSE_CHARS)

    def test_the_tick_reads_every_entry_of_a_request(self):
        wanted = [{"title": f"A ticket we need ({n})", "text": "x", "labels": [], "assignee": ""} for n in range(25)]
        [(_sid, _run, read)] = trackeritems.requests("x\n" + trackeritems.block("standards-watch", 7, wanted))
        self.assertEqual(len(read), 25)


class TheJobAndItsPage(unittest.TestCase):
    def test_the_template_job_loads_and_its_rules_hold(self):
        job = template_job()
        self.assertEqual((job.standards, job.model, job.page, job.lab_only), ("watch", "local", True, False))
        base = ("---\nname: W\nwhen: daily 06:05\ntools: [web]\nmay_file: 3\nfile_to: tracker\nshape: ticket\nmodel: local\ncitations: true\n"
                "page: true\nstandards: watch\n{extra}---\nWatch the standards we build on, every day.\n")
        schedules.parse("w", base.format(extra=""))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("w", base.format(extra="lab_only: true\n"))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("w", base.format(extra="").replace("standards: watch", "standards: other"))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("w", base.format(extra="").replace("page: true\n", ""))
        self.assertIn("standards", scheduledraft.INERT, "a copy from the screen leaves it out")

    def test_the_template_page_is_built_by_code(self):
        page = pagefile.load(TEMPLATES, "standards-watch")
        self.assertEqual(page["title"], "Standards we build on")
        ids = [w["id"] for w in page["widgets"]]
        for wanted in ("daily", "weekly", "upcoming", "work", "note"):
            self.assertIn(wanted, ids)
        self.assertEqual(set(pagefile.fills(page)), set(standards.FILLS))
        seen = {"mcp": {"title": "2027-03-30 spec", "date": "2027-03-30", "link": ""}}
        filled = standards.fills(shipped(), DAY, seen, [], [{"item": "boot-shim", "url": by_id(shipped(), "boot-shim")["pins"][0]["url"],
                                                              "status": "gone"}])
        self.assertIn("2027-03-30 spec", filled["standards.daily"])
        self.assertIn("a pin is gone", filled["standards.weekly"])
        self.assertIn("2027-01-15", filled["standards.upcoming"].splitlines()[0], "nearest deadline first")
        for name, text in filled.items():
            self.assertLessEqual(len(text), pagefile.MAX_NOTE, name)
        body = pagefile.save_body(page, "standards-watch", "note", "k", "why", filled)
        self.assertTrue(all((w.get("options") or {}).get("text") != pagefile.UNFILLED for w in body["widgets"] if w["id"] in ("daily", "weekly")))


if __name__ == "__main__":
    unittest.main()
