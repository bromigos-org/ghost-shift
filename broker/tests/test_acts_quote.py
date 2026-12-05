"""A quote the product refuses says why (acts.py `_quote_refused`; docs/tools.md):
a studio's `via: http` acts quoted with `estimate.wrap`, `arguments: {"kind": ...}`
and `carry: {"confirmation_token": ...}`, the way the other company's are in the lab's
broker configuration, against a strict stand-in of the product's API that
answers 400 `{"error": {"code": "validation"}}` to any body of another shape.

The first real act was refused as plain `no_estimate`: the quote answered 400
with a JSON error, and only the product's own logs said why. Now the reason
carries the status and the code (`no_estimate:http_400:validation`), never
the message; nothing is held or counted, as before. Every name is made up.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import connections  # noqa: E402
import test_acts  # noqa: E402

API = "https://api.studio.example/v1"
TOKEN = "pat_" + "q" * 40
ZONE = "America/Los_Angeles"
PROMPT = "a paper boat crossing a puddle after rain"
MESSAGE = "Prompt mentions Jane Doe; refused."
ANSWER = {"keys": ["credits", "charged", "refunded", "net"], "dimensions": {"status": ["queued", "running", "succeeded", "failed", "canceled"]},
          "types": {"id": {"type": "id"}, "error": {"type": "drop"}}, "max_items": 20}


def act(kind: str, fields: dict, fixed: dict) -> dict:
    """A studio act shaped like the other company's in the lab (helm/agent-broker/instances/acme.yaml)."""
    return {"name": f"make_{kind}", "tool": f"generate_{kind}", "connection": "studio", "via": "http", "path": f"/generate/{kind}",
            "method": "POST", "idempotency_header": "Idempotency-Key", "no_charge_statuses": [400, 402, 409, 422, 429],
            "fields": fields, "fixed": fixed, "answer": copy.deepcopy(ANSWER), "result": {"id": "id", "status": "status"},
            "cost": {"from_answer": "credits.net", "tolerance_pct": 0, "settled_by": {"act": "job_status", "statuses": ["succeeded", "failed", "canceled"]},
                     "estimate": {"path": "/jobs/cost", "wrap": kind, "arguments": {"kind": kind}, "cost_field": "credits",
                                  "carry": {"confirmation_token": "confirmation_token"}}}}


IMAGE = act("image", {"model": {"type": "string", "values": ["flux-3-image", "imagen-4"], "required": True},
                      "prompt": {"type": "string", "max": 600, "required": True},
                      "aspect_ratio": {"type": "string", "values": ["1:1", "9:16"]}},
            {"num_images": 1, "render_quality": "auto"})
VIDEO = act("video", {"model": {"type": "string", "values": ["kling-v3-t2v"], "required": True},
                      "prompt": {"type": "string", "max": 600, "required": True},
                      "duration_seconds": {"type": "integer", "max": 5, "values": [1, 2, 3, 4, 5], "required": True}},
            {"generate_audio": False})
# The job's status: free, its answer the job's, with `credits` once it finished.
JOB_STATUS = {"name": "job_status", "tool": "get_job", "connection": "studio", "via": "http", "method": "GET", "path": "/jobs/{job_id}",
              "fields": {"job_id": {"type": "id", "required": True}}, "answer": copy.deepcopy(ANSWER), "result": {"id": "id", "status": "status"},
              "cost": {"per_call": 0}}
# What the product takes for each kind: exactly the act's fixed and argument fields.
TAKES = {"image": {"model", "prompt", "aspect_ratio", "num_images", "render_quality"},
         "video": {"model", "prompt", "duration_seconds", "generate_audio"}}


def config(*extra_fixed) -> dict:
    image, video = copy.deepcopy(IMAGE), copy.deepcopy(VIDEO)
    for name, value in extra_fixed:
        image["fixed"][name] = value
        video["fixed"][name] = value
    return {"businesses": {"example": {
        "token_url": "https://admin.studio.example/oauth/token", "mcp_url": "https://admin.studio.example/mcp", "scopes": [],
        "connections": {"studio": {"auth": "token", "api_url": API}},
        "time_zone": ZONE, "acts_switch": "on",
        "budgets": {"studio": {"unit": "credits", "period": "month", "amount": 5000, "per_act": 300, "per_run": 600}},
        "acts": [image, video, copy.deepcopy(JOB_STATUS)]}}}


