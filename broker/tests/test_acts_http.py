"""Acts over a product's HTTP API, the way its command-line tool calls it
(acts.py, `via: http`; docs/tools.md): a live quote before the hold (the
quote's body wraps the act's), a GET with the job's id in the path, the act's
key as the product's Idempotency-Key, and the statuses the product documents
as refused before any charge. A stand-in API shaped like a real generation
API's published OpenAPI document: it refuses an unknown field, an unknown
model and a duration the model does not render, exactly as its quote does.
Made-up names; nothing real is called.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402

API = "https://api.studio.example"
TOKEN = "pat_" + "p" * 40
ZONE = "America/Los_Angeles"
PROMPT = "a paper boat crossing a puddle after rain"

# The catalogue: what the stand-in renders, and what each costs.
VIDEO_MODELS = {"wan-3.0": {"durations": range(5, 31), "per_second": 10}, "seedance-2.0-mini": {"durations": range(4, 16), "per_second": 6}}
IMAGE_MODELS = {"gpt-image-2.5-flare": 8, "nano-banana-2.1": 12}
VIDEO_KEYS = {"model", "prompt", "aspect_ratio", "duration_seconds", "project_id", "generate_audio", "confirmation_token"}
IMAGE_KEYS = {"model", "prompt", "aspect_ratio", "num_images", "project_id", "confirmation_token"}

JOB_ANSWER = {
    "keys": ["credits", "charged", "refunded", "net", "progress", "typical_seconds"],
    "dimensions": {"status": ["queued", "running", "succeeded", "failed", "canceled"], "modality": ["image", "video", "audio", "3d"]},
    "types": {"id": {"type": "id"}, "model": {"type": "own_text", "max": 80}, "created_at": {"type": "own_text", "max": 40},
              "updated_at": {"type": "own_text", "max": 40}, "completed_at": {"type": "own_text", "max": 40},
              **{name: {"type": "drop"} for name in ("user_id", "status_detail", "status_message", "fal_request_id", "agent_session_id", "asset",
                                                      "error", "failure", "cancellation", "warnings", "held_things", "person_found")}},
    "max_items": 50}


def config(**changes) -> dict:
    entry = {
        "token_url": "https://admin.studio.example/oauth/token", "mcp_url": "https://admin.studio.example/mcp", "scopes": [],
        "connections": {"studio": {"auth": "token", "api_url": API}},
        "time_zone": ZONE, "acts_switch": "on", "outward_switch": "off",
        "budgets": {"studio": {"unit": "credits", "period": "month", "amount": 5500, "per_act": 300, "per_run": 600}},
        "acts": [
            {"name": "make_video", "tool": "generate_video", "connection": "studio", "via": "http", "path": "/v1/generate/video",
             "idempotency_header": "Idempotency-Key", "no_charge_statuses": [400, 402, 409, 422],
             "fields": {"model": {"type": "string", "values": sorted(VIDEO_MODELS), "required": True},
                        "prompt": {"type": "string", "max": 2000, "required": True},
                        "aspect_ratio": {"type": "string", "values": ["16:9", "9:16", "1:1"]},
                        "duration_seconds": {"type": "integer", "max": 15},
                        "project_id": {"type": "id"}},
             "answer": JOB_ANSWER, "result": {"id": "id", "status": "status"},
             "cost": {"from_answer": "credits.charged", "estimate": {"path": "/v1/jobs/cost", "wrap": "video", "arguments": {"kind": "video"},
                                                                     "cost_field": "credits"}, "tolerance_pct": 0}},
            {"name": "make_image", "tool": "generate_image", "connection": "studio", "via": "http", "path": "/v1/generate/image",
             "idempotency_header": "Idempotency-Key", "no_charge_statuses": [400, 402, 409, 422],
             "fields": {"model": {"type": "string", "values": sorted(IMAGE_MODELS), "required": True},
                        "prompt": {"type": "string", "max": 2000, "required": True},
                        "aspect_ratio": {"type": "string", "values": ["1:1", "16:9", "9:16", "4:5"]},
                        "project_id": {"type": "id"}},
             "fixed": {"num_images": 1},
             "answer": JOB_ANSWER, "result": {"id": "id", "status": "status"},
             "cost": {"from_answer": "credits.charged", "estimate": {"path": "/v1/jobs/cost", "wrap": "image", "arguments": {"kind": "image"},
                                                                     "cost_field": "credits"}, "tolerance_pct": 0}},
            {"name": "job_status", "tool": "get_job", "connection": "studio", "via": "http", "method": "GET", "path": "/v1/jobs/{job_id}",
             "fields": {"job_id": {"type": "id", "required": True}},
             "answer": JOB_ANSWER, "result": {"id": "id", "status": "status"}, "cost": {"per_call": 0}},
        ]}
    entry.update(changes)
    return {"businesses": {"example": entry}}


class StandIn:
    """The product's API as its OpenAPI document describes it."""

    def __init__(self):
        self.calls, self.jobs, self.keys, self.lock = [], {}, {}, threading.Lock()
        self.balance, self.overcharge, self.slow = 10**6, 0, 0.0
        # The quote's confirmation tokens: each held to the price it quoted.
        # `drift`: what the price moved by between the quote and the submit;
        # `token_field`: where the quote puts its token ("" for a quote with none).
        self.quotes, self.drift, self.token_field = {}, 0, "confirmation_token"

    @staticmethod
    def problem(status, detail, code=""):
        body = {"type": "about:blank", "title": detail, "status": status, "detail": detail}
        if code:
            body["code"] = code
        return status, {"Content-Type": "application/problem+json"}, json.dumps(body).encode()

    def price(self, kind, body):
        """(credits, None) or (None, the refusal), as quote and submit both validate."""
        keys, models = (VIDEO_KEYS, VIDEO_MODELS) if kind == "video" else (IMAGE_KEYS, IMAGE_MODELS)
        if not isinstance(body, dict) or set(body) - keys:
            return None, self.problem(400, "unknown field", "validation")
        if body.get("model") not in models:
            return None, self.problem(400, "unknown model", "validation")
        if not isinstance(body.get("prompt"), str) or not body["prompt"]:
            return None, self.problem(400, "prompt is required", "validation")
        if kind == "video":
            seconds = body.get("duration_seconds", 5)
            if seconds not in models[body["model"]]["durations"]:
                return None, self.problem(400, "duration not rendered by this model", "validation")
            return seconds * models[body["model"]]["per_second"], None
        return IMAGE_MODELS[body["model"]] * body.get("num_images", 1), None

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.problem(401, "unauthorized")
        path = url[len(API):]
        if method == "GET":
            found = re.fullmatch(r"/v1/jobs/([0-9a-f-]{36})", path)
            if not found or found.group(1) not in self.jobs:
                return self.problem(404, "no such job")
            job = dict(self.jobs[found.group(1)], status="succeeded", progress=1,
                       asset={"id": str(uuid.uuid4()), "prompt": PROMPT, "signed_url": "https://storage.example/x?X-Goog-Signature=abc"},
                       warnings=["seed not supported by this model"], completed_at="2027-01-15T10:01:02.123456789Z")
            return 200, {}, json.dumps(job).encode()
        sent = json.loads(body)
        if path == "/v1/jobs/cost":
            kind = sent.get("kind")
            credits, refusal = self.price(kind, sent.get(kind))
            if refusal:
                return refusal
            quote = {"kind": kind, "model": sent[kind]["model"], "credits": credits, "basis": "one_generation", "settings": [],
                     "expires_at": "2027-01-15T11:00:00Z", "sufficient_credits": True}
            if self.token_field:
                token = "cft_" + uuid.uuid4().hex + uuid.uuid4().hex
                self.quotes[token] = (kind, credits)
                quote[self.token_field] = token
            return 200, {}, json.dumps(quote).encode()
        kind = {"/v1/generate/video": "video", "/v1/generate/image": "image"}.get(path)
        if kind is None:
            return self.problem(404, "not found")
        credits, refusal = self.price(kind, sent)
        if refusal:
            return refusal
        credits += self.drift
        if "confirmation_token" in sent and self.quotes.get(sent["confirmation_token"]) != (kind, credits):
            # The documented refusal before any charge: the price is not the one quoted.
            return self.problem(422, "the price changed since the quote", "confirmation_rejected")
        key = headers.get("Idempotency-Key")
        if self.slow:
            time.sleep(self.slow)
        with self.lock:
            if key and key in self.keys:
                return 202, {"Idempotent-Replayed": "true"}, json.dumps(self.jobs[self.keys[key]]).encode()
            if credits > self.balance:
                return self.problem(402, "not enough credits", "insufficient_credits")
            charged = credits + self.overcharge
            self.balance -= charged
            job_id = str(uuid.uuid4())
            self.jobs[job_id] = {"id": job_id, "user_id": str(uuid.uuid4()), "modality": kind, "model": sent["model"], "status": "queued",
                                 "status_message": "Queued behind 2 jobs", "created_at": "2027-01-15T10:00:00.123456789Z",
                                 "updated_at": "2027-01-15T10:00:00.123456789Z", "credits": {"charged": charged, "refunded": 0, "net": charged}}
            if key:
                self.keys[key] = job_id
        return 202, {}, json.dumps(self.jobs[job_id]).encode()

    def charged(self):
        return sum(job["credits"]["charged"] for job in self.jobs.values())


