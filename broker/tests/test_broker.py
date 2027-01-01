"""The account broker makes a ticket only for the one trusted job it is for,
and exchanges a ticket for an account's token exactly once. And it keeps
the status feed the tick's job leaves, for readers on a port of their own.

A local RSA key pair stands in for GitHub's, and a fake key source for its
JWKS endpoint: nothing here touches the network beyond 127.0.0.1.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import base64
import hashlib
import hmac
import json
import urllib.parse
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, HTTPServer

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402
import plane_routes  # noqa: E402

AUDIENCE = "http://agent-broker.agent-broker.svc.cluster.local:8080"
NOW = 1_800_000_000
OWNER_ID, REPO_ID, REPO = "1000001", "2000002", "example-org/agents"
ACCOUNT_ONE = "account-one-" + "a" * 40
ACCOUNT_TWO = "account-two-" + "b" * 40

CONFIG = {
    "audience": AUDIENCE,
    "businesses": {
        "example": {
            "repository_owner_id": OWNER_ID,
            "repository_id": REPO_ID,
            "repository": REPO,
            "default_branch": "main",
            "workflows": {".github/workflows/work.yml": ["author", "second-review"], ".github/workflows/review.yml": ["review"],
                          ".github/workflows/schedule.yml": ["schedule"]},
        },
        # A business whose accounts were never stored: no directory at all.
        "empty": {
            "repository_owner_id": "1000009",
            "repository_id": "2000009",
            "repository": "empty-org/agents",
            "default_branch": "trunk",
            "workflows": {".github/workflows/work.yml": ["author", "second-review"]},
        },
    },
}
REVIEW = f"{REPO}/.github/workflows/review.yml@refs/heads/main"
SCHEDULE = f"{REPO}/.github/workflows/schedule.yml@refs/heads/main"
WORK = f"{REPO}/.github/workflows/work.yml@refs/heads/main"
TICK = f"{REPO}/.github/workflows/tick.yml@refs/heads/main"
# A status feed, as the tick reads it back from the Status issue. The title
# is text someone else wrote.
TITLE = "Fix <the> `thing` & tell @everyone"
FEED = {"schema": 1, "generated_at": "2027-01-15T07:59:30Z", "business": "Example", "control_repo": REPO,
        "working": [{"repo": "app", "issue": 7, "title": TITLE}], "warnings": []}

KEYS = {}


def setUpModule():
    for name in ("github", "rotated", "stranger"):
        KEYS[name] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    KEYS["small"] = rsa.generate_private_key(public_exponent=65537, key_size=1024)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwk(kid: str, key, **extra) -> dict:
    numbers = key.public_key().public_numbers()
    size = (numbers.n.bit_length() + 7) // 8
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": b64(numbers.n.to_bytes(size, "big")), "e": b64(numbers.e.to_bytes(3, "big")), **extra}


def jwks(*pairs) -> bytes:
    return json.dumps({"keys": [jwk(kid, key) for kid, key in pairs]}).encode()


def sign(claims, key="github", kid="key-1", header=None, raw_payload=None) -> str:
    head = {"alg": "RS256", "typ": "JWT", "kid": kid}
    head.update(header or {})
    head = {k: v for k, v in head.items() if v is not None}
    signing = b64(json.dumps(head).encode()) + "." + b64(raw_payload if raw_payload is not None else json.dumps(claims).encode())
    signature = KEYS[key].sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing + "." + b64(signature)


def claims(**changes) -> dict:
    """What GitHub puts in the token of the trusted job that asks for a
    ticket for account 1."""
    base = {
        "jti": "jti-" + os.urandom(8).hex(),
        "sub": f"repo:{REPO}:environment:agent-account-1",
        "aud": AUDIENCE,
        "iss": broker.ISSUER,
        "iat": NOW - 5,
        "nbf": NOW - 300,
        "exp": NOW + 295,
        "ref": "refs/heads/main",
        "ref_type": "branch",
        "ref_protected": "false",
        "repository": REPO,
        "repository_id": REPO_ID,
        "repository_owner": "example-org",
        "repository_owner_id": OWNER_ID,
        "run_id": "777001",
        "run_number": "12",
        "run_attempt": "1",
        "actor": "someone",
        "workflow": "Work",
        "event_name": "workflow_dispatch",
        "workflow_ref": f"{REPO}/.github/workflows/work.yml@refs/heads/main",
        "job_workflow_ref": f"{REPO}/.github/workflows/work.yml@refs/heads/main",
        "runner_environment": "self-hosted",
        "environment": "agent-account-1",
    }
    for key, value in changes.items():
        if value is None:
            base.pop(key, None)
        else:
            base[key] = value
    return base


SESSIONS = f"{REPO}/.github/workflows/sessions-tick.yml@refs/heads/main"


def sessions_claims(**changes) -> dict:
    """What GitHub puts in the token of the session store's run: its own
    workflow file, started by a dispatch, in no environment."""
    base = {"sub": f"repo:{REPO}:ref:refs/heads/main", "workflow": "Session store", "event_name": "workflow_dispatch", "workflow_ref": SESSIONS,
            "job_workflow_ref": SESSIONS, "run_id": "999101"}
    base.update(changes)
    out = claims(**base)
    if "environment" not in changes:
        out.pop("environment", None)
    return out


def tick_claims(**changes) -> dict:
    """What GitHub puts in the token of the tick's job: the tick's workflow
    file, started by its schedule, in the `agents` environment."""
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Tick", "event_name": "schedule", "workflow_ref": TICK, "job_workflow_ref": TICK,
            "environment": "agents", "run_id": "999001"}
    base.update(changes)
    return claims(**base)


class Source:
    """Stands in for GitHub's JWKS endpoint."""

    def __init__(self, document: bytes):
        self.document = document
        self.calls = 0
        self.fail = False

    def __call__(self) -> bytes:
        self.calls += 1
        if self.fail:
            raise broker.JwksError("down")
        return self.document


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example"))
        self.store("example", 1, ACCOUNT_ONE + "\n")
        self.store("example", 2, ACCOUNT_TWO)
        self.now = float(NOW)
        self.mono = 1000.0
        self.lines = []
        self.source = Source(jwks(("key-1", KEYS["github"])))
        self.settings = broker.parse_config(json.dumps(CONFIG))
        keys = broker.Jwks(self.source, self.settings.jwks_ttl_seconds, self.settings.jwks_max_stale_seconds,
                           self.settings.jwks_refetch_seconds, clock=lambda: self.mono, log=lambda **f: self.lines.append(f))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))

    def store(self, business: str, number: int, value: str):
        with open(os.path.join(self.dir.name, business, f"claude_{number}"), "w", encoding="ascii") as handle:
            handle.write(value)

    def ask(self, token: str, purpose="author", body=None):
        """A trusted job asks for a ticket."""
        if body is None:
            body = json.dumps({"purpose": purpose}).encode()
        return self.broker.handle("POST", "/v1/ticket", {"authorization": f"Bearer {token}"}, "192.0.2.9", body)

    def redeem(self, ticket: str):
        """A model's job exchanges its ticket."""
        return self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {ticket}"}, "192.0.2.10")

    def ticket(self, purpose="author", **changes) -> str:
        status, body = self.ask(sign(claims(**changes)), purpose)
        self.assertEqual(status, 200, self.last())
        return body["ticket"]

    def last(self) -> dict:
        return [line for line in self.lines if line.get("event") in ("ticket", "redeem")][-1]

    def refused(self, token: str, reason: str, purpose="author"):
        status, body = self.ask(token, purpose)
        self.assertEqual((status, body), (403, {"error": "forbidden"}), reason)
        self.assertEqual((self.last()["event"], self.last()["decision"]), ("ticket", "refused"))
        self.assertEqual(self.last()["reason"], reason)

    def spent(self, ticket: str, reason: str):
        self.assertEqual(self.redeem(ticket), (403, {"error": "forbidden"}), reason)
        self.assertEqual((self.last()["event"], self.last()["decision"], self.last()["reason"]), ("redeem", "refused", reason))

    # The status feed's mirror.

    def leave(self, token: str, body=None):
        """The tick's job leaves a feed."""
        if body is None:
            body = json.dumps(FEED).encode()
        return self.broker.handle("POST", "/v1/feed", {"authorization": f"Bearer {token}"}, "192.0.2.11", body)

    def reader(self) -> "broker.Reader":
        """What the readers' listener serves, for this broker."""
        return broker.Reader(feeds=self.broker.feeds, businesses=tuple(b.name for b in self.settings.businesses), clock=lambda: self.now,
                             log=lambda **f: self.lines.append(f))

    def read(self, target="/v1/feed", headers=None, method="GET"):
        return self.reader().handle(method, target, headers or {}, "192.0.2.12")

    def feeds(self, target="/v1/feed") -> list:
        status, payload, _headers = self.read(target)
        self.assertEqual(status, 200)
        document = json.loads(payload)
        self.assertEqual(sorted(document), ["feeds", "schema"])
        self.assertEqual(document["schema"], 1)
        return document["feeds"]

    def last_feed(self) -> dict:
        return [line for line in self.lines if line.get("event") == "feed"][-1]

    def no_feed(self, token: str, reason: str, body=None, answer=(403, {"error": "forbidden"})):
        before = self.feeds()
        self.assertEqual(self.leave(token, body), answer, reason)
        self.assertEqual((self.last_feed()["decision"], self.last_feed()["reason"]), ("refused", reason))
        self.assertEqual(self.feeds(), before, f"{reason}: nothing was kept")


