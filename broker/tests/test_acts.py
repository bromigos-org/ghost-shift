"""Acts: a business making things through its own product, under a budget its
founders set (acts.py; docs/tools.md). A stand-in product: an MCP server
that makes images and videos and reports their cost, and the HTTP endpoint a
command-line tool would call. Nothing real is called; every name is made up.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import mcp_fake  # noqa: E402
import broker  # noqa: E402
import test_admin  # noqa: E402
import test_broker  # noqa: E402
import test_session_grant  # noqa: E402
from test_broker import Case, sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402

STUDIO_MCP = "https://studio.example/mcp"
STUDIO_API = "https://api.studio.example"
STUDIO_TOKEN = "studio-token-" + "k" * 30
CLI_TOKEN = "cli-token-" + "c" * 30
PROMPT = "a neon fox dancing on a rooftop at dusk"
ZONE = "America/Los_Angeles"

VIDEO = {
    "name": "make_video", "tool": "generate_video", "connection": "studio",
    "fields": {"prompt": {"type": "string", "max": 300, "required": True}, "aspect": {"type": "string", "values": ["9:16", "16:9"]},
               "seconds": {"type": "integer", "max": 30}},
    "fixed": {"quality": "standard"},
    "answer": {"keys": ["credits_used", "seconds"], "dimensions": {"state": ["queued", "done"]},
               "types": {"asset_id": {"type": "id"}, "asset_url": {"type": "url", "hosts": ["studio.example"]}, "note": {"type": "drop"}}},
    "result": {"id": "asset_id", "link": "asset_url", "status": "state"},
    "cost": {"from_answer": "credits_used", "reserve": 40},
}
IMAGE = {
    "name": "make_image", "tool": "gen_image", "connection": "cli", "via": "http", "path": "/v1/gen/image",
    "fields": {"prompt": {"type": "string", "max": 300, "required": True}},
    "answer": {"keys": ["cost", "credits"], "dimensions": {"state": ["done"]}, "types": {"id": {"type": "id"}, "url": {"type": "url", "hosts": ["studio.example"]}}},
    "result": {"id": "id", "link": "url", "status": "state"},
    "cost": {"from_answer": "cost.credits", "estimate": {"path": "/v1/gen/image/estimate", "cost_field": "estimate.credits"}, "tolerance_pct": 10},
}
DRAFT = {
    "name": "draft_in_calendar", "tool": "draft_post", "connection": "studio",
    "fields": {"asset_url": {"type": "url", "hosts": ["studio.example"], "required": True, "max": 300}, "caption": {"type": "string", "max": 200}},
    "answer": {"keys": [], "types": {"draft_id": {"type": "id"}}},
    "result": {"id": "draft_id"},
    "cost": {"per_call": 0.5},
}
# Attaches a file to a draft post: `upload` in its name, inside by `attaches_to`;
# its system's ids carry prefixes.
UPLOAD = {
    "name": "upload_media", "tool": "upload_media", "connection": "studio", "attaches_to": "draft_id",
    "fields": {"draft_id": {"type": "id", "prefix": "drf_", "required": True}, "file_url": {"type": "url", "hosts": ["studio.example"], "required": True}},
    "answer": {"keys": [], "types": {"media_id": {"type": "id", "prefix": "med_"}}},
    "result": {"id": "media_id"},
    "cost": {"per_call": 0},
}
BOOST = {
    "name": "boost_post", "tool": "boost_post", "connection": "studio", "outward": True,
    "fields": {"post_id": {"type": "id", "required": True}},
    "answer": {"keys": ["spent"], "types": {"boost_id": {"type": "id"}}},
    "result": {"id": "boost_id"},
    "cost": {"per_call": 20},
}


def config(**changes) -> dict:
    data = copy.deepcopy(test_admin.CONFIG)
    entry = data["businesses"]["example"]
    entry.update({
        "connections": {"studio": {"auth": "token", "mcp_url": STUDIO_MCP}, "cli": {"auth": "token", "api_url": STUDIO_API}},
        "time_zone": ZONE, "acts_switch": "on",
        "budgets": {"studio": {"unit": "credits", "period": "week", "amount": 100, "per_act": 60, "per_run": 90},
                    "cli": {"unit": "credits", "period": "day", "amount": 30}},
        "acts": [copy.deepcopy(VIDEO), copy.deepcopy(IMAGE), copy.deepcopy(DRAFT), copy.deepcopy(BOOST)],
    })
    entry.update(changes)
    return data


class FakeStudio:
    """The product: its MCP server (a video, a draft, a boost) and the
    endpoint its command-line tool calls (an image, its estimate)."""

    def __init__(self):
        self.calls, self.cost, self.extra, self.made, self.slow = [], 25, {}, 0, 0.0
        # A test's gate: while set to an unset Event, every tool call waits on it.
        self.gate = None
        self.image_cost, self.image_estimate = 4, 5
        self.lock = threading.Lock()

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body))
        sent = json.loads(body)
        if url.startswith(STUDIO_API):
            assert headers["Authorization"] == f"Bearer {CLI_TOKEN}"
            if url.endswith("/estimate"):
                return 200, {}, json.dumps({"estimate": {"credits": self.image_estimate}}).encode()
            with self.lock:
                self.made += 1
            return 200, {}, json.dumps({"id": str(7000 + self.made), "url": f"https://studio.example/a/{7000 + self.made}", "state": "done",
                                        "cost": {"credits": self.image_cost}}).encode()
        assert url == STUDIO_MCP and headers["Authorization"] == f"Bearer {STUDIO_TOKEN}", url
        if sent["method"] in ("server/discover", "initialize"):
            return mcp_fake.login_answer(sent, "studio-1")
        if sent["method"] == "notifications/initialized":
            return 202, {}, b""
        tool, arguments = sent["params"]["name"], sent["params"]["arguments"]
        if self.slow:
            time.sleep(self.slow)
        if self.gate is not None:
            self.gate.wait(10)
        with self.lock:
            self.made += 1
            number = 9000 + self.made
        if tool == "generate_video":
            answer = {"asset_id": str(number), "asset_url": f"https://studio.example/v/{number}", "state": "queued", "credits_used": self.cost,
                      "seconds": arguments.get("seconds", 10), "note": f"made from: {arguments['prompt']}", **self.extra}
        elif tool == "draft_post":
            answer = {"draft_id": str(number)}
        elif tool == "upload_media":
            answer = {"media_id": getattr(self, "media_id", f"med_{number}x7q")}
        else:
            answer = {"boost_id": str(number), "spent": 20}
        return self.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(answer)}], "structuredContent": answer})

    @staticmethod
    def reply(number, result, extra=None):
        return 200, {"Content-Type": "application/json", **(extra or {})}, json.dumps({"jsonrpc": "2.0", "id": number, "result": result}).encode()

    def tools(self):
        return [json.loads(body)["params"]["name"] for url, _h, body in self.calls if url == STUDIO_MCP and json.loads(body)["method"] == "tools/call"]


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Desk(unittest.TestCase):
    """The desk and its ledger, without the routes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds, self.state = os.path.join(self.tmp.name, "admin"), os.path.join(self.tmp.name, "state")
        for folder, name, value in (("example", "client_id", "client-id-123"), ("example", "client_secret", test_admin.SECRET),
                                    ("example@studio", "token", STUDIO_TOKEN), ("example@cli", "token", CLI_TOKEN)):
            os.makedirs(os.path.join(self.creds, folder), exist_ok=True)
            with open(os.path.join(self.creds, folder, name), "w") as handle:
                handle.write(value + "\n")
        # Friday 2027-01-15, 10:00 in Los Angeles.
        self.now = datetime(2027, 1, 15, 10, 0, tzinfo=ZoneInfo(ZONE)).timestamp()
        self.studio = FakeStudio()
        self.lines = []
        self.desk = self.make(config())

    def make(self, data, ledger=True):
        if getattr(self, "desk", None) is not None and self.desk.ledger is not None:
            self.desk.ledger.close()
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        desk = admin.AdminDesk(sites, self.creds, send=self.studio, monotonic=time.monotonic)
        held = acts.SpendLedger(self.state, clock=lambda: self.now, log=lambda **f: self.lines.append(f)) if ledger else None
        if held is not None:
            self.assertTrue(held.open())
            self.addCleanup(held.close)
        return acts.ActDesk(desk, held, self.creds, clock=lambda: self.now)

    def restart(self, data=None):
        self.desk = self.make(data or config())

    def total(self, connection="studio") -> dict:
        return [t for t in self.desk.totals("example") if t["connection"] == connection][0]

    def act(self, name="make_video", key="schedule/trend-watch/101/1", who="schedule/trend-watch/101", **arguments):
        arguments = arguments or {"prompt": PROMPT, "aspect": "9:16"}
        return self.desk.act("example", [{"key": key, "act": name, "arguments": arguments}], who)[0]

    def ledger_text(self) -> str:
        with open(os.path.join(self.state, acts.LEDGER_NAME), encoding="ascii") as handle:
            return handle.read()

    # ---- the plain path
    def test_an_act_is_made_its_cost_settled_and_only_its_id_link_and_status_leave(self):
        result = self.act()
        self.assertEqual(result["result"], "made", result)
        self.assertEqual(result["made"], {"id": "9001", "link": "https://studio.example/v/9001", "status": "queued"})
        self.assertEqual((result["cost"], result["spent"], result["budget"], result["left"], result["unit"]), (25, 25, 100, 75, "credits"))
        self.assertEqual(result["period"], "2027-W02")
        call = [json.loads(body) for url, _h, body in self.studio.calls if url == STUDIO_MCP][-1]
        self.assertEqual(call["params"]["arguments"], {"quality": "standard", "prompt": PROMPT, "aspect": "9:16"}, "the fixed arguments with the job's")
        self.assertNotIn("note", json.dumps(result), "nothing of the answer but the result's fields")

    def test_arguments_outside_the_limits_are_refused_and_nothing_is_called_or_reserved(self):
        for arguments, why in (({"prompt": PROMPT, "aspect": "4:3"}, "aspect: not one of the allowed values"),
                               ({"prompt": "x" * 301}, "prompt: not plain text"),
                               ({"prompt": PROMPT, "seconds": 31}, "seconds: not a whole number"),
                               ({"prompt": PROMPT, "quality": "ultra"}, "quality: a field"),
                               ({"aspect": "9:16"}, "prompt: required"),
                               ({"prompt": "line\x00break"}, "prompt: not plain text")):
            result = self.act(**arguments)
            self.assertEqual(result["result"], "refused")
            self.assertIn(why, result["why"])
            self.assertNotIn(PROMPT, result["why"], "the reason names the field, never the value")
        self.assertEqual(self.studio.tools(), [])
        self.assertNotIn('"t":"reserve"', self.ledger_text())

    def test_an_answer_with_anything_not_allowed_refuses_the_whole_result_and_still_counts(self):
        self.studio.extra = {"author": "Jane Doe"}
        result = self.act()
        self.assertEqual(result["result"], "refused")
        self.assertIn("answer: $.author", result["why"])
        self.assertNotIn("made", result)
        self.assertEqual(result["spent"], 25, "it was made and charged: counted")
        self.studio.extra = {"asset_url": "https://elsewhere.example/v/1"}
        self.assertEqual(self.act(key="schedule/trend-watch/101/2")["result"], "refused", "a link on another host")

    # ---- the budget
    def test_the_budget_per_act_per_run_and_per_period(self):
        self.assertEqual(self.act(key="schedule/a/1/1", who="schedule/a/1")["result"], "made")     # 25 of 100; run a/1: 25
        self.assertEqual(self.act(key="schedule/a/1/2", who="schedule/a/1")["result"], "made")     # 50; run a/1: 50
        third = self.act(key="schedule/a/1/3", who="schedule/a/1")                                  # reserve 40: run would be 90 + ... ok
        self.assertEqual(third["result"], "made")                                                   # 75; run a/1: 75
        fourth = self.act(key="schedule/a/1/4", who="schedule/a/1")
        self.assertEqual((fourth["result"], fourth["why"]), ("refused", "over_per_run"), "75 spent in the run + 40 held > 90")
        fifth = self.act(key="schedule/b/2/1", who="schedule/b/2")
        self.assertEqual((fifth["result"], fifth["why"]), ("refused", "over_budget"), "75 + 40 held > 100")
        self.assertEqual(self.studio.tools(), ["generate_video"] * 3)
        self.assertIn('"why":"over_budget"', self.ledger_text())

    def test_a_reservation_over_the_per_act_cap_is_refused(self):
        data = config()
        data["businesses"]["example"]["budgets"]["studio"]["per_act"] = 30
        self.desk = self.make(data)
        self.assertEqual(self.act()["why"], "over_per_act", "40 is held for a video: more than one act may cost")

    def test_no_budget_or_a_zero_budget_refuses_the_act(self):
        data = config()
        del data["businesses"]["example"]["budgets"]["studio"]
        self.desk = self.make(data)
        self.assertEqual(self.act()["why"], "no_budget")
        data["businesses"]["example"]["budgets"]["studio"] = {"unit": "credits", "period": "day", "amount": 0}
        self.desk = self.make(data)
        self.assertEqual(self.act()["why"], "no_budget")
        self.assertEqual(self.studio.tools(), [])

    def test_parallel_runs_never_overspend(self):
        # Every call the product gets waits at the gate until all eight runs
        # have reserved or been refused: the count does not depend on how
        # fast the machine is. (With a sleep instead, a slow runner let the
        # first two settle at 25 each before the last runs reserved; 50 + 40
        # fits in 100, so a third was made, rightly, and the count read 3.)
        gate = threading.Event()
        self.studio.gate = gate
        results = []

        def one(n):
            results.append(self.act(key=f"schedule/r{n}/1/1", who=f"schedule/r{n}/1"))

        threads = [threading.Thread(target=one, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        # The refusals come back at once; the reserved runs wait at the gate.
        # More than two held at once would leave fewer than six refusals.
        deadline = time.monotonic() + 10
        while len(results) < 6 and time.monotonic() < deadline:
            time.sleep(0.01)
        refused_while_held = len(results)
        gate.set()
        for thread in threads:
            thread.join()
        self.assertEqual(refused_while_held, 6, "40 is held per act: two fit in 100 at once, never a third")
        made = [r for r in results if r["result"] == "made"]
        self.assertEqual(len(made), 2, "40 is held per act: two fit in 100 at once")
        self.assertTrue(all(r["why"] == "over_budget" for r in results if r["result"] == "refused"))
        self.assertEqual(self.total()["spent"], 50)
        # Once both settled at 25, 50 + 40 fits: a third is made, and the
        # count still never passes the budget.
        self.studio.gate = None
        self.assertEqual(self.act(key="schedule/r9/1/1", who="schedule/r9/1")["result"], "made")
        self.assertEqual(self.act(key="schedule/r10/1/1", who="schedule/r10/1")["why"], "over_budget", "75 + 40 held > 100")
        self.assertLessEqual(self.total()["spent"], 100)

    def test_a_period_rolls_over_at_the_business_s_own_midnight(self):
        # Sunday 23:59 in Los Angeles is Monday 07:59 in UTC: still last week.
        self.now = datetime(2027, 1, 17, 23, 59, tzinfo=ZoneInfo(ZONE)).timestamp()
        for n in range(1, 4):
            self.assertEqual(self.act(key=f"schedule/x/{n}/1", who=f"schedule/x/{n}")["result"], "made")
        self.assertEqual(self.act(key="schedule/x/9/1", who="schedule/x/9")["why"], "over_budget")
        self.now = datetime(2027, 1, 18, 0, 1, tzinfo=ZoneInfo(ZONE)).timestamp()
        fresh = self.act(key="schedule/x/10/1", who="schedule/x/10")
        self.assertEqual((fresh["result"], fresh["period"], fresh["spent"]), ("made", "2027-W03", 25))
        key, start, end = acts.period_of("week", ZONE, self.now)
        self.assertEqual((key, start, end), ("2027-W03", "2027-01-18T00:00:00-08:00", "2027-01-25T00:00:00-08:00"))
        self.assertEqual(acts.period_of("month", ZONE, datetime(2027, 3, 31, 23, 30, tzinfo=ZoneInfo(ZONE)).timestamp())[0], "2027-03",
                         "06:30 UTC on April 1st is still March in Los Angeles")
        self.assertEqual(acts.period_of("day", ZONE, datetime(2027, 3, 14, 12, tzinfo=ZoneInfo(ZONE)).timestamp())[1:],
                         ("2027-03-14T00:00:00-08:00", "2027-03-15T00:00:00-07:00"), "a day of 23 hours where the clocks change")

    def test_a_restart_mid_reservation_counts_a_sent_call_and_releases_an_unsent_one(self):
        ledger = self.desk.ledger
        budget = self.desk.site("example").budgets["studio"]
        state, sent = ledger.reserve("example", "studio", "make_video", "schedule/c/1/1", "schedule/c/1", "schedule/c/1", 4000, budget, "2027-W02", "credits")
        self.assertEqual(state, "reserved")
        ledger.called(sent)
        state, unsent = ledger.reserve("example", "studio", "make_video", "schedule/c/1/2", "schedule/c/1", "schedule/c/1", 4000, budget, "2027-W02", "credits")
        self.assertEqual(state, "reserved")
        self.assertEqual(self.total()["reserved"], 80)
        self.restart()
        total = self.total()
        self.assertEqual((total["spent"], total["reserved"], total["unknown"]), (40, 0, 1), "the sent call counted at what was held")
        self.assertEqual(self.act(key="schedule/c/1/1", who="schedule/c/1")["result"], "present", "its key is not sent again")
        self.assertEqual(self.studio.tools(), [])
        self.assertIn('"result":"released"', self.ledger_text())

    def test_a_reservation_older_than_its_life_expires_as_counted(self):
        ledger = self.desk.ledger
        budget = self.desk.site("example").budgets["studio"]
        _state, rid = ledger.reserve("example", "studio", "make_video", "schedule/d/1/1", "schedule/d/1", "schedule/d/1", 4000, budget, "2027-W02", "credits")
        ledger.called(rid)
        self.now += acts.RESERVE_SECONDS + 1
        self.act(key="schedule/d/2/1", who="schedule/d/2")
        self.assertEqual(self.total()["spent"], 65, "40 for the lost call, 25 for the new one")

    def test_a_reported_cost_over_the_reservation_is_counted_and_holds_the_act(self):
        self.studio.cost = 55
        result = self.act()
        self.assertEqual((result["result"], result["why"], result["cost"], result["spent"]), ("made", "cost_over_reservation", 55, 55))
        held = self.act(key="schedule/trend-watch/102/1", who="schedule/trend-watch/102")
        self.assertEqual((held["result"], held["why"]), ("refused", "held"))
        self.assertEqual(self.total()["held"], ["make_video"])
        self.restart()
        self.assertEqual(self.act(key="schedule/trend-watch/103/1", who="schedule/trend-watch/103")["why"], "held", "a hold survives a restart")

    def test_a_cost_the_tool_does_not_report_counts_what_was_held(self):
        self.studio.extra = {}
        self.studio.cost = None
        result = self.act()
        self.assertEqual((result["result"], result["cost"], result["why"]), ("made", 40, "cost_not_reported"))

    # ---- the switches
    def test_the_stop_file_stops_every_act_at_once(self):
        open(os.path.join(self.creds, "example", "acts_stop"), "w").close()
        for name, arguments in (("make_video", {"prompt": PROMPT}), ("make_image", {"prompt": PROMPT})):
            self.assertEqual(self.act(name=name, **arguments)["why"], "stopped")
        self.assertEqual(self.studio.calls, [])
        self.assertEqual(self.desk.catalog("example")["switch"], "off")
        os.remove(os.path.join(self.creds, "example", "acts_stop"))
        self.assertEqual(self.act()["result"], "made")

    def test_the_stops_own_entry_stops_every_act_too(self):
        """The receiver writes the stop to its own Vault entry, which the lab mounts
        beside the admin client as <business>@stop (docs/connections.md)."""
        os.makedirs(os.path.join(self.creds, "example@stop"), exist_ok=True)
        open(os.path.join(self.creds, "example@stop", "acts_stop"), "w").close()
        self.assertEqual(self.act()["why"], "stopped")
        self.assertEqual(self.studio.calls, [])
        os.remove(os.path.join(self.creds, "example@stop", "acts_stop"))
        self.assertEqual(self.act()["result"], "made")

    def test_the_acts_switch_off_refuses_everything(self):
        self.desk = self.make(config(acts_switch="off"))
        self.assertEqual(self.act()["why"], "acts_off")
        self.desk = self.make(config(acts_switch=None) if False else {**config(), "businesses": {"example": {
            k: v for k, v in config()["businesses"]["example"].items() if k != "acts_switch"}}})
        self.assertEqual(self.act()["why"], "acts_off", "off unless a person writes `on`")

    def test_an_outward_act_runs_only_while_the_outward_switch_is_on(self):
        self.assertEqual(self.act(name="boost_post", post_id="123")["why"], "outward_off")
        self.desk = self.make(config(outward_switch="on"))
        result = self.act(name="boost_post", key="schedule/o/1/1", post_id="123")
        self.assertEqual((result["result"], result["cost"]), ("made", 20))

    def test_without_a_ledger_nothing_is_made(self):
        self.desk = self.make(config(), ledger=False)
        self.assertEqual(self.act()["why"], "no_ledger")
        self.assertEqual(self.studio.calls, [])

    # ---- the record
    def test_the_ledger_holds_sizes_and_ids_never_contents(self):
        self.act()
        self.act(key="schedule/trend-watch/101/2", **{"prompt": PROMPT + " again"})
        text = self.ledger_text()
        for content in (PROMPT, "neon", "https://", "studio.example", STUDIO_TOKEN, "made from"):
            self.assertNotIn(content, text, content)
        lines = [json.loads(line) for line in text.splitlines()]
        self.assertEqual([line["t"] for line in lines], ["reserve", "call", "settle", "reserve", "call", "settle"])
        self.assertEqual(lines[2]["made_id"], "9001")
        self.assertEqual(lines[5]["spent"], 5000, "the running total, in hundredths")
        self.assertEqual(os.stat(os.path.join(self.state, acts.LEDGER_NAME)).st_mode & 0o777, 0o600)

    def test_a_key_is_made_once_even_across_a_restart(self):
        first = self.act()
        self.restart()
        again = self.act()
        self.assertEqual((again["result"], again["made"]["id"], again["cost"]), ("present", first["made"]["id"], 25))
        self.assertEqual(self.studio.tools(), ["generate_video"])

    # ---- the command-line shape, estimates, and a chain
    def test_the_command_line_endpoint_with_its_token_and_a_live_estimate(self):
        result = self.act(name="make_image", key="schedule/i/1/1", who="schedule/i/1", prompt=PROMPT)
        self.assertEqual((result["result"], result["estimate"], result["cost"], result["made"]["id"]), ("made", 5, 4, "7001"))
        urls = [url for url, _h, _b in self.studio.calls]
        self.assertEqual(urls, [STUDIO_API + "/v1/gen/image/estimate", STUDIO_API + "/v1/gen/image"])
        self.studio.image_cost = 6
        over = self.act(name="make_image", key="schedule/i/1/2", who="schedule/i/1", prompt=PROMPT)
        self.assertEqual((over["result"], over["why"]), ("made", "cost_over_reservation"))
        self.assertEqual(self.act(name="make_image", key="schedule/i/1/3", who="schedule/i/1", prompt=PROMPT)["why"], "held")

    def test_an_estimate_over_what_is_left_is_refused_before_anything_is_made(self):
        self.studio.image_estimate = 31
        self.assertEqual(self.act(name="make_image", key="schedule/i/2/1", prompt=PROMPT)["why"], "over_budget")
        self.assertEqual([url for url, _h, _b in self.studio.calls], [STUDIO_API + "/v1/gen/image/estimate"])

    def test_a_video_then_its_draft_in_the_calendar(self):
        results = self.desk.act("example", [
            {"key": "schedule/t/1/1", "act": "make_video", "arguments": {"prompt": PROMPT}},
            {"key": "schedule/t/1/2", "act": "draft_in_calendar", "arguments": {"asset_url": "@1.link", "caption": "Out now"}}], "schedule/t/1")
        self.assertEqual([r["result"] for r in results], ["made", "made"])
        call = [json.loads(body) for url, _h, body in self.studio.calls if url == STUDIO_MCP][-1]
        self.assertEqual(call["params"]["arguments"]["asset_url"], results[0]["made"]["link"])
        self.assertEqual(results[1]["cost"], 0.5)
        refused = self.desk.act("example", [{"key": "schedule/t/2/1", "act": "draft_in_calendar", "arguments": {"asset_url": "@1.link"}}], "schedule/t/2")
        self.assertEqual(refused[0]["result"], "refused", "no earlier item")

    def with_upload(self):
        data = config()
        data["businesses"]["example"]["acts"].append(copy.deepcopy(UPLOAD))
        return data

    def test_an_act_that_only_attaches_to_a_draft_is_declared_inside(self):
        """`upload_media` looks outward by its name; naming the
        draft it attaches to (`attaches_to`) makes it inside, so it runs with
        the outward switch off. The declaration is held to its shape."""
        self.assertFalse(admin.parse_admin_config(json.dumps(self.with_upload()), {"example"})["example"].acts.acts["upload_media"].outward)
        self.desk = self.make(self.with_upload())
        result = self.act("upload_media", key="schedule/launch/3/1", who="schedule/launch/3",
                          draft_id="drf_k29xq1", file_url="https://studio.example/v/1")
        self.assertEqual((result["result"], result["made"]["id"]), ("made", "med_9001x7q"), result)

        def bad(edit):
            data = self.with_upload()
            edit(data["businesses"]["example"]["acts"][-1])
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})
        bad(lambda a: a.pop("attaches_to"))                                              # looks outward, says nothing
        bad(lambda a: a.update(outward=True))                                            # inside and outward at once
        bad(lambda a: a.update(attaches_to="file_url"))                                  # not an id, not a draft's
        bad(lambda a: a["fields"].update(post_id={"type": "id", "required": True}) or a.update(attaches_to="post_id"))   # not a draft
        bad(lambda a: a["fields"]["draft_id"].update(required=False))                    # it may attach to nothing
        bad(lambda a: a.update(attaches_to="nothing_draft"))                             # not one of its fields

    def test_ids_with_a_declared_prefix(self):
        """An id field may declare its system's prefix; such an id
        passes with an opaque body holding a digit, never a word or a name,
        and never where no prefix is declared."""
        self.desk = self.make(self.with_upload())
        for n, (made, ok) in enumerate((("med_9001x7q", True), ("med_8f3k-q2_Z", True), ("med_JaneDoe", False), ("med_12", False),
                                        ("ast_9001x7q", False), ("med_9001 x7", False)), 1):
            self.studio.media_id = made
            result = self.act("upload_media", key=f"schedule/launch/{n}/1", who=f"schedule/launch/{n}",
                              draft_id="drf_k29xq1", file_url="https://studio.example/v/1")
            self.assertEqual(result["result"] == "made", ok, (made, result))
        for n, draft in enumerate(("drf_abcdef", "drf_", "drafts_k29xq1", "k29xq1"), 20):
            result = self.act("upload_media", key=f"schedule/launch/{n}/1", who=f"schedule/launch/{n}", draft_id=draft,
                              file_url="https://studio.example/v/1")
            self.assertEqual((result["result"], result["why"]), ("refused", "arguments: draft_id: not an id"), draft)
        spec = {"type": "id", "prefix": "drf_", "required": True}
        self.assertTrue(admin.id_ok("1789_22", "drf_") and admin.id_ok("drf_k29xq1", "drf_") and not admin.id_ok("drf_k29xq1"))
        for prefix in ("DRF_", "drf", "drf-", "a_very_long_prefix_", 7):
            data = self.with_upload()
            data["businesses"]["example"]["acts"][-1]["fields"]["draft_id"] = dict(spec, prefix=prefix)
            with self.assertRaises(admin.AdminConfigError, msg=prefix):
                admin.parse_admin_config(json.dumps(data), {"example"})
        data = self.with_upload()
        data["businesses"]["example"]["acts"][-1]["fields"]["file_url"]["prefix"] = "drf_"
        with self.assertRaises(admin.AdminConfigError, msg="a prefix is for an id only"):
            admin.parse_admin_config(json.dumps(data), {"example"})


    def test_a_run_of_eight_acts_uses_what_earlier_ones_made_and_the_budget_still_caps_it(self):
        """A person may let a job ask for up to 8 acts a run; a
        later act may use what any earlier one made (`@5`), and the run's
        `per_run` still refuses what would pass it."""
        def draft(n):
            return {"act": "draft_in_calendar", "arguments": {"asset_url": f"@{n}.link"}}
        asked = [{"act": "make_video", "arguments": {"prompt": PROMPT}}, draft(1), {"act": "make_video", "arguments": {"prompt": PROMPT}}, draft(3),
                 {"act": "make_video", "arguments": {"prompt": PROMPT}}, draft(5), draft(3), draft(1)]
        self.assertEqual(len(asked), acts.MAX_ITEMS)
        results = self.desk.act("example", [{"key": f"schedule/launch/9/{n}", **item} for n, item in enumerate(asked, 1)], "schedule/launch/9")
        self.assertEqual([(r["result"], r["why"] if r["result"] != "made" else "") for r in results],
                         [("made", ""), ("made", ""), ("made", ""), ("made", ""), ("refused", "over_per_run"),
                          ("refused", "arguments: asset_url: item 5 made no link"), ("made", ""), ("made", "")])
        self.assertEqual(self.studio.tools().count("generate_video"), 2, "the third video would pass the run's 90 credits")
        self.assertLessEqual(self.total()["spent"], 90)

    def test_a_declared_length_takes_a_random_body_without_a_digit(self):
        """The other company's content ids: `a_` and 16 base64url characters of 12 random
        bytes, digit-free about once in fifteen. With `length` declared the
        body is held to that length and alphabet, digit or not; a word that
        is not exactly that long is refused."""
        data = self.with_upload()
        upload = data["businesses"]["example"]["acts"][-1]
        upload["answer"]["types"]["media_id"] = {"type": "id", "prefix": ["m_", "a_"], "length": 16}
        upload["fields"]["draft_id"] = {"type": "id", "prefix": "a_", "length": 16, "required": True}
        self.desk = self.make(data)
        for n, (made, ok) in enumerate((("a_AbCdEfGhIjKlMnOp", True), ("m_Ab-d_fGhIjKlMn9z", True), ("a_JaneDoe", False), ("a_AbCdEfGhIjKlMnOpQ", False),
                                        ("a_AbCdEfGhIjKlMn+p", False), ("r_AbCdEfGhIjKlMnOp", False), ("m_AbCdEfGhIjKlMnOp-poster", False)), 40):
            self.studio.media_id = made
            result = self.act("upload_media", key=f"schedule/launch/{n}/1", who=f"schedule/launch/{n}", draft_id="a_ZyXwVuTsRqPoNmLk",
                              file_url="https://studio.example/v/1")
            self.assertEqual(result["result"] == "made", ok, (made, result))
        self.assertEqual(self.act("upload_media", key="schedule/launch/60/1", who="schedule/launch/60", draft_id="a_Short",
                                  file_url="https://studio.example/v/1")["why"], "arguments: draft_id: not an id")
        # Each of 12 random bytes, as base64url: every such body passes.
        import base64
        import secrets
        spec = {"prefixes": ("a_",), "length": 16, "alphabet": "base64url"}
        self.assertTrue(all(admin.id_ok("a_" + base64.urlsafe_b64encode(secrets.token_bytes(12)).decode(), spec) for _ in range(500)))
        for bad in ({"length": 16}, {"prefix": "a_", "length": 5}, {"prefix": "a_", "length": 65}, {"prefix": "a_", "alphabet": "hex"},
                    {"prefix": "a_", "length": 16, "alphabet": "emoji"}, {"prefix": ["a_"] * 2, "length": 16}, {"prefix": [], "length": 16}):
            broken = self.with_upload()
            broken["businesses"]["example"]["acts"][-1]["answer"]["types"]["media_id"] = {"type": "id", **bad}
            with self.assertRaises(admin.AdminConfigError, msg=bad):
                admin.parse_admin_config(json.dumps(broken), {"example"})