class HttpActs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds, self.state = os.path.join(self.tmp.name, "admin"), os.path.join(self.tmp.name, "state")
        os.makedirs(os.path.join(self.creds, "example@studio"))
        with open(os.path.join(self.creds, "example@studio", "token"), "w") as handle:
            handle.write(TOKEN + "\n")
        self.now = datetime(2027, 1, 15, 10, 0, tzinfo=ZoneInfo(ZONE)).timestamp()
        self.api = StandIn()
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

    def video(self, key="schedule/trend/1/1", who="schedule/trend/1", **fields):
        arguments = {"model": "wan-3.0", "prompt": PROMPT, "aspect_ratio": "9:16", "duration_seconds": 10, **fields}
        return self.desk.act("example", [{"key": key, "act": "make_video", "arguments": arguments}], who)[0]

    def ledger_text(self) -> str:
        with open(os.path.join(self.state, acts.LEDGER_NAME), encoding="ascii") as handle:
            return handle.read()

    def spent(self):
        return self.desk.totals("example")[0]["spent"]

    def test_a_video_is_quoted_held_at_the_quote_made_and_counted_at_what_was_charged(self):
        made = self.video()
        self.assertEqual((made["result"], made["estimate"], made["cost"], made["made"]["status"]), ("made", 100, 100, "queued"))
        quote, submit = self.api.calls
        self.assertEqual((quote[0], quote[1], json.loads(quote[3])["kind"]), ("POST", API + "/v1/jobs/cost", "video"))
        self.assertEqual(json.loads(quote[3])["video"], json.loads(submit[3]), "the quote prices exactly the body that is sent")
        self.assertRegex(submit[2]["Idempotency-Key"], r"^[0-9a-f]{40}$")
        self.assertEqual(self.spent(), 100)

    def test_what_the_api_refuses_is_refused_before_any_hold(self):
        for fields, why in (({"model": "unknown-9"}, "arguments: model: not one of the allowed values"),
                            ({"duration_seconds": 16}, "arguments: duration_seconds: not a whole number"),
                            ({"style": "noir"}, "arguments: style: a field"),
                            ({"model": "seedance-2.0-mini", "duration_seconds": 3}, "no_estimate")):
            result = self.video(key=f"schedule/trend/1/{len(self.api.calls) % 9 + 1}", **fields)
            self.assertEqual(result["result"], "refused", fields)
            self.assertTrue(result["why"].startswith(why), (fields, result["why"]))
        self.assertFalse([c for c in self.api.calls if "/generate/" in c[1]], "nothing was submitted")
        self.assertEqual(self.spent(), 0)
        self.assertNotIn('"t":"reserve"', self.ledger_text())

    def test_a_status_the_api_documents_as_uncharged_releases_the_hold(self):
        self.api.balance = 50
        result = self.video()
        self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "http_402:insufficient_credits", 0))
        self.assertEqual(self.spent(), 0)
        self.assertEqual(self.desk.totals("example")[0]["reserved"], 0)

    def test_a_retry_with_the_same_key_is_never_charged_twice(self):
        first = self.video()
        self.desk.ledger.keys.clear()  # as if the broker never heard the answer
        again = self.video()
        self.assertEqual(again["made"]["id"], first["made"]["id"])
        self.assertEqual(len(self.api.jobs), 1, "the product saw the same key and made nothing new")

    def test_more_charged_than_quoted_is_counted_in_full_and_holds_the_act(self):
        self.api.overcharge = 7
        made = self.video()
        self.assertEqual((made["result"], made["why"], made["cost"]), ("made", "cost_over_reservation", 107))
        self.assertEqual(self.spent(), 107)
        self.assertEqual(self.video(key="schedule/trend/2/1", who="schedule/trend/2")["why"], "held")

    def test_the_caps_per_act_per_run_and_per_month(self):
        self.assertEqual(self.video(duration_seconds=15)["result"], "made")   # 150
        over_act = self.desk.act("example", [{"key": "schedule/trend/9/1", "act": "make_video",
                                              "arguments": {"model": "wan-3.0", "prompt": PROMPT, "duration_seconds": 15}}], "schedule/trend/9")[0]
        self.assertEqual(over_act["result"], "made")
        data = config()
        data["businesses"]["example"]["budgets"]["studio"]["per_act"] = 120
        self.desk = self.make(data)
        self.assertEqual(self.video(key="schedule/trend/3/1", who="schedule/trend/3", duration_seconds=15)["why"], "over_per_act")
        data["businesses"]["example"]["budgets"]["studio"].update(per_act=300, per_run=250)
        self.desk = self.make(data)
        self.assertEqual(self.video(key="schedule/trend/4/1", who="schedule/trend/4")["result"], "made")      # 100 of the run's 250
        self.assertEqual(self.video(key="schedule/trend/4/2", who="schedule/trend/4")["result"], "made")      # 200
        self.assertEqual(self.video(key="schedule/trend/4/3", who="schedule/trend/4")["why"], "over_per_run")
        data["businesses"]["example"]["budgets"]["studio"].update(amount=500, per_run=600)
        self.desk = self.make(data)
        self.assertEqual(self.spent(), 500)
        self.assertEqual(self.video(key="schedule/trend/5/1", who="schedule/trend/5")["why"], "over_budget")
        submitted = len([c for c in self.api.calls if "/generate/" in c[1]])
        self.assertEqual(submitted, 4)
        self.assertEqual(self.api.charged(), 500, "the product charged exactly what the ledger counted")

    def test_parallel_runs_never_pass_the_month(self):
        data = config()
        data["businesses"]["example"]["budgets"]["studio"]["amount"] = 350
        self.desk = self.make(data)
        self.api.slow = 0.05
        results = []
        threads = [threading.Thread(target=lambda n=n: results.append(self.video(key=f"schedule/p{n}/1/1", who=f"schedule/p{n}/1")))
                   for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(1 for r in results if r["result"] == "made"), 3)
        self.assertLessEqual(self.api.charged(), 350)

    def test_the_stop_file_stops_it_and_nothing_is_called(self):
        os.makedirs(os.path.join(self.creds, "example"), exist_ok=True)
        open(os.path.join(self.creds, "example", "acts_stop"), "w").close()
        self.assertEqual(self.video()["why"], "stopped")
        self.assertEqual(self.api.calls, [])

    def test_no_token_refuses_with_a_plain_reason_and_holds_nothing(self):
        os.remove(os.path.join(self.creds, "example@studio", "token"))
        result = self.video()
        self.assertEqual((result["result"], result["why"]), ("refused", "no_estimate:no_credentials"))
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.desk.totals("example")[0]["reserved"], 0)
        self.assertNotIn('"t":"reserve"', self.ledger_text())

    def test_a_job_s_status_is_free_and_its_answer_keeps_no_prompt_or_signed_link(self):
        made = self.video()
        status = self.desk.act("example", [{"key": "schedule/trend/1/2", "act": "job_status", "arguments": {"job_id": made["made"]["id"]}}],
                               "schedule/trend/1")[0]
        self.assertEqual((status["result"], status["made"]["status"], status["cost"]), ("made", "succeeded", 0))
        method, url, _headers, body = self.api.calls[-1]
        self.assertEqual((method, url, body), ("GET", f"{API}/v1/jobs/{made['made']['id']}", None))
        self.assertNotIn(PROMPT, json.dumps(status))
        self.assertNotIn("Signature", json.dumps(status))
        self.assertEqual(self.spent(), 100)
        bad = self.desk.act("example", [{"key": "schedule/trend/1/3", "act": "job_status", "arguments": {"job_id": "../billing"}}], "schedule/trend/1")[0]
        self.assertEqual(bad["why"], "arguments: job_id: not an id")

    def test_the_shapes_are_strict(self):
        def bad(edit):
            data = config()
            edit(data["businesses"]["example"]["acts"])
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})

        bad(lambda a: a[2].update(path="/v1/jobs/{job}"))                      # not a field
        bad(lambda a: a[2]["fields"].update(extra={"type": "string"}))         # a GET has no body
        bad(lambda a: a[2].update(method="DELETE"))
        bad(lambda a: a[0].update(no_charge_statuses=[401]))                   # a refused token is never "no charge"
        bad(lambda a: a[0].update(no_charge_statuses=[500]))
        bad(lambda a: a[0].update(idempotency_header="X Key"))
        bad(lambda a: a[0]["cost"]["estimate"].update(wrap="bad key!"))
        bad(lambda a: a[0].update(path="/v1/{a}/{b}"))