class Issues(Case):
    def test_a_trusted_job_gets_a_ticket_and_the_model_job_redeems_it(self):
        status, body = self.ask(sign(claims()))
        self.assertEqual(status, 200)
        self.assertEqual(sorted(body), ["expires_at", "ticket"])
        # 256 random bits, URL-safe, and good for six hours by default.
        self.assertRegex(body["ticket"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(len(base64.urlsafe_b64decode(body["ticket"] + "=")), 32)
        self.assertEqual(body["expires_at"], NOW + 6 * 3600)
        line = self.last()
        self.assertEqual({k: line[k] for k in ("event", "decision", "reason", "business", "account", "run_id", "run_attempt", "workflow", "purpose", "remote")},
                         {"event": "ticket", "decision": "issued", "reason": "ok", "business": "example", "account": 1, "run_id": "777001", "run_attempt": "1",
                          "workflow": ".github/workflows/work.yml", "purpose": "author", "remote": "192.0.2.9"})
        self.assertRegex(line["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(self.redeem(body["ticket"]), (200, {"token": ACCOUNT_ONE}))
        line = self.last()
        self.assertEqual({k: line[k] for k in ("event", "decision", "reason", "business", "account", "run_id", "run_attempt", "workflow", "purpose", "remote")},
                         {"event": "redeem", "decision": "redeemed", "reason": "ok", "business": "example", "account": 1, "run_id": "777001", "run_attempt": "1",
                          "workflow": ".github/workflows/work.yml", "purpose": "author", "remote": "192.0.2.10"})

    def test_the_account_comes_from_the_environment_claim_alone(self):
        ticket = self.ticket(environment="agent-account-2", sub=f"repo:{REPO}:environment:agent-account-2")
        self.assertEqual(self.redeem(ticket), (200, {"token": ACCOUNT_TWO}))
        # Nothing in either request can name another account.
        status, body = self.broker.handle("POST", "/v1/ticket", {"authorization": f"Bearer {sign(claims(run_id='777002'))}", "x-account": "2"}, "",
                                          json.dumps({"purpose": "author"}).encode())
        self.assertEqual(status, 200)
        answer = self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {body['ticket']}", "x-account": "2"}, "", b'{"account": 2}')
        self.assertEqual(answer, (200, {"token": ACCOUNT_ONE}))
        for extra in ({"purpose": "author", "account": 2}, {"purpose": "author", "business": "empty"}):
            self.refused_body(json.dumps(extra).encode())

    def refused_body(self, body: bytes):
        status, answer = self.ask(sign(claims(run_id="777003")), body=body)
        self.assertEqual((status, answer), (403, {"error": "forbidden"}), body)
        self.assertEqual(self.last()["reason"], "wrong_purpose")

    def test_each_workflow_has_its_own_purposes(self):
        self.assertEqual(self.redeem(self.ticket("review", job_workflow_ref=REVIEW, workflow_ref=REVIEW, run_id="888001")), (200, {"token": ACCOUNT_ONE}))
        self.assertEqual(self.redeem(self.ticket("schedule", job_workflow_ref=SCHEDULE, workflow_ref=SCHEDULE, run_id="888002")), (200, {"token": ACCOUNT_ONE}))
        self.assertEqual(self.redeem(self.ticket("second-review", run_id="888003")), (200, {"token": ACCOUNT_ONE}))

    def test_a_local_job_s_ticket_redeems_to_the_gateway_key_not_a_claude_token(self):
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"],
                                                            **{".github/workflows/schedule.yml": ["schedule", "schedule-local"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        local = {"job_workflow_ref": SCHEDULE, "workflow_ref": SCHEDULE}
        # No gateway key yet: no ticket, with a clear reason.
        self.assertEqual(self.ask(sign(claims(run_id="777001", **local)), "schedule-local"), (404, {"error": "not found"}))
        self.assertEqual(self.last()["reason"], "no_gateway_key")
        key = "sk-gateway-" + "d" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(key + "\n")
        self.assertEqual(self.redeem(self.ticket("schedule-local", run_id="777002", **local)), (200, {"gateway_key": key}))
        # The same run's frontier purpose still gets the account's token.
        self.assertEqual(self.redeem(self.ticket("schedule", run_id="777002", **local)), (200, {"token": ACCOUNT_ONE}))
        self.assertNotIn(key, json.dumps(self.lines))
        line = self.broker.credentials_line()["example"]
        self.assertEqual(line["gateway_key"], "unknown")
        self.assertNotIn("gateway_key", self.broker.credentials_line()["empty"])

    def test_a_ghost_run_on_gpt_redeems_to_the_gateway_key_never_an_account(self):
        """agents docs/how-it-works.md, "Which model writes": purpose `author-gpt`."""
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"],
                                                            **{".github/workflows/work.yml": ["author", "second-review", "author-gpt"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        key = "sk-gateway-" + "e" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(key + "\n")
        self.assertEqual(self.redeem(self.ticket("author-gpt", run_id="666001")), (200, {"gateway_key": key}))
        self.assertEqual(self.redeem(self.ticket("author", run_id="666002")), (200, {"token": ACCOUNT_ONE}), "Claude's purpose is unchanged")
        # ticket 1542: with a scout key on file, a Claude run gets that key beside its token, never the gateway key above.
        scout = "sk-scout-" + "f" * 32
        with open(os.path.join(self.dir.name, "example", "scout_key"), "w", encoding="ascii") as handle:
            handle.write(scout + "\n")
        self.assertEqual(self.redeem(self.ticket("author", run_id="666003")), (200, {"token": ACCOUNT_ONE, "scout_key": scout}))
        self.assertTrue(self.last()["scout"])
        self.assertEqual(self.redeem(self.ticket("author-gpt", run_id="666004")), (200, {"gateway_key": key}), "only a Claude run gets it")
        self.assertNotIn(key, json.dumps(self.lines))

    def test_a_ghost_run_on_the_lab_model_redeems_to_the_gateway_key(self):
        """opencode-trial: purpose `author-local` (the `lab` family)."""
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"],
                                                            **{".github/workflows/work.yml": ["author", "author-local"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        key = "sk-gateway-" + "d" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(key + "\n")
        self.assertEqual(self.redeem(self.ticket("author-local", run_id="666007")), (200, {"gateway_key": key}))
        self.assertNotIn(key, json.dumps(self.lines))

    def test_the_reviews_gate_redeems_to_the_review_key_never_the_schedules_key(self):
        """agents #408: review.yml's `review-gate` ticket redeems to the
        business's review_key (every model the review asks), never its
        gateway_key (the schedules'); an entry without one is refused with
        the reason said."""
        review = {"job_workflow_ref": REVIEW, "workflow_ref": REVIEW}
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"],
                                                            **{".github/workflows/review.yml": ["review", "review-gate"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        schedules, reviews = "sk-gateway-" + "e" * 32, "sk-review-" + "f" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(schedules + "\n")
        # No review_key yet: no ticket, and the answer says why.
        self.assertEqual(self.ask(sign(claims(run_id="666003", **review)), "review-gate"), (404, {"error": "no_review_key"}))
        with open(os.path.join(self.dir.name, "example", "review_key"), "w", encoding="ascii") as handle:
            handle.write(reviews + "\n")
        self.assertEqual(self.redeem(self.ticket("review-gate", run_id="666004", **review)), (200, {"gateway_key": reviews}))
        self.assertEqual(self.broker.credentials_line()["example"]["review_key"], "unknown", "present, no expiry")
        self.refused(sign(claims(run_id="666005")), "wrong_purpose", purpose="review-gate")
        self.assertNotIn(reviews, json.dumps(self.lines))
        self.assertNotIn(schedules, json.dumps(self.lines))

    def test_the_bench_redeems_to_the_lab_only_scout_key_never_a_plan_s_key(self):
        """agents docs/bench.md: bench.yml's `bench` ticket redeems to the
        business's scout key (the lab's own models, no subscription), never
        its gateway_key (which can reach a plan) or a Claude token; an entry
        without one is refused with the reason said."""
        bench = f"{REPO}/.github/workflows/bench.yml@refs/heads/main"
        where = {"job_workflow_ref": bench, "workflow_ref": bench}
        settings = dict(CONFIG, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"],
                                                            **{".github/workflows/bench.yml": ["bench"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=self.broker.jwks, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        plans, scout = "sk-gateway-" + "e" * 32, "sk-scout-" + "f" * 32
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write(plans + "\n")
        # No scout_key yet: no ticket, and the answer says why.
        self.assertEqual(self.ask(sign(claims(run_id="666011", **where)), "bench"), (404, {"error": "no_scout_key"}))
        with open(os.path.join(self.dir.name, "example", "scout_key"), "w", encoding="ascii") as handle:
            handle.write(scout + "\n")
        self.assertEqual(self.redeem(self.ticket("bench", run_id="666012", **where)), (200, {"gateway_key": scout}))
        # Only where the configuration lists it: never from another workflow.
        self.refused(sign(claims(run_id="666013")), "wrong_purpose", purpose="bench")
        self.refused(sign(claims(run_id="666014", job_workflow_ref=REVIEW, workflow_ref=REVIEW)), "wrong_purpose", purpose="bench")
        self.assertNotIn(scout, json.dumps(self.lines))
        self.assertNotIn(plans, json.dumps(self.lines))

    def test_a_schedules_ticket_carries_the_businesss_reddit_app_when_it_has_one(self):
        ids = {"reddit_client_id": "abcDEF12345", "reddit_client_secret": "s3cret-value-" + "x" * 16}
        sched = {"job_workflow_ref": SCHEDULE, "workflow_ref": SCHEDULE}
        self.assertEqual(self.redeem(self.ticket("schedule", run_id="666001", **sched)), (200, {"token": ACCOUNT_ONE}), "none: nothing more")
        for name, value in ids.items():
            with open(os.path.join(self.dir.name, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.assertEqual(self.redeem(self.ticket("schedule", run_id="666002", **sched)),
                         (200, {"token": ACCOUNT_ONE, "feeds": {"reddit": {"client_id": ids["reddit_client_id"], "client_secret": ids["reddit_client_secret"]}}}))
        self.assertEqual(self.redeem(self.ticket("review", job_workflow_ref=REVIEW, workflow_ref=REVIEW, run_id="666003")), (200, {"token": ACCOUNT_ONE}),
                         "never to a work or review run")
        self.assertNotIn(ids["reddit_client_secret"], json.dumps(self.lines))

    def test_a_purpose_the_workflow_does_not_have_is_refused(self):
        for purpose, ref in (("author", REVIEW), ("second-review", REVIEW), ("schedule", REVIEW), ("review", SCHEDULE), ("author", SCHEDULE),
                             ("review", None), ("schedule", None), ("admin", None), ("Author", None), ("", None), ("author ", None)):
            change = {"job_workflow_ref": ref, "workflow_ref": ref} if ref else {}
            self.refused(sign(claims(**change)), "wrong_purpose", purpose)
        for body in (b"", b"{}", b"author", b'"author"', b'["author"]', b'{"purpose": 1}', b'{"purpose": null}', b'{"purpose": ["author"]}',
                     b'{"purpose": "author", "purpose": "author"}', b'{"Purpose": "author"}', b"\xff"):
            self.refused_body(body)
        # None of those used the run's ticket up.
        self.assertEqual(self.ask(sign(claims()))[0], 200)

    def test_nothing_secret_is_ever_logged(self):
        token = sign(claims())
        ticket = self.ask(token)[1]["ticket"]
        self.ask(token)
        self.redeem(ticket)
        self.redeem(ticket)
        self.ask(sign(claims(environment="agent-account-7")))
        self.ask(sign(claims(repository_id="5")))
        logged = json.dumps(self.lines)
        self.assertGreaterEqual(len(self.lines), 6)
        for secret in (ACCOUNT_ONE, ACCOUNT_TWO, token, token.split(".")[2], token.split(".")[1], ticket, broker._ticket_hash(ticket)):
            self.assertNotIn(secret, logged)

    def test_the_account_file_is_read_when_the_ticket_is_redeemed(self):
        first, second, third = self.ticket(run_id="1"), self.ticket(run_id="2"), self.ticket(run_id="3")
        self.assertEqual(self.redeem(first), (200, {"token": ACCOUNT_ONE}))
        # Rotated between the ticket and its use: the new value is served.
        rotated = "account-one-rotated-" + "c" * 40
        self.store("example", 1, rotated)
        self.assertEqual(self.redeem(second), (200, {"token": rotated}))
        # Taken away between the ticket and its use: nothing, and the ticket is spent.
        os.remove(os.path.join(self.dir.name, "example", "claude_1"))
        self.assertEqual(self.redeem(third), (404, {"error": "not found"}))
        self.assertEqual((self.last()["decision"], self.last()["reason"]), ("unknown_account", "no_such_account"))
        self.store("example", 1, rotated)
        self.spent(third, "unknown_or_used_ticket")
        # And no ticket is made for an account that has no token.
        os.remove(os.path.join(self.dir.name, "example", "claude_1"))
        self.assertEqual(self.ask(sign(claims(run_id="4"))), (404, {"error": "not found"}))


class Tickets(Case):
    def test_a_ticket_works_once(self):
        ticket = self.ticket()
        self.assertEqual(self.redeem(ticket), (200, {"token": ACCOUNT_ONE}))
        self.spent(ticket, "unknown_or_used_ticket")
        self.spent(ticket, "unknown_or_used_ticket")

    def test_an_unknown_ticket_is_refused(self):
        self.ticket()
        for unknown in ("A" * 43, base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()):
            self.spent(unknown, "unknown_or_used_ticket")

    def test_a_request_with_no_ticket_is_refused(self):
        ticket = self.ticket()
        jwt = sign(claims(run_id="9"))
        for headers in ({}, {"authorization": ""}, {"authorization": "Bearer"}, {"authorization": "Bearer "}, {"authorization": f"Basic {ticket}"},
                        {"authorization": ticket}, {"authorization": f"Bearer {ticket[:-1]}"}, {"authorization": f"Bearer {ticket}A"},
                        {"authorization": f"Bearer {ticket} extra"}, {"authorization": f"Bearer  {ticket}"}, {"authorization": f"Bearer {ticket[:-1]}="},
                        # An identity token is not a ticket: the redeem route never looks at one.
                        {"authorization": f"Bearer {jwt}"}, {"x-ticket": ticket}):
            self.assertEqual(self.broker.handle("POST", "/v1/redeem", headers, ""), (403, {"error": "forbidden"}), headers)
            self.assertEqual(self.last()["reason"], "no_ticket")
        # A ticket in the body is not a ticket either.
        self.assertEqual(self.broker.handle("POST", "/v1/redeem", {}, "", json.dumps({"ticket": ticket}).encode()), (403, {"error": "forbidden"}))
        self.assertEqual(self.redeem(ticket)[0], 200, "and none of that spent the real one")

    def test_a_ticket_expires(self):
        early, late = self.ticket(run_id="1"), self.ticket(run_id="2")
        self.now += self.settings.ticket_lifetime_seconds - 1
        self.assertEqual(self.redeem(early)[0], 200)
        self.now += 1
        self.spent(late, "expired_ticket")
        self.spent(late, "unknown_or_used_ticket")

    def test_the_lifetime_is_configurable(self):
        self.broker.settings = broker.parse_config(json.dumps({**CONFIG, "ticket_lifetime_seconds": 600}))
        status, body = self.ask(sign(claims()))
        self.assertEqual(body["expires_at"], NOW + 600)
        self.now += 600
        self.spent(body["ticket"], "expired_ticket")

    def test_tickets_are_different_and_each_is_for_its_own_account(self):
        one = self.ticket(run_id="1")
        two = self.ticket(run_id="2", environment="agent-account-2")
        again = self.ticket(run_id="3")
        self.assertEqual(len({one, two, again}), 3)
        self.assertEqual(self.redeem(two), (200, {"token": ACCOUNT_TWO}))
        self.assertEqual(self.redeem(one), (200, {"token": ACCOUNT_ONE}))

    def test_only_the_hash_of_a_ticket_is_kept(self):
        ticket = self.ticket()
        kept = self.broker.memory._tickets
        self.assertEqual(list(kept), [broker._ticket_hash(ticket)])
        self.assertNotIn(ticket, repr(vars(self.broker.memory)))
        record = kept[broker._ticket_hash(ticket)]
        self.assertEqual((record.business, record.account, record.run_id, record.run_attempt, record.workflow, record.purpose, record.expires_at),
                         ("example", 1, "777001", "1", ".github/workflows/work.yml", "author", NOW + 6 * 3600))
        self.redeem(ticket)
        self.assertEqual(kept, {}, "redeemed means deleted")

    def test_after_a_restart_no_earlier_ticket_is_accepted(self):
        unused, used = self.ticket(run_id="1"), self.ticket(run_id="2")
        self.assertEqual(self.redeem(used)[0], 200)
        # A new process: same configuration and files, an empty memory.
        keys = broker.Jwks(self.source, 3600, 21600, 30, clock=lambda: self.mono)
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        self.spent(unused, "unknown_or_used_ticket")
        self.spent(used, "unknown_or_used_ticket")
        # The run's trusted job can ask again (a re-run does), and that one works.
        self.assertEqual(self.redeem(self.ticket(run_id="1")), (200, {"token": ACCOUNT_ONE}))

    def test_redeeming_never_needs_githubs_keys(self):
        ticket = self.ticket()
        calls = self.source.calls
        self.source.fail = True
        self.mono += 10 ** 6
        self.assertEqual(self.redeem(ticket)[0], 200)
        self.assertEqual(self.source.calls, calls)

    def test_expired_tickets_are_swept(self):
        self.ticket(run_id="1")
        self.now += self.settings.ticket_lifetime_seconds + 61
        self.ticket(run_id="2", iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(len(self.broker.memory._tickets), 1)


class RefusesBadTokens(Case):
    def test_no_bearer_token(self):
        for headers in ({}, {"authorization": ""}, {"authorization": "Basic abc"}, {"authorization": "Bearer abc"}, {"authorization": "Bearer a.b"},
                        {"authorization": "Bearer a.b."}, {"authorization": "Bearer a.b.c.d"}, {"authorization": "Bearer  a.b.c"}):
            self.assertEqual(self.broker.handle("POST", "/v1/ticket", headers, "", b'{"purpose": "author"}'), (403, {"error": "forbidden"}), headers)
            self.assertEqual(self.last()["reason"], "no_bearer_token")
        self.assertEqual(self.source.calls, 0, "no key is fetched for something that is not a token")
        # A ticket is not an identity token: it cannot be used to get another.
        ticket = self.ticket()
        self.assertEqual(self.ask(ticket, "second-review"), (403, {"error": "forbidden"}))
        self.assertEqual(self.last()["reason"], "no_bearer_token")

    def test_alg_none_is_refused(self):
        good = sign(claims())
        head, body, signature = good.split(".")
        for alg in ("none", "None", "NONE", ""):
            unsigned = b64(json.dumps({"alg": alg, "typ": "JWT", "kid": "key-1"}).encode())
            self.refused(f"{unsigned}.{body}.{signature}", "alg_not_allowed")
            self.refused(f"{unsigned}.{body}.AA", "alg_not_allowed")
        self.assertEqual(self.source.calls, 0, "a token that is not RS256 never reaches a key")

    def test_hmac_with_the_public_key_is_refused(self):
        # The classic confusion: HS256, keyed with the RSA public key's bytes.
        public = KEYS["github"].public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        for alg, digest in (("HS256", hashlib.sha256), ("HS384", hashlib.sha384), ("HS512", hashlib.sha512)):
            signing = b64(json.dumps({"alg": alg, "typ": "JWT", "kid": "key-1"}).encode()) + "." + b64(json.dumps(claims()).encode())
            token = signing + "." + b64(hmac.new(public, signing.encode(), digest).digest())
            self.refused(token, "alg_not_allowed")
        for alg in ("RS384", "RS512", "PS256", "ES256", "rs256"):
            self.refused(sign(claims(), header={"alg": alg}), "alg_not_allowed")

    def test_a_bad_signature_is_refused(self):
        self.refused(sign(claims(), key="stranger"), "bad_signature")
        head, body, signature = sign(claims()).split(".")
        # The signature of one token on the claims of another.
        other = sign(claims(environment="agent-account-2")).split(".")[1]
        self.refused(f"{head}.{other}.{signature}", "bad_signature")
        self.refused(f"{head}.{body}.{signature[:-4]}AAAA", "bad_signature")
        self.refused(f"{head}.{body}.AAAA", "bad_signature")

    def test_headers_that_point_at_another_key_change_nothing(self):
        stranger = jwk("key-1", KEYS["stranger"])
        token = sign(claims(), key="stranger", header={"jwk": stranger, "jku": "https://example.invalid/jwks", "x5u": "https://example.invalid/x5"})
        self.refused(token, "bad_signature")
        self.refused(sign(claims(), header={"crit": ["exp"]}), "malformed_token")
        self.refused(sign(claims(), header={"kid": None}), "no_key_id")
        self.refused(sign(claims(), header={"kid": 7}), "no_key_id")

    def test_malformed_tokens(self):
        head, body, signature = sign(claims()).split(".")
        self.refused(f"{b64(b'not json')}.{body}.{signature}", "malformed_token")
        self.refused(f"{b64(b'[1]')}.{body}.{signature}", "malformed_token")
        self.refused(f"{head}.{body}.{'A' * 9000}", "malformed_token")
        self.refused(f"A.{body}.{signature}", "malformed_token")
        # Signed by the right key, but the claims are not one JSON object.
        self.refused(sign(None, raw_payload=b'["agent-account-1"]'), "malformed_token")
        self.refused(sign(None, raw_payload=b"\xff\xfe"), "malformed_token")

    def test_a_claim_that_appears_twice_is_refused(self):
        payload = json.dumps(claims())[:-1] + ', "environment": "agent-account-2"}'
        self.refused(sign(None, raw_payload=payload.encode()), "malformed_token")

    def test_wrong_issuer(self):
        for issuer in ("https://token.actions.githubusercontent.com/", "https://example.invalid", "http://token.actions.githubusercontent.com",
                       "https://token.actions.githubusercontent.com.example.invalid", None, [broker.ISSUER]):
            self.refused(sign(claims(iss=issuer)), "wrong_issuer")

    def test_wrong_audience(self):
        for audience in ("https://github.com/example-org", AUDIENCE + "/", AUDIENCE.upper(), "", None, [AUDIENCE], [AUDIENCE, "other"], 7):
            self.refused(sign(claims(aud=audience)), "wrong_audience")

    def test_expired(self):
        self.refused(sign(claims(exp=NOW - 31)), "expired")
        self.refused(sign(claims(exp=NOW - 30)), "expired")
        self.assertEqual(self.ask(sign(claims(exp=NOW - 29)))[0], 200, "inside the leeway")

    def test_not_yet_valid(self):
        self.refused(sign(claims(nbf=NOW + 31)), "not_yet_valid")
        self.assertEqual(self.ask(sign(claims(nbf=NOW + 29)))[0], 200, "inside the leeway")

    def test_issued_in_the_future(self):
        self.refused(sign(claims(iat=NOW + 31, exp=NOW + 600)), "issued_in_the_future")
        self.assertEqual(self.ask(sign(claims(iat=NOW + 29, exp=NOW + 600)))[0], 200, "inside the leeway")

    def test_too_old(self):
        # Still inside its own lifetime, but older than this broker accepts.
        self.refused(sign(claims(iat=NOW - 301, nbf=NOW - 400, exp=NOW + 3600)), "too_old")

    def test_times_must_be_numbers(self):
        for change in ({"exp": None}, {"iat": None}, {"exp": str(NOW + 100)}, {"iat": "now"}, {"nbf": "0"}, {"exp": True}, {"iat": [NOW]}):
            self.refused(sign(claims(**change)), "bad_times")
        self.refused(sign(None, raw_payload=json.dumps(claims()).replace(str(NOW + 295), "Infinity").encode()), "malformed_token")

    def test_a_token_without_an_id_is_refused(self):
        self.refused(sign(claims(jti=None)), "no_token_id")
        self.refused(sign(claims(jti="")), "no_token_id")
        self.refused(sign(claims(jti=12)), "no_token_id")


class RefusesOtherJobs(Case):
    def test_wrong_owner_id(self):
        self.refused(sign(claims(repository_owner_id="1000009")), "wrong_owner")
        self.refused(sign(claims(repository_owner_id=None)), "wrong_owner")
        self.refused(sign(claims(repository_owner_id=int(OWNER_ID))), "wrong_owner")

    def test_wrong_repository_id(self):
        # Another repository, even one with the same name (a deleted and
        # recreated repository, or a renamed organisation) has another id.
        self.refused(sign(claims(repository_id="2000003")), "unknown_repository")
        self.refused(sign(claims(repository_id=None)), "unknown_repository")
        self.refused(sign(claims(repository_id=int(REPO_ID))), "unknown_repository")
        # Another business's repository id with this one's owner and name.
        self.refused(sign(claims(repository_id="2000009")), "wrong_owner")

    def test_wrong_repository_name(self):
        self.refused(sign(claims(repository="example-org/other")), "wrong_repository_name")
        self.refused(sign(claims(repository="Example-Org/agents")), "wrong_repository_name")

    def test_wrong_ref(self):
        for ref in ("refs/heads/feature", "refs/heads/main2", "refs/tags/main", "refs/pull/7/merge", "main", None):
            self.refused(sign(claims(ref=ref)), "wrong_ref")

    def test_a_workflow_file_on_another_ref_or_another_file(self):
        for ref in (f"{REPO}/.github/workflows/work.yml@refs/heads/feature",
                    f"{REPO}/.github/workflows/work.yml@refs/tags/main",
                    f"{REPO}/.github/workflows/work.yml@refs/heads/main2",
                    f"{REPO}/.github/workflows/work.yml@0123456789012345678901234567890123456789",
                    f"{REPO}/.github/workflows/tick.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/ci.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/evil.yml@refs/heads/main",
                    f"other-org/agents/.github/workflows/work.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/work.yml",
                    None):
            self.refused(sign(claims(job_workflow_ref=ref, workflow_ref=ref)), "wrong_workflow")

    def test_a_job_reached_through_another_workflow(self):
        caller = f"{REPO}/.github/workflows/evil.yml@refs/heads/main"
        self.refused(sign(claims(workflow_ref=caller)), "called_from_another_workflow")
        self.refused(sign(claims(workflow_ref=None)), "called_from_another_workflow")

    def test_wrong_event(self):
        for event in ("push", "pull_request", "pull_request_target", "schedule", "workflow_run", "workflow_call", "issue_comment", "", None):
            self.refused(sign(claims(event_name=event)), "wrong_event")

    def test_a_github_hosted_runner_is_refused(self):
        self.refused(sign(claims(runner_environment="github-hosted")), "wrong_runner")
        self.refused(sign(claims(runner_environment=None)), "wrong_runner")
        self.refused(sign(claims(runner_environment="Self-Hosted")), "wrong_runner")

    def test_a_missing_or_garbage_environment_is_refused(self):
        for environment in (None, "", "agents", "agent-account-", "agent-account-0", "agent-account-01", "agent-account-100", "agent-account-1 ",
                            "agent-account-1\n", " agent-account-1", "agent-account-1/../2", "AGENT-ACCOUNT-1", "agent-account-one", "agent-account--1",
                            "xagent-account-1", 1, ["agent-account-1"]):
            self.refused(sign(claims(environment=environment)), "bad_environment")

    def test_run_ids_must_be_numbers(self):
        self.refused(sign(claims(run_id="abc")), "bad_run")
        self.refused(sign(claims(run_attempt=None)), "bad_run")
        self.refused(sign(claims(run_id=777001)), "bad_run")

    def test_an_environment_naming_an_account_with_no_file(self):
        self.assertEqual(self.ask(sign(claims(environment="agent-account-3"))), (404, {"error": "not found"}))
        self.assertEqual((self.last()["decision"], self.last()["reason"], self.last()["account"]), ("unknown_account", "no_such_account", 3))
        self.assertEqual(self.ask(sign(claims(environment="agent-account-99")))[0], 404)

    def test_a_business_with_no_accounts_at_all(self):
        ref = "empty-org/agents/.github/workflows/work.yml@refs/heads/trunk"
        token = sign(claims(repository="empty-org/agents", repository_id="2000009", repository_owner_id="1000009", ref="refs/heads/trunk",
                            job_workflow_ref=ref, workflow_ref=ref))
        self.assertEqual(self.ask(token), (404, {"error": "not found"}))
        self.assertEqual((self.last()["business"], self.last()["reason"]), ("empty", "no_such_account"))
        self.assertEqual(self.broker.memory._tickets, {})

    def test_an_account_file_that_is_not_a_token(self):
        for value in ("", "\n", "short", "two words in here", "x" * 9000, "caf\u00e9-" + "a" * 20):
            with open(os.path.join(self.dir.name, "example", "claude_4"), "w", encoding="utf-8") as handle:
                handle.write(value)
            self.assertEqual(self.ask(sign(claims(environment="agent-account-4"))), (404, {"error": "not found"}), repr(value[:20]))
            self.assertEqual(self.last()["reason"], "account_not_a_token")
        # An account that had no token does not use up the run's ticket.
        self.store("example", 4, ACCOUNT_TWO)
        self.assertEqual(self.ask(sign(claims(environment="agent-account-4")))[0], 200)


class Replay(Case):
    def test_the_same_identity_token_twice(self):
        token = sign(claims())
        self.assertEqual(self.ask(token)[0], 200)
        self.refused(token, "replayed_token")
        # Not for another purpose either.
        self.refused(token, "replayed_token", "second-review")

    def test_one_ticket_per_run_attempt_and_purpose(self):
        one = dict(job_workflow_ref=REVIEW, workflow_ref=REVIEW, run_id="555")
        first = self.ask(sign(claims(**one)), "review")[1]["ticket"]
        # A new identity token (new jti) for the same run, attempt and purpose.
        self.refused(sign(claims(**one)), "ticket_already_issued", "review")
        # Still refused once the first ticket has been used.
        self.assertEqual(self.redeem(first)[0], 200)
        self.refused(sign(claims(**one)), "ticket_already_issued", "review")
        # Naming another account does not get a second one.
        self.refused(sign(claims(environment="agent-account-2", **one)), "ticket_already_issued", "review")
        # Another attempt, another run: their own.
        self.assertEqual(self.ask(sign(claims(run_attempt="2", **one)), "review")[0], 200)
        self.assertEqual(self.ask(sign(claims(**{**one, "run_id": "556"})), "review")[0], 200)

    def test_the_work_workflow_has_two_purposes(self):
        # The agent, and for high-risk paths the second reviewer: one ticket each.
        author, second = self.ticket("author", run_id="600"), self.ticket("second-review", run_id="600")
        self.refused(sign(claims(run_id="600")), "ticket_already_issued", "author")
        self.refused(sign(claims(run_id="600")), "ticket_already_issued", "second-review")
        self.assertEqual(self.redeem(second)[0], 200)
        self.assertEqual(self.redeem(author)[0], 200)

    def test_the_run_is_remembered_long_after_the_ticket_is_gone(self):
        self.assertEqual(self.redeem(self.ticket(run_id="700"))[0], 200)
        self.now += 12 * 3600
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.refused(sign(claims(run_id="700", **fresh)), "ticket_already_issued")
        self.now += self.settings.issuance_memory_seconds
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(self.ask(sign(claims(run_id="700", **fresh)))[0], 200, "forgotten only after the memory's span")

    def test_a_refused_request_uses_nothing_up(self):
        self.refused(sign(claims(run_id="800", runner_environment="github-hosted")), "wrong_runner")
        self.refused(sign(claims(run_id="800")), "wrong_purpose", "review")
        self.assertEqual(self.ask(sign(claims(run_id="800")))[0], 200)

    def test_a_full_memory_refuses(self):
        self.broker.memory = broker.Memory(max_entries=3)
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.refused(sign(claims(run_id="2")), "memory_full")


class Keys(Case):
    def test_keys_are_fetched_once_and_cached(self):
        for run in range(5):
            self.assertEqual(self.ask(sign(claims(run_id=str(100 + run))))[0], 200)
        self.assertEqual(self.source.calls, 1)

    def test_rotation_an_unknown_key_id_triggers_one_refetch(self):
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.assertEqual(self.source.calls, 1)
        # GitHub rotates: the new key is published, the cache has not seen it.
        self.source.document = jwks(("key-1", KEYS["github"]), ("key-2", KEYS["rotated"]))
        self.mono += 60
        self.assertEqual(self.ask(sign(claims(run_id="2"), key="rotated", kid="key-2"))[0], 200)
        self.assertEqual(self.source.calls, 2)
        self.assertEqual(self.ask(sign(claims(run_id="3"), key="rotated", kid="key-2"))[0], 200)
        self.assertEqual(self.source.calls, 2)

    def test_an_unknown_key_id_is_one_refetch_not_a_loop(self):
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.mono += 60
        for attempt in range(20):
            self.refused(sign(claims(), key="stranger", kid=f"nobody-{attempt}"), "unknown_key")
        self.assertEqual(self.source.calls, 2, "one refetch for the first unknown key id, none for the nineteen after it")
        self.mono += self.settings.jwks_refetch_seconds + 1
        self.refused(sign(claims(), key="stranger", kid="nobody"), "unknown_key")
        self.assertEqual(self.source.calls, 3)

    def test_a_removed_key_stops_verifying_after_the_cache_expires(self):
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.source.document = jwks(("key-2", KEYS["rotated"]))
        self.mono += self.settings.jwks_ttl_seconds + 1
        self.refused(sign(claims(run_id="2")), "unknown_key")

    def test_no_keys_means_unavailable_not_allowed(self):
        self.source.fail = True
        self.assertEqual(self.ask(sign(claims())), (503, {"error": "unavailable"}))
        self.assertEqual(self.last()["decision"], "unavailable")
        self.assertEqual(self.ask(sign(claims())), (503, {"error": "unavailable"}))
        self.assertEqual(self.source.calls, 1, "not hammered while it is down")
        self.source.fail = False
        self.mono += self.settings.jwks_refetch_seconds + 1
        self.assertEqual(self.ask(sign(claims()))[0], 200)

    def test_cached_keys_outlive_an_outage_for_a_bounded_time(self):
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.source.fail = True
        self.mono += self.settings.jwks_ttl_seconds + 60
        self.assertEqual(self.ask(sign(claims(run_id="2")))[0], 200)
        self.mono += self.settings.jwks_max_stale_seconds
        self.assertEqual(self.ask(sign(claims(run_id="3")))[0], 503)

    def test_a_slow_key_fetch_does_not_hold_up_requests_that_need_none(self):
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.mono += 60
        started, release = threading.Event(), threading.Event()
        document = self.source.document

        def slow():
            self.source.calls += 1
            started.set()
            release.wait(10)
            return document

        self.broker.jwks._fetch = slow
        answers = {}
        # An unknown key id starts a fetch, which hangs.
        stranger = threading.Thread(target=lambda: answers.update(stranger=self.ask(sign(claims(), key="stranger", kid="nobody"))))
        stranger.start()
        self.assertTrue(started.wait(5))
        try:
            # Meanwhile a token signed by a key already held is answered at once.
            done = threading.Event()
            threading.Thread(target=lambda: (answers.update(known=self.ask(sign(claims(run_id="2")))), done.set())).start()
            self.assertTrue(done.wait(2), "a request that needs no fetch waited for someone else's")
            self.assertEqual(answers["known"][0], 200)
        finally:
            release.set()
            stranger.join(10)
        self.assertEqual(answers["stranger"], (403, {"error": "forbidden"}))
        self.assertEqual(self.source.calls, 2, "still one refetch")

    def test_requests_that_arrive_during_a_fetch_use_its_result(self):
        # Rotation: two jobs show a token signed by the new key at the same
        # moment. One fetch, and both are answered.
        self.assertEqual(self.ask(sign(claims(run_id="1")))[0], 200)
        self.mono += 60
        rotated = jwks(("key-1", KEYS["github"]), ("key-2", KEYS["rotated"]))
        started, release = threading.Event(), threading.Event()

        def slow():
            self.source.calls += 1
            started.set()
            release.wait(10)
            return rotated

        self.broker.jwks._fetch = slow
        answers = []
        threads = [threading.Thread(target=lambda n=n: answers.append(self.ask(sign(claims(run_id=str(10 + n)), key="rotated", kid="key-2")))) for n in range(2)]
        threads[0].start()
        self.assertTrue(started.wait(5))
        threads[1].start()
        release.set()
        for thread in threads:
            thread.join(10)
        self.assertEqual(sorted(status for status, _body in answers), [200, 200])
        self.assertEqual(self.source.calls, 2)

    def test_a_jwks_document_is_filtered(self):
        good = jwk("good", KEYS["github"])
        document = {"keys": [
            good,
            jwk("small", KEYS["small"]),
            jwk("enc", KEYS["rotated"], use="enc"),
            jwk("ps", KEYS["rotated"], alg="PS256"),
            {**jwk("ec", KEYS["rotated"]), "kty": "EC"},
            {**jwk("no-n", KEYS["rotated"]), "n": ""},
            {**jwk("even", KEYS["rotated"]), "e": b64(b"\x04")},
            jwk("good", KEYS["stranger"]),   # a second key under a name already taken
            "junk", {"kid": 5},
        ]}
        self.assertEqual(list(broker.parse_jwks(json.dumps(document).encode())), ["good"])
        for bad in (b"", b"[]", b"{}", b'{"keys": {}}', json.dumps({"keys": [jwk("small", KEYS["small"])]}).encode(),
                    json.dumps({"keys": [jwk(f"k{i}", KEYS["github"]) for i in range(broker.MAX_JWKS_KEYS + 1)]}).encode()):
            with self.assertRaises(broker.JwksError):
                broker.parse_jwks(bad)

    def test_a_token_signed_by_a_small_key_never_verifies(self):
        self.source.document = json.dumps({"keys": [jwk("key-1", KEYS["small"])]}).encode()
        self.assertEqual(self.ask(sign(claims(), key="small"))[0], 503)


class Fetch(unittest.TestCase):
    """The real fetcher, against a local server."""

    def serve(self, handler):
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def handler(self, status=200, body=b"{}", location=None, delay=0.0):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                import time as _time
                _time.sleep(delay)
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass   # the fetcher gave up first; that is the test

            def log_message(self, *args):
                pass
        return H

    def test_fetches(self):
        url = self.serve(self.handler(body=b'{"keys": []}'))
        self.assertEqual(broker.fetch_url(url, require_https=False), b'{"keys": []}')

    def test_only_https_unless_told(self):
        with self.assertRaises(broker.JwksError):
            broker.fetch_url("http://127.0.0.1:1/jwks")
        self.assertTrue(broker.JWKS_URL.startswith("https://token.actions.githubusercontent.com/"))

    def test_size_is_bounded(self):
        url = self.serve(self.handler(body=b"x" * 5000))
        with self.assertRaises(broker.JwksError):
            broker.fetch_url(url, max_bytes=4096, require_https=False)

    def test_time_is_bounded(self):
        url = self.serve(self.handler(delay=1.5))
        with self.assertRaises(broker.JwksError):
            broker.fetch_url(url, timeout=0.3, require_https=False)

    def test_redirects_and_errors_are_not_followed(self):
        target = self.serve(self.handler(body=b'{"keys": []}'))
        for status in (301, 302, 307, 404, 500):
            url = self.serve(self.handler(status=status, location=target))
            with self.assertRaises(broker.JwksError):
                broker.fetch_url(url, require_https=False)

    def test_nothing_listening(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(broker.JwksError):
            broker.fetch_url(f"http://127.0.0.1:{port}/", timeout=1, require_https=False)


class Config(unittest.TestCase):
    def parse(self, change):
        data = json.loads(json.dumps(CONFIG))
        change(data)
        return broker.parse_config(json.dumps(data))

    def test_the_example_file_loads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.example.json")
        with open(path, encoding="utf-8") as handle:
            settings = broker.parse_config(handle.read())
        self.assertEqual([b.name for b in settings.businesses], ["example"])
        self.assertEqual(settings.businesses[0].workflow_ref(".github/workflows/work.yml"), "example-org/agents/.github/workflows/work.yml@refs/heads/main")

    def test_defaults(self):
        settings = broker.parse_config(json.dumps(CONFIG))
        self.assertEqual((settings.leeway_seconds, settings.max_token_age_seconds), (30, 300))
        self.assertGreaterEqual(settings.issuance_memory_seconds, 6 * 86400)
        self.assertEqual(settings.ticket_lifetime_seconds, 6 * 3600)
        self.assertEqual(settings.businesses[0].workflows[".github/workflows/work.yml"], ("author", "second-review"))

    def test_bad_configurations_are_refused(self):
        def set_path(*path_and_value):
            *path, value = path_and_value

            def change(data):
                node = data
                for key in path[:-1]:
                    node = node[key]
                if value is None:
                    node.pop(path[-1], None)
                else:
                    node[path[-1]] = value
            return change

        example = ("businesses", "example")
        bad = [
            set_path("audience", None), set_path("audience", ""), set_path("audience", "has space"), set_path("surprise", 1),
            set_path("businesses", []), set_path("leeway_seconds", 600), set_path("leeway_seconds", "30"), set_path("max_token_age_seconds", True),
            set_path(*example, "repository_owner_id", 1000001), set_path(*example, "repository_owner_id", "abc"), set_path(*example, "repository_owner_id", None),
            set_path(*example, "repository_id", "0"), set_path(*example, "repository_id", "2000009"),
            set_path(*example, "repository", "no-slash"), set_path(*example, "repository", "a/b/c"),
            set_path(*example, "default_branch", "refs/heads/main"), set_path(*example, "default_branch", ""),
            set_path(*example, "workflows", {}), set_path(*example, "workflows", ["work.yml"]),
            set_path(*example, "workflows", {"work.yml": ["author"]}), set_path(*example, "workflows", {".github/workflows/../../x.yml": ["author"]}),
            set_path(*example, "workflows", {".github/workflows/work.yml": []}), set_path(*example, "workflows", {".github/workflows/work.yml": "author"}),
            set_path(*example, "workflows", {".github/workflows/work.yml": 2}), set_path(*example, "workflows", {".github/workflows/work.yml": ["author", "author"]}),
            set_path(*example, "workflows", {".github/workflows/work.yml": ["Author"]}), set_path(*example, "workflows", {".github/workflows/work.yml": [1]}),
            set_path("ticket_lifetime_seconds", 5), set_path("ticket_lifetime_seconds", 10 ** 6), set_path("ticket_lifetime_seconds", "6h"),
            set_path(*example, "events", ["push"]), set_path(*example, "account", 1),
            set_path("businesses", "Example", CONFIG["businesses"]["example"]), set_path("businesses", "../x", CONFIG["businesses"]["empty"]),
        ]
        for number, change in enumerate(bad):
            with self.subTest(case=number), self.assertRaises(broker.ConfigError):
                self.parse(change)
        for text in ("", "[]", "{", '{"audience": "a", "audience": "b", "businesses": {}}'):
            with self.assertRaises(broker.ConfigError):
                broker.parse_config(text)


class Http(Case):
    """Through a real socket."""

    def setUp(self):
        super().setUp()
        self.server = broker.Server(("127.0.0.1", 0), self.broker, request_seconds=1.0, idle_seconds=1.0, max_connections=4, max_per_source=4)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def raw(self, data: bytes, wait=True) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(data)
            if not wait:
                return b""
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)

    def call(self, method, path, headers=None, body=b""):
        lines = [f"{method} {path} HTTP/1.1", "Host: broker"] + [f"{k}: {v}" for k, v in (headers or {}).items()]
        if body:
            lines.append(f"Content-Length: {len(body)}")
        answer = self.raw("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
        head, _, payload = answer.partition(b"\r\n\r\n")
        return int(head.split()[1]), (json.loads(payload) if payload else None), head.decode()

    def test_healthz_needs_nothing(self):
        status, body, head = self.call("GET", "/healthz")
        self.assertEqual((status, body), (200, {"status": "ok", "started_at": broker.STARTED_AT, "previous_stop": broker.PREVIOUS_STOP,
                                               "feed_max_bytes": broker.MAX_FEED_BYTES}))
        self.assertIn(body["previous_stop"], broker.RESTART_CAUSES)
        self.assertRegex(body["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", "when this process started: a work run compares it with its jobs")
        self.assertIn("Connection: close", head)
        self.assertEqual(self.source.calls, 0)

    def test_how_the_previous_process_stopped(self):
        """ticket 650: the restart's cause, from the mark the process before
        left in the state directory."""
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(broker.read_previous_stop(folder), "first", "no mark: a new state directory")
            self.assertEqual(broker.read_previous_stop(folder), "crash", "it started and never reached its stop")
            broker.mark_stopped(folder)
            self.assertEqual(broker.read_previous_stop(folder), "shutdown")
            with open(os.path.join(folder, broker.STOP_MARK), encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["how"], "running", "this process's own mark until it stops")
            with open(os.path.join(folder, broker.STOP_MARK), "w") as handle:
                handle.write("{not json")
            self.assertEqual(broker.read_previous_stop(folder), "unknown")
            self.assertFalse(os.path.exists(os.path.join(folder, broker.STOP_MARK + ".tmp")))
        self.assertEqual(broker.read_previous_stop(""), "unknown", "no state directory")
        broker.mark_stopped("")   # nothing to write, and no error

    PURPOSE = b'{"purpose": "author"}'

    def test_ticket_then_redeem(self):
        status, body, head = self.call("POST", "/v1/ticket", {"Authorization": f"Bearer {sign(claims())}"}, body=self.PURPOSE)
        self.assertEqual(status, 200)
        self.assertIn("Cache-Control: no-store", head)
        ticket = body["ticket"]
        status, body, head = self.call("POST", "/v1/redeem", {"Authorization": f"Bearer {ticket}"})
        self.assertEqual((status, body), (200, {"token": ACCOUNT_ONE}))
        self.assertIn("Cache-Control: no-store", head)
        # Once.
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": f"Bearer {ticket}"})[:2], (403, {"error": "forbidden"}))
        # Without a ticket, with an unknown one, with one that is too long.
        self.assertEqual(self.call("POST", "/v1/redeem")[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": "Bearer " + "B" * 43})[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": "Bearer " + "B" * 44})[:2], (403, {"error": "forbidden"}))
        # A ticket request without an identity token, or with a forged one, or without a purpose.
        self.assertEqual(self.call("POST", "/v1/ticket", body=self.PURPOSE)[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", "/v1/ticket", {"Authorization": f"Bearer {sign(claims(), key='stranger')}"}, body=self.PURPOSE)[:2], (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", "/v1/ticket", {"Authorization": f"Bearer {sign(claims(run_id='2'))}"})[:2], (403, {"error": "forbidden"}))

    def test_there_are_no_other_routes(self):
        token = sign(claims())
        for path in ("/", "/v1", "/v1/ticket/", "/v1/ticket?account=2", "/v1/redeem/", "/v1/redeem?ticket=x", "/healthz/", "/healthz?x=1", "/metrics", "/v1/accounts",
                     "/accounts/example/claude_1", "/../accounts/example/claude_1", "/v2/ticket", "/v1/tickets",
                     # The route of the first design is gone.
                     "/v1/account-token"):
            for method in ("GET", "POST"):
                self.assertEqual(self.call(method, path, {"Authorization": f"Bearer {token}"}, body=self.PURPOSE if method == "POST" else b"")[:2],
                                 (404, {"error": "not found"}), path)
        for method, path in (("GET", "/v1/ticket"), ("PUT", "/v1/ticket"), ("GET", "/v1/redeem"), ("DELETE", "/v1/redeem"), ("POST", "/healthz"), ("HEAD", "/healthz")):
            self.assertEqual(self.call(method, path)[0], 405, f"{method} {path}")
        self.assertEqual(self.broker.memory._tickets, {})

    def test_oversized_headers_are_refused(self):
        token = sign(claims())
        status, body, _ = self.call("POST", "/v1/ticket", {"Authorization": f"Bearer {token}", "X-Padding": "a" * (broker.MAX_HEADER_BYTES + 1)}, body=self.PURPOSE)
        self.assertEqual(status, 431)
        status, _, _ = self.call("POST", "/v1/ticket", {"Authorization": "Bearer " + "A" * 20000 + ".B.C"}, body=self.PURPOSE)
        self.assertEqual(status, 431)
        headers = {f"X-H{i}": "v" for i in range(broker.MAX_HEADER_LINES + 5)}
        self.assertEqual(self.call("GET", "/healthz", headers)[0], 431)
        # Never answered with a ticket, and the identity token was not spent.
        status, body, _ = self.call("POST", "/v1/ticket", {"Authorization": f"Bearer {token}"}, body=self.PURPOSE)
        self.assertEqual(status, 200)
        ticket = body["ticket"]
        # The same for the redeem route: refused, and the ticket is not spent.
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": f"Bearer {ticket}", "X-Padding": "a" * (broker.MAX_HEADER_BYTES + 1)})[0], 431)
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": "Bearer " + "A" * 20000})[0], 431)
        self.assertEqual(self.call("POST", "/v1/redeem", {"Authorization": f"Bearer {ticket}"})[:2], (200, {"token": ACCOUNT_ONE}))

    def test_an_oversized_or_chunked_body_is_refused(self):
        for route, most in (("/v1/ticket", broker.MAX_TICKET_REQUEST_BYTES), ("/v1/redeem", broker.MAX_BODY_BYTES)):
            self.assertEqual(self.call("POST", route, body=b"x" * (most + 1))[0], 413)
            self.assertEqual(self.call("POST", route, {"Content-Length": "999999999"})[0], 413)
            self.assertEqual(self.call("POST", route, {"Transfer-Encoding": "chunked"})[0], 400)
            self.assertEqual(self.call("POST", route, {"Content-Length": "-1"})[0], 400)

    def test_malformed_requests(self):
        for data in (b"GARBAGE\r\n\r\n", b"GET /healthz\r\n\r\n", b"GET /healthz HTTP/2\r\n\r\n", b"get /healthz HTTP/1.1\r\n\r\n", b"GET healthz HTTP/1.1\r\n\r\n",
                     b"GET /healthz HTTP/1.1\r\nno colon here\r\n\r\n", b"GET /healthz HTTP/1.1\r\n folded: x\r\n\r\n",
                     b"GET /healthz HTTP/1.1\r\nA: 1\r\na: 2\r\n\r\n", b"GET /healthz HTTP/1.1\r\nX: caf\xc3\xa9\r\n\r\n",
                     b"POST /v1/ticket HTTP/1.1\r\nAuthorization: Bearer a.b.c\r\nAuthorization: Bearer d.e.f\r\n\r\n",
                     b"GET /healthz HTTP/1.1\r\n\r\nGET /healthz HTTP/1.1\r\n\r\n"):
            answer = self.raw(data)
            self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), data)

    def test_a_slow_client_is_cut_off(self):
        self.assertTrue(self.raw(b"GET /healthz HTTP/1.1\r\nHost: x\r\n").startswith(b"HTTP/1.1 408 "))
        self.assertTrue(self.raw(b"POST /v1/redeem HTTP/1.1\r\nContent-Length: 10\r\n\r\nabc").startswith(b"HTTP/1.1 408 "))
        self.assertTrue(self.raw(b"").startswith(b"HTTP/1.1 408 "), "a client that says nothing")

    def test_more_connections_than_allowed_are_closed_at_once(self):
        held = []
        try:
            for _ in range(4):
                sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                sock.sendall(b"GET /healthz HTTP/1.1\r\n")   # unfinished: holds its slot until the deadline
                held.append(sock)
            import time as _time
            _time.sleep(0.2)
            self.assertEqual(self.raw(b"GET /healthz HTTP/1.1\r\n\r\n"), b"")
        finally:
            for sock in held:
                sock.close()
        import time as _time
        _time.sleep(1.3)
        self.assertEqual(self.call("GET", "/healthz")[0], 200, "and the slots come back")

    def serve(self, app, **limits):
        server = broker.Server(("127.0.0.1", 0), app, **limits)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, server.server_address[1]

    def silent(self, port, count, source="127.0.0.2"):
        """Connections that say nothing, from another address. Returns the
        ones the server kept open."""
        import time as _time
        opened = []
        for _ in range(count):
            sock = socket.create_connection(("127.0.0.1", port), timeout=5, source_address=(source, 0))
            self.addCleanup(sock.close)
            opened.append(sock)
        _time.sleep(0.3)
        kept = []
        for sock in opened:
            sock.setblocking(False)
            try:
                if sock.recv(1) == b"":
                    continue          # closed by the server at once
            except BlockingIOError:
                kept.append(sock)     # still open: it holds a slot
            except OSError:
                continue
        return kept

    def get(self, port, path="/healthz", method="GET", source="127.0.0.1"):
        with socket.create_connection(("127.0.0.1", port), timeout=5, source_address=(source, 0)) as sock:
            sock.sendall(f"{method} {path} HTTP/1.1\r\nHost: broker\r\n\r\n".encode())
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        answer = b"".join(chunks)
        return int(answer.split()[1]) if answer else 0

    def test_one_address_cannot_take_every_slot(self):
        """A lane pod that opens many silent connections holds a few of
        them; every other caller is still answered."""
        server, port = self.serve(self.broker, request_seconds=5.0, idle_seconds=5.0, max_connections=64, max_per_source=4)
        kept = self.silent(port, 100)
        self.assertEqual(len(kept), 4, "one address holds at most its share, the other 96 were closed at once")
        # Another address is not affected: the health route and the real work.
        self.assertEqual(self.get(port), 200)
        status, body = None, None
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            payload = b'{"purpose": "author"}'
            sock.sendall(f"POST /v1/ticket HTTP/1.1\r\nAuthorization: Bearer {sign(claims())}\r\nContent-Length: {len(payload)}\r\n\r\n".encode() + payload)
            answer = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 200 "), answer[:60])
        # The greedy address itself is refused more, not served less later.
        self.assertEqual(self.get(port, source="127.0.0.2"), 0)
        for sock in kept:
            sock.close()

    def test_many_addresses_still_stop_at_the_global_cap(self):
        server, port = self.serve(self.broker, request_seconds=5.0, idle_seconds=5.0, max_connections=6, max_per_source=4)
        kept = sum(len(self.silent(port, 10, source=f"127.0.0.{n}")) for n in (2, 3, 4))
        self.assertEqual(kept, 6)

    def test_a_silent_connection_is_dropped_after_the_idle_time(self):
        """The whole request has ten seconds; a connection that sends nothing
        at all has much less."""
        import time as _time
        server, port = self.serve(self.broker, request_seconds=30.0, idle_seconds=0.4, max_connections=64, max_per_source=2)
        kept = self.silent(port, 2)
        self.assertEqual(len(kept), 2)
        self.assertEqual(self.get(port, source="127.0.0.2"), 0, "its share is used")
        _time.sleep(0.6)
        self.assertEqual(self.get(port, source="127.0.0.2"), 200, "and comes back when the silent ones are dropped")
        # A client that trickles bytes is held to the idle time between them too.
        started = _time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"GET /healthz HTTP/1.1\r\n")
            self.assertTrue(sock.recv(65536).startswith(b"HTTP/1.1 408 "))
        self.assertLess(_time.monotonic() - started, 2.0)

    def test_the_health_listener_answers_while_the_main_one_is_full(self):
        """What the kubelet probes: its own port, outside the callers' caps,
        with one route. A full main listener must not get the pod restarted
        (a restart forgets every ticket)."""
        server, port = self.serve(self.broker, request_seconds=5.0, idle_seconds=5.0, max_connections=4, max_per_source=4)
        health, health_port = self.serve(broker.Health(alive=lambda: True), **broker.HEALTH_LIMITS)
        self.assertEqual(len(self.silent(port, 20, source="127.0.0.1")), 4)
        self.assertEqual(self.get(port), 0, "the main listener is full for this address")
        for _ in range(10):
            self.assertEqual(self.get(health_port), 200)
        # No other route there, and nothing of the broker's.
        ticket = self.ticket()
        for method, path in (("POST", "/v1/ticket"), ("POST", "/v1/redeem"), ("GET", "/"), ("GET", "/v1/redeem"), ("GET", "/healthz/"), ("GET", "/metrics")):
            self.assertEqual(self.get(health_port, path, method), 404, f"{method} {path}")
        self.assertEqual(self.get(health_port, "/healthz", "POST"), 405)
        with socket.create_connection(("127.0.0.1", health_port), timeout=5) as sock:
            sock.sendall(f"POST /v1/redeem HTTP/1.1\r\nAuthorization: Bearer {ticket}\r\n\r\n".encode())
            self.assertTrue(sock.recv(65536).startswith(b"HTTP/1.1 404 "))
        self.assertEqual(self.redeem(ticket)[0], 200, "a ticket shown to the health port was not spent")

    def test_the_health_listener_says_when_the_main_one_has_died(self):
        health, health_port = self.serve(broker.Health(alive=lambda: False), **broker.HEALTH_LIMITS)
        self.assertEqual(self.get(health_port), 503)

    def test_an_internal_error_says_nothing(self):
        self.broker.redeem = lambda *args: (_ for _ in ()).throw(RuntimeError("boom with a secret"))
        status, body, _ = self.call("POST", "/v1/redeem", {"Authorization": "Bearer a.b.c"})
        self.assertEqual((status, body), (500, {"error": "internal"}))
        self.assertNotIn("secret", json.dumps(self.lines))


class LeavesAFeed(Case):
    """POST /v1/feed: the tick's job, and no other, leaves the status feed."""

    def test_the_tick_leaves_a_feed_and_a_reader_gets_it(self):
        self.assertEqual(self.feeds(), [], "nothing yet")
        self.assertEqual(self.leave(sign(tick_claims())), (200, {"status": "stored"}))
        self.assertEqual(self.feeds(), [{"business": "example", "received_at": "2027-01-15T08:00:00Z", "feed": FEED}])
        line = self.last_feed()
        self.assertEqual({k: line[k] for k in ("event", "decision", "reason", "business", "repository", "run_id", "run_attempt", "workflow", "environment", "remote", "bytes")},
                         {"event": "feed", "decision": "stored", "reason": "ok", "business": "example", "repository": REPO, "run_id": "999001", "run_attempt": "1",
                          "workflow": TICK, "environment": "agents", "remote": "192.0.2.11", "bytes": len(json.dumps(FEED))})
        self.assertRegex(line["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_tick_started_by_hand_leaves_one_too(self):
        self.assertEqual(self.leave(sign(tick_claims(event_name="workflow_dispatch")))[0], 200)

    def test_the_newest_feed_replaces_the_one_before(self):
        self.assertEqual(self.leave(sign(tick_claims()))[0], 200)
        self.now += 600
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, run_id="999002")
        newer = {**FEED, "generated_at": "2027-01-15T08:09:30Z", "working": []}
        self.assertEqual(self.leave(sign(tick_claims(**fresh)), json.dumps(newer).encode())[0], 200)
        self.assertEqual(self.feeds(), [{"business": "example", "received_at": "2027-01-15T08:10:00Z", "feed": newer}], "one per business: the newest")

    def test_the_business_comes_from_the_token_never_from_the_body(self):
        # A feed says which business it is about. The broker does not ask it.
        body = json.dumps({**FEED, "business": "empty", "control_repo": "empty-org/agents"}).encode()
        self.assertEqual(self.leave(sign(tick_claims()), body)[0], 200)
        self.assertEqual([entry["business"] for entry in self.feeds()], ["example"])
        self.assertEqual(self.feeds("/v1/feed?business=empty"), [])
        # Nor a header, nor anything else of the request.
        token = sign(tick_claims(run_id="999003", jti="another"))
        self.now += broker.FEED_MIN_INTERVAL_SECONDS
        self.assertEqual(self.broker.handle("POST", "/v1/feed", {"authorization": f"Bearer {token}", "x-business": "empty"}, "", json.dumps(FEED).encode())[0], 200)
        self.assertEqual([entry["business"] for entry in self.feeds()], ["example"])
        # The other business's own tick leaves its own.
        ref = "empty-org/agents/.github/workflows/tick.yml@refs/heads/trunk"
        other = sign(tick_claims(repository="empty-org/agents", repository_id="2000009", repository_owner_id="1000009", ref="refs/heads/trunk",
                                 job_workflow_ref=ref, workflow_ref=ref))
        self.assertEqual(self.leave(other, json.dumps({"schema": 1, "business": "Empty"}).encode())[0], 200)
        self.assertEqual([(entry["business"], entry["feed"]["business"]) for entry in self.feeds()], [("empty", "Empty"), ("example", "Example")])

    def test_a_ticket_jobs_identity_leaves_no_feed(self):
        """The identities that get tickets (work, review, schedule: each in
        an account's environment, started by a dispatch) are refused here."""
        for ref in (WORK, REVIEW, SCHEDULE):
            self.no_feed(sign(claims(job_workflow_ref=ref, workflow_ref=ref)), "wrong_workflow")
            # Not even if it were in the tick's environment, or started by the schedule.
            self.no_feed(sign(claims(job_workflow_ref=ref, workflow_ref=ref, environment="agents", event_name="schedule")), "wrong_workflow")

    def test_a_ticks_identity_gets_no_ticket(self):
        """And the other way round: the identity that leaves a feed is
        refused a ticket, for every purpose, so the tick's job can never
        hold an account's token."""
        for purpose in ("author", "second-review", "review", "schedule"):
            for event in ("schedule", "workflow_dispatch"):
                self.refused(sign(tick_claims(event_name=event)), "wrong_workflow", purpose)
            # Not even if it claimed an account's environment.
            self.refused(sign(tick_claims(event_name="workflow_dispatch", environment="agent-account-1")), "wrong_workflow", purpose)
        self.assertEqual(self.broker.memory._tickets, {})
        # A token that left a feed is of no use for a ticket afterwards either.
        token = sign(tick_claims())
        self.assertEqual(self.leave(token)[0], 200)
        self.refused(token, "wrong_workflow")

    def test_the_configuration_cannot_give_the_tick_tickets(self):
        data = json.loads(json.dumps(CONFIG))
        data["businesses"]["example"]["workflows"][".github/workflows/tick.yml"] = ["author"]
        with self.assertRaises(broker.ConfigError):
            broker.parse_config(json.dumps(data))
        self.assertEqual(broker.FEED_WORKFLOW, ".github/workflows/tick.yml")
        for business in self.settings.businesses:
            self.assertNotIn(broker.FEED_WORKFLOW, business.workflows)

    def test_wrong_workflow(self):
        for ref in (f"{REPO}/.github/workflows/tick.yml@refs/heads/feature",
                    f"{REPO}/.github/workflows/tick.yml@refs/tags/main",
                    f"{REPO}/.github/workflows/tick.yml@refs/heads/main2",
                    f"{REPO}/.github/workflows/tick.yml@0123456789012345678901234567890123456789",
                    f"{REPO}/.github/workflows/tick.yaml@refs/heads/main",
                    f"{REPO}/.github/workflows/ci.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/broker.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/evil.yml@refs/heads/main",
                    "other-org/agents/.github/workflows/tick.yml@refs/heads/main",
                    f"{REPO}/.github/workflows/tick.yml",
                    None):
            self.no_feed(sign(tick_claims(job_workflow_ref=ref, workflow_ref=ref)), "wrong_workflow")

    def test_a_job_reached_through_another_workflow(self):
        self.no_feed(sign(tick_claims(workflow_ref=f"{REPO}/.github/workflows/evil.yml@refs/heads/main")), "called_from_another_workflow")
        self.no_feed(sign(tick_claims(workflow_ref=None)), "called_from_another_workflow")

    def test_wrong_ref(self):
        for ref in ("refs/heads/feature", "refs/heads/main2", "refs/tags/main", "refs/pull/7/merge", "main", None):
            self.no_feed(sign(tick_claims(ref=ref)), "wrong_ref")

    def test_wrong_event(self):
        for event in ("push", "pull_request", "pull_request_target", "workflow_run", "workflow_call", "issue_comment", "repository_dispatch", "Schedule", "", None,
                      ["schedule"]):
            self.no_feed(sign(tick_claims(event_name=event)), "wrong_event")

    def test_wrong_repository(self):
        self.no_feed(sign(tick_claims(repository_id="2000003")), "unknown_repository")
        self.no_feed(sign(tick_claims(repository_id=None)), "unknown_repository")
        self.no_feed(sign(tick_claims(repository_id=int(REPO_ID))), "unknown_repository")
        self.no_feed(sign(tick_claims(repository_owner_id="1000009")), "wrong_owner")
        # Another business's repository id with this one's owner and name.
        self.no_feed(sign(tick_claims(repository_id="2000009")), "wrong_owner")
        self.no_feed(sign(tick_claims(repository="example-org/other")), "wrong_repository_name")

    def test_a_github_hosted_runner_is_refused(self):
        for runner in ("github-hosted", None, "Self-Hosted"):
            self.no_feed(sign(tick_claims(runner_environment=runner)), "wrong_runner")

    def test_the_environment_is_the_ticks_and_no_other(self):
        for environment in (None, "", "agent-account-1", "Agents", "agents ", " agents", "agents\n", "agents-2", "production", 1, ["agents"], {"name": "agents"}):
            self.no_feed(sign(tick_claims(environment=environment)), "bad_environment")

    def test_run_ids_must_be_numbers(self):
        self.no_feed(sign(tick_claims(run_id="abc")), "bad_run")
        self.no_feed(sign(tick_claims(run_attempt=None)), "bad_run")

    def test_the_token_is_checked_as_for_a_ticket(self):
        self.no_feed(sign(tick_claims(exp=NOW - 31)), "expired")
        self.no_feed(sign(tick_claims(nbf=NOW + 31)), "not_yet_valid")
        self.no_feed(sign(tick_claims(iat=NOW + 31, exp=NOW + 600)), "issued_in_the_future")
        self.no_feed(sign(tick_claims(iat=NOW - 301, nbf=NOW - 400, exp=NOW + 3600)), "too_old")
        self.no_feed(sign(tick_claims(), key="stranger"), "bad_signature")
        head, body, signature = sign(tick_claims()).split(".")
        # A ticket job's signature on the tick's claims.
        self.no_feed(f"{head}.{body}.{sign(claims()).split('.')[2]}", "bad_signature")
        unsigned = b64(json.dumps({"alg": "none", "typ": "JWT", "kid": "key-1"}).encode())
        self.no_feed(f"{unsigned}.{body}.{signature}", "alg_not_allowed")
        self.no_feed(sign(tick_claims(), key="stranger", kid="nobody"), "unknown_key")
        self.no_feed(sign(tick_claims(aud="https://github.com/example-org")), "wrong_audience")
        self.no_feed(sign(tick_claims(aud=[AUDIENCE])), "wrong_audience")
        self.no_feed(sign(tick_claims(iss="https://example.invalid")), "wrong_issuer")
        self.no_feed(sign(tick_claims(jti=None)), "no_token_id")
        for headers in ({}, {"authorization": ""}, {"authorization": "Basic abc"}, {"authorization": "Bearer abc"}, {"authorization": "Bearer " + "T" * 43}):
            self.assertEqual(self.broker.handle("POST", "/v1/feed", headers, "", json.dumps(FEED).encode()), (403, {"error": "forbidden"}), headers)
            self.assertEqual(self.last_feed()["reason"], "no_bearer_token")
        self.assertEqual(self.feeds(), [])

    def test_no_keys_means_unavailable_not_stored(self):
        self.source.fail = True
        self.assertEqual(self.leave(sign(tick_claims())), (503, {"error": "unavailable"}))
        self.assertEqual(self.last_feed()["decision"], "unavailable")
        self.assertEqual(self.feeds(), [])

    def test_a_body_that_is_not_a_feed_is_refused(self):
        token = sign(tick_claims())
        # Far deeper than any parser's own limit, whatever stack it was given.
        deep = b"[" * 100000 + b"]" * 100000
        for body in (b"", b"not json", b"\xff\xfe", b"[]", b'[{"schema": 1}]', b'"schema"', b"1", b"null", b"{}", b'{"schema": 2}', b'{"schema": 0}',
                     b'{"schema": "1"}', b'{"schema": 1.0}', b'{"schema": 1e0}', b'{"schema": true}', b'{"schema": null}', b'{"schema": [1]}',
                     b'{"Schema": 1}', b'{"schema": 1, "schema": 1}', b'{"schema": 2, "schema": 1}', b'{"schema": 1, "a": {"b": 1, "b": 2}}',
                     b'{"schema": 1, "n": NaN}', b'{"schema": 1, "n": Infinity}', b'{"schema": 1} trailing', b'{"schema": 1, "deep": ' + deep + b"}"):
            self.no_feed(token, "not_a_feed", body, answer=(400, {"error": "bad request"}))
        # A refused body did not use the identity token up.
        self.assertEqual(self.leave(token)[0], 200)

    def test_text_that_is_not_unicode_is_refused(self):
        """Half of a surrogate pair, written as an escape, is JSON to a
        lenient parser and an error to a strict one. A reader gets every
        business's feed in one answer, so one such string would cost a
        strict reader all of them."""
        token = sign(tick_claims())
        for body in (b'{"schema": 1, "title": "\\ud800"}', b'{"schema": 1, "title": "\\udc00"}', b'{"schema": 1, "title": "a\\udfffb"}',
                     b'{"schema": 1, "title": "\\udc00\\ud800"}', b'{"schema": 1, "title": "\\ud83d"}', b'{"schema": 1, "title": "\\ud83d \\ude00"}',
                     b'{"schema": 1, "\\ud800": 1}', b'{"schema": 1, "working": [{"repo": "app", "title": ["\\udbff"]}]}',
                     # The same thing as raw bytes is not UTF-8 at all.
                     b'{"schema": 1, "title": "\xed\xa0\x80"}'):
            self.no_feed(token, "not_a_feed", body, answer=(400, {"error": "bad request"}))
        # A whole pair is a character, escaped or not; so is anything else Unicode has.
        body = b'{"schema": 1, "title": "\\ud83d\\ude00 \xf0\x9f\x98\x80 \\u0000 \\uffff \xef\xbf\xbd"}'
        self.assertEqual(self.leave(token, body)[0], 200)
        status, payload, _headers = self.read()
        self.assertEqual(json.loads(payload)["feeds"][0]["feed"], json.loads(body))
        # What a reader gets is always text a strict parser takes: it is
        # ASCII, and every escaped surrogate in it is one half of a whole pair.
        import re as _re
        without_pairs = _re.sub(rb"\\ud[89ab][0-9a-f]{2}\\ud[c-f][0-9a-f]{2}", b"", payload)
        self.assertIsNone(_re.search(rb"\\ud[89a-f][0-9a-f]{2}", without_pairs))

    def test_a_feed_nested_too_deep_is_refused(self):
        """By a count of its brackets, before any parser reads it: how deep
        a parser can go depends on the interpreter and the stack it has, and
        what the broker accepts must not."""
        def nested(depth, inner=b"1"):
            # The top-level object is the first level.
            return b'{"schema": 1, "deep": ' + b"[" * (depth - 1) + inner + b"]" * (depth - 1) + b"}"

        limit = broker.MAX_FEED_DEPTH
        self.assertGreaterEqual(limit, 8, "a real feed is three or four deep")
        self.assertLessEqual(limit, 64)
        token = sign(tick_claims())
        for body in (nested(limit + 1), nested(limit + 2), nested(500), nested(limit, b'{"a": 1}'), nested(limit, b"[]"),
                     b'{"schema": 1, "a": {"b": ' + nested(limit - 1) + b"}}"):
            self.no_feed(token, "not_a_feed", body, answer=(400, {"error": "bad request"}))
        self.assertFalse(broker._nests_deeper(nested(limit), limit))
        self.assertTrue(broker._nests_deeper(nested(limit + 1), limit))
        # Brackets inside strings are text, not nesting: also after an
        # escaped quote or backslash, and in a key.
        brackets = "[{" * 100
        text = {"schema": 1, "title": brackets, "quote": '"' + brackets, "slash": "\\" + brackets + '\\"' + brackets, brackets: brackets, "caf\u00e9": ["\u00e9[", {"x": "]"}]}
        for encoded in (json.dumps(text).encode(), json.dumps(text, ensure_ascii=False).encode()):
            self.assertFalse(broker._nests_deeper(encoded, 3))
            self.assertTrue(broker._nests_deeper(encoded, 2))
        self.assertEqual(self.leave(token, json.dumps(text, ensure_ascii=False).encode())[0], 200)
        self.assertEqual(self.feeds()[0]["feed"], text)
        # At the limit exactly: taken, and a reader gets it back whole.
        self.now += broker.FEED_MIN_INTERVAL_SECONDS
        self.assertEqual(self.leave(sign(tick_claims(run_id="999002")), nested(limit))[0], 200)
        self.assertEqual(self.feeds()[0]["feed"], json.loads(nested(limit)))

    def test_a_feed_that_is_too_large_is_refused(self):
        # 4 MiB, the tick's whole file (feed.FILE_FEED_BYTES) with room; 256 KiB until 3 Dec 2026, 1 MiB until 24 Dec.
        self.assertEqual(broker.MAX_FEED_BYTES, 4194304)
        self.assertLessEqual(broker.MAX_FEED_BYTES, broker.MAX_LEDGER_BYTES, "no more than the main listener takes on another route")
        self.assertGreater(broker.MAX_FEED_BYTES, 65536, "an issue body's worth fits")
        fits = json.dumps({"schema": 1, "pad": "x" * (broker.MAX_FEED_BYTES - 30)}).encode()
        self.assertLessEqual(len(fits), broker.MAX_FEED_BYTES)
        over = json.dumps({"schema": 1, "pad": "x" * broker.MAX_FEED_BYTES}).encode()
        self.no_feed(sign(tick_claims()), "too_large", over, answer=(413, {"error": "body too large"}))
        self.assertEqual(self.leave(sign(tick_claims()), fits)[0], 200)
        # The listener lets a body this large through for this route only.
        self.assertEqual(self.broker.body_limit("POST", "/v1/feed"), broker.MAX_FEED_BYTES)
        self.assertEqual(self.broker.body_limit("POST", "/v1/ticket"), broker.MAX_TICKET_REQUEST_BYTES)
        for method, target in (("POST", "/v1/redeem"), ("GET", "/v1/feed"), ("PUT", "/v1/feed"), ("POST", "/v1/feed/"), ("POST", "/v1/feed?x=1"),
                               ("POST", "/healthz")):
            self.assertEqual(self.broker.body_limit(method, target), broker.MAX_BODY_BYTES, f"{method} {target}")

    def test_a_burst_is_refused(self):
        self.assertEqual(self.leave(sign(tick_claims(run_id="1")))[0], 200)
        second = {**FEED, "working": []}
        for seconds in (0, 1, broker.FEED_MIN_INTERVAL_SECONDS - 2):
            self.now = NOW + seconds
            self.no_feed(sign(tick_claims(run_id=f"2{seconds}")), "too_soon", json.dumps(second).encode(), answer=(429, {"error": "too many requests"}))
        self.assertEqual(self.feeds()[0]["feed"], FEED, "the first one stays")
        # Another business is not held back by this one's.
        ref = "empty-org/agents/.github/workflows/tick.yml@refs/heads/trunk"
        other = dict(repository="empty-org/agents", repository_id="2000009", repository_owner_id="1000009", ref="refs/heads/trunk", job_workflow_ref=ref, workflow_ref=ref)
        self.assertEqual(self.leave(sign(tick_claims(**other)))[0], 200)
        self.no_feed(sign(tick_claims(**other)), "too_soon", answer=(429, {"error": "too many requests"}))
        self.now = NOW + broker.FEED_MIN_INTERVAL_SECONDS
        self.assertEqual(self.leave(sign(tick_claims(run_id="3")), json.dumps(second).encode())[0], 200)
        self.assertEqual([entry["feed"] for entry in self.feeds() if entry["business"] == "example"], [second])
        self.assertGreaterEqual(broker.FEED_MIN_INTERVAL_SECONDS, 10)
        self.assertLess(broker.FEED_MIN_INTERVAL_SECONDS, 600, "shorter than the time between two ticks")

    def test_the_same_identity_token_twice(self):
        token = sign(tick_claims())
        self.assertEqual(self.leave(token)[0], 200)
        self.now += broker.FEED_MIN_INTERVAL_SECONDS + 1
        self.no_feed(token, "replayed_token", json.dumps({**FEED, "working": []}).encode())
        # Inside the interval too: "this token was used" comes before "too soon".
        other = sign(tick_claims(run_id="999002"))
        self.assertEqual(self.leave(other)[0], 200)
        self.no_feed(other, "replayed_token")

    def test_a_token_is_remembered_only_when_its_feed_was_kept(self):
        """A feed that was refused leaves nothing behind: not the feed, and
        not the token's id."""
        self.assertEqual(self.leave(sign(tick_claims(run_id="1")))[0], 200)
        early = sign(tick_claims(run_id="2"))
        self.no_feed(early, "too_soon", answer=(429, {"error": "too many requests"}))
        self.no_feed(early, "not_a_feed", b"{}", answer=(400, {"error": "bad request"}))
        self.assertEqual(len(self.broker.feeds.tokens), 1)
        self.now += broker.FEED_MIN_INTERVAL_SECONDS
        self.assertEqual(self.leave(early)[0], 200, "the same token, once the interval is over")
        self.no_feed(early, "replayed_token")
        # Remembered until the token could no longer pass the time checks, and then forgotten.
        self.assertEqual(len(self.broker.feeds.tokens), 2)
        self.now += 3600
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(self.leave(sign(tick_claims(run_id="3", **fresh)))[0], 200)
        self.assertEqual(len(self.broker.feeds.tokens), 1)

    def test_feeds_never_use_the_memory_that_guards_tickets(self):
        """The ticket route refuses when its replay memory is full. Nothing
        sent to the feed route may fill it, and a full one does not stop a
        feed."""
        self.broker.memory = broker.Memory(max_entries=3)
        for run in range(40):
            self.now = NOW + run * broker.FEED_MIN_INTERVAL_SECONDS
            fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
            self.assertEqual(self.leave(sign(tick_claims(run_id=str(1000 + run), **fresh)))[0], 200)
            self.leave(sign(tick_claims(run_id=str(2000 + run), **fresh)))                 # too soon
            self.leave(sign(tick_claims(run_id=str(3000 + run), **fresh)), b"not a feed")   # not a feed
        memory = self.broker.memory
        self.assertEqual((memory._tokens, memory._issued, memory._tickets), ({}, {}, {}))
        # Few entries, however many feeds went by: the tokens of the last quarter of an hour.
        self.assertLessEqual(len(self.broker.feeds.tokens), 25)
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(self.ask(sign(claims(run_id="1", **fresh)))[0], 200, "the one ticket this small memory has room for")
        self.refused(sign(claims(run_id="2", **fresh)), "memory_full")
        # And the tickets' memory being full does not stop a feed.
        self.now += broker.FEED_MIN_INTERVAL_SECONDS
        fresh = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)
        self.assertEqual(self.leave(sign(tick_claims(run_id="4000", **fresh)))[0], 200)
        self.assertFalse(hasattr(memory, "once"))

    def test_nothing_of_a_feed_or_a_token_is_logged(self):
        token = sign(tick_claims())
        secret = "a-title-from-a-private-repository"
        body = json.dumps({**FEED, "working": [{"repo": "app", "title": secret}]}).encode()
        self.leave(token, body)
        self.leave(token, body)
        self.leave(sign(tick_claims(environment="agent-account-1")), body)
        self.leave(sign(tick_claims(jti="x")), b'{"schema": 2, "title": "' + secret.encode() + b'"}')
        self.read()
        self.read("/v1/feed?business=example")
        self.read(headers={"if-none-match": '"x"'})
        logged = json.dumps(self.lines)
        self.assertGreaterEqual(len([line for line in self.lines if line.get("event") in ("feed", "feed_read")]), 7)
        for hidden in (secret, TITLE, "generated_at", token, token.split(".")[1], token.split(".")[2], ACCOUNT_ONE):
            self.assertNotIn(hidden, logged)

    def test_what_is_kept_is_ascii_without_markup_characters(self):
        """As in the Status issue: the feed's text never carries a raw
        backtick, <, >, & or @, and any JSON parser gives them back."""
        body = json.dumps({"schema": 1, "title": TITLE + " \u00e9\u2028 \\<x> \"q\"", "<key>": "&"}, ensure_ascii=False).encode()
        self.assertEqual(self.leave(sign(tick_claims()), body)[0], 200)
        status, payload, _headers = self.read()
        payload.decode("ascii")
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        self.assertEqual(json.loads(payload)["feeds"][0]["feed"], json.loads(body))

    def test_a_restart_forgets_the_feed(self):
        self.assertEqual(self.leave(sign(tick_claims()))[0], 200)
        self.assertEqual(len(self.feeds()), 1)
        # A new process: same configuration, an empty memory. Nothing was written anywhere.
        keys = broker.Jwks(self.source, 3600, 21600, 30, clock=lambda: self.mono)
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        self.assertEqual(self.feeds(), [], "empty until the next tick")
        self.assertEqual(os.listdir(self.dir.name), ["example"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir.name, "example"))), ["claude_1", "claude_2"])
        self.assertEqual(self.leave(sign(tick_claims(run_id="999002")))[0], 200)
        self.assertEqual(len(self.feeds()), 1)

    def test_the_main_listener_never_serves_a_feed(self):
        """Lanes reach the main listener. It takes a feed and gives none."""
        self.assertEqual(self.leave(sign(tick_claims()))[0], 200)
        token = sign(tick_claims(run_id="999002"))
        for method in ("GET", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.broker.handle(method, "/v1/feed", {"authorization": f"Bearer {token}"}, ""), (405, {"error": "method not allowed"}), method)
        for target in ("/v1/feed?business=example", "/v1/feed/", "/v1/feeds", "/v1/feed/example", "/feed", "/v2/feed"):
            for method in ("GET", "POST"):
                self.assertEqual(self.broker.handle(method, target, {"authorization": f"Bearer {token}"}, "", json.dumps(FEED).encode()), (404, {"error": "not found"}), target)
        # A ticket is not a way in either.
        ticket = self.ticket()
        self.assertEqual(self.broker.handle("GET", "/v1/feed", {"authorization": f"Bearer {ticket}"}, ""), (405, {"error": "method not allowed"}))
        self.assertEqual(self.broker.handle("POST", "/v1/feed", {"authorization": f"Bearer {ticket}"}, "", json.dumps(FEED).encode()), (403, {"error": "forbidden"}))


class ReadsTheFeed(Case):
    """GET /v1/feed on the readers' listener, and nothing else there."""

    def other_business(self, **changes) -> str:
        ref = "empty-org/agents/.github/workflows/tick.yml@refs/heads/trunk"
        return sign(tick_claims(repository="empty-org/agents", repository_id="2000009", repository_owner_id="1000009", ref="refs/heads/trunk",
                                job_workflow_ref=ref, workflow_ref=ref, **changes))

    def test_empty_after_start(self):
        status, payload, headers = self.read()
        self.assertEqual((status, payload), (200, b'{"schema":1,"feeds":[]}'))
        self.assertRegex(headers["ETag"], r'^"[0-9a-f]{32}"$')
        self.assertEqual(self.read("/v1/feed?business=example")[:2], (200, b'{"schema":1,"feeds":[]}'))

    def test_the_envelope(self):
        self.leave(sign(tick_claims()))
        self.now += 45
        self.leave(self.other_business(iat=self.now - 5), json.dumps({"schema": 1, "business": "Empty"}).encode())
        status, payload, headers = self.read()
        self.assertEqual(json.loads(payload), {"schema": 1, "feeds": [
            {"business": "empty", "received_at": "2027-01-15T08:00:45Z", "feed": {"schema": 1, "business": "Empty"}},
            {"business": "example", "received_at": "2027-01-15T08:00:00Z", "feed": FEED},
        ]})
        self.assertEqual(broker.MIRROR_SCHEMA, 1)
        self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_one_business(self):
        self.leave(sign(tick_claims()))
        self.leave(self.other_business(), json.dumps({"schema": 1}).encode())
        self.assertEqual([entry["business"] for entry in self.feeds("/v1/feed?business=example")], ["example"])
        self.assertEqual([entry["business"] for entry in self.feeds("/v1/feed?business=empty")], ["empty"])
        self.assertEqual([entry["business"] for entry in self.feeds()], ["empty", "example"])
        # A business this broker does not serve: not an empty list, so a
        # reader with a wrong name finds out.
        self.assertEqual(self.read("/v1/feed?business=nobody")[:2], (404, {"error": "not found"}))
        for query in ("?", "?business", "?business=", "?business=Example", "?business=example&x=1", "?business=example&business=empty", "?x=1", "?business=../x",
                      "?business=example%20", "?Business=example", "?business=example#x", "?=example"):
            self.assertEqual(self.read("/v1/feed" + query)[:2], (400, {"error": "bad request"}), query)

    def test_an_unchanged_feed_is_not_sent_again(self):
        self.leave(sign(tick_claims()))
        status, payload, headers = self.read()
        etag = headers["ETag"]
        self.assertEqual(self.read(headers={"if-none-match": etag}), (304, None, headers))
        for sent in (f"W/{etag}", f'"other", {etag}', f'"other",{etag} , "more"', "*"):
            self.assertEqual(self.read(headers={"if-none-match": sent})[:2], (304, None), sent)
        for sent in ("", '"other"', etag.strip('"'), etag.upper(), f"{etag}x", f"x{etag}"):
            self.assertEqual(self.read(headers={"if-none-match": sent})[:2], (200, payload), sent)
        # The tag is of the bytes that would be sent: with one business
        # here, asking for it by name is the same answer.
        self.assertEqual(self.read("/v1/feed?business=example")[2]["ETag"], etag)
        self.leave(self.other_business(), json.dumps({"schema": 1}).encode())
        etag = self.read()[2]["ETag"]
        one = self.read("/v1/feed?business=example")[2]["ETag"]
        self.assertNotEqual(one, etag)
        self.assertEqual(self.read("/v1/feed?business=example", {"if-none-match": one})[0], 304)
        self.assertEqual(self.read("/v1/feed?business=example", {"if-none-match": etag})[0], 200)
        # A newer feed: a new tag, and the old one gets the document.
        self.now += 600
        self.assertEqual(self.leave(sign(tick_claims(iat=self.now - 5, exp=self.now + 295, run_id="999002")))[0], 200)
        status, _payload, headers = self.read(headers={"if-none-match": etag})
        self.assertEqual(status, 200)
        self.assertNotEqual(headers["ETag"], etag)

    def test_nothing_else_is_served_there(self):
        token = sign(tick_claims())
        ticket = self.ticket()
        body = json.dumps(FEED).encode()
        for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
            self.assertEqual(self.reader().handle(method, "/v1/feed", {"authorization": f"Bearer {token}"}, "", body), (405, {"error": "method not allowed"}), method)
        self.assertEqual(self.feeds(), [], "a feed sent to the readers' listener is never looked at")
        for target in ("/", "/healthz", "/v1", "/v1/ticket", "/v1/redeem", "/v1/feed/", "/v1/feeds", "/v1/feed/example", "/v1/accounts", "/accounts/example/claude_1",
                       "/metrics", "/v2/feed", "/healthz?x=1"):
            for method in ("GET", "POST"):
                for bearer in (token, ticket):
                    self.assertEqual(self.reader().handle(method, target, {"authorization": f"Bearer {bearer}"}, "", body), (404, {"error": "not found"}), target)
        # Neither was used up by being shown there.
        self.assertEqual(self.leave(token)[0], 200)
        self.assertEqual(self.redeem(ticket)[0], 200)

    def test_no_secret_is_in_what_a_reader_gets(self):
        self.leave(sign(tick_claims()))
        ticket = self.ticket()
        self.redeem(ticket)
        for target in ("/v1/feed", "/v1/feed?business=example"):
            status, payload, headers = self.read(target)
            for secret in (ACCOUNT_ONE, ACCOUNT_TWO, ticket, AUDIENCE, REPO_ID, OWNER_ID):
                self.assertNotIn(secret.encode(), payload + json.dumps(headers).encode())
        # The reader holds the feeds and the business names, and nothing else of the broker.
        self.assertEqual(sorted(vars(self.reader())), ["businesses", "clock", "feeds", "log"])

    def test_the_health_listener_serves_no_feed(self):
        health = broker.Health(alive=lambda: True)
        self.leave(sign(tick_claims()))
        for method in ("GET", "POST"):
            self.assertEqual(health.handle(method, "/v1/feed", {}, ""), (404, {"error": "not found"}))


class FeedHttp(Case):
    """The two listeners, through real sockets."""

    def setUp(self):
        super().setUp()
        self.port = self.serve(self.broker, request_seconds=2.0, idle_seconds=1.0, max_connections=8, max_per_source=8)
        self.reader_port = self.serve(self.reader(), **broker.READER_LIMITS)

    def serve(self, app, **limits) -> int:
        server = broker.Server(("127.0.0.1", 0), app, **limits)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port, method, path, headers=None, body=b"", length=None):
        lines = [f"{method} {path} HTTP/1.1", "Host: broker"] + [f"{k}: {v}" for k, v in (headers or {}).items()]
        if body or length is not None:
            lines.append(f"Content-Length: {len(body) if length is None else length}")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        head, _, payload = b"".join(chunks).partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n")[1:])
        return int(head.split()[1]), payload, fields

    def test_a_feed_goes_in_on_one_port_and_out_on_the_other(self):
        body = json.dumps(FEED).encode()
        status, payload, fields = self.call(self.port, "POST", "/v1/feed", {"Authorization": f"Bearer {sign(tick_claims())}"}, body)
        self.assertEqual((status, json.loads(payload)), (200, {"status": "stored"}))
        self.assertEqual(fields["Cache-Control"], "no-store")
        status, payload, fields = self.call(self.reader_port, "GET", "/v1/feed")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["feeds"], [{"business": "example", "received_at": "2027-01-15T08:00:00Z", "feed": FEED}])
        self.assertEqual((fields["Content-Type"], fields["Content-Length"], fields["Cache-Control"], fields["Connection"], fields["X-Content-Type-Options"]),
                         ("application/json", str(len(payload)), "no-cache", "close", "nosniff"))
        etag = fields["ETag"]
        status, payload, fields = self.call(self.reader_port, "GET", "/v1/feed", {"If-None-Match": etag})
        self.assertEqual((status, payload, fields["ETag"]), (304, b"", etag))
        self.assertNotIn("Content-Length", fields)
        self.assertNotIn("Content-Type", fields)
        self.assertEqual(self.call(self.reader_port, "GET", "/v1/feed?business=example")[0], 200)
        self.assertEqual(self.call(self.reader_port, "GET", "/v1/feed?business=nobody")[0], 404)

    def test_get_on_the_main_port_is_refused(self):
        self.call(self.port, "POST", "/v1/feed", {"Authorization": f"Bearer {sign(tick_claims())}"}, json.dumps(FEED).encode())
        for path, expected in (("/v1/feed", 405), ("/v1/feed?business=example", 404), ("/v1/feed/", 404)):
            status, payload, fields = self.call(self.port, "GET", path, {"Authorization": f"Bearer {sign(tick_claims(run_id='2'))}"})
            self.assertEqual(status, expected, path)
            self.assertNotIn(b"feeds", payload)
            self.assertNotIn(b"Example", payload)
            self.assertNotIn("ETag", fields)

    def test_post_on_the_reader_port_is_refused(self):
        token = sign(tick_claims())
        status, payload, _fields = self.call(self.reader_port, "POST", "/v1/feed", {"Authorization": f"Bearer {token}"}, json.dumps(FEED).encode())
        self.assertEqual((status, json.loads(payload)), (405, {"error": "method not allowed"}))
        self.assertEqual(json.loads(self.call(self.reader_port, "GET", "/v1/feed")[1])["feeds"], [])
        for method, path in (("POST", "/v1/ticket"), ("POST", "/v1/redeem"), ("GET", "/healthz"), ("GET", "/")):
            self.assertEqual(self.call(self.reader_port, method, path, {"Authorization": f"Bearer {token}"})[0], 404, f"{method} {path}")
        # The readers' listener takes no document at all.
        self.assertEqual(self.call(self.reader_port, "POST", "/v1/feed", body=b"x" * (broker.MAX_BODY_BYTES + 1))[0], 413)

    def test_an_oversized_or_chunked_feed_is_refused(self):
        token = sign(tick_claims())
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.call(self.port, "POST", "/v1/feed", headers, length=broker.MAX_FEED_BYTES + 1)[0], 413)
        self.assertEqual(self.call(self.port, "POST", "/v1/feed", headers, length=999999999)[0], 413)
        self.assertEqual(self.call(self.port, "POST", "/v1/feed", {**headers, "Transfer-Encoding": "chunked"})[0], 400)
        # The other routes keep their small limit.
        for route, most in (("/v1/ticket", broker.MAX_TICKET_REQUEST_BYTES), *((r, broker.MAX_BODY_BYTES) for r in ("/v1/redeem", "/v1/feed/", "/v1/feed?x=1"))):
            self.assertEqual(self.call(self.port, "POST", route, body=b"x" * (most + 1))[0], 413, route)
        self.assertEqual(self.call(self.port, "PUT", "/v1/feed", body=b"x" * (broker.MAX_BODY_BYTES + 1))[0], 413)
        # A feed far larger than that limit, and under its own, is taken whole.
        large = json.dumps({"schema": 1, "pad": "x" * 200000}).encode()
        status, payload, _fields = self.call(self.port, "POST", "/v1/feed", headers, large)
        self.assertEqual((status, json.loads(payload)), (200, {"status": "stored"}))
        status, payload, _fields = self.call(self.reader_port, "GET", "/v1/feed")
        self.assertEqual(json.loads(payload)["feeds"][0]["feed"], json.loads(large))
        # Without an identity token it is read and refused, like any request.
        self.assertEqual(self.call(self.port, "POST", "/v1/feed", body=large)[0], 403)

    def test_a_feed_of_600_kb_goes_through_whole(self):
        """ticket 1243: a tick's feed of 248,720 bytes was near the old
        256 KiB, and the lead's queues widen. One of 600 KB, in entries as a
        feed has them, is taken through the socket and served whole on the
        readers' port; /healthz says what is taken."""
        entry = {"repo": "app", "title": "A title of ordinary length <with> `marks` & @someone", "why": "w" * 300, "plain": "p" * 300}
        document = {"schema": 1, "working": [{**entry, "issue": n} for n in range(900)]}
        body = json.dumps(document, separators=(",", ":")).encode()
        self.assertGreater(len(body), 600000)
        self.assertLess(len(body), broker.MAX_FEED_BYTES)
        status, payload, _fields = self.call(self.port, "POST", "/v1/feed", {"Authorization": f"Bearer {sign(tick_claims())}"}, body)
        self.assertEqual((status, json.loads(payload)), (200, {"status": "stored"}))
        status, payload, _fields = self.call(self.reader_port, "GET", "/v1/feed")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["feeds"][0]["feed"], document)
        self.assertEqual(json.loads(self.call(self.port, "GET", "/healthz")[1])["feed_max_bytes"], broker.MAX_FEED_BYTES)

    def test_the_readers_have_limits_of_their_own(self):
        self.assertLessEqual(broker.READER_LIMITS["max_connections"], broker.MAX_CONNECTIONS)
        self.assertLess(broker.READER_LIMITS["max_per_source"], broker.READER_LIMITS["max_connections"])


LEAD_TOKEN = "lead-token-" + "x" * 40
OTHER_LEAD_TOKEN = "lead-token-" + "y" * 40


def lead_request(**changes) -> dict:
    """A start request as the lead sends it (docs/lead.md)."""
    base = {
        "request_id": "a" * 32, "business": "example", "kind": "fix", "repo": "app", "title": "Fix the parser on empty input",
        "body": "Goal: the parser accepts empty input.\nVerify: python -m pytest tests/test_parser.py", "paths": ["src/parser.py", "tests/**"], "size": 40,
        "source": {"intake_id": "b" * 32, "provenance": "owner_verified", "quote": "fix the parser <now> & tell @me"}, "agreement": "agreed",
        "decided_at": "2027-01-15T07:59:00Z",
    }
    source = changes.pop("source", None)
    base.update(changes)
    if source is not None:
        base["source"] = {**base["source"], **source}
    return base


ANSWER_SIG = "ed25519:" + "A" * 86 + "=="


def lead_answer(provenance="request_answer_owner", sig=ANSWER_SIG, **changes) -> dict:
    """A start request that follows an answer in the session store
    (docs/lead.md, "Answers to requests"): the store's signed resolution
    and its signature beside the usual fields."""
    resolution = {"v": 1, "tenant": "example", "request_id": "req_" + "0123456789abcdefghjkmnpqrs", "short_id": "Q-41", "version": 2, "choice": "house",
                  "option_kind": "choose", "answered_by": "sub-1234", "role": "owner" if provenance == "request_answer_owner" else "member", "via": "phone",
                  "device": "pixel-9", "answered_at": "2027-01-15T07:58:00Z", "event": {"session_id": "ses_" + "0123456789abcdefghjkmnpqrs", "seq": 57}}
    resolution.update(changes)
    return {**lead_request(source={"provenance": provenance, "quote": "Q-41: House track"}), "resolution": resolution, "sig": sig}


def lead_result(**changes) -> dict:
    base = {"request_id": "a" * 32, "outcome": "start", "rule": "start_alone.fix", "repo": "app", "issue": 12}
    base.update(changes)
    return base


class LeadCase(Case):
    def setUp(self):
        super().setUp()
        self.lead_token("example", LEAD_TOKEN)
        self.port = broker.LeadPort(queue=self.broker.lead, feeds=self.broker.feeds, businesses=tuple(b.name for b in self.settings.businesses),
                                    accounts_dir=self.dir.name, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def lead_token(self, business, value):
        os.makedirs(os.path.join(self.dir.name, business), exist_ok=True)
        with open(os.path.join(self.dir.name, business, broker.LEAD_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(value + "\n")

    def lead(self, method, target, body=b"", token=LEAD_TOKEN, headers=None):
        """The lead calls its port."""
        sent = {"authorization": f"Bearer {token}"} if token else {}
        sent.update(headers or {})
        return self.port.handle(method, target, sent, "192.0.2.20", body)

    def send(self, request=None, token=LEAD_TOKEN):
        body = request if isinstance(request, bytes) else json.dumps(request or lead_request()).encode()
        return self.lead("POST", "/v1/lead/requests", body, token)

    def pending(self, token=None):
        """The tick asks for what waits, on the main port."""
        return self.broker.handle("GET", "/v1/lead/pending", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11")

    def report(self, results, token=None):
        body = json.dumps({"results": results}).encode() if not isinstance(results, bytes) else results
        return self.broker.handle("POST", "/v1/lead/results", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def waiting(self):
        status, payload = self.pending()
        self.assertEqual(status, 200)
        document = json.loads(payload)
        self.assertEqual(sorted(document), ["accounts", "basis", "holds", "lead", "queue", "requests", "schema"])
        # No hold on any account: nothing for the planner to bench (holds.py).
        self.assertEqual(document["holds"], [])
        return document["requests"]

    def outcomes(self, since=None):
        status, payload = self.lead("GET", "/v1/lead/results" + (f"?since={since}" if since is not None else ""))
        self.assertEqual(status, 200)
        return json.loads(payload)

    def last_lead(self) -> dict:
        return [line for line in self.lines if line.get("event") == "lead"][-1]

    def refused_lead(self, answer, reason, expected=(403, {"error": "forbidden"})):
        self.assertEqual(answer, expected, reason)
        self.assertEqual((self.last_lead()["decision"], self.last_lead()["reason"]), ("refused", reason))


class LeadPortRequests(LeadCase):
    """POST /v1/lead/requests on the lead's port."""

    def test_a_request_waits_for_the_tick_and_the_tick_gets_it(self):
        self.assertEqual(self.send(), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [lead_request()])
        line = self.last_lead()
        self.assertEqual({k: line[k] for k in ("event", "route", "decision", "business", "request_id", "kind", "repo", "remote")},
                         {"event": "lead", "route": "/v1/lead/requests", "decision": "queued", "business": "example", "request_id": "a" * 32, "kind": "fix",
                          "repo": "app", "remote": "192.0.2.20"})

    def test_the_bearer_token_is_required_and_must_be_the_businesss(self):
        self.refused_lead(self.send(token=""), "no_bearer_token")
        self.refused_lead(self.send(token=OTHER_LEAD_TOKEN), "unknown_token")
        self.refused_lead(self.send(token=LEAD_TOKEN[:-1] + "z"), "unknown_token")
        self.refused_lead(self.lead("POST", "/v1/lead/requests", json.dumps(lead_request()).encode(), headers={"authorization": f"Basic {LEAD_TOKEN}"}, token=""),
                          "no_bearer_token")
        self.refused_lead(self.send(token="short"), "no_bearer_token")
        # An identity token, or a ticket, is not a lead token.
        self.refused_lead(self.send(token=sign(tick_claims())), "no_bearer_token")
        self.assertEqual(self.waiting(), [])

    def test_a_business_without_a_token_file_has_no_lead(self):
        os.remove(os.path.join(self.dir.name, "example", broker.LEAD_TOKEN_FILE))
        self.refused_lead(self.send(), "unknown_token")
        for value in ("", "too-short", "has spaces in it and is long enough to pass", "x" * 300):
            self.lead_token("example", value)
            self.refused_lead(self.send(token=LEAD_TOKEN), "unknown_token")

    def test_the_token_names_the_business_and_the_body_must_agree(self):
        self.lead_token("empty", OTHER_LEAD_TOKEN)
        self.refused_lead(self.send(token=OTHER_LEAD_TOKEN), "not_a_request", (400, {"error": "bad request"}))
        self.assertEqual(self.send(lead_request(business="empty"), token=OTHER_LEAD_TOKEN), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [], "the example business's tick gets none of the other's")

    def test_a_request_on_one_reading_is_taken_as_it_is(self):
        """`one-reading` (docs/lead.md, "One reading is not two"): taken and
        handed to the tick unchanged; the tick never reads it as agreement."""
        request = lead_request(agreement="one-reading")
        self.assertEqual(self.send(request), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [request])

    def test_a_rotated_token_works_on_the_next_request(self):
        self.lead_token("example", OTHER_LEAD_TOKEN)
        self.refused_lead(self.send(), "unknown_token")
        self.assertEqual(self.send(token=OTHER_LEAD_TOKEN)[0], 200)

    def test_the_same_request_twice_is_taken_once(self):
        self.assertEqual(self.send(), (200, {"status": "queued"}))
        self.assertEqual(self.send(lead_request(title="Something else entirely")), (200, {"status": "known"}))
        self.assertEqual(self.waiting(), [lead_request()])
        # And once decided, never again.
        self.assertEqual(self.report([lead_result()])[0], 200)
        self.assertEqual(self.send(), (200, {"status": "known"}))
        self.assertEqual(self.waiting(), [])

    def test_what_is_not_a_request_is_refused(self):
        bad = {
            "not JSON": b"{not json",
            "not an object": b"[]",
            "a key twice": b'{"request_id": "a", "request_id": "b"}',
            "NaN": json.dumps(lead_request()).replace('"size": 40', '"size": NaN').encode(),
            "half a surrogate pair": json.dumps(lead_request()).replace("Goal", "\\ud800Goal").encode(),
            "not UTF-8": json.dumps(lead_request()).encode().replace(b"Goal", b"\xff\xfeGoal"),
            "too deep": json.dumps(lead_request(paths=[[[["x"]]]])).encode(),
            "a field missing": json.dumps({k: v for k, v in lead_request().items() if k != "size"}).encode(),
            "a field too many": json.dumps({**lead_request(), "start": True}).encode(),
            "source with a field too many": json.dumps(lead_request(source={"verified": True})).encode(),
            "short id": json.dumps(lead_request(request_id="a" * 31)).encode(),
            "kind with a space": json.dumps(lead_request(kind="fix it")).encode(),
            "repo with a slash": json.dumps(lead_request(repo="other/app")).encode(),
            "repo dot-dot": json.dumps(lead_request(repo="..")).encode(),
            "path outside": json.dumps(lead_request(paths=["../x"])).encode(),
            "path absolute": json.dumps(lead_request(paths=["/etc/passwd"])).encode(),
            "path with a backtick": json.dumps(lead_request(paths=["a`b"])).encode(),
            "path twice": json.dumps(lead_request(paths=["a", "a"])).encode(),
            "too many paths": json.dumps(lead_request(paths=[f"p{n}" for n in range(21)])).encode(),
            "size a flag": json.dumps(lead_request(size=True)).encode(),
            "size zero": json.dumps(lead_request(size=0)).encode(),
            "title on two lines": json.dumps(lead_request(title="Fix the\nparser")).encode(),
            "title too short": json.dumps(lead_request(title="Fix")).encode(),
            "body empty": json.dumps(lead_request(body="")).encode(),
            "body too long": json.dumps(lead_request(body="x" * 8001)).encode(),
            "control character": json.dumps(lead_request(body="a\u0000b")).encode(),
            "quote too long": json.dumps(lead_request(source={"quote": "x" * 501})).encode(),
            "agreement unknown": json.dumps(lead_request(agreement="mostly")).encode(),
            "agreement near agreed": json.dumps(lead_request(agreement="Agreed")).encode(),
            "time not UTC": json.dumps(lead_request(decided_at="2027-01-15T07:59:00+01:00")).encode(),
        }
        for why, body in bad.items():
            self.refused_lead(self.send(body), "not_a_request", (400, {"error": "bad request"}))
            self.assertNotIn(b"Goal", json.dumps(self.last_lead()).encode(), f"{why}: no body in the log")
        self.assertEqual(self.waiting(), [])

    def test_an_answers_follow_up_carries_its_resolution(self):
        """The owner's or a member's answer, relayed or not, with the
        store's resolution and signature: taken, and handed to the tick
        unchanged."""
        for n, request in enumerate((lead_answer(), lead_answer("request_answer_member"), lead_answer(relayed_by="bridge", via="watch", device=None),
                                     lead_answer(option_kind="alternative"))):
            request = {**request, "request_id": f"{n + 1:032x}"}
            self.assertEqual(self.send(request), (200, {"status": "queued"}))
            self.assertIn(request, self.waiting())

    def test_what_is_not_an_answers_follow_up_is_refused(self):
        plain = lead_request()
        bad = {
            "a resolution on the owner's own words": {**plain, "resolution": lead_answer()["resolution"], "sig": ANSWER_SIG},
            "an answer's provenance without one": lead_request(source={"provenance": "request_answer_owner"}),
            "a resolution without its signature": {k: v for k, v in lead_answer().items() if k != "sig"},
            "an owner's word for a member's answer": {**lead_answer(), "resolution": lead_answer("request_answer_member")["resolution"]},
            "a member's word for an owner's answer": {**lead_answer("request_answer_member"), "resolution": lead_answer()["resolution"]},
            "a decline": lead_answer(option_kind="decline"),
            "the owner does it": lead_answer(option_kind="owner_does_it"),
            "another business's answer": lead_answer(tenant="empty"),
            "a signature of another shape": lead_answer(sig="ed25519:xyz"),
            "a field too many": lead_answer(approved=True),
            "version a flag": lead_answer(version=True),
            "v two": lead_answer(v=2),
            "via unknown": lead_answer(via="email"),
            "device with a space": lead_answer(device="my phone"),
            "event without its place": lead_answer(event={"session_id": "ses_" + "0123456789abcdefghjkmnpqrs"}),
            "event nested too deep": lead_answer(event={"session_id": "ses_" + "0123456789abcdefghjkmnpqrs", "seq": [[1]]}),
            "request id of another shape": lead_answer(request_id="req_short"),
            "time not UTC": lead_answer(answered_at="2027-01-15T07:58:00+01:00"),
        }
        for why, request in bad.items():
            self.refused_lead(self.send(json.dumps(request).encode()), "not_a_request", (400, {"error": "bad request"}))
        self.assertEqual(self.waiting(), [])

    def test_an_oversized_request_is_refused(self):
        self.refused_lead(self.port.request("example", b"x" * (broker.MAX_LEAD_REQUEST_BYTES + 1), "192.0.2.20", self.now), "too_large",
                          (413, {"error": "body too large"}))

    def test_the_queue_is_bounded(self):
        for n in range(broker.MAX_LEAD_PENDING):
            self.assertEqual(self.send(lead_request(request_id=f"{n:032x}"))[0], 200)
        self.assertEqual(self.send(lead_request(request_id="f" * 32)), (429, {"error": "too many requests", "reason": "queue_full"}))
        self.assertEqual((self.last_lead()["decision"], self.last_lead()["reason"]), ("full", "too_many_pending"))
        with unittest.mock.patch.object(broker, "MAX_LEAD_SEEN", broker.MAX_LEAD_PENDING):
            self.assertEqual(self.send(lead_request(request_id="e" * 32))[1]["reason"], "ids_full", "the ids it remembers, not the queue")
            self.assertEqual(self.last_lead()["reason"], "too_many_remembered")
        self.assertEqual(len(self.waiting()), broker.MAX_LEAD_PENDING, "the tick gets all of them")

    def withdraw(self, ids, token=LEAD_TOKEN, body=None):
        return self.lead("POST", "/v1/lead/withdraw", body if body is not None else json.dumps({"schema": 1, "request_ids": ids}).encode(), token)

    def test_a_lead_takes_its_own_waiting_requests_back(self):
        """One ask filed again at every restart filled the sandbox's queue on
        2026-12-17: the lead takes the repeats back and the queue has room."""
        with patch.object(broker, "MAX_LEAD_PENDING", 150):
            for n in range(150):
                self.send(lead_request(request_id=f"{n:032x}"))
            self.assertEqual(self.send(lead_request(request_id="f" * 32))[0], 429)
        self.assertEqual(self.withdraw([f"{n:032x}" for n in range(1, 150)] + ["e" * 32]), (200, {"withdrawn": 149}))
        self.assertEqual((self.last_lead()["decision"], self.last_lead()["asked"], self.last_lead()["count"]), ("withdrawn", 150, 149))
        self.assertEqual([r["request_id"] for r in self.waiting()], [f"{0:032x}"])
        self.assertEqual(self.outcomes()["results"], [], "no outcome: the lead asked for none")
        self.assertEqual(self.send(lead_request(request_id="f" * 32))[0], 200)
        self.assertEqual(self.send(lead_request(request_id=f"{1:032x}")), (200, {"status": "known"}), "one taken back does not come back")

    def test_a_lead_takes_back_nothing_of_another_businesss(self):
        self.broker.lead.add("other", "b" * 32, "{}", self.now)
        self.assertEqual(self.withdraw(["b" * 32]), (200, {"withdrawn": 0}))
        self.assertIn("b" * 32, self.broker.lead._pending["other"])
        self.refused_lead(self.withdraw(["b" * 32], token="wrong-" + "w" * 40), "unknown_token")

    def test_what_is_not_a_withdrawal_is_refused(self):
        self.send()
        for body in (b"", b"[]", b"{}", json.dumps({"schema": 1, "request_ids": []}).encode(), json.dumps({"schema": 1, "request_ids": ["a"]}).encode(),
                     json.dumps({"schema": 2, "request_ids": ["a" * 32]}).encode(), json.dumps({"schema": 1, "request_ids": "a" * 32}).encode(),
                     json.dumps({"schema": 1, "request_ids": ["a" * 32], "business": "other"}).encode(),
                     json.dumps({"schema": 1, "request_ids": ["a" * 32] * (broker.MAX_LEAD_WITHDRAWN + 1)}).encode()):
            self.refused_lead(self.withdraw([], body=body), "not_a_withdrawal", (400, {"error": "bad request"}))
        self.assertEqual(self.lead("GET", "/v1/lead/withdraw")[0], 405)
        self.assertEqual(len(self.waiting()), 1)
        self.assertEqual(self.port.body_limit("POST", "/v1/lead/withdraw"), broker.MAX_LEAD_REQUEST_BYTES)

    def test_a_request_nobody_decides_expires_and_the_lead_is_told(self):
        self.send()
        self.now += broker.LEAD_PENDING_SECONDS + 1
        self.assertEqual(json.loads(self.broker.lead.pending("example", self.now))["requests"], [])
        (result,) = self.outcomes()["results"]
        self.assertEqual((result["request_id"], result["outcome"], result["rule"]), ("a" * 32, "expired", "not-decided-in-time"))
        # The tick is told too (`expired`), for a day, so a request never vanishes unseen (the shift doctor's `unfiled_tickets`).
        (gone,) = json.loads(self.broker.lead.pending("example", self.now))["expired"]
        self.assertEqual((gone["request_id"], gone["kind"], gone["title"]), ("a" * 32, "fix", "Fix the parser on empty input"))
        self.assertRegex(gone["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.now += broker.LEAD_EXPIRED_SECONDS + 1
        self.assertNotIn("expired", json.loads(self.broker.lead.pending("example", self.now)), "a day on, no longer said")

    def test_what_is_kept_carries_no_markup_characters(self):
        self.send()
        status, payload = self.pending()
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        self.assertEqual(json.loads(payload)["requests"][0]["source"]["quote"], "fix the parser <now> & tell @me")

    def test_nothing_secret_or_written_is_logged(self):
        self.send()
        self.send(token=OTHER_LEAD_TOKEN)
        logged = json.dumps(self.lines)
        for needle in (LEAD_TOKEN, OTHER_LEAD_TOKEN, "Goal", "fix the parser", "Fix the parser"):
            self.assertNotIn(needle, logged)

    def test_a_restart_forgets_them(self):
        """Without a state directory (BROKER_STATE_DIR) only."""
        self.send()
        self.broker.lead = broker.LeadQueue()
        self.assertEqual(self.waiting(), [])

    def restart(self, write=True):
        """The broker replaced by a new process (a new image) with the same
        state directory: written by the old one, read back by the new one."""
        path = os.path.join(self.dir.name, "state")
        if write:
            old = broker.state_file(self.broker, path)
            self.assertTrue(old.acquire())
            self.assertTrue(old.write_once())
            os.close(old._lock_handle)
        self.broker.lead = broker.LeadQueue()
        new = broker.state_file(self.broker, path)
        self.assertTrue(new.acquire())
        self.addCleanup(lambda: os.close(new._lock_handle))
        counts = new.load()
        self.port = broker.LeadPort(queue=self.broker.lead, feeds=self.broker.feeds, businesses=tuple(b.name for b in self.settings.businesses),
                                    accounts_dir=self.dir.name, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        return counts

    def test_with_a_state_file_a_restart_mid_queue_keeps_what_waits(self):
        words = lead_request(request_id="d" * 32, kind="words", repo="", title="Done when for ACME-27: one clear vocabulary",
                             body="the glossary page lists every rule and budget name once.", paths=[], size=1,
                             source={"provenance": "lead_words", "quote": "Done when for ACME-27"}, target="words",
                             key="plane/" + "1" * 8 + "-1111-4111-8111-" + "1" * 12, decision="done_when")
        self.assertEqual(self.send(), (200, {"status": "queued"}))
        self.assertEqual(self.send(words), (200, {"status": "queued"}))
        self.report([lead_result()])
        cursor = self.outcomes()["next"]
        self.now += 30
        counts = self.restart()
        self.assertEqual(counts.get("lead"), 1, "the one request still waiting")
        self.assertEqual(self.waiting(), [words], "the tick after the restart is served the words request queued before it")
        self.assertEqual(self.send(words), (200, {"status": "known"}), "sent again, it is taken once")
        self.assertEqual(self.send(), (200, {"status": "known"}), "a decided one is not taken again")
        self.report([lead_result(request_id="d" * 32, outcome="never", rule="words.added", repo="", issue=0)])
        self.assertEqual(self.waiting(), [])
        after = self.outcomes(since=cursor)
        self.assertEqual([(r["request_id"], r["rule"]) for r in after["results"]], [("d" * 32, "words.added")],
                         "the lead's place in the outcomes holds across the restart")
        self.assertEqual(after["next"], cursor + 1)

    def test_a_state_file_that_was_tampered_with_restores_no_request(self):
        self.send()
        self.send(lead_request(request_id="c" * 32))
        path = os.path.join(self.dir.name, "state")
        made = broker.state_file(self.broker, path)
        self.assertTrue(made.acquire())
        made.write_once()
        os.close(made._lock_handle)
        with open(os.path.join(path, "state.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        held = data["stores"]["lead"]["pending"]["example"]
        held["c" * 32][1] = held["c" * 32][1].replace("app", "../etc")
        held["a" * 32][1] = held["a" * 32][1].replace("a" * 32, "e" * 32)
        with open(os.path.join(path, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        self.assertEqual(self.restart(write=False).get("lead"), 0, "a request that no longer passes its check, or names another id, is dropped")
        self.assertEqual(self.waiting(), [])


class LeadPortReads(LeadCase):
    """GET /v1/lead/results and GET /v1/lead/feed on the lead's port."""

    def test_the_lead_reads_the_outcomes_after_a_number(self):
        self.send()
        self.send(lead_request(request_id="c" * 32))
        self.assertEqual(self.outcomes(), {"schema": 1, "results": [], "next": 0})
        self.report([lead_result(), lead_result(request_id="c" * 32, outcome="propose", rule="size", issue=13)])
        document = self.outcomes()
        self.assertEqual([(r["seq"], r["request_id"], r["outcome"], r["issue"]) for r in document["results"]], [(1, "a" * 32, "start", 12), (2, "c" * 32, "propose", 13)])
        self.assertEqual(document["next"], 2)
        self.assertEqual(self.outcomes(since=1)["results"][0]["request_id"], "c" * 32)
        self.assertEqual(self.outcomes(since=2)["results"], [])
        for query in ("?since=", "?since=-1", "?since=x", "?after=1", "?since=1&since=2"):
            self.assertEqual(self.lead("GET", "/v1/lead/results" + query), (400, {"error": "bad request"}), query)

    def test_a_waiting_question_hears_an_outcome_at_once(self):
        # GS-332: the broker holds the lead's question until the
        # tick reports an outcome, instead of the lead asking every 5 seconds.
        self.send()
        answers = []
        began = time.monotonic()
        asking = threading.Thread(target=lambda: answers.append(self.lead("GET", "/v1/lead/results?since=0&wait=240")))
        asking.start()
        time.sleep(0.2)
        self.assertTrue(asking.is_alive(), "with nothing to tell, the question is held")
        self.report([lead_result()])
        asking.join(5)
        self.assertFalse(asking.is_alive())
        self.assertLess(time.monotonic() - began, 1.5, "the outcome reaches the lead within a second of the tick's report")
        status, payload = answers[0]
        self.assertEqual(status, 200)
        self.assertEqual([(r["seq"], r["outcome"]) for r in json.loads(payload)["results"]], [(1, "start")])
        held = [line for line in self.lines if line.get("event") == "lead" and line.get("route") == "/v1/lead/results"][-1]
        self.assertEqual((held["decision"], held["wait"]), ("served", 240))

    def test_a_waiting_question_with_an_outcome_kept_answers_at_once(self):
        self.send()
        self.report([lead_result()])
        began = time.monotonic()
        self.assertEqual([r["seq"] for r in self.outcomes_waiting(0, 240)["results"]], [1])
        self.assertLess(time.monotonic() - began, 0.5)

    def test_a_waiting_question_ends_at_its_wait_with_nothing(self):
        began = time.monotonic()
        self.assertEqual(self.outcomes_waiting(0, 1), {"schema": 1, "results": [], "next": 0})
        self.assertGreaterEqual(time.monotonic() - began, 0.9)

    def test_a_stopping_broker_answers_the_held_question_now(self):
        answers = []
        asking = threading.Thread(target=lambda: answers.append(self.lead("GET", "/v1/lead/results?since=0&wait=240")))
        asking.start()
        time.sleep(0.2)
        began = time.monotonic()
        self.broker.lead.close()
        asking.join(5)
        self.assertLess(time.monotonic() - began, 1.0, "the drain at shutdown is not held up by a lead's question")
        self.assertEqual(json.loads(answers[0][1]), {"schema": 1, "results": [], "next": 0})
        began = time.monotonic()
        self.outcomes_waiting(0, 240)
        self.assertLess(time.monotonic() - began, 0.5, "after the close, no question waits")

    def test_a_request_that_waits_too_long_expires_while_the_question_is_held(self):
        queue = broker.LeadQueue()
        queue.add("example", "a" * 32, "{}", 1000.0)
        clock = iter([1000.0 + broker.LEAD_PENDING_SECONDS + 1] * 5)
        ticks = iter([0.0, 0.0, 0.0, 1.0, 1.0, 1.0])
        old = broker.LEAD_RESULTS_RECHECK_SECONDS
        broker.LEAD_RESULTS_RECHECK_SECONDS = 0.01
        self.addCleanup(setattr, broker, "LEAD_RESULTS_RECHECK_SECONDS", old)
        answer = json.loads(queue.results("example", 0, 1000.0, wait=240, clock=lambda: next(clock), monotonic=lambda: next(ticks)))
        self.assertEqual([(r["request_id"], r["outcome"]) for r in answer["results"]], [("a" * 32, "expired")])

    def test_the_wait_is_bounded_and_needs_since(self):
        for query in ("?wait=5", "?since=0&wait=", "?since=0&wait=241", "?since=0&wait=05", "?since=0&wait=5&wait=6", "?wait=5&since=0"):
            self.assertEqual(self.lead("GET", "/v1/lead/results" + query), (400, {"error": "bad request"}), query)
        self.assertEqual(self.outcomes_waiting(0, 0), {"schema": 1, "results": [], "next": 0}, "wait=0 answers at once")

    def outcomes_waiting(self, since, wait):
        status, payload = self.lead("GET", f"/v1/lead/results?since={since}&wait={wait}")
        self.assertEqual(status, 200)
        return json.loads(payload)

    def test_the_lead_reads_its_own_businesss_feed_only(self):
        self.leave(sign(tick_claims()))
        status, payload = self.lead("GET", "/v1/lead/feed")
        self.assertEqual(status, 200)
        self.assertEqual([entry["business"] for entry in json.loads(payload)["feeds"]], ["example"])
        self.lead_token("empty", OTHER_LEAD_TOKEN)
        status, payload = self.lead("GET", "/v1/lead/feed", token=OTHER_LEAD_TOKEN)
        self.assertEqual(json.loads(payload)["feeds"], [], "another business's lead sees nothing of this one")
        self.assertEqual(self.lead("GET", "/v1/lead/feed?business=empty"), (400, {"error": "bad request"}))

    def test_reads_need_the_token_too(self):
        for target in ("/v1/lead/results", "/v1/lead/feed"):
            self.refused_lead(self.lead("GET", target, token=""), "no_bearer_token")
            self.refused_lead(self.lead("GET", target, token=OTHER_LEAD_TOKEN), "unknown_token")

    def test_nothing_else_is_served_there(self):
        for method, target in (("GET", "/v1/lead/requests"), ("POST", "/v1/lead/results"), ("POST", "/v1/lead/feed")):
            self.assertEqual(self.lead(method, target), (405, {"error": "method not allowed"}), target)
        for method, target in (("GET", "/v1/lead/pending"), ("GET", "/v1/feed"), ("POST", "/v1/ticket"), ("POST", "/v1/redeem"), ("POST", "/v1/feed"),
                               ("GET", "/healthz"), ("GET", "/")):
            self.assertEqual(self.lead(method, target), (404, {"error": "not found"}), target)


class LeadTickRoutes(LeadCase):
    """GET /v1/lead/pending and POST /v1/lead/results on the main port: the
    tick's job, by its identity token, exactly as for a feed."""

    def test_the_tick_learns_when_the_lead_last_read_its_feed(self):
        """docs/how-it-works.md, "The size check": a business whose lead has
        not been heard from for 15 minutes does not wait for its answer."""
        def lead():
            status, payload = self.pending(sign(tick_claims(iat=self.now)))
            self.assertEqual(status, 200, payload)
            return json.loads(payload)["lead"]

        self.assertEqual(lead(), {"heard_at": None, "since": broker.STARTED_AT}, "not heard since this process started")
        self.now += 60
        self.assertEqual(self.lead("GET", "/v1/lead/feed")[0], 200)
        self.now += 60
        self.assertEqual(lead(), {"heard_at": broker._utc(NOW + 60), "since": broker.STARTED_AT})
        # A refused read is no sign of a lead; another business's read is not this one's.
        self.now += 60
        self.assertEqual(self.lead("GET", "/v1/lead/feed", token="lead-" + "0" * 43)[0], 403)
        self.assertEqual(self.lead("GET", "/v1/lead/feed?x=1")[0], 400)
        self.broker.lead.hear("other", self.now)
        self.assertEqual(lead()["heard_at"], broker._utc(NOW + 60))

    def test_the_tick_learns_the_claude_pool_by_its_tokens(self):
        """docs/accounts.md, "How many accounts there are": the numbers of the Claude accounts this
        broker holds a token for, by the files' names alone, so a subscription added to the pool is
        counted without a repository variable."""
        directory = os.path.join(self.broker.accounts_dir, "example")
        for name in ("claude_3", "claude_3_issued", "claude_3_label", "gateway_key"):
            with open(os.path.join(directory, name), "w", encoding="ascii") as handle:
                handle.write("x")
        status, payload = self.pending(sign(tick_claims(iat=self.now)))
        self.assertEqual(status, 200, payload)
        held = json.loads(payload)["accounts"]
        self.assertIn(3, held)
        self.assertEqual(held, sorted(held))
        self.assertNotIn("x", payload.decode() if isinstance(payload, bytes) else payload, "names only")

    def test_the_tick_reports_and_the_requests_stop_waiting(self):
        self.send()
        self.assertEqual(self.report([lead_result()]), (200, {"status": "recorded", "results": 1}))
        self.assertEqual(self.waiting(), [])
        line = [l for l in self.lines if l.get("event") == "lead_results"][-1]
        self.assertEqual((line["decision"], line["business"], line["workflow"], line["environment"], line["results"]), ("recorded", "example", TICK, "agents", 1))

    def test_a_request_nobody_reported_waits_for_the_next_tick(self):
        self.send()
        self.assertEqual(len(self.waiting()), 1)
        self.assertEqual(len(self.waiting()), 1, "asking is not deciding")

    def test_only_the_ticks_identity(self):
        self.send()
        others = {
            "a ticket job": sign(claims()),
            "a work run": sign(tick_claims(workflow_ref=WORK, job_workflow_ref=WORK)),
            "another branch": sign(tick_claims(ref="refs/heads/feature")),
            "the tick on another branch": sign(tick_claims(workflow_ref=TICK.replace("main", "feature"), job_workflow_ref=TICK.replace("main", "feature"))),
            "a push": sign(tick_claims(event_name="push")),
            "a hosted runner": sign(tick_claims(runner_environment="github-hosted")),
            "an account's environment": sign(tick_claims(environment="agent-account-1")),
            "no environment": sign(tick_claims(environment=None)),
            "another repository": sign(tick_claims(repository_id="9999999")),
            "another audience": sign(tick_claims(aud="https://elsewhere.example")),
            "too old": sign(tick_claims(iat=NOW - 1000)),
            "a stranger's key": sign(tick_claims(), key="stranger"),
            "a lead token": LEAD_TOKEN,
            "nothing": "",
        }
        for why, token in others.items():
            headers = {"authorization": f"Bearer {token}"} if token else {}
            self.assertEqual(self.broker.handle("GET", "/v1/lead/pending", headers, "192.0.2.11"), (403, {"error": "forbidden"}), why)
            self.assertEqual(self.broker.handle("POST", "/v1/lead/results", headers, "192.0.2.11", json.dumps({"results": [lead_result()]}).encode()),
                             (403, {"error": "forbidden"}), why)
        self.assertEqual(len(self.waiting()), 1, "nobody else's report took it out")

    def test_a_lane_gets_nothing_from_the_lead(self):
        # A lane's job holds a ticket job's identity at most (work, review,
        # schedule; an account's environment), or none.
        for token in (sign(claims()), sign(claims(workflow_ref=REVIEW, job_workflow_ref=REVIEW, environment="agent-account-2"))):
            self.assertEqual(self.pending(token), (403, {"error": "forbidden"}))
        self.assertEqual(self.broker.handle("POST", "/v1/lead/requests", {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.30",
                                            json.dumps(lead_request()).encode()), (404, {"error": "not found"}), "the lead's route is not on the lanes' port")

    def test_an_identity_token_is_used_once(self):
        token = sign(tick_claims())
        self.assertEqual(self.pending(token)[0], 200)
        self.assertEqual(self.pending(token), (403, {"error": "forbidden"}))
        self.assertEqual(self.report([lead_result()], token), (403, {"error": "forbidden"}))
        self.assertEqual([l["reason"] for l in self.lines if l.get("event") in ("lead_pending", "lead_results")][-2:], ["replayed_token", "replayed_token"])

    def test_the_lead_and_the_feed_share_one_memory_apart_from_the_tickets(self):
        before = len(self.broker.memory._tokens)
        for _ in range(3):
            self.pending()
        self.assertEqual(len(self.broker.memory._tokens), before, "never the memory that guards tickets")
        self.assertEqual(len(self.broker.feeds.tokens), 3)
        # A token that left a feed is not used again on the lead's routes, nor the other way round.
        fed = sign(tick_claims(run_id="777001"))
        self.assertEqual(self.broker.handle("POST", "/v1/feed", {"authorization": f"Bearer {fed}"}, "192.0.2.11", json.dumps(FEED).encode())[0], 200)
        self.assertEqual(self.pending(fed), (403, {"error": "forbidden"}))
        self.assertEqual(self.report([lead_result()], fed), (403, {"error": "forbidden"}))
        asked = sign(tick_claims(run_id="777002"))
        self.assertEqual(self.pending(asked)[0], 200)
        self.now += broker.FEED_MIN_INTERVAL_SECONDS + 1
        self.assertEqual(self.broker.handle("POST", "/v1/feed", {"authorization": f"Bearer {asked}"}, "192.0.2.11", json.dumps(FEED).encode()),
                         (403, {"error": "forbidden"}))

    def test_the_answer_to_the_tick_stays_under_what_it_reads(self):
        queue = broker.LeadQueue()
        big = json.dumps({"x": "y" * (broker.MAX_LEAD_REQUEST_BYTES - 100)})
        for n in range(30):
            self.assertEqual(queue.add("example", f"{n:032x}", big.replace("y", "z", 1) if n else big, self.now + n), "queued")
        with patch.object(broker, "MAX_LEAD_SERVED_BYTES", 100 * 1024):
            payload = queue.pending("example", self.now + 100)
        served = json.loads(payload)["requests"]
        self.assertLessEqual(len(payload), 100 * 1024)
        self.assertEqual(len(served), 1)
        self.assertEqual(served[0], json.loads(big), "the oldest first")
        self.assertLess(broker.MAX_LEAD_SERVED_BYTES, 1024 * 1024)

    def test_what_is_not_a_report_is_refused(self):
        bad = {
            "not JSON": b"{x",
            "no list": json.dumps({"results": {}}).encode(),
            "a key too many": json.dumps({"results": [], "more": 1}).encode(),
            "an unknown outcome": json.dumps({"results": [lead_result(outcome="started")]}).encode(),
            "the broker's own outcome": json.dumps({"results": [lead_result(outcome="expired")]}).encode(),
            "a field too many": json.dumps({"results": [{**lead_result(), "note": "x"}]}).encode(),
            "issue a flag": json.dumps({"results": [lead_result(issue=True)]}).encode(),
            "bad rule": json.dumps({"results": [lead_result(rule="Start It")]}).encode(),
            "bad repo": json.dumps({"results": [lead_result(repo="a/b")]}).encode(),
            "too many": json.dumps({"results": [lead_result(request_id=f"{n:032x}") for n in range(41)]}).encode(),
        }
        for why, body in bad.items():
            self.assertEqual(self.report(body), (400, {"error": "bad request"}), why)
        self.assertEqual(self.report(b"x" * (broker.MAX_LEAD_RESULTS_BYTES + 1)), (413, {"error": "body too large"}))

    def test_other_methods_are_refused(self):
        self.assertEqual(self.broker.handle("POST", "/v1/lead/pending", {}, "192.0.2.11"), (405, {"error": "method not allowed"}))
        self.assertEqual(self.broker.handle("GET", "/v1/lead/results", {}, "192.0.2.11"), (405, {"error": "method not allowed"}))

    def test_no_keys_means_unavailable(self):
        self.source.fail = True
        self.broker.jwks = broker.Jwks(self.source, 60, 0, 5, clock=lambda: self.mono)
        self.assertEqual(self.pending(), (503, {"error": "unavailable"}))


class LeadHttp(LeadCase):
    """The lead's port and the main port, through real sockets."""

    def setUp(self):
        super().setUp()
        self.main_port = FeedHttp.serve(self, self.broker, request_seconds=2.0, idle_seconds=1.0, max_connections=8, max_per_source=8)
        self.lead_port = FeedHttp.serve(self, self.port, **broker.LEAD_LIMITS)

    def call(self, port, method, path, headers=None, body=b"", length=None):
        return FeedHttp.call(self, port, method, path, headers, body, length)

    def test_a_request_goes_in_on_the_leads_port_and_out_on_the_main_one(self):
        status, payload, _fields = self.call(self.lead_port, "POST", "/v1/lead/requests", {"Authorization": f"Bearer {LEAD_TOKEN}"}, json.dumps(lead_request()).encode())
        self.assertEqual((status, json.loads(payload)), (200, {"status": "queued"}))
        status, payload, _fields = self.call(self.main_port, "GET", "/v1/lead/pending", {"Authorization": f"Bearer {sign(tick_claims())}"})
        self.assertEqual((status, json.loads(payload)["requests"]), (200, [lead_request()]))

    def test_size_limits_hold_on_the_wire(self):
        headers = {"Authorization": f"Bearer {LEAD_TOKEN}"}
        self.assertEqual(self.call(self.lead_port, "POST", "/v1/lead/requests", headers, length=broker.MAX_LEAD_REQUEST_BYTES + 1)[0], 413)
        self.assertEqual(self.call(self.lead_port, "POST", "/v1/lead/requests", {**headers, "Transfer-Encoding": "chunked"})[0], 400)
        self.assertEqual(self.call(self.lead_port, "GET", "/v1/lead/results", headers, body=b"x" * (broker.MAX_BODY_BYTES + 1))[0], 413)
        self.assertEqual(self.call(self.main_port, "POST", "/v1/lead/results", headers, length=broker.MAX_LEAD_RESULTS_BYTES + 1)[0], 413)
        self.assertEqual(self.call(self.main_port, "POST", "/v1/lead/requests", headers, body=b"x" * (broker.MAX_BODY_BYTES + 1))[0], 413,
                         "the main port takes no request of the lead's, of any size")

    def test_the_leads_port_has_limits_of_its_own(self):
        self.assertLessEqual(broker.LEAD_LIMITS["max_connections"], broker.MAX_CONNECTIONS)
        self.assertLess(broker.LEAD_LIMITS["max_per_source"], broker.LEAD_LIMITS["max_connections"])


# ---------------------------------------------------------------- Plane

PLANE_TOKEN = "plane_api_" + "k" * 32
PLANE_URL = "http://plane-api.plane:8000"
PROJECT = "11111111-1111-4111-8111-111111111111"
READY = "22222222-2222-4222-8222-222222222222"
OTHER_LABEL = "33333333-3333-4333-8333-333333333333"
TODO, DOING, DONE = ("44444444-4444-4444-8444-444444444441", "44444444-4444-4444-8444-444444444442", "44444444-4444-4444-8444-444444444443")
MEMBER, GUEST = "55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552"
ITEM_A, ITEM_B, ITEM_C, ITEM_D = ("66666666-6666-4666-8666-66666666666" + c for c in "abcd")


def stamp(seconds: float) -> str:
    return broker._utc(seconds).replace("Z", ".123456+00:00")


class FakePlane(plane_routes.Plane151):
    """Stands in for Plane's REST API (v1), as makeplane/plane 1.5.1 answers
    it: paginated lists under `results`, members as a plain list, a comment
    with a known external id refused with 409."""

    def __init__(self, now):
        self.calls = []
        self.comments = {}
        self.links = {}
        self.fail = {}
        base = {"created_by": MEMBER, "created_at": stamp(now - 3600), "updated_at": stamp(now - 3600)}
        self.items = [
            {"id": ITEM_A, "name": "Fix the parser", "sequence_id": 7, "labels": [READY], "state": TODO, **base},
            {"id": ITEM_B, "name": "Not ready", "sequence_id": 8, "labels": [OTHER_LABEL], "state": TODO, **base},
            {"id": ITEM_C, "name": "Done already", "sequence_id": 9, "labels": [READY], "state": DONE, **base},
            {"id": ITEM_D, "name": "Made ready by a guest", "sequence_id": 10, "labels": [READY, OTHER_LABEL], "state": DOING, **base},
        ]
        self.descriptions = {ITEM_A: "<p>It crashes on <b>empty</b> input.</p>", ITEM_D: "<p>x</p>"}
        self.activities = {ITEM_A: [], ITEM_D: [{"field": "labels", "verb": "updated", "new_identifier": READY, "actor": GUEST, "created_at": stamp(now - 60)}]}
        self.states = {}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        assert url.startswith(PLANE_URL + "/api/v1/workspaces/acme/"), url
        assert timeout <= broker.PLANE_CALL_SECONDS
        path = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):]
        route = path.split("?", 1)[0]
        for prefix, status in self.fail.items():
            if route.startswith(prefix):
                return status, b'{"error": "nope"}'

        def page(results):
            return 200, json.dumps({"results": results, "next_page_results": False, "next_cursor": "500:1:0"}).encode()

        if route == "projects/":
            return page([{"id": PROJECT, "identifier": "ACME", "name": "Acme"}])
        if route == "members/":
            return 200, json.dumps([{"id": MEMBER, "display_name": "nick", "role": 20}, {"id": GUEST, "display_name": "visitor", "role": 5}]).encode()
        if route == f"projects/{PROJECT}/labels/":
            return page([{"id": READY, "name": "ghost-ready"}, {"id": OTHER_LABEL, "name": "repo:app"}])
        if route == f"projects/{PROJECT}/states/":
            return page([{"id": TODO, "name": "Todo", "group": "unstarted", "sequence": 1}, {"id": DOING, "name": "In Progress", "group": "started", "sequence": 2},
                         {"id": DONE, "name": "Done", "group": "completed", "sequence": 3}])
        if route == f"projects/{PROJECT}/work-items/":
            query = urllib.parse.parse_qs(path.split("?", 1)[1]) if "?" in path else {}
            if "external_id" in query and "external_source" in query:
                # makeplane/plane 1.5.1: with both, the one item, or 404.
                found = [i for i in self.items if (i.get("external_id"), i.get("external_source")) == (query["external_id"][0], query["external_source"][0])]
                return (200, json.dumps(found[0]).encode()) if found else (404, b'{"error": "Issue does not exist"}')
            # Without both, Plane ignores `external_id`: the list, whatever it says
            # (an item marked `_old` is past the pages a scan reads).
            return page([{"description_html": self.descriptions.get(i["id"], ""), **{k: v for k, v in i.items() if k != "_old"}}
                         for i in self.items if not i.get("_old")])
        if route.startswith("work-items/ACME-") and method == "GET":
            # Plane's route for an identifier and number: any item of the project, however old.
            number = route[len("work-items/ACME-"):].strip("/")
            found = [i for i in self.items if str(i["sequence_id"]) == number]
            if found:
                return 200, json.dumps({"project": PROJECT, **{k: v for k, v in found[0].items() if k != "_old"}}).encode()
            return 404, b'{"error": "Issue does not exist"}'
        if route == f"projects/{PROJECT}/intake-issues/" and method == "GET":
            return page([])
        for item in self.items:
            base = f"projects/{PROJECT}/work-items/{item['id']}/"
            if route == base and method == "GET":
                return 200, json.dumps({"id": item["id"], "description_html": self.descriptions.get(item["id"], ""), "labels": item.get("labels", []),
                                        **{k: item[k] for k in ("external_source", "external_id") if k in item}}).encode()
            if route == base and method == "PATCH":
                sent = json.loads(body)
                if "state" in sent:
                    self.states[item["id"]] = sent["state"]
                if "labels" in sent:
                    item["labels"] = sent["labels"]
                if "external_id" in sent:
                    item.update(external_id=sent["external_id"], external_source=sent.get("external_source"))
                return 200, b"{}"
            if route == base + "activities/":
                return page(self.activities.get(item["id"], []))
            if route == base + "comments/":
                sent = json.loads(body)
                if sent["external_id"] in self.comments:
                    return 409, b'{"error": "exists"}'
                self.comments[sent["external_id"]] = sent
                sent["_id"] = f"{len(self.calls):08x}-0000-4000-8000-000000000000"
                return 201, json.dumps({"id": sent["_id"]}).encode()
            if route.startswith(base + "comments/") and method == "DELETE":
                wanted = route[len(base + "comments/"):].strip("/")
                for external, sent in list(self.comments.items()):
                    if sent.get("_id") == wanted:
                        del self.comments[external]
                        return 204, b""
                return 404, b'{"error": "not found"}'
            if route == base + "links/":
                sent = json.loads(body)
                held = self.links.setdefault(item["id"], [])
                if sent["url"] in [link["url"] for link in held]:
                    return 400, b'{"error": "URL already exists for this Issue"}'
                held.append(sent)
                return 201, b"{}"
        return 404, b'{"error": "not found"}'


def plane_update(**changes) -> dict:
    base = {"project": PROJECT, "item": ITEM_A, "key": "picked/app/12", "text": "A ghost picked this up.\nIt is <app#12> & more.\n\nSecond paragraph.",
            "links": [{"title": "GitHub: app#12", "url": "https://github.com/example-org/app/issues/12"}], "state": "group:started"}
    base.update(changes)
    return base


class PlaneCase(Case):
    def setUp(self):
        super().setUp()
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = FakePlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def items(self, body=None, token=None):
        if body is None:
            body = json.dumps({"projects": ["ACME"], "label": "ghost-ready"}).encode()
        return self.broker.handle("POST", "/v1/plane/items", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def update(self, updates, token=None):
        body = updates if isinstance(updates, bytes) else json.dumps({"updates": updates}).encode()
        return self.broker.handle("POST", "/v1/plane/updates", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def document(self, **kwargs) -> dict:
        status, payload = self.items(**kwargs)
        self.assertEqual(status, 200, self.lines[-1])
        return json.loads(payload)

    def last_plane(self, event) -> dict:
        return [line for line in self.lines if line.get("event") == event][-1]


class PlaneItems(PlaneCase):
    def test_the_tick_gets_the_ready_items_with_who_made_them_ready(self):
        document = self.document()
        self.assertEqual((document["schema"], document["workspace"], document["web"]), (1, "acme", "https://plane.example"))
        [project] = document["projects"]
        self.assertEqual((project["identifier"], project["id"], project["label"], project["more"]), ("ACME", PROJECT, True, 0))
        # Not ready, and done: left out. Oldest first.
        self.assertEqual([item["id"] for item in project["items"]], [ITEM_A, ITEM_D])
        first, second = project["items"]
        self.assertEqual(first["name"], "Fix the parser")
        self.assertEqual(first["sequence_id"], 7)
        self.assertEqual(first["description_html"], "<p>It crashes on <b>empty</b> input.</p>")
        self.assertEqual((first["labels"], first["state"], first["truncated"]), (["ghost-ready"], {"name": "Todo", "group": "unstarted"}, False))
        # No activity added the label, long enough ago: it was on when the item was made.
        self.assertEqual((first["ready_by"]["id"], first["ready_by"]["name"], first["ready_by"]["role"]), (MEMBER, "nick", 20))
        # The newest activity that added the label says who.
        self.assertEqual((second["ready_by"]["id"], second["ready_by"]["role"]), (GUEST, 5))
        self.assertEqual(sorted(second["labels"]), ["ghost-ready", "repo:app"])
        line = self.last_plane("plane_items")
        self.assertEqual((line["decision"], line["business"], line["items"], line["workflow"]), ("served", "example", 2, TICK))

    def test_a_ready_item_carries_its_creation_key_with_no_other_list_asked_for(self):
        """What the tick finds the ticket before it by (scripts/agentlib/beforework.py): only fields the list asks Plane for come back."""
        self.fake.items[0].update(external_id="unstick/app/12", external_source="ghosts")

        def asked(method, url, *rest, **more):
            answer = self.fake(method, url, *rest, **more)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "/work-items/?" in url and "fields" in query and answer[0] == 200:
                keep = set(query["fields"][0].split(","))
                found = json.loads(answer[1])
                found["results"] = [{k: v for k, v in row.items() if k in keep} for row in found["results"]]
                return (200, json.dumps(found).encode(), *answer[2:])
            return answer
        self.broker.plane._send = asked
        first, second = self.document()["projects"][0]["items"]
        self.assertEqual((first["key"], second["key"]), ("unstick/app/12", None))

    def test_who_wrote_the_description(self):
        # The creator, and every member an activity shows editing the
        # description, each once with their workspace role (docs/plane.md).
        self.assertEqual(self.document()["projects"][0]["items"][0]["written_by"], [{"id": MEMBER, "name": "nick", "role": 20}])
        self.fake.activities[ITEM_A] = [{"field": "description", "verb": "updated", "actor": GUEST, "created_at": stamp(self.now - 300)},
                                        {"field": "description_html", "verb": "updated", "actor": MEMBER, "created_at": stamp(self.now - 200)},
                                        {"field": "name", "verb": "updated", "actor": "99999999-9999-4999-8999-999999999999", "created_at": stamp(self.now - 100)}]
        self.broker.plane._cache.clear()
        self.broker.plane._ready_items.clear()  # the ready items read before, too (an edit moves `updated_at` in Plane)
        self.assertEqual(self.document()["projects"][0]["items"][0]["written_by"],
                         [{"id": MEMBER, "name": "nick", "role": 20}, {"id": GUEST, "name": self.document()["projects"][0]["items"][0]["written_by"][1]["name"], "role": 5}])
        # Cannot be told: an edit with no actor, or no creator.
        self.fake.activities[ITEM_A] = [{"field": "description", "verb": "updated", "actor": None}]
        self.broker.plane._ready_items.clear()  # Plane moves `updated_at` with such an edit
        self.assertIsNone(self.document()["projects"][0]["items"][0]["written_by"])
        self.fake.activities[ITEM_A] = []
        self.broker.plane._ready_items.clear()  # Plane moves `updated_at` with such an edit
        self.fake.items[0]["created_by"] = None
        self.broker.plane._ready_items.clear()  # Plane moves `updated_at` with such an edit
        self.assertIsNone(self.document()["projects"][0]["items"][0]["written_by"])

    def test_a_writer_that_is_no_person_is_said_to_be_one(self):
        """The tick takes an item for VECTOR's own only when a bot's account alone wrote it (planner.py `systems_words`)."""
        plain = self.broker.plane._send

        def asked(method, url, *rest, **more):
            answer = plain(method, url, *rest, **more)
            if "/members/" in url and answer[0] == 200:
                return (200, json.dumps([dict(m, email="bot_ghosts_acme@bots.invalid") if m["id"] == GUEST else m for m in json.loads(answer[1])]).encode(), *answer[2:])
            return answer
        self.broker.plane._send = asked
        self.fake.items[0]["created_by"] = GUEST
        self.assertEqual([(w["id"], w.get("bot")) for w in self.document()["projects"][0]["items"][0]["written_by"]], [(GUEST, True)])
        self.fake.items[0]["created_by"] = MEMBER
        self.broker.plane._ready_items.clear()
        self.assertEqual([(w["id"], "bot" in w) for w in self.document()["projects"][0]["items"][0]["written_by"]], [(MEMBER, False)])

    def test_the_answer_escapes_what_could_end_a_block(self):
        status, payload = self.items()
        for character in b"`<>&@":
            self.assertNotIn(bytes([character]), payload)
        self.assertEqual(json.loads(payload)["projects"][0]["items"][0]["description_html"], "<p>It crashes on <b>empty</b> input.</p>")

    def test_who_cannot_be_told_yet_is_null(self):
        # Edited a moment ago and no activity yet: Plane may not have written it.
        self.fake.items[0]["updated_at"] = stamp(self.now - 10)
        self.assertIsNone(self.document()["projects"][0]["items"][0]["ready_by"])

    def test_a_long_description_is_cut_and_marked(self):
        self.fake.descriptions[ITEM_A] = "<p>" + "x" * (broker.MAX_PLANE_HTML_CHARS + 10) + "</p>"
        item = self.document()["projects"][0]["items"][0]
        self.assertTrue(item["truncated"])
        self.assertEqual(len(item["description_html"]), broker.MAX_PLANE_HTML_CHARS)

    def test_an_unknown_project_and_a_missing_label(self):
        document = self.document(body=json.dumps({"projects": ["NOPE", "ACME"], "label": "no-such-label"}).encode())
        self.assertEqual(document["projects"], [{"identifier": "NOPE", "id": None, "label": False, "items": [], "more": 0},
                                                {"identifier": "ACME", "id": PROJECT, "label": False, "items": [], "more": 0, "catalog": None}])

    def test_the_token_goes_to_plane_in_a_header_and_nowhere_else(self):
        status, payload = self.items()
        self.assertEqual(status, 200)
        self.assertTrue(self.fake.calls)
        for _method, url, headers, _body in self.fake.calls:
            self.assertEqual(headers["X-Api-Key"], PLANE_TOKEN)
            self.assertNotIn(PLANE_TOKEN, url)
        self.assertNotIn(PLANE_TOKEN.encode(), payload)
        self.assertNotIn(PLANE_TOKEN, json.dumps(self.lines))

    def test_a_rotated_token_is_used_on_the_next_request(self):
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write("plane_api_" + "r" * 32)
        self.items()
        self.assertEqual(self.fake.calls[-1][2]["X-Api-Key"], "plane_api_" + "r" * 32)

    def test_only_the_ticks_identity(self):
        for name, token in {"a ticket job": sign(claims()), "a work run": sign(tick_claims(workflow_ref=WORK, job_workflow_ref=WORK)),
                            "another branch": sign(tick_claims(ref="refs/heads/feature")), "an account's environment": sign(tick_claims(environment="agent-account-1")),
                            "a stranger's key": sign(tick_claims(), key="stranger"), "the lead's token": LEAD_TOKEN, "the plane token": PLANE_TOKEN}.items():
            self.assertEqual(self.items(token=token), (403, {"error": "forbidden"}), name)
        self.assertEqual(self.fake.calls, [], "nothing reached Plane")

    def test_a_token_is_used_once_across_the_ticks_routes(self):
        token = sign(tick_claims())
        self.assertEqual(self.items(token=token)[0], 200)
        self.assertEqual(self.items(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.leave(token), (403, {"error": "forbidden"}))

    def test_a_business_without_plane_or_without_its_token(self):
        self.broker.plane.sites = {}
        self.assertEqual(self.items(), (404, {"error": "not found"}))
        self.assertEqual(self.last_plane("plane_items")["reason"], "no_plane_for_business")
        self.setUp()
        os.remove(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE))
        self.assertEqual(self.items(), (404, {"error": "not found"}))
        self.assertEqual(self.last_plane("plane_items")["reason"], "no_plane_token")
        self.assertEqual(self.fake.calls, [])

    def test_plane_failing_is_502_and_says_nothing_of_plane_s_answer(self):
        self.fake.fail["members/"] = 500
        self.assertEqual(self.items(), (502, {"error": "plane did not answer as expected"}))
        line = self.last_plane("plane_items")
        self.assertEqual((line["decision"], line["plane_status"]), ("failed", 500))

    def test_a_bad_request_is_refused_before_plane_is_asked(self):
        for body in (b"", b"{}", b"[]", json.dumps({"projects": [], "label": "ghost-ready"}).encode(),
                     json.dumps({"projects": ["acme"], "label": "ghost-ready"}).encode(),
                     json.dumps({"projects": ["ACME", "ACME"], "label": "ghost-ready"}).encode(),
                     json.dumps({"projects": ["ACME"], "label": "<b>"}).encode(),
                     json.dumps({"projects": ["ACME"], "label": "x", "more": 1}).encode(),
                     b'{"projects": ["ACME"], "label": "a", "label": "b"}'):
            self.assertEqual(self.items(body=body), (400, {"error": "bad request"}), body)
        self.assertEqual(self.fake.calls, [])

    def test_the_cap_on_items(self):
        base = dict(self.fake.items[0])
        self.fake.items = [dict(base, id=f"77777777-7777-4777-8777-{n:012d}", sequence_id=100 + n) for n in range(broker.MAX_PLANE_ITEMS + 3)]
        project = self.document()["projects"][0]
        self.assertEqual((len(project["items"]), project["more"]), (broker.MAX_PLANE_ITEMS, 3))

    def test_every_ready_item_each_tick_an_unchanged_one_from_memory(self):
        """2 Dec 2026: 143 ready, 25 listed, 118 "wait for a later tick". Every
        ready item is listed now; one unchanged since it was read costs no call."""
        self.assertGreaterEqual(broker.MAX_PLANE_ITEMS, 150)
        base = dict(self.fake.items[0])
        self.fake.items = [dict(base, id=f"77777777-7777-4777-8777-{n:012d}", sequence_id=100 + n) for n in range(40)]
        first = self.document()["projects"][0]
        self.assertEqual((len(first["items"]), first["more"]), (40, 0))
        before = len(self.fake.calls)
        again = self.document()["projects"][0]
        self.assertEqual([i["sequence_id"] for i in again["items"]], [i["sequence_id"] for i in first["items"]])
        reads = [c for c in self.fake.calls[before:] if "fields=id,description_html" in str(c)]
        self.assertEqual(reads, [], "nothing changed: no item read again")

    def test_items_not_started_yet_take_the_places_before_items_in_progress(self):
        """The tick moves an item it filed to In Progress. The oldest items
        in progress must not take every place: newer ready items in Todo come
        first, each group oldest first (2 Dec 2026: 134 ready, the 25 oldest
        all filed, none taken for seven hours)."""
        base = dict(self.fake.items[0])
        started = [dict(base, id=f"77777777-7777-4777-8777-{n:012d}", sequence_id=100 + n, state=DOING) for n in range(broker.MAX_PLANE_ITEMS)]
        fresh = [dict(base, id=f"88888888-8888-4888-8888-{n:012d}", sequence_id=500 + n) for n in range(3)]
        self.fake.items = started + fresh
        project = self.document()["projects"][0]
        sequences = [item["sequence_id"] for item in project["items"]]
        self.assertEqual(sequences[:3], [500, 501, 502])
        self.assertEqual(sequences[3:], list(range(100, 100 + broker.MAX_PLANE_ITEMS - 3)))
        self.assertEqual(project["more"], 3)


class PlaneUpdates(PlaneCase):
    def test_the_leads_decision_replaces_the_items_lane_label_and_keeps_the_rest(self):
        """docs/lead.md, "The lead's lane": with a new comment only; the
        lane label made when missing, the other labels kept."""
        made = []
        plain = self.fake.__call__

        def labelling(method, url, headers, body, timeout):
            route = url.split("/api/v1/workspaces/acme/", 1)[-1].split("?", 1)[0]
            if route == f"projects/{PROJECT}/labels/" and method == "POST":
                made.append({"id": f"cccccccc-cccc-4ccc-8ccc-{len(made) + 1:012d}", "name": json.loads(body)["name"]})
                return 201, json.dumps(made[-1]).encode()
            if route == f"projects/{PROJECT}/labels/" and method == "GET":
                held = [{"id": READY, "name": "ghost-ready"}, {"id": OTHER_LABEL, "name": "repo:app"},
                        {"id": "dddddddd-dddd-4ddd-8ddd-000000000001", "name": "for:lead"}, *made]
                return 200, json.dumps({"results": held, "next_page_results": False}).encode()
            return plain(method, url, headers, body, timeout)

        self.broker.plane._send = labelling
        item = next(i for i in self.fake.items if i["id"] == ITEM_B)
        item["labels"] = [OTHER_LABEL, "dddddddd-dddd-4ddd-8ddd-000000000001"]
        status, answer = self.update([plane_update(item=ITEM_B, key="triage/owner", text="For the owner: unsure.", links=[], state="", lane="needs-owner")])
        self.assertEqual((status, answer["results"][0]["lane"]), (200, "ok"), answer)
        self.assertEqual(item["labels"], [OTHER_LABEL, made[0]["id"]])
        self.assertEqual(made[0]["name"], "needs-owner")
        status, answer = self.update([plane_update(item=ITEM_B, key="triage/accept", text="Accepted.", links=[], state="", lane="none")])
        self.assertEqual((answer["results"][0]["lane"], item["labels"]), ("ok", [OTHER_LABEL]))
        for bad in ("for:anyone", "ghost-ready", 7):
            self.assertEqual(self.update([plane_update(key="triage/x", lane=bad)])[0], 400, bad)

    def test_a_comment_then_its_link_and_its_state(self):
        status, answer = self.update([plane_update()])
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"], [{"item": ITEM_A, "key": "picked/app/12", "result": "posted", "why": "ok", "links": "ok", "state": "ok"}])
        sent = self.fake.comments[f"{ITEM_A}/picked/app/12"]
        self.assertEqual(sent["external_source"], "ghosts")
        # Plain text, escaped: nothing the tick sent is markup.
        self.assertEqual(sent["comment_html"], "<p>A ghost picked this up.<br>It is &lt;app#12&gt; &amp; more.</p><p>Second paragraph.</p>"
                                               '<ul><li><a href="https://github.com/example-org/app/issues/12">GitHub: app#12</a></li></ul>')
        self.assertEqual(self.fake.links[ITEM_A], [{"url": "https://github.com/example-org/app/issues/12", "title": "GitHub: app#12"}])
        self.assertEqual(self.fake.states[ITEM_A], DOING, "the first state of the group")
        methods = [(method, url.split("/work-items/", 1)[-1]) for method, url, _h, _b in self.fake.calls if "/work-items/" in url]
        self.assertEqual(methods[0], ("POST", f"{ITEM_A}/comments/"), "the comment comes first")

    def test_an_item_filed_before_external_ids_is_found_by_its_footer_and_adopted(self):
        """The six updates the live broker could not land (2026-11-30):
        started issues whose tracker items were filed before external ids
        (the key only in the description's footer, in either form) or whose
        text a person rewrote keeping the key line. Each is found by its
        footer, given the external id, and updated; the next update is one
        lookup by the id."""
        cases = {
            "ghost/46372546542/schedule/1": "<p>Why it matters.</p><p>Key: ghost/46372546542/schedule/1</p>",
            "ghost/46379145360/schedule/2": "<h3>What this is</h3><p>Rewritten by hand.</p><p><sub>For the system: key ghost/46379145360/schedule/2</sub></p>",
            "ghost/46401119598/author/1": "<h3>What this is</h3><p>Stop the lab console's tests failing.</p><p>Key: ghost/46401119598/author/1</p>",
        }
        for n, (made, footer) in enumerate(cases.items()):
            with self.subTest(key=made):
                item = self.fake.items[n if n < 2 else 3]
                item.pop("external_id", None)
                item.pop("external_source", None)
                self.fake.descriptions[item["id"]] = footer
                status, answer = self.update([plane_update(project="ACME", item=f"key:{made}", key=f"started/app/{240 + n}")])
                self.assertEqual((status, answer["results"][0]["result"]), (200, "posted"), answer)
                self.assertEqual((item.get("external_id"), item.get("external_source")), (made, "ghosts"), "adopted")
                self.assertIn(f"{item['id']}/started/app/{240 + n}", self.fake.comments)
        self.fake.descriptions[ITEM_B] = "<p>Key: ghost/46379145360/schedule/10</p>"
        status, answer = self.update([plane_update(project="ACME", item="key:ghost/46379145360/schedule/1", key="started/app/250")])
        self.assertEqual(answer["results"][0]["why"], "no_item_for_key", "a key inside a longer one is not it")

    def test_an_update_that_cannot_land_is_reported_once_then_dropped(self):
        update = plane_update(project="ACME", item="key:ghost/999/schedule/1", key="started/app/232")
        self.assertEqual(self.update([update])[1]["results"][0], {"item": "key:ghost/999/schedule/1", "key": "started/app/232", "result": "failed",
                                                                  "why": "no_item_for_key"})
        calls = len(self.fake.calls)
        self.assertEqual(self.update([update])[1]["results"][0]["result"], "dropped")
        self.assertEqual(len(self.fake.calls), calls, "not asked of Plane again")
        listed = self.broker.plane.unlandable("example")
        self.assertEqual([(u["item"], u["key"], u["why"]) for u in listed], [("key:ghost/999/schedule/1", "started/app/232", "no_item_for_key")])
        self.now += broker.PLANE_UNLANDABLE_SECONDS + 1
        self.assertEqual(self.broker.plane.unlandable("example"), [], "it expires")

    def test_an_item_found_by_the_key_it_was_created_with(self):
        self.fake.items[0].update(external_id="ghost/123/schedule/1", external_source="ghosts")
        url = "https://github.com/example-org/app/issues/231"
        status, answer = self.update([plane_update(project="ACME", item="key:ghost/123/schedule/1", key="started/app/231",
                                                   text=f"Started by the system: {url}", links=[{"title": "app#231", "url": url}])])
        self.assertEqual((status, answer["results"][0]["result"], answer["results"][0]["state"]), (200, "posted", "ok"))
        self.assertIn(f"{ITEM_A}/started/app/231", self.fake.comments)
        self.assertEqual(self.fake.states[ITEM_A], DOING)
        # The same update next tick: known by the address it named, so the
        # item is not looked up again (no call to Plane at all).
        before = len(self.fake.calls)
        status, answer = self.update([plane_update(project="ACME", item="key:ghost/123/schedule/1", key="started/app/231",
                                                   text=f"Started by the system: {url}", links=[{"title": "app#231", "url": url}])])
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["why"]), ("present", "known"))
        self.assertEqual(self.fake.calls[before:], [])
        status, answer = self.update([plane_update(project="ACME", item="key:ghost/999/schedule/1", key="started/app/232")])
        self.assertEqual(answer["results"][0]["why"], "no_item_for_key")
        for bad in (plane_update(project=PROJECT, item="key:ghost/1/schedule/1"), plane_update(project="ACME", item="key:Not A Key")):
            self.assertEqual(self.update([bad])[0], 400, bad)

    def test_a_state_by_name(self):
        self.update([plane_update(state="done")])
        self.assertEqual(self.fake.states[ITEM_A], DONE)

    def test_an_unknown_state_changes_nothing(self):
        status, answer = self.update([plane_update(state="Nowhere")])
        self.assertEqual(answer["results"][0]["state"], "unknown_state")
        self.assertNotIn(ITEM_A, self.fake.states)

    def test_plane_has_it_already_and_nothing_else_is_done(self):
        self.fake.comments[f"{ITEM_A}/picked/app/12"] = {}
        status, answer = self.update([plane_update()])
        self.assertEqual(answer["results"], [{"item": ITEM_A, "key": "picked/app/12", "result": "present", "why": "plane_has_it"}])
        self.assertNotIn(ITEM_A, self.fake.states, "a state the founder changed by hand stays")
        self.assertNotIn(ITEM_A, self.fake.links)

    def test_a_state_that_failed_after_a_new_comment_lands_on_the_next_send(self):
        """2026-12-14: an update whose comment Plane took but whose state (or
        lane) change failed was 409 `present` on every later send, and its
        state and lane were never tried again: a close that half landed kept
        its card open, labelled for the owner, for good. Now the new comment
        is taken back when the rest fails, so the next send is a new one."""
        self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_A}/"] = 500
        # Only the PATCH fails: the comment's own route is longer.
        real = self.fake.__call__

        def send(method, url, headers, body, timeout):
            route = url.split("/workspaces/acme/", 1)[-1].split("?", 1)[0]
            if method == "PATCH" and route == f"projects/{PROJECT}/work-items/{ITEM_A}/" and self.fake.fail.get(route):
                self.fake.calls.append((method, url, dict(headers), body))
                return self.fake.fail[route], b'{"error": "nope"}'
            saved = dict(self.fake.fail)
            self.fake.fail.clear()
            try:
                return real(method, url, headers, body, timeout)
            finally:
                self.fake.fail.update(saved)
        self.broker.plane = broker.PlaneDesk(self.broker.plane.sites, self.plane_dir, send=send, clock=lambda: self.now, monotonic=lambda: self.mono)
        update = plane_update(state="group:completed", lane="none")
        first = self.update([update])[1]["results"][0]
        self.assertEqual((first["result"], first["state"]), ("failed", "failed_500"), first)
        self.assertNotIn(f"{ITEM_A}/picked/app/12", self.fake.comments, "the comment is taken back: the update did not land")
        self.assertNotIn(ITEM_A, self.fake.states)
        del self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_A}/"]
        again = self.update([update])[1]["results"][0]
        self.assertEqual((again["result"], again["state"]), ("posted", "ok"), again)
        self.assertEqual(self.fake.states[ITEM_A], DONE, "the close lands on the next send")
        self.assertIn(f"{ITEM_A}/picked/app/12", self.fake.comments)
        # Landed: the same update again is `present`, and changes nothing.
        self.assertEqual(self.update([update])[1]["results"][0]["result"], "present")

    def test_an_item_by_a_ref_older_than_the_scanned_pages_is_found(self):
        """2026-12-14: `ref:ticket 48`, `ref:ticket 331`, `ref:ticket 1364`...
        each `no_item_for_key`: the broker found a ref only among the newest
        thousand work items, so a card's close or a done item's update on an
        older one was reported once and dropped. Plane's own route for an
        identifier and number finds any."""
        self.fake.items[0]["_old"] = True
        status, answer = self.update([plane_update(project="ACME", item="ref:ACME-7", key="choice/cho_" + "c" * 26, state="group:completed", lane="none")])
        self.assertEqual((status, answer["results"][0]["result"], answer["results"][0]["state"]), (200, "posted", "ok"), answer)
        self.assertEqual(self.fake.states[ITEM_A], DONE)
        self.assertEqual(self.update([plane_update(project="ACME", item="ref:ACME-404", key="choice/cho_" + "d" * 26)])[1]["results"][0]["why"],
                         "no_item_for_key", "a number Plane does not have is still not found")

    def test_a_delivered_update_costs_no_call_the_next_time(self):
        self.update([plane_update()])
        before = len(self.fake.calls)
        status, answer = self.update([plane_update()])
        self.assertEqual(answer["results"][0]["result"], "present")
        self.assertEqual(len(self.fake.calls), before)
        # After a restart the memory is empty and Plane says it has it.
        self.broker.plane = broker.PlaneDesk(self.broker.plane.sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.assertEqual(self.update([plane_update()])[1]["results"][0]["why"], "plane_has_it")
        self.assertEqual(len(self.fake.comments), 1)

    def test_a_failed_comment_is_failed_and_not_remembered(self):
        self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_A}/comments/"] = 500
        self.assertEqual(self.update([plane_update()])[1]["results"][0], {"item": ITEM_A, "key": "picked/app/12", "result": "failed", "why": "comment_500"})
        del self.fake.fail[f"projects/{PROJECT}/work-items/{ITEM_A}/comments/"]
        self.assertEqual(self.update([plane_update()])[1]["results"][0]["result"], "posted")

    def test_a_link_plane_has_already_is_fine(self):
        self.update([plane_update()])
        status, answer = self.update([plane_update(key="pr/app/13")])
        self.assertEqual((answer["results"][0]["result"], answer["results"][0]["links"]), ("posted", "ok"))

    def test_bad_updates_are_refused_before_plane_is_asked(self):
        bad = {
            "no list": b'{"updates": {}}',
            "too many": json.dumps({"updates": [plane_update(key=f"pr/app/{n}") for n in range(broker.MAX_PLANE_UPDATES + 1)]}).encode(),
            "a key twice": json.dumps({"updates": [plane_update(), plane_update()]}).encode(),
            "an extra field": json.dumps({"updates": [dict(plane_update(), html="<b>")]}).encode(),
            "not a uuid": json.dumps({"updates": [plane_update(item="../../x")]}).encode(),
            "a key with a slash at the end": json.dumps({"updates": [plane_update(key="picked/")]}).encode(),
            "an upper-case kind": json.dumps({"updates": [plane_update(key="Picked/x")]}).encode(),
            "a kind alone": json.dumps({"updates": [plane_update(key="picked")]}).encode(),
            "no text": json.dumps({"updates": [plane_update(text="")]}).encode(),
            "too much text": json.dumps({"updates": [plane_update(text="x" * (broker.MAX_PLANE_TEXT_CHARS + 1))]}).encode(),
            "a control character": json.dumps({"updates": [plane_update(text="a\x1bb")]}).encode(),
            "a link that is not https": json.dumps({"updates": [plane_update(links=[{"title": "x", "url": "javascript:alert(1)"}])]}).encode(),
            "a link title over two lines": json.dumps({"updates": [plane_update(links=[{"title": "x\ny", "url": "https://github.com/a"}])]}).encode(),
            "four links": json.dumps({"updates": [plane_update(links=[{"title": "x", "url": "https://github.com/a"}] * 4)]}).encode(),
            "a state with markup": json.dumps({"updates": [plane_update(state="<b>")]}).encode(),
            "a group that is not one": json.dumps({"updates": [plane_update(state="group:later")]}).encode(),
        }
        for name, body in bad.items():
            self.assertEqual(self.update(body), (400, {"error": "bad request"}), name)
        self.assertEqual(self.fake.calls, [])

    def test_only_the_ticks_identity(self):
        self.assertEqual(self.update([plane_update()], token=sign(claims())), (403, {"error": "forbidden"}))
        self.assertEqual(self.update([plane_update()], token=LEAD_TOKEN), (403, {"error": "forbidden"}))
        self.assertEqual(self.fake.calls, [])

    def test_the_log_holds_counts_and_no_text(self):
        self.update([plane_update()])
        line = self.last_plane("plane_updates")
        self.assertEqual((line["decision"], line["posted"], line["present"], line["failed"]), ("done", 1, 0, 0))
        self.assertNotIn("ghost picked", json.dumps(self.lines))
        self.assertNotIn(PLANE_TOKEN, json.dumps(self.lines))


class PlaneConfig(unittest.TestCase):
    def test_strict(self):
        good = {"businesses": {"example": {"url": PLANE_URL, "workspace": "acme"}}}
        self.assertEqual(broker.parse_plane_config(json.dumps(good), {"example"}), {"example": broker.PlaneSite(PLANE_URL, "acme")})
        for name, bad in {
            "an unknown business": {"businesses": {"other": {"url": PLANE_URL, "workspace": "acme"}}},
            "an extra key": {"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "token": "x"}}},
            "a url with a path": {"businesses": {"example": {"url": PLANE_URL + "/api", "workspace": "acme"}}},
            "a url with credentials": {"businesses": {"example": {"url": "http://u:p@plane:8000", "workspace": "acme"}}},
            "a workspace with a slash": {"businesses": {"example": {"url": PLANE_URL, "workspace": "acme/../x"}}},
            "a web address that is not https": {"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "http://plane.example"}}},
            "a web address with a path": {"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example/x"}}},
            "something else at the top": {"businesses": {}, "token": "x"},
        }.items():
            with self.assertRaises(broker.ConfigError, msg=name):
                broker.parse_plane_config(json.dumps(bad), {"example"})

    def test_the_example_file_loads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plane.example.json")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(sorted(broker.parse_plane_config(handle.read(), {"example"})), ["example"])

    def test_build_reads_it_and_without_the_file_there_is_no_plane(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(CONFIG, handle)
            built = broker.build(path, directory, fetch=lambda: b"", plane_config=os.path.join(directory, "plane.json"), plane_dir=directory)
            self.assertEqual(built.plane.sites, {})
            with open(os.path.join(directory, "plane.json"), "w", encoding="utf-8") as handle:
                json.dump({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme"}}}, handle)
            built = broker.build(path, directory, fetch=lambda: b"", plane_config=os.path.join(directory, "plane.json"), plane_dir=directory)
            self.assertEqual(sorted(built.plane.sites), ["example"])


def session_event(**changes) -> dict:
    event = {"type": "attempt.started", "session": {"anchor": "github:1#7", "kind": "fleet_task"}, "occurred_at": "2027-01-15T08:00:00Z",
             "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "gh-ledger", "key": "11/22"}, "class": "index",
             "payload": {"repo": "app", "issue": 7, "title": TITLE}}
    event.update(changes)
    return event


class FakeStore:
    """Stands in for the session store's writers' port."""

    def __init__(self, status=200, answer=None, fail=None):
        self.status, self.fail, self.calls = status, fail, []
        self.answer = answer if answer is not None else json.dumps({"schema": 1, "receipts": [{"status": "appended", "seq": 2}]}).encode()

    def __call__(self, url, headers, body, timeout, method="POST"):
        self.calls.append({"url": url, "headers": dict(headers), "body": body, "timeout": timeout, "method": method})
        if self.fail:
            raise broker.SessionsError(self.fail)
        return self.status, self.answer


class SessionsRelay(Case):
    """POST /v1/sessions/events on the main port: the tick's job, by its
    identity token exactly as for a feed, relayed to the session store with
    the broker's writer token and the verified business. Nothing kept."""

    URL = "http://session-store.session-store:8091/v1/append"
    WRITER = "w" + "0123456789abcdef" * 4

    def setUp(self):
        super().setUp()
        self.token_file = os.path.join(self.dir.name, "writer_broker")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(self.WRITER + "\n")
        self.store_side = FakeStore()
        self.broker.sessions = broker.SessionsRelay(self.URL, self.token_file, self.store_side)

    def relay(self, token=None, body=None):
        if body is None:
            body = json.dumps({"schema": 1, "events": [session_event()]}).encode()
        headers = {"authorization": f"Bearer {token if token is not None else sign(tick_claims())}"} if token != "" else {}
        return self.broker.handle("POST", "/v1/sessions/events", headers, "192.0.2.40", body)

    def last_line(self) -> dict:
        return [line for line in self.lines if line.get("event") == "sessions_events"][-1]

    def test_whether_the_ticks_reach_the_store_is_noted(self):
        """docs/events.md, "A store that takes no tick": the relay notes a
        batch the store could not take, and the tick's marker once it did."""
        from unittest import mock
        seen = broker.TicksStored(clock=lambda: 5000.0)
        marker = json.dumps({"schema": 1, "events": [session_event(source={"adapter": "wakes", "key": "wakes/tick/123"})]}, separators=(",", ":")).encode()
        with mock.patch.object(broker, "TICKS_STORED", seen):
            for store_side in (FakeStore(status=503, answer=b"{}"), FakeStore(fail="timeout")):
                self.broker.sessions = broker.SessionsRelay(self.URL, self.token_file, store_side)
                self.assertEqual(self.relay()[0], 503)
            self.assertEqual(seen.read("example"), {"last": 5000.0, "run": None, "failing": 5000.0, "failed": 5000.0, "batches": 2})
            self.broker.sessions = broker.SessionsRelay(self.URL, self.token_file, self.store_side)
            self.assertEqual(self.relay()[0], 200)
            self.assertEqual(seen.read("example")["batches"], 2, "a batch that got through is not a whole tick")
            self.assertEqual(self.relay(body=marker)[0], 200)
            self.assertEqual(seen.read("example"), {"last": 5000.0, "run": "123", "failing": None, "failed": None, "batches": 0})
            self.assertEqual(self.relay(token="not-a-token")[0], 403)
            self.assertEqual(seen.read("example")["batches"], 0, "a request that is refused here says nothing about the store")

    def test_whether_the_starts_reach_the_store_is_noted(self):
        """docs/shift-doctor.md, `session_starts`: the newest start the store took, the newest planned tick it was told of, and what the
        tick left out. A start the store refused, a review's, and a tick that planned nothing count for nothing."""
        from unittest import mock
        seen = broker.StartsSeen(clock=lambda: 1_797_000_000.0)
        event = lambda kind, at, key, **payload: session_event(type=kind, occurred_at=at, source={"adapter": "wakes", "key": key}, payload=payload)  # noqa: E731
        batch = [event("attempt.started", "2026-12-25T10:00:00Z", "1/1", workflow="work"), event("attempt.started", "2026-12-25T10:30:00Z", "1/2", workflow="review"),
                 event("attempt.started", "2026-12-25T10:40:00Z", "1/3", workflow="work"),
                 event("fleet.tick", "2026-12-25T10:20:00Z", "wakes/tick/7/fleet", ready=4), event("fleet.tick", "2026-12-25T10:50:00Z", "wakes/tick/8/fleet", ok=False)]
        self.store_side.answer = json.dumps({"receipts": [{"status": s} for s in ("appended", "appended", "refused", "duplicate", "appended")]}).encode()
        send = lambda said: self.broker.handle("POST", "/v1/sessions/events", {"authorization": f"Bearer {sign(tick_claims())}",  # noqa: E731
                                               **({"session-left-out": said} if said else {})}, "192.0.2.40", json.dumps({"schema": 1, "events": batch}).encode())
        with mock.patch.object(broker, "STARTS_SEEN", seen):
            self.assertIsNone(seen.observed("example")["told_to"])
            self.assertEqual(send(None)[0], 200)
            self.assertEqual({k: seen.observed("example")[k] for k in ("told_to", "start_at", "left_out")},
                             {"told_to": "2026-12-25T10:20:00Z", "start_at": "2026-12-25T10:00:00Z", "left_out": None})
            self.assertEqual(send("12 no_key=10 no_session=2")[0], 200)
            self.assertEqual({k: seen.observed("example")["left_out"][k] for k in ("lines", "why")}, {"lines": 12, "why": {"no_key": 10, "no_session": 2}})
            for said in ("12 <b>", "-1", "12 no_key=x", "0 " + "a=1 " * 9):
                self.assertEqual(send(said)[0], 200, "words it does not know stop no batch")
            self.assertEqual(seen.observed("example")["left_out"]["lines"], 12)
            self.assertIsNone(seen.observed("another")["start_at"], "each business its own")
        self.assertNotIn("session-left-out", {k.lower() for call in self.store_side.calls for k in call["headers"]}, "it is the broker's to know, not the store's")

    def test_which_parked_questions_are_settled(self):
        """docs/how-it-works.md, "A parked run": the tick asks which of its
        ghosts' questions were settled lately, through the relay, for its
        business; states only."""
        self.store_side.answer = json.dumps({"schema": 1, "questions": [{"short_id": "Q-41", "run": 46779503951, "state": "answered", "by": "person"}]}).encode()
        status, answer = self.broker.handle("POST", "/v1/sessions/questions", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.40",
                                            json.dumps({"days": 15}).encode())
        self.assertEqual((status, answer["questions"][0]["by"]), (200, "person"))
        call = self.store_side.calls[-1]
        self.assertEqual((call["url"], json.loads(call["body"]), call["headers"]["Session-Tenant"]),
                         ("http://session-store.session-store:8091/v1/questions/state", {"days": 15}, "example"))
        self.assertEqual([line.get("questions") for line in self.lines if line.get("event") == "sessions_questions"][-1], 1)
        self.broker.handle("POST", "/v1/sessions/questions", {"authorization": f"Bearer {sign(tick_claims())}"}, "x", json.dumps({"days": 15, "open": True}).encode())
        self.assertEqual(json.loads(self.store_side.calls[-1]["body"]), {"days": 15, "open": True}, "those still open too")
        for bad in ({"days": 0}, {"days": 16}, {"days": "15"}, {"days": True}, {"days": 3, "x": 1}, {"days": 3, "open": False}, {"open": True}, {"request_ids": ["Q-4"]}):
            self.assertEqual(self.broker.handle("POST", "/v1/sessions/questions", {"authorization": f"Bearer {sign(tick_claims())}"}, "x",
                                                json.dumps(bad).encode())[0], 400, bad)
        self.assertEqual(self.broker.handle("POST", "/v1/sessions/questions", {}, "x", json.dumps({"days": 15}).encode())[0], 403)

    def test_the_choices_people_made_and_what_came_of_them(self):
        """docs/sessions.md, "Choices": the tick reads the queued choices and
        writes back each outcome through the relay, by its identity, for its
        business; strictly shaped."""
        choice = "cho_" + "a" * 26
        self.store_side.answer = json.dumps({"schema": 1, "choices": [{"choice_id": choice, "choice": "handoff"}], "next": 3}).encode()
        headers = {"authorization": f"Bearer {sign(tick_claims())}"}
        status, answer = self.broker.handle("POST", "/v1/sessions/choices", headers, "192.0.2.40", json.dumps({"after": 2}).encode())
        self.assertEqual((status, answer["choices"][0]["choice_id"]), (200, choice))
        call = self.store_side.calls[-1]
        self.assertEqual((call["url"], json.loads(call["body"]), call["headers"]["Session-Tenant"]),
                         ("http://session-store.session-store:8091/v1/choices", {"after": 2, "limit": 50}, "example"))
        self.store_side.answer = json.dumps({"schema": 1, "status": "recorded", "state": "done"}).encode()
        said = {"choice_id": choice, "state": "done", "line": "Handed to the coordinator."}
        status, answer = self.broker.handle("POST", "/v1/sessions/choices/outcome", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.40",
                                            json.dumps(said).encode())
        self.assertEqual((status, answer["status"]), (200, "recorded"))
        self.assertTrue(self.store_side.calls[-1]["url"].endswith(f"/v1/choices/{choice}/outcome"))
        for bad in ({"after": -1}, {"after": 1, "x": 2}, {"after": "1"}):
            self.assertEqual(self.broker.handle("POST", "/v1/sessions/choices", {"authorization": f"Bearer {sign(tick_claims())}"}, "x",
                                                json.dumps(bad).encode())[0], 400, bad)
        # A change to a scheduled job says the pull request it was made in.
        pull = "https://github.com/example-org/control/pull/12"
        status, answer = self.broker.handle("POST", "/v1/sessions/choices/outcome", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.40",
                                            json.dumps(dict(said, url=pull)).encode())
        self.assertEqual((status, json.loads(self.store_side.calls[-1]["body"])["url"]), (200, pull))
        for bad in (dict(said, state="maybe"), dict(said, line=""), dict(said, choice_id="dir_" + "a" * 26), dict(said, extra=1),
                    dict(said, url="https://evil.example/pull/1"), dict(said, url="http://github.com/a/b/pull/1")):
            self.assertEqual(self.broker.handle("POST", "/v1/sessions/choices/outcome", {"authorization": f"Bearer {sign(tick_claims())}"}, "x",
                                                json.dumps(bad).encode())[0], 400, bad)
        self.assertIn(self.broker.handle("POST", "/v1/sessions/choices", {}, "x", b"{}")[0], (401, 403), "the tick's identity only")

    def test_what_vector_asked_and_what_came_of_it(self):
        """docs/sessions.md, "VECTOR's rounds": the tick reads the open asks
        and answers each through the relay, by its identity, for its business."""
        ask = "vra_" + "a" * 24
        post = lambda path, body, token=None: self.broker.handle("POST", path, {"authorization": f"Bearer {token or sign(tick_claims())}"},  # noqa: E731
                                                                 "192.0.2.40", json.dumps(body).encode())
        self.store_side.answer = json.dumps({"schema": 1, "asks": [{"id": ask, "move": "start", "ref": "ACME-3"}]}).encode()
        status, answer = post("/v1/sessions/asks", {})
        self.assertEqual((status, answer["asks"][0]["ref"]), (200, "ACME-3"))
        call = self.store_side.calls[-1]
        self.assertEqual((call["url"], call["body"], call["method"], call["headers"]["Session-Tenant"]),
                         ("http://session-store.session-store:8091/v1/vector/asks", None, "GET", "example"))
        self.store_side.answer = json.dumps({"schema": 1, "status": "done"}).encode()
        said = {"id": ask, "result": "done", "line": "A ghost has started on it."}
        self.assertEqual(post("/v1/sessions/asks/done", said), (200, {"schema": 1, "status": "done"}))
        call = self.store_side.calls[-1]
        self.assertEqual((call["url"].rsplit("8091", 1)[1], json.loads(call["body"])), (f"/v1/vector/asks/{ask}/done", {"schema": 1, "result": "done", "line": said["line"]}))
        self.assertNotIn("started", json.dumps([line for line in self.lines if str(line.get("event", "")).startswith("sessions_ask")]), "never a line in the log")
        calls = len(self.store_side.calls)
        for path, bad in (("/v1/sessions/asks", {"x": 1}), *(("/v1/sessions/asks/done", b) for b in (
                {}, dict(said, id="../x"), dict(said, result="maybe"), dict(said, line=" "), dict(said, line="x" * 301), dict(said, extra=1)))):
            self.assertEqual(post(path, bad)[0], 400, bad)
        self.assertEqual(post("/v1/sessions/asks", {}, sign(sessions_claims()))[0], 403, "the tick's to read, not the session store's run")
        self.assertEqual(self.broker.handle("GET", "/v1/sessions/asks", {"authorization": f"Bearer {sign(tick_claims())}"}, "x")[0], 405)
        self.assertEqual(len(self.store_side.calls), calls)

    def test_which_ledger_lines_the_store_holds(self):
        """docs/sessions.md, "Held lines": the tick asks which of its ledger
        lines the store holds, through the relay, by its identity, for its
        business; strictly shaped, counts in the log, never a key."""
        self.store_side.answer = json.dumps({"schema": 1, "held": ["8/7001"]}).encode()
        headers = {"authorization": f"Bearer {sign(tick_claims())}"}
        asked = {"adapter": "gh-ledger", "keys": ["8/7001", "8/7002/ref", "17/9/media/2"]}
        status, answer = self.broker.handle("POST", "/v1/sessions/held", headers, "192.0.2.40", json.dumps(asked).encode())
        self.assertEqual((status, answer["held"]), (200, ["8/7001"]))
        call = self.store_side.calls[-1]
        self.assertEqual((call["url"], json.loads(call["body"]), call["headers"]["Session-Tenant"], call["headers"]["Authorization"]),
                         ("http://session-store.session-store:8091/v1/held", asked, "example", f"Bearer {self.WRITER}"))
        line = [x for x in self.lines if x.get("event") == "sessions_held"][-1]
        self.assertEqual((line["decision"], line["asked"], line["held"]), ("relayed", 3, 1))
        self.assertNotIn("7001", json.dumps(line), "never a key in the log")
        # A day's notice: the tick sends each kind once a day (2026-12-12, `same_key_other_content`).
        notice = {"adapter": "keeper", "keys": ["keeper/notice/watch_starts/2026-12-12"]}
        self.assertEqual(self.broker.handle("POST", "/v1/sessions/held", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.40",
                                            json.dumps(notice).encode())[0], 200)
        self.assertEqual(json.loads(self.store_side.calls[-1]["body"]), notice)
        for bad in ({"adapter": "keeper", "keys": ["keeper/ABC#1/2/" + "a" * 64]}, {"adapter": "keeper", "keys": ["keeper/notice/watch_starts/today"]},
                    {"adapter": "feed", "keys": []}, {"keys": []}, {"adapter": "gh-ledger", "keys": ["../x"]}, {"adapter": "gh-ledger", "keys": [1]},
                    {"adapter": "gh-ledger", "keys": ["1/2"] * (broker.MAX_HELD_KEYS + 1)}, {"adapter": "gh-ledger", "keys": [], "x": 1}):
            self.assertEqual(self.broker.handle("POST", "/v1/sessions/held", {"authorization": f"Bearer {sign(tick_claims())}"}, "x",
                                                json.dumps(bad).encode())[0], 400, str(bad)[:60])
        self.assertIn(self.broker.handle("POST", "/v1/sessions/held", {}, "x", b"{}")[0], (401, 403), "the tick's identity only")
        self.assertEqual(self.broker.handle("GET", "/v1/sessions/held", {"authorization": f"Bearer {sign(tick_claims())}"}, "x")[0], 405)

    def test_the_session_store_s_run_may_use_the_session_step_s_routes_and_no_other(self):
        """docs/sessions.md, "The session store's run": sessions-tick.yml's
        job (default branch, the schedule or a dispatch, the lab's runners,
        no environment) relays events, asks which lines and tick markers the
        store holds, and sends comments that steer, as the tick's job did. It
        leaves no feed, reads no lead's request, no choice, no tracker item."""
        good = lambda **more: sign(sessions_claims(**more))  # noqa: E731
        self.assertEqual(self.relay(token=good())[0], 200)
        self.assertEqual(self.store_side.calls[-1]["headers"]["Session-Tenant"], "example")
        self.store_side.answer = json.dumps({"schema": 1, "held": ["wakes/tick/4601"]}).encode()
        asked = {"adapter": "wakes", "keys": ["wakes/tick/4601", "wakes/tick/4602"]}
        status, answer = self.broker.handle("POST", "/v1/sessions/held", {"authorization": f"Bearer {good()}"}, "192.0.2.40", json.dumps(asked).encode())
        self.assertEqual((status, answer["held"]), (200, ["wakes/tick/4601"]))
        self.assertEqual(json.loads(self.store_side.calls[-1]["body"]), asked, "the adapter goes on as asked")
        steer = {"steers": [{"key": "gh/42/7/" + "a" * 12, "anchor": "github:42#7", "author": "someone", "text": "x"}]}
        self.store_side.answer = json.dumps({"schema": 1, "results": [{"key": steer["steers"][0]["key"], "result": "sent"}]}).encode()
        status, _ = self.broker.handle("POST", "/v1/sessions/steers", {"authorization": f"Bearer {good()}"}, "192.0.2.40", json.dumps(steer).encode())
        self.assertEqual(status, 200)
        calls = len(self.store_side.calls)
        for path, body in (("/v1/feed", json.dumps(FEED).encode()), ("/v1/lead/pending", b""), ("/v1/lead/results", b"{}"),
                           ("/v1/sessions/choices", b'{"after":0}'), ("/v1/sessions/notes", b"{}"), ("/v1/plane/items", b"{}"),
                           ("/v1/plane/create", b"{}"), ("/v1/admin/fingerprint", b"{}"), ("/v1/ticket", b'{"purpose":"author"}')):
            method = "GET" if path == "/v1/lead/pending" else "POST"
            status, _ = self.broker.handle(method, path, {"authorization": f"Bearer {good()}"}, "192.0.2.40", body)
            self.assertIn(status, (401, 403, 404), path)      # refused, or a route this broker's test set-up does not serve
        self.assertEqual(len(self.store_side.calls), calls, "nothing else reached the store")
        self.assertEqual(self.broker.handle("POST", "/v1/sessions/choices", {"authorization": f"Bearer {good()}"}, "x", b'{"after":0}')[0], 403,
                         "people's choices are the tick's to read")
        for why, token in {"an environment": good(environment="agents"), "an account's environment": good(environment="agent-account-1"),
                           "a push": good(event_name="push"), "a workflow_run": good(event_name="workflow_run"), "another branch": good(
                               workflow_ref=SESSIONS.replace("refs/heads/main", "refs/heads/x"), job_workflow_ref=SESSIONS.replace("refs/heads/main", "refs/heads/x")),
                           "called from another workflow": good(workflow_ref=TICK), "a hosted runner": good(runner_environment="github-hosted"),
                           "another repository": good(repository_id="9999999")}.items():
            self.assertEqual(self.relay(token=token), (403, {"error": "forbidden"}), why)
        token = good()
        self.assertEqual(self.relay(token=token)[0], 200)
        self.assertEqual(self.relay(token=token), (403, {"error": "forbidden"}), "a token once")

    def test_held_tick_markers_are_strictly_shaped(self):
        for bad in ({"adapter": "wakes", "keys": ["wakes/heartbeat/1"]}, {"adapter": "wakes", "keys": ["8/7001"]}, {"adapter": "wakes", "keys": ["wakes/tick/x"]},
                    {"adapter": "gh-ledger", "keys": ["wakes/tick/1"]}, {"adapter": "feed", "keys": ["wakes/tick/1"]}):
            self.assertEqual(self.broker.handle("POST", "/v1/sessions/held", {"authorization": f"Bearer {sign(tick_claims())}"}, "x",
                                                json.dumps(bad).encode())[0], 400, bad)

    def test_a_config_that_gives_the_session_store_s_run_tickets_is_refused(self):
        self.assertEqual(broker.SESSIONS_WORKFLOW, ".github/workflows/sessions-tick.yml")
        self.assertNotIn(broker.SESSIONS_WORKFLOW, [w for b in self.broker.settings.businesses for w in b.workflows])

    def test_relays_with_the_verified_business_and_its_own_token(self):
        body = json.dumps({"schema": 1, "events": [session_event()]}).encode()
        status, answer = self.relay(body=body)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(answer)["receipts"][0]["status"], "appended")
        call = self.store_side.calls[0]
        self.assertEqual(call["url"], self.URL)
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {self.WRITER}")
        self.assertEqual(call["headers"]["Session-Tenant"], "example")
        self.assertEqual(call["body"], body, "the body goes on unchanged")
        line = self.last_line()
        self.assertEqual((line["decision"], line["business"], line["events"], line["receipts_appended"]), ("relayed", "example", 1, 1))
        self.assertNotIn(TITLE, json.dumps(self.lines), "never a body in the log")

    def test_the_body_cannot_choose_the_tenant(self):
        body = json.dumps({"schema": 1, "events": [session_event()], "tenant": "other"}).encode()
        self.assertEqual(self.relay(body=body), (400, {"error": "bad request"}))
        self.relay()
        self.assertEqual(self.store_side.calls[-1]["headers"]["Session-Tenant"], "example")

    def test_only_the_ticks_identity_and_once(self):
        for why, token in {"a ticket job": sign(claims()), "a work run": sign(tick_claims(workflow_ref=WORK, job_workflow_ref=WORK)),
                           "an account's environment": sign(tick_claims(environment="agent-account-1")), "a push": sign(tick_claims(event_name="push")),
                           "another repository": sign(tick_claims(repository_id="9999999")), "a stranger's key": sign(tick_claims(), key="stranger"),
                           "a lead token": LEAD_TOKEN, "nothing": ""}.items():
            self.assertEqual(self.relay(token=token), (403, {"error": "forbidden"}), why)
        self.assertEqual(self.store_side.calls, [], "nothing reached the store")
        token = sign(tick_claims())
        self.assertEqual(self.relay(token=token)[0], 200)
        self.assertEqual(self.relay(token=token), (403, {"error": "forbidden"}))
        self.assertEqual(self.last_line()["reason"], "replayed_token")
        # One memory with the feed: a token that left a feed relays nothing.
        fed = sign(tick_claims(run_id="777002"))
        self.assertEqual(self.leave(fed)[0], 200)
        self.assertEqual(self.relay(token=fed), (403, {"error": "forbidden"}))

    def test_strict_batches_only(self):
        for why, body in {"not JSON": b"{", "a key twice": b'{"schema":1,"schema":1,"events":[{}]}', "no events": b'{"schema":1,"events":[]}',
                          "schema 2": b'{"schema":2,"events":[{}]}', "schema true": b'{"schema":true,"events":[{}]}',
                          "an event that is not an object": b'{"schema":1,"events":[1]}', "too many": json.dumps({"schema": 1, "events": [{}] * 201}).encode(),
                          "too deep": b'{"schema":1,"events":[' + b'[' * 20 + b']' * 20 + b']}',
                          "a lone surrogate": b'{"schema":1,"events":[{"a":"\\ud800"}]}'}.items():
            self.assertEqual(self.relay(body=body), (400, {"error": "bad request"}), why)
        self.assertEqual(self.relay(body=b"x" * (broker.MAX_SESSIONS_BYTES + 1)), (413, {"error": "body too large"}))
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/events"), broker.MAX_SESSIONS_BYTES)
        self.assertEqual(self.store_side.calls, [])

    def test_a_persons_landing_is_never_told_by_the_tick(self):
        """That line is the merge queue's pod's alone (queuepod.py): refused with all that came beside it, by its key or its kind."""
        notice = {"type": "keeper.notice", "source": {"adapter": "keeper", "key": "keeper/notice/tick_keeper/2026-12-22"}, "payload": {"kind": "tick_keeper", "line": "x"}}
        for change in ({"source": {"adapter": "keeper", "key": "keeper/notice/person_landed/2026-12-22/" + "a" * 40}}, {"payload": {"kind": "person_landed"}},
                       {"payload": {"kind": "tick_keeper", "line": "Landed on a person\u02bcs  App\u0001rove, Dec 22 20:26 PST"}}):
            self.assertEqual(self.relay(body=json.dumps({"schema": 1, "events": [session_event(), {**notice, **change}]}).encode()), (403, {"error": "forbidden"}))
            self.assertEqual(self.last_line()["reason"], "the_merge_queues_alone")
        self.assertEqual(self.store_side.calls, [])
        self.assertEqual(self.relay(body=json.dumps({"schema": 1, "events": [notice]}).encode())[0], 200, "its own notices go on")

    def test_the_stores_answers(self):
        conflict = json.dumps({"schema": 1, "receipts": [{"status": "conflict"}]}).encode()
        self.broker.sessions.send = FakeStore(409, conflict)
        self.assertEqual(self.relay(), (409, conflict))
        self.broker.sessions.send = FakeStore(403, b'{"error":"forbidden"}')
        self.assertEqual(self.relay()[0], 502, "the store refusing the broker's token is not the tick's 403")
        self.broker.sessions.send = FakeStore(503, b'{"error":"unavailable"}')
        self.assertEqual(self.relay()[0], 503)
        self.broker.sessions.send = FakeStore(200, b"not json")
        self.assertEqual(self.relay()[0], 502)
        self.broker.sessions.send = FakeStore(fail="no_answer:URLError")
        self.assertEqual(self.relay(), (503, {"error": "unavailable"}))
        self.assertEqual(self.last_line()["reason"], "no_answer:URLError")

    def test_no_writer_token_no_relay(self):
        os.remove(self.token_file)
        self.assertEqual(self.relay(), (503, {"error": "unavailable"}))
        self.assertEqual(self.last_line()["reason"], "no_writer_token")
        self.assertEqual(self.store_side.calls, [])

    def test_no_url_no_route(self):
        self.broker.sessions = broker.SessionsRelay()
        self.assertEqual(self.relay(), (404, {"error": "not found"}))
        self.assertEqual(self.broker.handle("GET", "/v1/sessions/events", {}, "192.0.2.40"), (405, {"error": "method not allowed"}))

    def test_nothing_is_kept(self):
        before = (len(self.broker.feeds._latest), len(self.broker.memory._tickets))
        self.relay()
        self.assertEqual((len(self.broker.feeds._latest), len(self.broker.memory._tickets)), before)
        self.assertEqual(sorted(vars(self.broker.sessions)), ["send", "token_file", "url"])

    def test_not_on_the_other_ports(self):
        token = sign(tick_claims())
        headers = {"authorization": f"Bearer {token}"}
        body = json.dumps({"schema": 1, "events": [session_event()]}).encode()
        self.assertEqual(self.reader().handle("POST", "/v1/sessions/events", headers, "192.0.2.12", body)[0], 404)
        lead = broker.LeadPort(queue=self.broker.lead, feeds=self.broker.feeds, businesses=("example",), accounts_dir=self.dir.name)
        self.assertEqual(lead.handle("POST", "/v1/sessions/events", headers, "192.0.2.13", body)[0], 404)
        self.assertEqual(broker.Health(alive=lambda: True).handle("POST", "/v1/sessions/events", headers, "192.0.2.14", body)[0], 404)

    def test_build_takes_only_an_address_with_a_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(CONFIG, handle)
            built = broker.build(path, directory, fetch=lambda: b"", sessions_url=self.URL, sessions_token_file="/x")
            self.assertEqual((built.sessions.url, built.sessions.token_file), (self.URL, "/x"))
            for bad in ("ftp://x/y", "http://x", "http://user@x/y", "http://x/y?z"):
                with self.assertRaises(broker.ConfigError, msg=bad):
                    broker.build(path, directory, sessions_url=bad)


class Main(unittest.TestCase):
    def test_build_reads_the_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(CONFIG, handle)
            built = broker.build(path, directory, fetch=lambda: b"")
            self.assertEqual(built.settings.audience, AUDIENCE)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{}")
            with self.assertRaises(broker.ConfigError):
                broker.build(path, directory)

    def test_the_ports_must_be_unprivileged_and_different(self):
        import contextlib
        import io
        for name, port in (("BROKER_PORT", "80"), ("BROKER_PORT", "443"), ("BROKER_PORT", "1024"), ("BROKER_PORT", "0"), ("BROKER_PORT", "99999"),
                           ("BROKER_PORT", "http"), ("BROKER_HEALTH_PORT", "80"), ("BROKER_HEALTH_PORT", "1024"), ("BROKER_HEALTH_PORT", "x"),
                           ("BROKER_HEALTH_PORT", "8080"),
                           # The readers' port is a third one: never the callers', never the kubelet's.
                           ("BROKER_FEED_PORT", "80"), ("BROKER_FEED_PORT", "1024"), ("BROKER_FEED_PORT", "x"), ("BROKER_FEED_PORT", ""),
                           ("BROKER_FEED_PORT", "8080"), ("BROKER_FEED_PORT", "8081"), ("BROKER_PORT", "8082"), ("BROKER_HEALTH_PORT", "8082"),
                           # The lead's port is a fourth one.
                           ("BROKER_LEAD_PORT", "80"), ("BROKER_LEAD_PORT", "x"), ("BROKER_LEAD_PORT", "8080"), ("BROKER_LEAD_PORT", "8081"),
                           ("BROKER_LEAD_PORT", "8082"), ("BROKER_PORT", "8083")):
            os.environ[name] = port
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(broker.main(), 2, f"{name}={port}")
            finally:
                del os.environ[name]

    def test_the_caps_leave_room_for_other_callers(self):
        self.assertLessEqual(broker.MAX_PER_SOURCE, 4)
        self.assertGreaterEqual(broker.MAX_CONNECTIONS, 8 * broker.MAX_PER_SOURCE)
        self.assertLess(broker.IDLE_SECONDS, broker.REQUEST_SECONDS)
        self.assertLessEqual(broker.IDLE_SECONDS, 5)


if __name__ == "__main__":
    unittest.main()


def lead_ticket(**changes) -> dict:
    """A request to file a tracker item (docs/lead.md, "Tickets")."""
    base = {**lead_request(kind="ticket", repo="", paths=[], size=1, title="Look into zero plan clicks", body="Done when: the clicks are tracked."),
            "target": "tracker", "assignee": "Louie R"}
    base.update(changes)
    return base


def lead_triage(**changes) -> dict:
    """The lead's decision on a routine proposal (docs/lead.md, "Triage")."""
    base = {**lead_request(kind="triage", paths=[], size=1, title="Speed up the parser's reads", body="Small and clear: worth doing.",
                           source={"provenance": "lead_triage", "quote": "Speed up the parser's reads"}),
            "target": "triage", "key": "ghost/2000001/author/1", "decision": "accept"}
    base.update(changes)
    return base


class LeadTriage(LeadCase):
    def test_a_decision_waits_like_any_other_request(self):
        self.assertEqual(self.send(lead_triage()), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [lead_triage()])

    def test_what_is_not_a_decision(self):
        for n, bad in enumerate((lead_triage(decision="start"), lead_triage(target="tracker"), lead_triage(key="lead/" + "a" * 32),
                                 lead_triage(paths=["src/x.py"]), lead_triage(size=40), lead_triage(agreement="split"),
                                 lead_triage(source={"intake_id": "b" * 32, "provenance": "owner_verified", "quote": "x"}),
                                 {k: v for k, v in lead_triage().items() if k != "key"})):
            self.assertEqual(self.send({**bad, "request_id": f"{n + 1:032x}"})[0], 400, bad)


def lead_size(**changes) -> dict:
    """The lead's reading of a ticket's size (docs/how-it-works.md, "The size check")."""
    base = {**lead_request(kind="size", paths=[], size=1, title="Size check: rework the parser",
                           body='{"verdict":"whole","reason":"One change.","duplicate_of":0,"children":[],"count":0}',
                           source={"provenance": "lead_size", "quote": "Size check: rework the parser"}),
            "target": "size", "key": "size/app/12/20261127T195000Z", "decision": "whole"}
    base.update(changes)
    return base


class LeadSize(LeadCase):
    def test_a_reading_waits_like_any_other_request(self):
        self.assertEqual(self.send(lead_size()), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [lead_size()])
        self.assertEqual(self.send(lead_size(request_id="c" * 32, key="narrow/app/12/20261127T190000Z", decision="unknown", body="Could not read it.")),
                         (200, {"status": "queued"}))

    def test_what_is_not_a_reading(self):
        for n, bad in enumerate((lead_size(decision="start"), lead_size(target="triage"), lead_size(key="ghost/1/author/1"),
                                 lead_size(key="size/app/12/0"), lead_size(paths=["src/x.py"]), lead_size(size=40), lead_size(agreement="split"),
                                 lead_size(source={"intake_id": "b" * 32, "provenance": "owner_verified", "quote": "x"}),
                                 {k: v for k, v in lead_size().items() if k != "key"})):
            self.assertEqual(self.send({**bad, "request_id": f"{n + 1:032x}"})[0], 400, bad)


class LeadTickets(LeadCase):
    """A ticket request: target `tracker`, an assignee, no repository or
    paths; and the tick's answer `filed` with the item's reference."""

    def test_a_ticket_request_waits_like_any_other(self):
        self.assertEqual(self.send(lead_ticket()), (200, {"status": "queued"}))
        self.assertEqual(self.waiting(), [lead_ticket()])
        self.assertEqual(self.send(lead_ticket(request_id="c" * 32, assignee="")), (200, {"status": "queued"}))

    def test_what_is_not_a_ticket_request(self):
        for n, bad in enumerate((lead_ticket(repo="app"), lead_ticket(paths=["x.py"]), lead_ticket(target="github"), lead_ticket(assignee="<b>"),
                                 {k: v for k, v in lead_ticket().items() if k != "target"}, {**lead_request(), "target": "tracker", "assignee": ""},
                                 lead_request(repo=""))):
            self.assertEqual(self.send({**bad, "request_id": f"{n + 1:032x}"})[0], 400, bad)

    def test_the_tick_answers_filed_with_the_reference(self):
        self.send(lead_ticket())
        filed = lead_result(outcome="filed", rule="tracker_items", repo="", issue=0, ref="ACME-41")
        self.assertEqual(self.report([filed]), (200, {"status": "recorded", "results": 1}))
        [result] = self.outcomes()["results"]
        self.assertEqual((result["outcome"], result["ref"], result["repo"]), ("filed", "ACME-41", ""))
        for bad in (lead_result(outcome="filed", repo="", issue=0), lead_result(outcome="filed", repo="", issue=0, ref="bromi-1"),
                    lead_result(ref="ACME-1"), lead_result(outcome="filed", repo="app", issue=0, ref="ACME-1")):
            self.now += 60
            self.assertEqual(self.report([bad])[0], 400, bad)