class StrictStudio:
    """The product's API, strict about shapes: anything but the expected body
    is a 400 `{"error": {"code": "validation", "message": ...}}`."""

    def __init__(self):
        self.calls, self.made, self.tokens = [], 0, {}
        # Each job: [status, credits once finished or None].
        self.jobs = {}

    @staticmethod
    def refuse(code="validation"):
        return 400, {"Content-Type": "application/json"}, json.dumps({"error": {"code": code, "message": MESSAGE}}).encode()

    def __call__(self, method, url, headers, body, timeout):
        sent = json.loads(body) if body else None
        self.calls.append((method, url, dict(headers), copy.deepcopy(sent)))
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        if url == API + "/jobs/cost":
            # Exactly {"kind": K, K: {the act's fields}}: nothing else at the top,
            # and no token, key or broker field inside.
            kind = sent.get("kind") if isinstance(sent, dict) else None
            if kind not in TAKES or set(sent) != {"kind", kind} or not isinstance(sent[kind], dict) or set(sent[kind]) - TAKES[kind]:
                return self.refuse()
            if "Idempotency-Key" in headers:
                return self.refuse()
            token = f"ct_{len(self.tokens) + 1:04d}abcdef"
            price = 12 if kind == "image" else 60
            self.tokens[token] = (kind, sent[kind], price)
            return 200, {}, json.dumps({"credits": price, "confirmation_token": token}).encode()
        for kind in TAKES:
            if url == f"{API}/generate/{kind}":
                # The quoted fields, flat, plus the quote's token at the top, with a key.
                token = sent.pop("confirmation_token", None) if isinstance(sent, dict) else None
                quoted = self.tokens.get(token)
                if quoted is None or quoted[0] != kind or sent != quoted[1] or not headers.get("Idempotency-Key"):
                    return self.refuse()
                self.made += 1
                job = str(7000 + self.made)
                self.jobs[job] = ["queued", None]
                # Accepted: the job is queued, and its cost is not known yet (the other company's 202).
                return 202, {}, json.dumps({"id": job, "status": "queued", "error": None}).encode()
        if method == "GET" and url.startswith(API + "/jobs/"):
            job = url.rsplit("/", 1)[1]
            if job not in self.jobs:
                return 404, {}, json.dumps({"error": {"code": "not_found"}}).encode()
            status, credits = self.jobs[job]
            return 200, {}, json.dumps({"id": job, "status": status, **({"credits": credits} if credits else {})}).encode()
        return 404, {}, b"{}"

    def finish(self, job, status, charged, refunded=0):
        self.jobs[job] = [status, {"charged": charged, "refunded": refunded, "net": charged - refunded}]