def carrying(**carry_changes) -> dict:
    """The configuration with the video act carrying the quote's token into its body."""
    data = config()
    data["businesses"]["example"]["acts"][0]["cost"]["estimate"]["carry"] = {"confirmation_token": "confirmation_token", **carry_changes}
    return data


class CarriedQuote(unittest.TestCase):
    """`cost.estimate.carry`: the quote's confirmation token goes into the
    submit, so the price held is the price charged, or nothing is charged."""

    setUp = HttpActs.setUp
    video = HttpActs.video
    ledger_text = HttpActs.ledger_text
    spent = HttpActs.spent

    def make(self, data):
        if self.desk is not None:
            self.desk.ledger.close()
        self.logged = getattr(self, "logged", [])
        if data == config():
            data = carrying()
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        ledger = acts.SpendLedger(self.state, clock=lambda: self.now, log=lambda **fields: self.logged.append(fields))
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        return acts.ActDesk(admin.AdminDesk(sites, self.creds, send=self.api, monotonic=time.monotonic), ledger, self.creds, clock=lambda: self.now)

    def lines(self):
        return [json.loads(line) for line in self.ledger_text().splitlines() if line.strip()]

    def submits(self):
        return [c for c in self.api.calls if "/generate/" in c[1]]

    def test_the_quote_s_token_is_carried_and_the_hold_is_the_quoted_price(self):
        made = self.video()
        self.assertEqual((made["result"], made["estimate"], made["cost"]), ("made", 100, 100))
        quote, submit = self.api.calls
        token = next(t for t in self.api.quotes)
        body = json.loads(submit[3])
        self.assertEqual(body["confirmation_token"], token, "the token goes in unchanged")
        self.assertEqual({k: v for k, v in body.items() if k != "confirmation_token"}, json.loads(quote[3])["video"],
                         "the rest of the body is what was quoted")
        (reserve,) = [line for line in self.lines() if line["t"] == "reserve"]
        self.assertEqual(reserve["amount"], 100 * 100, "the hold is the quoted credits")
        self.assertEqual((self.spent(), self.api.charged()), (100, 100))

    def test_a_price_that_moved_is_refused_by_the_product_and_nothing_is_charged(self):
        self.api.drift = 5
        result = self.video()
        self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "http_422:confirmation_rejected", 0))
        self.assertEqual(len(self.submits()), 1, "the submit was sent with the token")
        self.assertEqual(self.api.charged(), 0)
        self.assertEqual((self.spent(), self.desk.totals("example")[0]["reserved"]), (0, 0))
        (settle,) = [line for line in self.lines() if line["t"] == "settle"]
        self.assertEqual((settle["result"], settle["cost"]), ("released", 0))

    def test_a_quote_without_its_token_is_never_submitted(self):
        for number, (field, value) in enumerate((("", None), ("confirmation_token", None), ("confirmation_token", True),
                                                 ("confirmation_token", {"nested": "x"}), ("confirmation_token", "")), start=1):
            # A quote with no token at all, then one whose token is null, a
            # boolean, an object or empty.
            self.api.token_field = field
            if field:
                def answer(method, url, headers, body, timeout, value=value):
                    status, head, raw = self.api(method, url, headers, body, timeout)
                    if url.endswith("/v1/jobs/cost") and status == 200:
                        raw = json.dumps({**json.loads(raw), "confirmation_token": value}).encode()
                    return status, head, raw
                self.desk.admin.send = answer
            result = self.video(key=f"schedule/trend/{number}/1", who=f"schedule/trend/{number}")
            self.assertEqual((result["result"], result["why"], result["cost"]), ("refused", "no_carry:confirmation_token", 0), (field, value))
        self.assertEqual(self.submits(), [], "nothing was submitted")
        self.assertEqual((self.spent(), self.desk.totals("example")[0]["reserved"], self.api.charged()), (0, 0, 0))
        settles = [line for line in self.lines() if line["t"] == "settle"]
        self.assertEqual(len(settles), 5)
        self.assertTrue(all((s["result"], s["cost"], s["why"]) == ("released", 0, "no_carry") for s in settles), settles)

    def test_the_token_is_never_logged_recorded_or_answered(self):
        import contextlib
        import io
        import logging

        class Catch(logging.Handler):
            def __init__(self):
                super().__init__(logging.DEBUG)
                self.records = []

            def emit(self, record):
                self.records.append(record.getMessage())

        catch, root = Catch(), logging.getLogger()
        root.addHandler(catch)
        old_level = root.level
        root.setLevel(logging.DEBUG)
        self.addCleanup(lambda: (root.removeHandler(catch), root.setLevel(old_level)))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            made = self.video()
            self.api.drift = 5
            rejected = self.video(key="schedule/trend/2/1", who="schedule/trend/2")
            self.api.drift, self.api.token_field = 0, ""
            missing = self.video(key="schedule/trend/3/1", who="schedule/trend/3")
        self.assertEqual([r["result"] for r in (made, rejected, missing)], ["made", "refused", "refused"])
        tokens = list(self.api.quotes)
        self.assertEqual(len(tokens), 2)
        seen = "\n".join([json.dumps([made, rejected, missing]), json.dumps(self.desk.totals("example")), self.ledger_text(),
                          json.dumps(self.logged, default=str), out.getvalue(), err.getvalue(), *catch.records])
        for token in tokens:
            self.assertNotIn(token, seen)
            self.assertNotIn(token[4:], seen)

    def test_carry_s_shape_is_strict(self):
        def bad(edit, data=None):
            data = data or carrying()
            edit(data["businesses"]["example"]["acts"])
            with self.assertRaises(admin.AdminConfigError) as caught:
                admin.parse_admin_config(json.dumps(data), {"example"})
            return str(caught.exception)

        def no_estimate(a):
            a[0]["cost"] = {"from_answer": "credits.charged", "reserve": 150, "carry": {"confirmation_token": "confirmation_token"}}
        self.assertIn("goes inside", bad(no_estimate))
        self.assertIn("a field a job may set", bad(lambda a: a[0]["cost"]["estimate"]["carry"].update(confirmation_token="prompt")))
        self.assertIn("a field a job may set", bad(lambda a: a[0]["cost"]["estimate"]["carry"].update(confirmation_token="model.token")))
        self.assertIn("`fixed`", bad(lambda a: (a[0].update(fixed={"confirmation_token": "x"}))))
        self.assertIn("`fixed`", bad(lambda a: a[1]["cost"]["estimate"].update(carry={"confirmation_token": "num_images"})))
        for name in ("confirmation token", "1token", "a.b.c.d.e", "", "token-id"):
            self.assertIn("maps at most", bad(lambda a, n=name: a[0]["cost"]["estimate"].update(carry={n: "confirmation_token"})))
            self.assertIn("maps at most", bad(lambda a, n=name: a[0]["cost"]["estimate"].update(carry={"confirmation_token": n})))
        self.assertIn("maps at most", bad(lambda a: a[0]["cost"]["estimate"].update(carry={f"f{n}": f"d{n}" for n in range(5)})))
        self.assertIn("maps at most", bad(lambda a: a[0]["cost"]["estimate"].update(carry=["confirmation_token"])))
        self.assertIn("maps at most", bad(lambda a: a[0]["cost"]["estimate"].update(carry={"confirmation_token": 1})))
        self.assertIn("of its own", bad(lambda a: a[0]["cost"]["estimate"]["carry"].update(other="confirmation_token.again")))

        def over_mcp(a):
            a[0].update(via="mcp")
            for key in ("path", "idempotency_header", "no_charge_statuses"):
                a[0].pop(key)
            a[0]["cost"]["estimate"].pop("path")
            a[0]["cost"]["estimate"].pop("wrap")
            a[0]["cost"]["estimate"]["tool"] = "estimate_video"
        self.assertIn("`via: http`", bad(over_mcp))
        # Well-formed: dotted on both sides, up to four, a field of its own.
        data = carrying(**{"quote.id": "quote_ref.id"})
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        self.assertEqual(sites["example"].acts.acts["make_video"].estimate["carry"],
                         (("confirmation_token", "confirmation_token"), ("quote.id", "quote_ref.id")))
        self.assertEqual(admin.parse_admin_config(json.dumps(config()), {"example"})["example"].acts.acts["make_video"].estimate["carry"], ())


if __name__ == "__main__":
    unittest.main()
