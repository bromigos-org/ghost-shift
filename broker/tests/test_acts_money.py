"""Two money rules of acts (acts.py; docs/tools.md), against a stand-in of a
product's generation API on a real local HTTP server, reached through the
broker's own sender (admin._send), so a timeout is a real one:

  * A submit whose outcome is unknown (the request may have left, and no
    answer came) is counted at once at what was held, never 0. Only the
    product's answer to a replay with the same idempotency key changes that:
    nothing charged releases it, a charge counts what was charged. A restart
    in between keeps it counted.
  * A switch per connection (`connection_switches`): an act runs only while
    the business's acts switch and its connection's switch are both on; a
    connection the map does not turn on stays off; the founders' stop stops
    every connection at once.

The stand-in is the one the studio acts were proved against (a quote with a
confirmation token, then the submit, `Idempotency-Key` honoured: the same
key is answered with the same job and no second charge). Made-up names;
nothing real is called: every URL the broker builds is checked against the
two made-up hosts and sent to 127.0.0.1.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acts  # noqa: E402
import admin  # noqa: E402

STUDIO, CONTENT = "api.studio.example", "content.studio.example"
TOKEN = "stu_" + "t" * 40           # a stand-in, never a real token
ZONE = "America/Los_Angeles"
PROMPT = "a paper boat crossing a puddle after rain"
IMAGE_PRICES = {"flux-3-image": 3, "nano-banana-2": 4}

JOB = {"keys": ["credits", "charged", "refunded", "net", "progress", "asset", "failure"],
       "dimensions": {"status": ["queued", "running", "succeeded", "failed", "canceled"]},
       "types": {"id": {"type": "id"}, "code": {"type": "own_text", "max": 64}, "signed_url": {"type": "drop"}, "prompt": {"type": "drop"},
                 "model": {"type": "drop"}},
       "max_items": 20}


def config(**changes) -> dict:
    entry = {
        "token_url": "https://admin.studio.example/oauth/token", "mcp_url": "https://admin.studio.example/mcp", "scopes": [],
        "connections": {"studio": {"auth": "token", "api_url": f"https://{STUDIO}/v1"},
                        "content_drafts": {"auth": "token", "api_url": f"https://{CONTENT}/v1"}},
        "time_zone": ZONE, "acts_switch": "on", "outward_switch": "off",
        "connection_switches": {"studio": "on", "content_drafts": "off"},
        "budgets": {"studio": {"unit": "credits", "period": "month", "amount": 5000, "per_act": 300, "per_run": 600},
                    "content_drafts": {"unit": "credits", "period": "month", "amount": 840, "per_run": 60}},
        "acts": [
            {"name": "make_image", "tool": "generate_image", "connection": "studio", "via": "http", "method": "POST", "path": "/generate/image",
             "idempotency_header": "Idempotency-Key", "no_charge_statuses": [400, 402, 409, 422, 429],
             "fields": {"prompt": {"type": "string", "max": 600, "required": True},
                        "model": {"type": "string", "values": sorted(IMAGE_PRICES), "required": True}},
             "fixed": {"num_images": 1},
             "answer": JOB, "result": {"id": "id", "status": "status"},
             "cost": {"from_answer": "credits.net", "tolerance_pct": 0,
                      "estimate": {"path": "/jobs/cost", "wrap": "image", "arguments": {"kind": "image"}, "cost_field": "credits",
                                   "carry": {"confirmation_token": "confirmation_token"}}}},
            {"name": "create_draft", "tool": "create_draft", "connection": "content_drafts", "via": "http", "path": "/drafts",
             "fields": {"title": {"type": "string", "max": 110, "required": True}},
             "answer": {"keys": [], "dimensions": {"state": ["draft"]}, "types": {"id": {"type": "id"}}},
             "result": {"id": "id", "status": "state"}, "cost": {"per_call": 21}},
        ]}
    for name, value in changes.items():
        if value is None:
            entry.pop(name, None)
        else:
            entry[name] = value
    return {"businesses": {"example": entry}}


class StandIn:
    """The product's API: a quote with a confirmation token, the submit
    (charged once per Idempotency-Key, the same key answered with the same
    job), and a drafts endpoint on the second host."""

    def __init__(self):
        self.requests, self.jobs, self.keys, self.quotes = [], {}, {}, {}
        self.lock = threading.Lock()
        self.charged = 0
        self.slow = 0.0                # seconds the submit takes, after it has made and charged the job
        self.replay = None             # job -> the answer to a key already seen (default: the job as made)

    def handle(self, host, method, path, headers, raw):
        with self.lock:
            self.requests.append({"host": host, "method": method, "path": path, "headers": headers, "body": raw})
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {"code": "unauthorized"}
        sent = json.loads(raw)
        if host == CONTENT:
            return (200, {"id": str(uuid.uuid4()), "state": "draft"}) if path == "/v1/drafts" else (404, {"code": "not_found"})
        if path == "/v1/jobs/cost":
            body = sent.get("image") or {}
            if body.get("model") not in IMAGE_PRICES:
                return 400, {"code": "validation"}
            token = "cft_" + uuid.uuid4().hex
            self.quotes[token] = IMAGE_PRICES[body["model"]]
            return 200, {"credits": IMAGE_PRICES[body["model"]], "sufficient_credits": True, "confirmation_token": token}
        if path != "/v1/generate/image":
            return 404, {"code": "not_found"}
        body = dict(sent)
        token = body.pop("confirmation_token", None)
        if body.get("model") not in IMAGE_PRICES:
            return 400, {"code": "validation"}
        if self.quotes.get(token) != IMAGE_PRICES[body["model"]]:
            return 422, {"code": "confirmation_rejected"}
        key = headers.get("Idempotency-Key")
        with self.lock:
            if key in self.keys:
                job = self.jobs[self.keys[key]]
                answer = self.replay(job) if self.replay else dict(job)
            else:
                job_id = str(uuid.uuid4())
                # The submit's job carries no `credits` (only a read of the job does).
                self.jobs[job_id] = {"id": job_id, "status": "queued", "progress": 0, "failure": None, "asset": None}
                self.keys[key] = job_id
                self.charged += IMAGE_PRICES[body["model"]]
                answer = dict(self.jobs[job_id])
        if self.slow:
            time.sleep(self.slow)
        return 202, answer


class Server:
    def __init__(self, api: StandIn):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _any(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                host = self.headers.get("X-Stand-In-Host", "")
                status, data = api.handle(host, self.command, self.path, dict(self.headers.items()), raw)
                out = json.dumps(data).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    pass                      # the broker stopped waiting (a timeout)

            do_GET = do_POST = _any

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ActsMoney(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds, self.state = os.path.join(self.tmp.name, "admin"), os.path.join(self.tmp.name, "state")
        for connection in ("studio", "content_drafts"):
            os.makedirs(os.path.join(self.creds, f"example@{connection}"))
            with open(os.path.join(self.creds, f"example@{connection}", "token"), "w") as handle:
                handle.write(TOKEN + "\n")
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=ZoneInfo(ZONE)).timestamp()
        self.api = StandIn()
        self.server = Server(self.api)
        self.addCleanup(self.server.close)
        self.submit_timeout = None
        self.submit_port = None        # a port nothing listens on: the submit's connection is refused
        self.off_host = []
        self.desk = None
        self.desk = self.make(config())

    def tearDown(self):
        self.assertEqual(self.off_host, [], "nothing was addressed to another host")

    def send(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in (STUDIO, CONTENT) or parts.port is not None:
            self.off_host.append(url)
            raise OSError("not the stand-in's hosts")
        if self.submit_timeout is not None and "/generate/" in parts.path:
            timeout = self.submit_timeout
        port = self.submit_port if self.submit_port and "/generate/" in parts.path else self.server.port
        local = f"http://127.0.0.1:{port}{parts.path}"
        return admin._send(method, local, {**headers, "X-Stand-In-Host": parts.hostname}, body, timeout)

    def make(self, data):
        if self.desk is not None:
            self.desk.ledger.close()
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        ledger = acts.SpendLedger(self.state, clock=lambda: self.now)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        return acts.ActDesk(admin.AdminDesk(sites, self.creds, send=self.send, monotonic=time.monotonic), ledger, self.creds, clock=lambda: self.now)

    def act(self, name, arguments, key):
        return self.desk.act("example", [{"key": key, "act": name, "arguments": arguments}], key.rsplit("/", 1)[0])[0]

    def image(self, key="schedule/studio/1/1"):
        return self.act("make_image", {"prompt": PROMPT, "model": "nano-banana-2"}, key)

    def draft(self, key="schedule/content/1/1"):
        return self.act("create_draft", {"title": "How to light a paper boat"}, key)

    def total(self, connection="studio"):
        return next(t for t in self.desk.totals("example") if t["connection"] == connection)

    def ledger_text(self):
        with open(os.path.join(self.state, acts.LEDGER_NAME), encoding="ascii") as handle:
            return handle.read()

    def submits(self):
        return [r for r in self.api.requests if r["path"].startswith("/v1/generate/")]

    def lose_the_answer(self, key="schedule/studio/1/1"):
        """The submit reaches the product, which makes and charges the job,
        and the answer never comes back in time: a real timeout."""
        self.api.slow, self.submit_timeout = 0.6, 0.2
        lost = self.image(key)
        self.api.slow, self.submit_timeout = 0.0, None
        self.assertEqual((len(self.api.jobs), self.api.charged), (1, 4), "the product made and charged it")
        return lost

    # ---- 1. an unknown outcome is counted at what was held
    def test_a_submit_that_times_out_after_send_is_counted_at_the_held_amount_not_0(self):
        lost = self.lose_the_answer()
        self.assertEqual((lost["result"], lost["why"], lost["cost"]), ("unknown", "outcome_unknown:timeout", 4))
        total = self.total()
        self.assertEqual((total["spent"], total["reserved"], total["unknown"], total["acts"]), (4, 0, 1, 1), "counted at once, at the quote")
        settle = [json.loads(line) for line in self.ledger_text().splitlines() if '"t":"settle"' in line]
        self.assertEqual([(s["result"], s["cost"], s.get("why")) for s in settle], [("unknown", 400, "outcome_unknown")])
        self.assertNotIn("cft_", self.ledger_text(), "the quote's token is never written")

    def test_a_replay_that_shows_the_charge_counts_the_real_cost(self):
        self.lose_the_answer()
        # The product finished the job and charged 3 of the 4 it quoted.
        self.api.replay = lambda job: dict(job, status="succeeded", progress=1, credits={"charged": 3, "refunded": 0, "net": 3})
        again = self.image()
        self.assertEqual((again["result"], again["why"], again["cost"]), ("made", "replayed", 3))
        total = self.total()
        self.assertEqual((total["spent"], total["unknown"], total["acts"]), (3, 0, 1), "counted once, at what was charged")
        first, second = self.submits()
        self.assertEqual((first["body"], first["headers"]["Idempotency-Key"]), (second["body"], second["headers"]["Idempotency-Key"]),
                         "the replay is the same request: the same body (its quote's token) and the same key")
        self.assertEqual([r["path"] for r in self.api.requests].count("/v1/jobs/cost"), 1, "no second quote")
        self.assertEqual((len(self.api.jobs), self.api.charged), (1, 4), "and the product made and charged nothing more")
        self.assertEqual(self.image()["result"], "present", "settled: the key is not sent a third time")
        self.assertEqual(len(self.submits()), 2)

    def test_a_replay_answered_no_charge_nothing_made_releases_it(self):
        self.lose_the_answer()
        self.api.replay = lambda job: {"status": "canceled", "progress": 0, "failure": {"code": "never_started"},
                                       "credits": {"charged": 0, "refunded": 0, "net": 0}}
        again = self.image()
        self.assertEqual((again["result"], again["why"], again["cost"]), ("released", "replay_no_charge", 0))
        total = self.total()
        self.assertEqual((total["spent"], total["reserved"], total["unknown"], total["acts"]), (0, 0, 0, 0))
        self.assertIn('"proved":true', self.ledger_text())
        self.desk = self.make(config())
        self.assertEqual((self.total()["spent"], self.total()["unknown"]), (0, 0), "the release is read back after a restart")

    def test_a_restart_in_between_keeps_it_counted_and_a_replay_still_settles_it(self):
        self.lose_the_answer()
        self.desk = self.make(config())
        total = self.total()
        self.assertEqual((total["spent"], total["unknown"]), (4, 1), "read back from the ledger on the state volume: still counted")
        # The body is gone with the old process: the replay asks a fresh
        # quote, sends the same key, and the product answers the same job.
        self.api.replay = lambda job: dict(job, status="succeeded", credits={"charged": 4, "refunded": 0, "net": 4})
        again = self.image()
        self.assertEqual((again["result"], again["cost"]), ("made", 4))
        self.assertEqual((self.total()["spent"], self.total()["unknown"], self.api.charged, len(self.api.jobs)), (4, 0, 4, 1))

    def test_a_replay_that_holds_nothing_more_is_not_refused_for_a_budget_spent_since(self):
        self.lose_the_answer()
        data = config()
        data["businesses"]["example"]["budgets"]["studio"]["amount"] = 3     # lowered below what is already counted
        self.desk = self.make(data)
        self.assertEqual(self.image(key="schedule/studio/2/1")["why"], "over_budget", "a new act is refused")
        self.api.replay = lambda job: dict(job, status="succeeded", credits={"charged": 4, "refunded": 0, "net": 4})
        again = self.image()
        self.assertEqual((again["result"], again["cost"], self.total()["unknown"]), ("made", 4, 0), "the replay settles what is counted")

    def test_a_replay_that_proves_nothing_leaves_it_counted(self):
        self.lose_the_answer()
        self.desk = self.make(config())
        # After the restart the replay carries a fresh quote's token; the
        # product refuses it before any charge. That says nothing of the
        # earlier call: it stays counted at the quote.
        self.api.quotes.clear()
        original = self.api.handle

        def refuse(host, method, path, headers, raw):
            if path.startswith("/v1/generate/"):
                with self.api.lock:
                    self.api.requests.append({"host": host, "method": method, "path": path, "headers": headers, "body": raw})
                return 409, {"code": "idempotency_key_reused"}
            return original(host, method, path, headers, raw)
        self.api.handle = refuse
        again = self.image()
        self.assertEqual((again["result"], again["why"], again["cost"]), ("unknown", "outcome_unknown:http_409:idempotency_key_reused", 4))
        self.assertEqual((self.total()["spent"], self.total()["reserved"], self.total()["unknown"]), (4, 0, 1))
        # A second loss on the replay keeps it counted too, once.
        self.api.handle = original
        self.api.slow, self.submit_timeout = 0.6, 0.2
        self.assertEqual(self.image()["result"], "unknown")
        self.api.slow, self.submit_timeout = 0.0, None
        self.assertEqual((self.total()["spent"], self.total()["unknown"], self.total()["acts"]), (4, 1, 1))

    def test_a_submit_whose_connection_is_refused_never_left_and_is_released(self):
        """Refused before it reached the product (nothing listens there): the
        request certainly never left, so nothing is counted."""
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        self.submit_port = closed.getsockname()[1]
        closed.close()
        lost = self.image()
        self.assertEqual((lost["result"], lost["why"], lost["cost"]), ("failed", "unreachable", 0))
        self.assertEqual((self.total()["spent"], self.total()["reserved"], self.total()["unknown"]), (0, 0, 0))
        self.assertEqual((self.api.jobs, self.api.charged), ({}, 0))

    # ---- 2. a switch per connection
    def test_studio_on_with_content_off(self):
        made, held = self.image(), self.draft()
        self.assertEqual(made["result"], "made")
        self.assertEqual((held["result"], held["why"]), ("refused", "connection_off:content_drafts"))
        self.assertFalse([r for r in self.api.requests if r["host"] == CONTENT], "nothing was sent to the content connection")
        self.assertIn('"why":"connection_off"', self.ledger_text())
        rows = {t["connection"]: (t["switch"], t["connection_switch"]) for t in self.desk.totals("example")}
        self.assertEqual(rows, {"studio": ("on", "on"), "content_drafts": ("off", "off")})
        catalog = self.desk.catalog("example")
        self.assertEqual(catalog["connection_switches"], {"content_drafts": "off", "studio": "on"})
        self.assertEqual({a["act"]: (a["connection_switch"], a["available"]) for a in catalog["acts"]},
                         {"make_image": ("on", "yes"), "create_draft": ("off", "connection_off:content_drafts")})

    def test_both_on_both_run(self):
        self.desk = self.make(config(connection_switches={"studio": "on", "content_drafts": "on"}))
        self.assertEqual((self.image()["result"], self.draft()["result"]), ("made", "made"))

    def test_the_stop_stops_both(self):
        self.desk = self.make(config(connection_switches={"studio": "on", "content_drafts": "on"}))
        os.makedirs(os.path.join(self.creds, "example@stop"))
        open(os.path.join(self.creds, "example@stop", "acts_stop"), "w").close()
        self.assertEqual((self.image()["why"], self.draft()["why"]), ("stopped", "stopped"))
        self.assertEqual(self.api.requests, [])
        self.assertEqual({t["switch"] for t in self.desk.totals("example")}, {"off"})

    def test_the_business_switch_off_stops_both_whatever_the_connections_say(self):
        self.desk = self.make(config(acts_switch="off", connection_switches={"studio": "on", "content_drafts": "on"}))
        self.assertEqual((self.image()["why"], self.draft()["why"]), ("acts_off", "acts_off"))
        self.assertEqual(self.api.requests, [])
        self.assertEqual({(t["switch"], t["connection_switch"]) for t in self.desk.totals("example")}, {("off", "on")})

    def test_a_connection_with_no_switch_of_its_own_stays_off(self):
        self.desk = self.make(config(connection_switches={"studio": "on"}))
        self.assertEqual(self.draft()["why"], "connection_off:content_drafts")
        self.assertEqual(self.image()["result"], "made", "turning studio on turned on nothing else")
        self.desk = self.make(config(connection_switches={}))
        self.assertEqual((self.image(key="schedule/studio/2/1")["why"], self.draft()["why"]),
                         ("connection_off:studio", "connection_off:content_drafts"), "an empty map turns every connection off")

    def test_without_the_map_the_business_switch_alone_decides_as_before(self):
        self.desk = self.make(config(connection_switches=None))
        self.assertEqual((self.image()["result"], self.draft()["result"]), ("made", "made"))
        self.assertEqual({t["connection_switch"] for t in self.desk.totals("example")}, {"on"})
        self.desk = self.make(config(connection_switches=None, acts_switch="off"))
        self.assertEqual(self.draft(key="schedule/content/2/1")["why"], "acts_off")

    def test_the_map_is_strict(self):
        for wrong in ({"studio": True}, {"studio": "yes"}, {"elsewhere": "on"}, ["studio"], "on"):
            with self.subTest(wrong=wrong), self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(config(connection_switches=wrong)), {"example"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