class OneShape(Desk):
    """The Google desk's acts in the same list, under the same switches,
    stop file, ledger and keys (docs/tools.md, docs/google.md)."""

    def make(self, data, ledger=True):
        data = copy.deepcopy(data)
        data["businesses"]["example"]["acts"] += [{"name": "doc_section", "via": "google"}, {"name": "share", "via": "google"}]
        return super().make(data, ledger)

    def external(self, name="doc_section", key="ghost/77.1/notes", outward=False, perform=None):
        return self.desk.external("example", name, key, "ghost/77.1", outward,
                                  perform or (lambda: ("1AbC_doc-77", "https://docs.google.com/document/d/1AbC_doc-77/edit", "written")))

    def test_a_listed_google_act_is_made_keyed_and_recorded_once(self):
        first = self.external()
        self.assertEqual((first["result"], first["made"]["id"], first["cost"]), ("made", "1AbC_doc-77", 0))
        self.restart()
        again = self.external(perform=lambda: self.fail("a made key is never made again"))
        self.assertEqual((again["result"], again["made"]["id"]), ("present", "1AbC_doc-77"))
        self.assertNotIn("docs.google.com", self.ledger_text())
        self.assertEqual(self.total()["spent"], 0, "free: nothing counted against a budget")

    def test_an_unlisted_one_an_outward_one_and_the_stop_file(self):
        self.assertEqual(self.external(name="file_trash")["why"], "not_listed")
        self.assertEqual(self.external(name="share", key="ghost/77.1/s", outward=True)["why"], "outward_off")
        self.desk = self.make(config(outward_switch="on"))
        self.assertEqual(self.external(name="share", key="ghost/77.1/s", outward=True)["result"], "made")
        open(os.path.join(self.creds, "example", "acts_stop"), "w").close()
        self.assertEqual(self.external(key="ghost/77.1/n2")["why"], "stopped")

    def test_a_desk_failure_is_a_failure_and_the_act_routes_refuse_a_google_act(self):
        def broken():
            raise RuntimeError("down")
        self.assertEqual(self.external(perform=broken)["result"], "failed")
        self.assertEqual(self.act(name="doc_section", file_id="x")["why"], "google_act_on_its_route")
        self.assertNotIn("doc_section", json.dumps(self.desk.catalog("example")["acts"]))

    def test_a_free_act_needs_no_budget(self):
        data = config()
        data["businesses"]["example"]["acts"][2]["cost"] = {"per_call": 0}
        del data["businesses"]["example"]["budgets"]["studio"]
        self.desk = self.make(data)
        made = self.desk.act("example", [{"key": "schedule/f/1/1", "act": "draft_in_calendar",
                                          "arguments": {"asset_url": "https://studio.example/v/1"}}], "schedule/f/1")[0]
        self.assertEqual((made["result"], made["cost"]), ("made", 0))
        self.assertEqual(self.act(key="schedule/f/1/2")["why"], "no_budget", "an act that costs still needs one")

    def test_the_google_acts_are_the_google_desk_s(self):
        import google_desk
        self.assertEqual(acts.GOOGLE_ACTS, google_desk.ACTS, "one list of Google acts, in both desks")

    def test_the_google_listing_is_strict(self):
        for bad in ({"name": "delete_forever", "via": "google"}, {"name": "share", "via": "google", "tool": "x"}):
            data = config()
            data["businesses"]["example"]["acts"].append(bad)
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})