class QuoteRefusals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds, self.state = os.path.join(self.tmp.name, "admin"), os.path.join(self.tmp.name, "state")
        os.makedirs(os.path.join(self.creds, "example@studio"))
        with open(os.path.join(self.creds, "example@studio", "token"), "w") as handle:
            handle.write(TOKEN + "\n")
        self.now = datetime(2027, 1, 15, 10, 0, tzinfo=ZoneInfo(ZONE)).timestamp()
        self.api = StrictStudio()
        self.desk = None
        self.desk = self.make(config())

    def make(self, data):
        if self.desk is not None:
            self.desk.ledger.close()
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        ledger = acts.SpendLedger(self.state, clock=lambda: self.now)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        return acts.ActDesk(admin.AdminDesk(sites, self.creds, send=self.api, monotonic=time.monotonic), ledger, self.creds, clock=lambda: self.now)

    def act(self, name, arguments, key="schedule/studio/1/1"):
        return self.desk.act("example", [{"key": key, "act": name, "arguments": arguments}], "schedule/studio/1")[0]

    def ledger_text(self):
        with open(os.path.join(self.state, acts.LEDGER_NAME), encoding="ascii") as handle:
            return handle.read()

    def check_made(self, kind, arguments, price):
        result = self.act(f"make_{kind}", arguments)
        self.assertEqual((result["result"], result["cost"], result["estimate"]), ("made", price, price), result)
        quote, submit = [c for c in self.api.calls if c[0] == "POST"]
        fields = {**config()["businesses"]["example"]["acts"][0 if kind == "image" else 1]["fixed"], **arguments}
        self.assertEqual(quote[3], {"kind": kind, kind: fields}, "the quote: exactly the act's fields under the kind")
        self.assertNotIn("Idempotency-Key", quote[2])
        token = submit[3]["confirmation_token"]
        self.assertTrue(token.startswith("ct_"))
        self.assertEqual({k: v for k, v in submit[3].items() if k != "confirmation_token"}, fields, "the submit: the same fields, flat")
        self.assertTrue(submit[2]["Idempotency-Key"])
        self.assertNotIn(token, self.ledger_text() + json.dumps(result), "the token is never recorded or answered")

    def test_an_image_is_quoted_and_made_in_the_product_s_shapes(self):
        self.check_made("image", {"model": "flux-3-image", "prompt": PROMPT, "aspect_ratio": "9:16"}, 12)

    def test_a_video_is_quoted_and_made_in_the_product_s_shapes(self):
        self.check_made("video", {"model": "kling-v3-t2v", "prompt": PROMPT, "duration_seconds": 5}, 60)

    def test_a_refused_quote_says_its_status_and_code_and_nothing_is_held(self):
        # A fixed field the product does not take: its quote answers 400 validation.
        self.desk = self.make(config(("project", "launch")))
        for name, arguments in (("make_image", {"model": "imagen-4", "prompt": PROMPT}),
                                ("make_video", {"model": "kling-v3-t2v", "prompt": PROMPT, "duration_seconds": 3})):
            result = self.act(name, arguments, key=f"schedule/studio/1/{1 + (name == 'make_video')}")
            self.assertEqual((result["result"], result["why"]), ("refused", "no_estimate:http_400:validation"), result)
            self.assertNotIn("cost", result)
        self.assertEqual([c[1] for c in self.api.calls], [API + "/jobs/cost"] * 2, "never submitted")
        text = self.ledger_text()
        self.assertNotIn('"t":"reserve"', text, "nothing held")
        self.assertIn('"why":"no_estimate"', text, "the ledger keeps the reason word")
        self.assertNotIn("Jane", text + json.dumps(self.desk.totals("example")))
        self.assertEqual(self.desk.totals("example")[0]["spent"], 0)

    def test_the_code_is_held_to_a_safe_shape(self):
        refused = acts._quote_refused
        self.assertEqual(refused("http_400", {"error": {"code": "validation", "message": MESSAGE}}), "no_estimate:http_400:validation")
        self.assertEqual(refused("http_402", {"code": "insufficient_credits", "detail": MESSAGE}), "no_estimate:http_402:insufficient_credits")
        self.assertEqual(refused("tool_error", {"error": "rate_limited", "message": MESSAGE}), "no_estimate:tool_error:rate_limited")
        for wrong in ({"error": {"code": "Validation"}}, {"error": {"code": "bad code"}}, {"error": {"code": "9lives"}}, {"error": MESSAGE},
                      {"code": 422}, {"message": MESSAGE}, {}, {"error": {"code": "a" * 41}}):
            self.assertEqual(refused("http_400", wrong), "no_estimate:http_400", wrong)
        # Within the reason's 60 characters, whole or not at all.
        self.assertEqual(refused("http_400", {"code": "a" * 39}), "no_estimate:http_400:" + "a" * 39)
        self.assertEqual(refused("http_400", {"code": "a" * 40}), "no_estimate:http_400", "61 characters: the code is left out, never cut")
        self.assertLessEqual(len(refused("tool_error", {"error": "a" * 40})), 60)
        self.assertEqual(refused("tool_error", {"error": "a" * 40}), "no_estimate:tool_error", "a code that would be cut is left out")


class SettledByStatus(QuoteRefusals):
    """`cost.settled_by`: an accepted job counts at its quote until its
    status, read through the business's `job_status`, says what it cost."""

    def image(self, key="schedule/studio/1/1"):
        return self.act("make_image", {"model": "flux-3-image", "prompt": PROMPT}, key=key)

    def status(self, job, key="schedule/studio/2/1"):
        return self.desk.act("example", [{"key": key, "act": "job_status", "arguments": {"job_id": job}}], "schedule/studio/2")[0]

    def spent(self):
        return self.desk.totals("example")[0]["spent"]

    def test_an_accepted_job_counts_its_quote_then_a_succeeded_one_its_net(self):
        made = self.image()
        self.assertEqual((made["result"], made["why"], made["cost"]), ("made", "cost_not_reported", 12))
        self.assertEqual(self.spent(), 12)
        self.api.finish(made["made"]["id"], "succeeded", 10)
        read = self.status(made["made"]["id"])
        self.assertEqual(read["result"], "made", read)
        self.assertEqual(read["settled"], {"act": "make_image", "id": made["made"]["id"], "cost": 10, "was": 12})
        self.assertEqual(self.spent(), 10, "the count equals the net")
        # Once: read again, nothing moves; and it survives a restart.
        self.status(made["made"]["id"], key="schedule/studio/2/2")
        self.desk = self.make(config())
        self.assertEqual(self.spent(), 10)
        self.assertIn('"t":"resettle"', self.ledger_text())
        self.assertNotIn("settled", self.status(made["made"]["id"], key="schedule/studio/2/3"))
        self.assertEqual(self.spent(), 10)

    def test_a_failed_job_s_refund_lowers_the_count_to_nothing(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.assertEqual(self.status(made["made"]["id"])["settled"]["cost"], 0)
        self.assertEqual(self.spent(), 0)
        self.assertEqual(self.desk.ledger.earlier("schedule/studio/1/1")["result"], "made", "it was made; it cost nothing")

    def test_a_job_that_never_reports_keeps_its_quote(self):
        made = self.image()
        job = made["made"]["id"]
        self.api.jobs[job] = ["running", None]
        self.assertNotIn("settled", self.status(job))
        self.api.jobs[job] = ["succeeded", None]                    # finished, but says no cost
        self.assertNotIn("settled", self.status(job, key="schedule/studio/2/2"))
        self.assertEqual(self.spent(), 12)

    def test_a_net_above_the_quote_is_counted_and_holds_the_act(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "succeeded", 15)
        read = self.status(made["made"]["id"])
        self.assertEqual((read["settled"]["cost"], read["settled"]["held"]), (15, "cost_over_reservation"))
        self.assertEqual(self.spent(), 15, "counted in full")
        again = self.image(key="schedule/studio/3/1")
        self.assertEqual((again["result"], again["why"]), ("refused", "held"))

    def test_the_settling_act_is_held_to_its_shape(self):
        def bad(edit):
            data = config()
            edit(data["businesses"]["example"]["acts"])
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})

        bad(lambda a: a[0]["cost"]["settled_by"].update(act="no_such_act"))
        bad(lambda a: a[0]["cost"]["settled_by"].update(act="make_video"))                 # costs something
        bad(lambda a: a[0]["cost"]["settled_by"].update(statuses=["done"]))                # not a status it answers
        bad(lambda a: a[0]["cost"]["settled_by"].update(statuses=[]))
        bad(lambda a: a[0]["cost"]["settled_by"].update(extra=1))
        bad(lambda a: a[0]["cost"].pop("from_answer"))                                     # nothing to settle from
        bad(lambda a: a[2]["answer"].update(keys=["charged"]))                             # its answer cannot hold credits
        bad(lambda a: a[2]["result"].pop("status"))
        site = admin.parse_admin_config(json.dumps(config()), {"example"})["example"].acts
        self.assertEqual(site.acts["make_image"].settled_by, {"act": "job_status", "statuses": ("succeeded", "failed", "canceled")})