class Configuration(unittest.TestCase):
    def parse(self, data):
        return admin.parse_admin_config(json.dumps(data), {"example"})

    def test_the_example_parses_and_the_switches_default_off(self):
        site = self.parse(config())["example"].acts
        self.assertEqual(sorted(site.acts), ["boost_post", "draft_in_calendar", "make_image", "make_video"])
        self.assertTrue(site.switch)
        self.assertFalse(site.outward, "outward off unless a person writes `on`")
        entry = config()["businesses"]["example"]
        entry.pop("acts_switch")
        self.assertFalse(self.parse({"businesses": {"example": entry}})["example"].acts.switch)

    def test_the_engine_s_example_parses_with_both_switches_off(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "admin.example.json"), encoding="utf-8") as handle:
            site = admin.parse_admin_config(handle.read(), {"example"})["example"].acts
        self.assertEqual((site.switch, site.outward), (False, False), "nothing is made, and nothing goes outward, until a person says so")
        self.assertTrue(site.acts["boost_post"].outward)
        self.assertEqual(site.acts["draft_in_calendar"].per_call, 0)

    def test_bad_acts_stop_the_broker(self):
        def bad(edit):
            data = config()
            edit(data["businesses"]["example"])
            with self.assertRaises(admin.AdminConfigError):
                self.parse(data)

        bad(lambda e: e["acts"][0].update(tool="publish_video"))                       # looks outward, not marked
        bad(lambda e: e["acts"][0].update(tool="send_newsletter"))
        bad(lambda e: e["acts"][0].update(name="share_clip"))
        bad(lambda e: e["acts"][0].update(connection="funnel"))                         # not a connection
        bad(lambda e: e["acts"][0].pop("connection"))                                   # the reading client
        bad(lambda e: e["acts"][0].update(tool="get_comment_trends"))                   # a reading query's tool
        bad(lambda e: e["acts"][0]["cost"].pop("reserve"))                              # cost from the answer, nothing held
        bad(lambda e: e["acts"][0]["cost"].update(per_call=1.005))
        bad(lambda e: e["acts"][0]["answer"]["types"]["asset_url"].update(hosts=[]))    # a link anywhere
        bad(lambda e: e["acts"][0]["answer"]["types"].update(words={"type": "phrase"}))
        bad(lambda e: e["acts"][0].update(fixed={"prompt": "x"}))                       # fixed and settable
        bad(lambda e: e["acts"][0].update(unknown=1))
        bad(lambda e: e["acts"][0]["result"].update(id="credits_used"))
        bad(lambda e: e["acts"][1].update(via="shell"))
        bad(lambda e: e["acts"][1].pop("path"))
        bad(lambda e: e.update(time_zone="Mars/Olympus"))
        bad(lambda e: e.update(acts_switch=True))
        bad(lambda e: e.update(outward_switch="yes"))
        bad(lambda e: e["budgets"]["studio"].update(period="year"))
        bad(lambda e: e["budgets"]["studio"].update(unit="dollars"))
        bad(lambda e: e["budgets"].update(nowhere={"unit": "credits", "period": "day", "amount": 1}))
        bad(lambda e: e["acts"].append(copy.deepcopy(e["acts"][0])))                   # a name twice

    def test_a_draft_tool_is_not_outward_by_its_name(self):
        site = self.parse(config())["example"].acts
        self.assertFalse(site.acts["draft_in_calendar"].outward)
        self.assertTrue(acts._outward_by_name("schedule_post") and acts._outward_by_name("boost_post"))
        self.assertFalse(acts._outward_by_name("draft_post") or acts._outward_by_name("generate_video"))