class SettledByRead(SettledByStatus):
    """The broker reads a job counted at its quote once by itself
    (ActDesk.settle_reads, from the connections reporter's loop), through
    the business's own `job_status`, so a refund counts without anyone
    asking: some minutes after the submit, a few more tries while it runs,
    a cap per pass, never under the stop or a switch, and from the ledger
    alone, so a restart picks it up. The other company's test image at 10:50 UTC on
    2026-12-02 was counted at its quote (`cost_not_reported`) because
    nothing called `job_status` for it."""

    def reads(self):
        return [c for c in self.api.calls if c[0] == "GET"]

    def rid(self, key="schedule/studio/1/1"):
        return self.desk.ledger.earlier(key)["rid"]

    def later(self, seconds):
        self.now += seconds
        return self.desk.settle_reads()

    def test_an_accepted_job_that_fails_is_read_once_by_itself_and_settles_to_nothing(self):
        made = self.image()
        job = made["made"]["id"]
        self.assertEqual(self.later(60), [], "not before the first wait")
        self.api.finish(job, "failed", 12, refunded=12)
        self.assertEqual(self.later(acts.SETTLE_READ_FIRST_SECONDS), [{"business": "example", "due": 1, "result": "read", "reads": [
            {"act": "make_image", "reservation": self.rid(), "try": 1, "result": "made", "status": "failed", "settled": {"cost": 0, "was": 12}}]}])
        self.assertEqual(self.spent(), 0)
        self.assertEqual(len(self.reads()), 1)
        self.assertEqual(self.reads()[0][1], f"{API}/jobs/{job}", "the status act's own path")
        # In the ledger as a job_status call, keyed by the reservation, then the resettle.
        lines = [json.loads(line) for line in self.ledger_text().splitlines()]
        reserve = [line for line in lines if line["t"] == "reserve" and line["act"] == "job_status"]
        self.assertEqual([(r["key"], r["who"], r["amount"]) for r in reserve], [(f"settle/{self.rid()}/1", f"settle/{self.rid()}", 0)])
        self.assertEqual([(line["t"], line["cost"], line["prior"]) for line in lines if line["t"] == "resettle"], [("resettle", 0, 1200)], "hundredths")
        # Once: never again.
        for _ in range(40):
            self.assertEqual(self.later(120), [])
        self.assertEqual(len(self.reads()), 1)

    def test_a_succeeded_job_settles_to_its_net(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "succeeded", 10)
        (line,) = self.later(acts.SETTLE_READ_FIRST_SECONDS + 30)
        self.assertEqual(line["reads"][0]["settled"], {"cost": 10, "was": 12})
        self.assertEqual(self.spent(), 10)

    def test_a_job_still_running_keeps_its_quote_and_the_reads_stop_after_the_window(self):
        made = self.image()
        self.api.jobs[made["made"]["id"]] = ["running", None]
        tries = []
        for _ in range(int(2 * acts.SETTLE_READ_WINDOW_SECONDS // 120)):
            for line in self.later(120):
                tries += [read["try"] for read in line["reads"]]
        self.assertEqual(tries, list(range(1, acts.SETTLE_READ_TRIES + 1)))
        self.assertEqual(len(self.reads()), acts.SETTLE_READ_TRIES)
        self.assertEqual(self.spent(), 12, "it keeps its quote")
        # It finishes after the window: nothing reads it by itself any more.
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.assertEqual(self.later(3600), [])
        self.assertEqual(self.spent(), 12)

    def test_a_job_that_finished_without_a_cost_is_not_read_again(self):
        made = self.image()
        self.api.jobs[made["made"]["id"]] = ["succeeded", None]
        self.assertEqual(len(self.later(acts.SETTLE_READ_FIRST_SECONDS)[0]["reads"]), 1)
        self.assertEqual(self.later(acts.SETTLE_READ_GAP_SECONDS), [])
        self.assertEqual(len(self.reads()), 1)

    def test_a_job_settled_by_its_own_status_call_is_never_read(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.assertEqual(self.status(made["made"]["id"])["settled"]["cost"], 0)
        self.assertEqual(self.later(acts.SETTLE_READ_FIRST_SECONDS), [])
        self.assertEqual(len(self.reads()), 1, "only the job's own call")

    def test_a_pass_reads_at_most_its_cap(self):
        made = [self.image(key=f"schedule/studio/1/{n}") for n in range(1, 13)]
        for result in made:
            self.api.finish(result["made"]["id"], "failed", 12, refunded=12)
        self.assertEqual(self.spent(), 144)
        (line,) = self.later(acts.SETTLE_READ_FIRST_SECONDS)
        self.assertEqual((len(line["reads"]), line["deferred"]), (acts.SETTLE_READS_PER_PASS, 2))
        self.assertEqual([r["reservation"] for r in line["reads"]], [self.rid(f"schedule/studio/1/{n}") for n in range(1, 11)], "the oldest first")
        (line,) = self.later(120)
        self.assertEqual((len(line["reads"]), line.get("deferred")), (2, None))
        self.assertEqual(self.spent(), 0)
        self.assertEqual(len(self.reads()), 12)

    def test_the_stop_and_the_switches_stop_the_reads(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.now += acts.SETTLE_READ_FIRST_SECONDS
        stop = os.path.join(self.creds, "example", "acts_stop")
        os.makedirs(os.path.dirname(stop))
        open(stop, "w").close()
        before = self.ledger_text()
        self.assertEqual(self.later(120), [{"business": "example", "due": 1, "reads": [], "result": "skipped", "skipped": {"stopped": 1}}])
        os.remove(stop)
        for edit, why in ((lambda b: b.update(acts_switch="off"), "acts_off"),
                          (lambda b: b.update(connection_switches={"studio": "off"}), "connection_off:studio")):
            data = config()
            edit(data["businesses"]["example"])
            self.desk = self.make(data)
            self.assertEqual(self.later(120)[0]["skipped"], {why: 1})
        self.assertEqual(self.reads(), [])
        self.assertEqual(self.ledger_text(), before, "nothing written while stopped or off")
        self.assertEqual(self.spent(), 12)
        self.desk = self.make(config())
        self.assertEqual(self.later(120)[0]["reads"][0]["settled"]["cost"], 0, "read once the stop and the switches are lifted")

    def test_the_reporter_s_pass_reads_and_logs(self):
        made = self.image()
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.now += acts.SETTLE_READ_FIRST_SECONDS
        logged = []
        broker = types.SimpleNamespace(acts=self.desk, log=lambda **fields: logged.append(fields), sessions=types.SimpleNamespace(url=""))
        connections.Reporter(broker).settle_reads()
        (line,) = logged
        self.assertEqual((line["event"], line["business"], line["result"], line["reads"][0]["settled"]), ("settle_read", "example", "read", {"cost": 0, "was": 12}))
        self.assertNotIn(f'"{made["made"]["id"]}"', json.dumps(line), "never the job's id")
        self.assertEqual(self.spent(), 0)

    def test_a_restart_still_reads_a_pending_job(self):
        made = self.image()
        self.api.jobs[made["made"]["id"]] = ["running", None]
        self.assertEqual(self.later(acts.SETTLE_READ_FIRST_SECONDS)[0]["reads"][0]["status"], "running")
        self.desk = self.make(config())                        # a new desk over the same ledger
        self.api.finish(made["made"]["id"], "failed", 12, refunded=12)
        self.assertEqual(self.later(60), [], "the gap after the first read is kept across the restart")
        (line,) = self.later(acts.SETTLE_READ_GAP_SECONDS)
        self.assertEqual(line["reads"][0]["try"], 2)
        self.assertEqual(self.spent(), 0)


class McpQuote(test_acts.Desk):
    """An MCP act's quote that answers a tool error says its code."""

    def test_a_refused_mcp_quote_says_its_code(self):
        data = test_acts.config()
        data["businesses"]["example"]["acts"][0]["cost"] = {"from_answer": "credits_used", "estimate": {"tool": "estimate_video", "cost_field": "credits"}}
        self.desk = self.make(data)
        real = self.studio.__class__.__call__

        def send(method, url, headers, body, timeout):
            sent = json.loads(body) if body else {}
            if sent.get("method") == "tools/call" and sent["params"]["name"] == "estimate_video":
                return self.studio.reply(sent["id"], {"isError": True, "structuredContent": {"error": "rate_limited", "message": MESSAGE},
                                                      "content": [{"type": "text", "text": MESSAGE}]})
            return real(self.studio, method, url, headers, body, timeout)
        self.desk.admin.send = send
        result = self.act()
        self.assertEqual((result["result"], result["why"]), ("refused", "no_estimate:tool_error:rate_limited"))
        self.assertNotIn('"t":"reserve"', self.ledger_text())


class QuoteRoute(test_acts.Routes):
    """The tick hears the reason, and the broker's log keeps it."""

    def test_the_route_answers_and_logs_the_code(self):
        real = self.broker.admin.send

        def send(method, url, headers, body, timeout):
            if url == test_acts.STUDIO_API + "/v1/gen/image/estimate":
                return 402, {}, json.dumps({"error": {"code": "insufficient_credits", "message": MESSAGE}}).encode()
            return real(method, url, headers, body, timeout)
        self.broker.admin.send = send
        status, answer = self.post("/v1/admin/act", {"items": [{"key": "schedule/trend-watch/101/1", "act": "make_image", "arguments": {"prompt": PROMPT}}]})
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"][0]["why"], "no_estimate:http_402:insufficient_credits")
        line = [line for line in self.lines if line.get("event") == "admin_act" and line.get("decision") == "quote_refused"][-1]
        self.assertEqual(line["quotes"], ["make_image:no_estimate:http_402:insufficient_credits"])
        self.assertNotIn("Jane", json.dumps(self.lines))


def setUpModule():
    test_acts.setUpModule()


def _own_tests_only(*classes):
    """These classes borrow their parents' set-up; the parents' own tests run in their own module."""
    for cls in classes:
        for name in dir(cls):
            if name.startswith("test") and name not in cls.__dict__:
                setattr(cls, name, None)


_own_tests_only(McpQuote, QuoteRoute, SettledByStatus, SettledByRead)


if __name__ == "__main__":
    unittest.main()