class Routes(Case):
    """The tick's route and the ghost's, end to end through the broker."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        creds = os.path.join(self.tmp.name, "admin")
        for folder, name, value in (("example", "client_id", "client-id-123"), ("example", "client_secret", test_admin.SECRET),
                                    ("example@studio", "token", STUDIO_TOKEN), ("example@cli", "token", CLI_TOKEN)):
            os.makedirs(os.path.join(creds, folder), exist_ok=True)
            with open(os.path.join(creds, folder, name), "w") as handle:
                handle.write(value + "\n")
        self.studio, reads = FakeStudio(), test_admin.FakeAdmin()

        def send(method, url, headers, body, timeout):
            return (reads if url in (test_admin.TOKEN_URL, test_admin.MCP_URL) or mcp_fake.METADATA in url else self.studio)(method, url, headers, body, timeout)

        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(config()), {"example", "empty"}), creds, send=send,
                                            monotonic=lambda: self.mono)
        ledger = acts.SpendLedger(os.path.join(self.tmp.name, "state"), clock=lambda: self.now)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        self.broker.acts = acts.ActDesk(self.broker.admin, ledger, creds, clock=lambda: self.now)

    def post(self, target, body, claims=None):
        self.now += 1
        token = sign(claims or tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        raw = json.dumps(body).encode()
        return self.broker.handle("POST", target, {"authorization": f"Bearer {token}"}, "192.0.2.70", raw)

    def test_the_tick_makes_a_schedule_s_acts_and_gets_the_totals(self):
        status, answer = self.post("/v1/admin/act", {"items": [{"key": "schedule/trend-watch/101/1", "act": "make_video", "arguments": {"prompt": PROMPT}}]})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["results"][0]["result"], "made")
        self.assertEqual([t["spent"] for t in answer["spend"] if t["connection"] == "studio"], [25])
        line = [line for line in self.lines if line.get("event") == "admin_act"][-1]
        self.assertEqual((line["made"], line["cost"]), (1, 25.0))
        self.assertNotIn(PROMPT, json.dumps(self.lines))

    def test_the_act_route_refuses_other_identities_and_other_shapes(self):
        body = {"items": [{"key": "schedule/trend-watch/101/1", "act": "make_video", "arguments": {"prompt": PROMPT}}]}
        observe = observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(self.post("/v1/admin/act", body, observe)[0], 403)
        for wrong in ({"items": []}, {"items": [{"key": "ghost/1/2", "act": "make_video", "arguments": {}}]},
                      {"items": [{"key": "schedule/a/1/1", "act": "Make Video", "arguments": {}}]},
                      {"items": [{"key": "schedule/a/1/1", "act": "make_video", "arguments": {}},
                                 {"key": "schedule/b/2/1", "act": "make_video", "arguments": {}}]}):
            self.assertEqual(self.post("/v1/admin/act", wrong)[0], 400, wrong)
        nine = {"items": [{"key": f"schedule/a/1/{n}", "act": "make_video", "arguments": {"prompt": PROMPT}} for n in range(1, acts.MAX_ITEMS + 2)]}
        self.assertEqual(self.post("/v1/admin/act", nine)[0], 400, "more than a run's most acts")
        self.assertEqual(self.studio.calls, [])

    def test_the_spend_route_and_the_read_route_show_the_budget(self):
        self.post("/v1/admin/act", {"items": [{"key": "schedule/trend-watch/101/1", "act": "make_video", "arguments": {"prompt": PROMPT}}]})
        observe = observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        status, answer = self.post("/v1/admin/spend", {"schema": 1}, observe)
        self.assertEqual(status, 200)
        studio = [item for item in answer["spend"] if item["connection"] == "studio"][0]
        self.assertEqual((studio["spent"], studio["budget"], studio["share"], studio["period"]), (25, 100, 0.25, "week"))
        status, payload = self.post("/v1/admin/read", {"schema": 1}, observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        catalog = json.loads(payload)["acts"]
        self.assertEqual({a["act"] for a in catalog["acts"]}, {"make_video", "make_image", "draft_in_calendar", "boost_post"})
        self.assertNotIn("generate_video", json.dumps(catalog), "never the tool's own name")
        self.assertNotIn("standard", json.dumps(catalog), "never a fixed argument")


class ActsOnly(Routes):
    """A business that lists acts and reads nothing: its read answers the
    catalog and no queries."""

    def setUp(self):
        super().setUp()
        data = config(queries=[])
        data["businesses"]["example"].pop("propose")
        self.broker.admin.sites = admin.parse_admin_config(json.dumps(data), {"example", "empty"})

    def test_the_read_has_the_acts_and_no_queries(self):
        status, payload = self.post("/v1/admin/read", {"schema": 1}, observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(status, 200)
        answer = json.loads(payload)
        self.assertEqual(answer["results"], {})
        self.assertEqual(answer["acts"]["switch"], "on")


class GhostRoute(test_session_grant.SessionCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        creds = os.path.join(tmp.name, "admin")
        for folder, name, value in (("example@studio", "token", STUDIO_TOKEN), ("example@cli", "token", CLI_TOKEN)):
            os.makedirs(os.path.join(creds, folder), exist_ok=True)
            with open(os.path.join(creds, folder, name), "w") as handle:
                handle.write(value + "\n")
        self.studio = FakeStudio()
        desk = admin.AdminDesk(admin.parse_admin_config(json.dumps(config()), {"example"}), creds, send=self.studio, monotonic=lambda: self.mono)
        ledger = acts.SpendLedger(os.path.join(tmp.name, "state"), clock=lambda: self.now)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        self.broker.acts = acts.ActDesk(desk, ledger, creds, clock=lambda: self.now)
        self.port.acts = self.broker.acts

    def act_grant(self, n=2):
        status, body = self.ask(sign(test_broker.claims()), "author", json.dumps({"purpose": "author", "session_anchor": test_session_grant.ANCHOR,
                                                                                    "acts": n}).encode())
        self.assertEqual(status, 200, self.last())
        status, answer = self.redeem(body["ticket"])
        self.assertEqual(answer["session"]["acts"], n, "the ghosts tool offers acts from this")
        return answer["session"]["grant"]

    def test_a_ghost_whose_ticket_allows_acts_makes_one_and_its_session_records_it(self):
        grant = self.act_grant()
        status, info = self.call("GET", "/v1/session/grant", grant)
        self.assertEqual(info["acts"]["max"], 2)
        self.assertIn("make_video", json.dumps(info["acts"]["catalog"]))
        status, answer = self.call("POST", "/v1/session/act", grant, {"key": "launch-clip", "act": "make_video", "arguments": {"prompt": PROMPT}})
        self.assertEqual((status, answer["result"], answer["cost"]), (200, "made", 25), self.lines[-1])
        self.assertTrue(answer["recorded"])
        (note,) = [e for e in self.store.appended() if e["type"] == "ghost.report"]
        self.assertIn("Made make_video 9001 for 25 credits", note["payload"]["text"])
        self.assertEqual(note["payload"]["refs"], [{"kind": "link", "ref": "https://studio.example/v/9001"}])
        self.assertNotIn(PROMPT, json.dumps(note))
        self.call("POST", "/v1/session/act", grant, {"key": "second", "act": "make_video", "arguments": {"prompt": PROMPT}})
        status, answer = self.call("POST", "/v1/session/act", grant, {"key": "third", "act": "make_video", "arguments": {"prompt": PROMPT}})
        self.assertEqual((status, answer["reason"]), (429, "act_limit"))
        status, again = self.call("POST", "/v1/session/act", grant, {"key": "launch-clip", "act": "make_video", "arguments": {"prompt": PROMPT}})
        self.assertEqual((status, again["result"]), (200, "present"), "a retry of a made key is answered, not counted")

    def test_a_grant_without_acts_and_a_ticket_that_asks_wrongly(self):
        grant = self.grant()
        status, answer = self.call("POST", "/v1/session/act", grant, {"key": "x", "act": "make_video", "arguments": {"prompt": PROMPT}})
        self.assertEqual((status, answer["reason"]), (429, "act_limit"))
        for body in ({"purpose": "author", "acts": 1}, {"purpose": "author", "session_anchor": test_session_grant.ANCHOR, "acts": 4},
                     {"purpose": "author", "session_anchor": test_session_grant.ANCHOR, "acts": True},
                     {"purpose": "second-review", "session_anchor": test_session_grant.ANCHOR, "acts": 1}):
            claims = test_broker.claims()
            status, _ = self.ask(sign(claims), body["purpose"], json.dumps(body).encode())
            self.assertEqual(status, 403, body)
        self.assertEqual(self.studio.calls, [])


if __name__ == "__main__":
    unittest.main()
