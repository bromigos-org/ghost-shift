"""The session grant (docs/media.md, "The session grant"): a model's job whose
purpose is listed under `sessions.purposes`, and whose trusted ticket job
named the run's session anchor, gets a grant with its token; the grant opens
the session routes on the media listener for that run and that session and
nothing else; the broker writes to the session store as its `ghost` writer,
with that writer's own token.

Nothing here touches the network beyond 127.0.0.1: the session store is a
fake that keeps the store's own rules for the `ghost` writer (the anchor in
`Session-Anchor`, the same key with other content is a conflict).

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import copy
import http.client
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_broker import CONFIG, NOW, Case, claims, sign, tick_claims  # noqa: E402
from test_media import MEDIA, FakeLab  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


ANCHOR = "github:1475073738#12"
OTHER = "lead:" + "e" * 32
APPEND = "http://session-store.session-store.svc.cluster.local:8091/v1/append"
INBOX = "http://session-store.session-store.svc.cluster.local:8091/v1/ghost/inbox"
SEND = "http://session-store.session-store.svc.cluster.local:8091/v1/ghost/send"
NOTES = "http://session-store.session-store.svc.cluster.local:8091/v1/ghost/notes/"
GHOST_TOKEN = "g" * 48
RELAY_TOKEN = "r" * 48
SESSIONS = {"url": "http://agent-broker.agent-broker.svc.cluster.local:8084", "ghost_token_file": "/sessions/writer_broker_ghosts",
            "grant_seconds": 3600, "purposes": {"example": ["author"]}}
OPTIONS = [{"id": "house", "label": "House track", "effect": "use the house track", "kind": "choose"},
           {"id": "none", "label": "No music", "effect": "ship without music", "kind": "decline"}]
ASK = {"key": "soundtrack", "category": "direction", "question": "Which soundtrack for the launch video?", "scope": "pick one of two licensed tracks",
       "options": OPTIONS, "recommendation": "house", "why": "the brief asks for music", "continue": True, "expires_in": 3600}


def config_with(sessions=SESSIONS) -> dict:
    data = copy.deepcopy(CONFIG)
    if sessions is not None:
        data["sessions"] = copy.deepcopy(sessions)
    return data


class FakeStore:
    """The session store's writers' port, as `send` sees it, with the rules
    the `ghost` writer meets there: its token, the tenant in Session-Tenant,
    events only for the anchor in Session-Anchor, the same key with the same
    content a duplicate and with other content a conflict."""

    def __init__(self, token=GHOST_TOKEN):
        self.token = token
        self.calls = []
        self.keys = {}
        self.down = False
        self.status = None
        self.refuse = None
        self.inbox = {"resolutions": [], "next": 0}
        self.requests = 0

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        if self.down:
            raise broker.SessionsError("no_answer:ConnectionRefusedError")
        if self.status is not None:
            return self.status, json.dumps({"error": {"code": {503: "unavailable", 403: "forbidden", 400: "bad_request"}.get(self.status, "internal"),
                                                      "message": "x"}}).encode()
        if headers.get("Authorization") != f"Bearer {self.token}" or headers.get("Session-Tenant") != "example":
            return 403, json.dumps({"error": {"code": "forbidden", "message": "x"}}).encode()
        anchor = headers.get("Session-Anchor")
        if method == "GET":
            assert url.startswith(INBOX + "?"), url
            return 200, json.dumps(self.inbox).encode()
        if url == SEND:
            message = json.loads(body)
            if self.refuse:
                return 409, json.dumps({"error": {"code": self.refuse, "message": "x"}}).encode()
            if message["to"] == "ses_" + "9" * 26:
                return 404, json.dumps({"error": {"code": "not_found", "message": "not found"}}).encode()
            key = ("send", anchor, message["key"])
            if key in self.keys and self.keys[key][0] != body:
                return 409, json.dumps({"error": {"code": "conflict", "message": "x"}}).encode()
            status = "duplicate" if key in self.keys else "sent"
            self.keys.setdefault(key, (body, {}))
            waits = {"delivery": {"when": "next_run", "say": "No ghost is working on GS-9 right now. Your note waits and is handed to its next run "
                                                             "when it starts (kept for a week)."}} if not message["to"].startswith(("GS-", "ses_")) else {}
            return 200, json.dumps({"schema": 1, "status": status, "message_id": "msg_" + "m" * 26, "number": 1, "state": "queued", "reason": None,
                                    **waits}).encode()
        if url.startswith(NOTES):
            return 200, json.dumps({"schema": 1, "message_id": url[len(NOTES):].split("/")[0], "state": "delivered", "status": "applied"}).encode()
        assert url == APPEND, url
        event = json.loads(body)["events"][0]
        if event["session"]["anchor"] != anchor:
            return 200, json.dumps({"schema": 1, "receipts": [{"status": "refused", "reason": "anchor_not_for_this_grant"}]}).encode()
        if self.refuse:
            return 200, json.dumps({"schema": 1, "receipts": [{"status": "refused", "reason": self.refuse}]}).encode()
        key = (event["source"]["adapter"], event["source"]["key"])
        content = json.dumps(event, sort_keys=True)
        if key in self.keys:
            if self.keys[key][0] != content:
                return 409, json.dumps({"schema": 1, "receipts": [{"status": "conflict", "reason": "same_key_other_content"}]}).encode()
            receipt = {"status": "duplicate", "duplicate": True, **self.keys[key][1]}
        else:
            self.requests += 1
            extra = {"request_id": "req_" + "a" * 25 + str(self.requests % 10), "short_id": f"Q-{self.requests}"} if event["type"] == "request.opened" else {}
            self.keys[key] = (content, extra)
            receipt = {"status": "appended", "duplicate": False, "seq": len(self.keys) + 1, **extra}
        return 200, json.dumps({"schema": 1, "receipts": [receipt]}).encode()

    def appended(self):
        return [json.loads(call["body"])["events"][0] for call in self.calls if call["method"] == "POST"]


class SessionCase(Case):
    def setUp(self):
        super().setUp()
        self.settings = broker.parse_config(json.dumps(config_with()))
        self.broker.settings = self.settings
        tokens = os.path.join(self.dir.name, "sessions")
        os.makedirs(tokens)
        self.ghost_file, self.relay_file = os.path.join(tokens, "writer_broker_ghosts"), os.path.join(tokens, "writer_broker")
        for path, value in ((self.ghost_file, GHOST_TOKEN), (self.relay_file, RELAY_TOKEN)):
            with open(path, "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        sessions = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"], {"example": ("author",)})
        self.store = FakeStore()
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda *a: self.fail("the relay is never used by a grant"))
        self.broker.ghost_sessions = broker.SessionDesk(sessions, APPEND, send=self.store)
        self.port = broker.SessionPort(desk=self.broker.ghost_sessions, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def ask_ticket(self, purpose="author", anchor=ANCHOR, **changes):
        body = {"purpose": purpose}
        if anchor is not None:
            body["session_anchor"] = anchor
        return self.ask(sign(claims(**changes)), purpose, json.dumps(body).encode())

    def session_ticket(self, purpose="author", anchor=ANCHOR, **changes) -> str:
        status, body = self.ask_ticket(purpose, anchor, **changes)
        self.assertEqual(status, 200, self.last())
        return body["ticket"]

    def grant(self, anchor=ANCHOR, **changes) -> str:
        status, answer = self.redeem(self.session_ticket(anchor=anchor, **changes))
        self.assertEqual(status, 200)
        self.assertIn("session", answer, "a session grant beside the token")
        return answer["session"]["grant"]

    def call(self, method, target, grant=None, body=None):
        headers = {"authorization": f"Bearer {grant}"} if grant is not None else {}
        raw = body if isinstance(body, bytes) else (b"" if body is None else json.dumps(body).encode())
        return self.port.handle(method, target, headers, "192.0.2.30", raw)

    def session_line(self) -> dict:
        return [line for line in self.lines if line.get("event") == "session"][-1]


class Config(unittest.TestCase):
    def test_a_good_configuration(self):
        settings = broker.parse_config(json.dumps(config_with()))
        self.assertEqual(settings.sessions, broker.SessionsConfig(SESSIONS["url"], SESSIONS["ghost_token_file"], 3600, {"example": ("author",)}))
        self.assertIsNone(broker.parse_config(json.dumps(CONFIG)).sessions, "no `sessions`: no session grant, as before")
        self.assertEqual(broker.parse_config(json.dumps(config_with({**SESSIONS, "grant_seconds": 21600}))).sessions.grant_seconds, 21600)

    def test_the_example_file_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "config.example.json"), encoding="utf-8") as handle:
            settings = broker.parse_config(handle.read())
        self.assertEqual(settings.sessions.purposes, {"example": ("author",)})

    def test_bad_configurations_are_refused(self):
        def changed(edit):
            data = copy.deepcopy(SESSIONS)
            edit(data)
            return data

        bad = [
            changed(lambda d: d.update(extra=1)),
            changed(lambda d: d.update(url="ftp://broker")),
            changed(lambda d: d.update(url="http://broker:8084/path")),
            changed(lambda d: d.pop("ghost_token_file")),
            changed(lambda d: d.update(ghost_token_file="writer_broker_ghosts")),
            changed(lambda d: d.update(ghost_token_file="/sessions/../accounts/example/claude_1")),
            changed(lambda d: d.update(grant_seconds=10)),
            changed(lambda d: d.update(grant_seconds=True)),
            changed(lambda d: d.update(purposes={})),
            changed(lambda d: d.update(purposes={"stranger": ["author"]})),
            changed(lambda d: d.update(purposes={"example": ["review-everything"]})),
            changed(lambda d: d.update(purposes={"example": ["author", "author"]})),
            changed(lambda d: d.update(purposes={"example": []})),
            changed(lambda d: d.update(purposes={"example": "author"})),
            "author",
        ]
        for sessions in bad:
            with self.assertRaises(broker.ConfigError, msg=json.dumps(sessions)):
                broker.parse_config(json.dumps(config_with(sessions)))

    def test_build_refuses_the_relays_token_for_the_ghost(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(config_with(), handle)
            built = broker.build(path, directory, fetch=lambda: b"", sessions_url=APPEND, sessions_token_file="/sessions/writer_broker")
            self.assertEqual((built.ghost_sessions.append_url, built.ghost_sessions.inbox_url), (APPEND, INBOX))
            self.assertEqual(built.ghost_sessions.config.ghost_token_file, "/sessions/writer_broker_ghosts")
            with self.assertRaises(broker.ConfigError):
                broker.build(path, directory, fetch=lambda: b"", sessions_url=APPEND, sessions_token_file="/sessions/writer_broker_ghosts")
            with self.assertRaises(broker.ConfigError):
                broker.build(path, directory, fetch=lambda: b"", sessions_url=APPEND, sessions_token_file="/sessions//writer_broker_ghosts")


class Tickets(SessionCase):
    def test_the_ticket_job_names_the_runs_session(self):
        for run, anchor in enumerate((ANCHOR, OTHER, "plane:0f8a2b9c-1d2e-4f50-8a6b-7c8d9e0f1a2b"), start=70):
            status, body = self.ask_ticket(anchor=anchor, run_id=str(run))
            self.assertEqual(status, 200, anchor)
            self.assertEqual(self.last()["session_anchor"], anchor)
        status, body = self.ask_ticket(anchor=None, run_id="77")
        self.assertEqual(status, 200)
        self.assertIsNone(self.last()["session_anchor"])

    def test_a_malformed_anchor_gets_no_ticket(self):
        for anchor in ("github:x#1", "github:0#1", "lead:" + "E" * 32, "brodec:m1/0f8a2b9c-1d2e-4f50-8a6b-7c8d9e0f1a2b", "assistant:vector",
                       "claude:m/0f8a2b9c-1d2e-4f50-8a6b-7c8d9e0f1a2b", "github:1#1 ", 12, None, ["github:1#1"]):
            body = json.dumps({"purpose": "author", "session_anchor": anchor}).encode()
            status, _ = self.ask(sign(claims(run_id="321")), "author", body)
            self.assertEqual(status, 403, anchor)
            self.assertEqual(self.last()["reason"], "bad_session_anchor", anchor)
        body = json.dumps({"purpose": "author", "session_anchor": ANCHOR, "tenant": "globex"}).encode()
        self.assertEqual(self.ask(sign(claims(run_id="322")), "author", body)[0], 403)
        self.assertEqual(self.last()["reason"], "wrong_purpose", "an unknown key: the request names no purpose properly")


class Grants(SessionCase):
    def test_an_author_job_with_an_anchor_gets_a_grant(self):
        status, answer = self.redeem(self.session_ticket())
        self.assertEqual(status, 200)
        self.assertEqual(sorted(answer), ["session", "token"])
        session = answer["session"]
        self.assertEqual(sorted(session), ["anchor", "expires_at", "grant", "index", "links", "url"])
        self.assertRegex(session["grant"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual((session["url"], session["anchor"], session["expires_at"]), (SESSIONS["url"], ANCHOR, NOW + 3600))
        self.assertTrue(self.last()["session"])
        self.assertNotIn(session["grant"], json.dumps(self.lines), "the grant is never logged")

    def test_media_and_session_grants_side_by_side(self):
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(MEDIA), {"example", "empty"}), "", send=FakeLab())
        status, answer = self.redeem(self.session_ticket())
        self.assertEqual(sorted(answer), ["media", "session", "token"])
        self.assertNotEqual(answer["media"]["grant"], answer["session"]["grant"])

    def test_no_grant_without_the_purpose_the_anchor_the_configuration_or_the_store(self):
        self.assertNotIn("session", self.redeem(self.session_ticket("second-review"))[1], "a purpose that is not listed")
        self.assertNotIn("session", self.redeem(self.session_ticket(anchor=None, run_id="901"))[1], "the ticket job named no session")
        self.assertNotIn("session", self.redeem(self.session_ticket(anchor="", run_id="902"))[1], "an empty anchor is none")
        ticket = self.session_ticket(run_id="903")
        self.broker.ghost_sessions.append_url = ""
        self.assertNotIn("session", self.redeem(ticket)[1], "no store to write to")
        self.broker.ghost_sessions = broker.SessionDesk()
        self.assertNotIn("session", self.redeem(self.session_ticket(run_id="904"))[1], "no configuration")
        self.assertEqual(broker.SessionPort(desk=self.broker.ghost_sessions, log=lambda **f: None).handle(
            "GET", "/v1/session/grant", {"authorization": "Bearer " + "A" * 43}, ""), broker.FORBIDDEN)

    def test_another_business_gets_none(self):
        settings = broker.parse_config(json.dumps(config_with({**SESSIONS, "purposes": {"empty": ["author"]}})))
        self.broker.ghost_sessions.config = settings.sessions
        self.assertNotIn("session", self.redeem(self.session_ticket())[1])

    def test_the_grant_says_what_it_allows(self):
        grant = self.grant(run_id="4242", run_attempt="2")
        status, answer = self.call("GET", "/v1/session/grant", grant)
        self.assertEqual(status, 200)
        self.assertEqual((answer["business"], answer["anchor"], answer["run_id"], answer["run_attempt"]), ("example", ANCHOR, "4242", "2"))
        self.assertEqual((answer["asks"], answer["reports"], answer["sends"]), ({"used": 0, "max": 20}, {"used": 0, "max": 60}, {"used": 0, "max": 30}))
        self.assertEqual(answer["routes"], ["ask", "report", "tag", "inbox", "send", "delivered", "read", "reply", "orders"])

    def test_no_grant_an_unknown_one_or_an_expired_one_is_refused(self):
        grant = self.grant()
        for headers in ({}, {"authorization": "Bearer"}, {"authorization": f"Basic {grant}"}, {"authorization": f"Bearer {grant}x"}):
            self.assertEqual(self.port.handle("GET", "/v1/session/grant", headers, ""), broker.FORBIDDEN)
            self.assertEqual(self.session_line()["reason"], "no_grant")
        self.assertEqual(self.call("GET", "/v1/session/grant", "B" * 43), broker.FORBIDDEN)
        self.assertEqual(self.session_line()["reason"], "unknown_or_expired_grant")
        self.now += 3600
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), broker.FORBIDDEN)
        self.assertEqual(self.store.calls, [])

    def test_a_ticket_or_a_media_grant_is_not_a_session_grant(self):
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(MEDIA), {"example", "empty"}), "", send=FakeLab())
        media = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        both = broker.GrantPort(media, self.port)
        ticket = self.session_ticket()
        self.assertEqual(self.call("GET", "/v1/session/grant", ticket), broker.FORBIDDEN)
        answer = self.redeem(ticket)[1]
        self.assertEqual(both.handle("GET", "/v1/session/grant", {"authorization": f"Bearer {answer['media']['grant']}"}, ""), broker.FORBIDDEN)
        self.assertEqual(both.handle("GET", "/v1/media/grant", {"authorization": f"Bearer {answer['session']['grant']}"}, ""), broker.FORBIDDEN)
        self.assertEqual(both.handle("GET", "/v1/session/grant", {"authorization": f"Bearer {answer['session']['grant']}"}, "")[0], 200)
        self.assertEqual(both.handle("GET", "/v1/media/grant", {"authorization": f"Bearer {answer['media']['grant']}"}, "")[0], 200)

    def test_only_the_six_routes_with_their_methods(self):
        grant = self.grant()
        self.assertEqual(self.call("POST", "/v1/session/grant", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "/v1/session/ask", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "/v1/session/report", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("POST", "/v1/session/inbox", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "/v1/session/send", grant), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", f"/v1/session/notes/msg_{'a' * 26}/delivered", grant), broker.NOT_ALLOWED)
        for target in ("/v1/session", "/v1/session/answer", "/v1/session/notes/x/delivered", "/v1/redeem", "/v1/media/grant"):
            self.assertEqual(self.call("GET", target, grant), broker.NOT_FOUND, target)


class TicketText(SessionCase):
    def test_the_ticket_once_per_grant_as_ticket_given(self):
        # docs/sessions.md, "The ticket a ghost was given": the run step sends it
        # before any model process exists; the store keeps the text on its row.
        grant = self.grant(run_id="557", run_attempt="1")
        body = {"key": "ticket", "title": "Launch video soundtrack", "text": "Use the house track.\n\nDone when: ..."}
        status, answer = self.call("POST", "/v1/session/ticket_text", grant, body)
        self.assertEqual((status, answer["status"]), (200, "appended"), answer)
        event = json.loads(self.store.calls[-1]["body"])["events"][0]
        self.assertEqual((event["type"], event["source"]["key"], event["payload"]["run_id"]), ("ticket.given", "run/557.1/ticket", 557))
        self.assertEqual(event["payload"]["text"], body["text"])
        self.assertEqual(self.call("POST", "/v1/session/ticket_text", grant, body)[0], 200, "the same body again: the same event")
        status, answer = self.call("POST", "/v1/session/ticket_text", grant, {**body, "key": "again", "text": "Something else"})
        self.assertEqual((status, answer["reason"]), (429, "ticket_text_once"), "once per grant")
        self.assertEqual(self.call("POST", "/v1/session/ticket_text", grant, {**body, "key": "x", "refs": []})[0], 400)
        self.assertNotIn("house track", json.dumps(self.lines), "never the text in the log")


class Asking(SessionCase):
    def test_the_answer_says_whether_the_businesss_lead_is_heard(self):
        # docs/how-it-works.md, "Questions wait": a ghost's question waits for
        # an answer only when the lead read its feed lately.
        queue = broker.LeadQueue()
        self.port.lead = queue
        grant = self.grant(run_id="556", run_attempt="1")
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "one"})[1]["lead"], "unknown", "not heard since this process began")
        queue.hear("example", self.now)
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "two"})[1]["lead"], "heard")
        self.now += broker.LEAD_AWAY_SECONDS + 1
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "three"})[1]["lead"], "away")
        # A business with no lead configured (no lead token) never waits, even just after a restart.
        self.port.lead_dir = self.dir.name if hasattr(self, "dir") else "/nonexistent-lead-dir"
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "four"})[1]["lead"], "away", "no lead token: away")
        self.port.lead_dir = ""
        other = broker.LeadQueue()
        self.assertEqual(other.heard("example", 1000.0), "unknown")
        other.hear("someone-else", 1000.0)
        self.assertEqual(other.heard("example", 1000.0 + broker.LEAD_AWAY_SECONDS + 1), "away", "another business's lead is not this one's")

    def test_an_ask_opens_a_request_on_the_grants_session(self):
        grant = self.grant(run_id="555", run_attempt="1")
        status, answer = self.call("POST", "/v1/session/ask", grant, ASK)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer, {"status": "appended", "request_id": "req_" + "a" * 25 + "1", "short_id": "Q-1", "lead": "away"},
                         "no lead queue on this port: the question does not wait")
        call = self.store.calls[-1]
        self.assertEqual((call["method"], call["url"]), ("POST", APPEND))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {GHOST_TOKEN}", "the ghost writer's token")
        self.assertEqual((call["headers"]["Session-Tenant"], call["headers"]["Session-Anchor"]), ("example", ANCHOR))
        event = json.loads(call["body"])
        self.assertEqual(sorted(event), ["events", "schema"])
        event = event["events"][0]
        self.assertEqual(event["type"], "request.opened")
        self.assertEqual(event["session"], {"anchor": ANCHOR, "kind": "fleet_task"})
        self.assertEqual(event["actor"], {"kind": "ghost", "id": "run-555.1"})
        self.assertEqual(event["source"], {"adapter": "ghost", "key": "run/555.1/soundtrack"})
        self.assertEqual(event["class"], "work")
        payload = event["payload"]
        self.assertEqual(payload["expires_at"], broker._utc(NOW + 3600), "the broker computes it from expires_in")
        self.assertEqual(payload["run_id"], 555)
        self.assertNotIn("expires_in", payload)
        self.assertNotIn("key", payload)
        for name in ("category", "question", "scope", "options", "recommendation", "why", "continue"):
            self.assertEqual(payload[name], ASK[name], name)

    def test_a_report_is_a_ghost_report(self):
        grant = self.grant(run_id="555", run_attempt="1")
        body = {"key": "tests-green", "text": "The parser tests pass now.", "refs": [{"kind": "url", "ref": "https://example.org/x"}]}
        self.assertEqual(self.call("POST", "/v1/session/report", grant, body), (200, {"status": "appended"}))
        event = self.store.appended()[-1]
        self.assertEqual((event["type"], event["source"]["key"]), ("ghost.report", "run/555.1/tests-green"))
        self.assertEqual(event["payload"], {"text": body["text"], "refs": body["refs"], "run_id": 555})

    def test_a_tag_is_a_tag_made(self):
        """A ghost tags a founder (docs/sessions.md, "Tags"): the store
        checks the shape and tells them."""
        grant = self.grant(run_id="555", run_attempt="1")
        body = {"key": "tag-1", "whom": {"kind": "person", "id": "Nick"}, "on": {"kind": "ticket", "ref": "app#7"}, "why": "Yours to decide."}
        self.assertEqual(self.call("POST", "/v1/session/tag", grant, body), (200, {"status": "appended"}))
        event = self.store.appended()[-1]
        self.assertEqual((event["type"], event["source"]["key"]), ("tag.made", "run/555.1/tag-1"))
        self.assertEqual(event["payload"], {"whom": body["whom"], "on": body["on"], "why": body["why"], "run_id": 555})
        self.assertEqual(self.call("POST", "/v1/session/tag", grant, {"key": "tag-2", "text": "no"})[0], 400)

    def test_a_task_grant_writes_to_a_tasks_session(self):
        grant = self.grant()
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "r1", "text": "Done."})[0], 200)
        self.assertEqual(self.store.appended()[-1]["session"], {"anchor": ANCHOR, "kind": "fleet_task"})

    def test_a_scheduled_jobs_grant_writes_to_its_schedules_session(self):
        """The shift doctor (docs/shift-doctor.md): purpose `schedule`, the
        session of its schedule's issue in the control repository."""
        self.broker.ghost_sessions.config = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"],
                                                                  {"example": ("author", "schedule")})
        schedule = test_broker.SCHEDULE
        ticket = self.session_ticket(purpose="schedule", workflow_ref=schedule, job_workflow_ref=schedule)
        status, answer = self.redeem(ticket)
        self.assertEqual(status, 200)
        grant = answer["session"]["grant"]
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "doctor-1", "text": "New: a lane queues jobs."})[0], 200)
        self.assertEqual(self.store.appended()[-1]["session"], {"anchor": ANCHOR, "kind": "schedule"})

    def test_a_local_scheduled_jobs_grant_is_a_schedules_too(self):
        """A job on the lab's or the gateway's model (purpose `schedule-local`,
        the highlights job's) is a scheduled job as much as one on Claude: its
        schedule's session, and the highlights' route, which only a job's
        grant may use. Until 2026-12-10 its grant was a task's, and every
        progress-highlights run was refused with 403 (GS-522)."""
        settings = config_with()
        example = settings["businesses"]["example"]
        example["workflows"] = dict(example["workflows"], **{".github/workflows/schedule.yml": ["schedule", "schedule-local"]})
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker.settings = self.settings
        with open(os.path.join(self.dir.name, "example", "gateway_key"), "w", encoding="ascii") as handle:
            handle.write("sk-gateway-" + "d" * 32 + "\n")
        self.broker.ghost_sessions.config = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"],
                                                                  {"example": ("author", "schedule", "schedule-local")})
        schedule = test_broker.SCHEDULE
        ticket = self.session_ticket(purpose="schedule-local", workflow_ref=schedule, job_workflow_ref=schedule)
        status, answer = self.redeem(ticket)
        self.assertEqual(status, 200, answer)
        self.assertIn("gateway_key", answer)
        grant = answer["session"]["grant"]
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "local-1", "text": "Highlights written."})[0], 200)
        self.assertEqual(self.store.appended()[-1]["session"], {"anchor": ANCHOR, "kind": "schedule"})
        # The highlights' route takes it to the store (a lab without Progress: 404, not the broker's 403).
        self.store.status = 404
        status, _said = self.call("POST", "/v1/session/progress", grant, {})
        self.assertEqual(status, 404)
        self.assertTrue(self.store.calls[-1]["url"].endswith("/v1/ghost/progress"))
        self.assertNotIn("for_a_scheduled_job_only", [line.get("reason") for line in self.lines])

    def test_bodies_are_held_to_their_keys_and_shapes(self):
        grant = self.grant()
        bad_asks = [{**ASK, "session": {"anchor": OTHER}}, {**ASK, "anchor": OTHER}, {**ASK, "tenant": "globex"}, {**ASK, "expires_at": "2030-01-01T00:00:00Z"},
                    {**ASK, "request_id": "req_x"}, {k: v for k, v in ASK.items() if k != "key"}, {**ASK, "key": "Upper"}, {**ASK, "key": "a/b"},
                    {**ASK, "key": "x" * 65}, {**ASK, "expires_in": 59}, {**ASK, "expires_in": 604801}, {**ASK, "expires_in": True},
                    {**ASK, "expires_in": "3600"}, {k: v for k, v in ASK.items() if k != "expires_in"}]
        for body in bad_asks:
            self.assertEqual(self.call("POST", "/v1/session/ask", grant, body)[0], 400, body)
        for raw in (b"", b"[]", b"not json", b'{"key":"a","key":"b"}', json.dumps({"key": "a", "text": [[[[[[[["deep"]]]]]]]]}).encode()):
            self.assertEqual(self.call("POST", "/v1/session/report", grant, raw)[0], 400, raw)
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "a", "text": "hi", "type": "request.answered"})[0], 400)
        self.assertEqual(self.store.calls, [], "nothing reached the store")

    def test_a_retry_sends_the_same_event_so_the_expiry_does_not_move(self):
        grant = self.grant()
        first = self.call("POST", "/v1/session/ask", grant, ASK)
        self.now += 600
        again = self.call("POST", "/v1/session/ask", grant, dict(reversed(list(ASK.items()))))
        self.assertEqual(again, (200, {**first[1], "status": "duplicate"}))
        bodies = [call["body"] for call in self.store.calls]
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[0], bodies[1], "byte for byte the first event: its times and its expiry")
        self.assertEqual(self.call("GET", "/v1/session/grant", grant)[1]["asks"]["used"], 1, "a retry is not another ask")

    def test_the_same_key_with_other_content_is_a_conflict(self):
        grant = self.grant()
        self.call("POST", "/v1/session/ask", grant, ASK)
        status, answer = self.call("POST", "/v1/session/ask", grant, {**ASK, "question": "Which font?"})
        self.assertEqual((status, answer["reason"]), (409, "key_used_for_other_content"))
        status, answer = self.call("POST", "/v1/session/report", grant, {"key": ASK["key"], "text": "x"})
        self.assertEqual((status, answer["reason"]), (409, "key_used_for_other_content"), "one key, one event, across routes")
        self.assertEqual(len(self.store.calls), 1)

    def test_limits_per_grant(self):
        grant = self.grant()
        for index in range(broker.MAX_SESSION_ASKS):
            self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": f"q{index}"})[0], 200, index)
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "q0"})[0], 200, "a retry still goes through")
        status, answer = self.call("POST", "/v1/session/ask", grant, {**ASK, "key": "one-more"})
        self.assertEqual((status, answer["reason"], answer["max"]), (429, "ask_limit", 20))
        for index in range(broker.MAX_SESSION_REPORTS):
            self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": f"r{index}", "text": "step"})[0], 200, index)
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "one-more-report", "text": "step"})[0], 429)
        other = self.grant(run_id="999")
        self.assertEqual(self.call("POST", "/v1/session/ask", other, {**ASK, "key": "one-more"})[0], 200, "another run has its own limits")

    def test_the_stores_reason_reaches_the_ghost_as_it_is(self):
        # 2026-12-02: the store refused an option's label as too long
        # (`payload.options[].label_too_long`) and the ghost was told only "refused".
        self.store.refuse = "payload.options[].label_too_long"
        status, answer = self.call("POST", "/v1/session/ask", self.grant(), {**ASK, "key": "sandbox-snapshot-gate"})
        self.assertEqual((status, answer), (400, {"error": "refused", "reason": "payload.options[].label_too_long"}))
        self.assertEqual(self.lines[-1]["reason"], "store:payload.options[].label_too_long", "and to the record")

    def test_the_broker_approves_nothing_and_passes_reserved_asks_to_the_store(self):
        grant = self.grant()
        reserved = {**ASK, "key": "licence", "category": "money", "cost": {"amount_minor": 2400, "currency": "USD"},
                    "eligible": {"roles": ["owner", "member"], "subs": []}}
        self.store.refuse = "reserved_refuses_choose"
        status, answer = self.call("POST", "/v1/session/ask", grant, reserved)
        self.assertEqual((status, answer), (400, {"error": "refused", "reason": "reserved_refuses_choose"}))
        sent = self.store.appended()[-1]["payload"]
        self.assertEqual((sent["category"], sent["eligible"], sent["options"]), ("money", reserved["eligible"], OPTIONS), "sent as asked, never changed")
        # The store refused it: the key is free again for a corrected ask.
        self.store.refuse = None
        fixed = {**reserved, "options": [{"id": "owner", "label": "I'll buy it", "effect": "the owner buys it", "kind": "owner_does_it"},
                                         {"id": "skip", "label": "Skip it", "effect": "no licence", "kind": "decline"}]}
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, fixed)[0], 200)
        self.assertNotIn("answer", json.dumps([c["url"] for c in self.store.calls]), "no route of the broker answers anything")


class Isolation(SessionCase):
    """Acceptance 9 of slice 2: a grant bound to anchor A cannot write to session B."""

    def test_a_grant_writes_only_its_own_session(self):
        one, two = self.grant(anchor=ANCHOR, run_id="11"), self.grant(anchor=OTHER, run_id="12")
        self.assertEqual(self.call("POST", "/v1/session/ask", one, ASK)[0], 200)
        self.assertEqual(self.call("POST", "/v1/session/ask", two, ASK)[0], 200)
        first, second = self.store.calls
        self.assertEqual((first["headers"]["Session-Anchor"], json.loads(first["body"])["events"][0]["session"]["anchor"]), (ANCHOR, ANCHOR))
        self.assertEqual((second["headers"]["Session-Anchor"], json.loads(second["body"])["events"][0]["session"]["anchor"]), (OTHER, OTHER))
        # Nothing the shell sends can name another session: the body has no
        # such key, and the store refuses an event for any anchor but the header's.
        for body in ({**ASK, "key": "b", "session": {"anchor": OTHER, "kind": "fleet_task"}}, {**ASK, "key": "b", "anchor": OTHER},
                     {**ASK, "key": "b", "session_id": "ses_" + "a" * 26}):
            self.assertEqual(self.call("POST", "/v1/session/ask", one, body)[0], 400)
        for headers in ({"session-anchor": OTHER}, {"session-tenant": "empty"}):
            self.port.handle("POST", "/v1/session/report", {"authorization": f"Bearer {one}", **headers}, "", json.dumps({"key": "c", "text": "x"}).encode())
            self.assertEqual((self.store.calls[-1]["headers"]["Session-Anchor"], self.store.calls[-1]["headers"]["Session-Tenant"]), (ANCHOR, "example"))

    def test_the_inbox_is_the_grants_session(self):
        grant = self.grant(anchor=OTHER)
        self.call("GET", "/v1/session/inbox", grant)
        self.assertEqual(self.store.calls[-1]["headers"]["Session-Anchor"], OTHER)

    def test_the_stores_refusal_of_another_anchor_reaches_the_shell(self):
        grant = self.grant()
        self.store.refuse = "anchor_not_for_this_grant"
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), (400, {"error": "refused", "reason": "anchor_not_for_this_grant"}))


class Store(SessionCase):
    def test_with_the_store_down_ask_answers_503_and_the_retry_is_the_same_event(self):
        """Acceptance 8 of slice 2: the ghost holds the step, and asks again later."""
        grant = self.grant()
        self.store.down = True
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), broker.UNAVAILABLE)
        self.assertEqual(self.session_line()["decision"], "unavailable")
        self.store.down = False
        self.now += 300
        status, answer = self.call("POST", "/v1/session/ask", grant, ASK)
        self.assertEqual((status, answer["status"]), (200, "appended"))
        self.assertEqual(self.store.calls[0]["body"], self.store.calls[1]["body"])

    def test_a_store_that_says_503_or_fails_is_503_or_502(self):
        grant = self.grant()
        self.store.status = 503
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), broker.UNAVAILABLE)
        self.assertEqual(self.call("GET", "/v1/session/inbox?wait=0", grant), broker.UNAVAILABLE)
        self.store.status = 500
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "a", "text": "x"})[0], 502)

    def test_a_store_refusal_is_a_4xx_with_its_word(self):
        grant = self.grant()
        self.store.status = 403
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), (403, {"error": "refused", "reason": "forbidden"}))
        self.store.status = 400
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "a", "text": "x"}), (400, {"error": "refused", "reason": "bad_request"}))

    def test_without_the_ghost_token_nothing_is_sent(self):
        grant = self.grant()
        os.remove(self.ghost_file)
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, ASK), broker.UNAVAILABLE)
        self.assertEqual(self.session_line()["reason"], "no_ghost_token")
        self.assertEqual(self.store.calls, [])

    def test_the_ghost_token_is_read_on_every_request_and_never_the_relays(self):
        grant = self.grant()
        self.call("POST", "/v1/session/report", grant, {"key": "a", "text": "x"})
        rotated = "h" * 48
        with open(self.ghost_file, "w", encoding="ascii") as handle:
            handle.write(rotated)
        self.store.token = rotated
        self.assertEqual(self.call("POST", "/v1/session/report", grant, {"key": "b", "text": "x"})[0], 200)
        sent = json.dumps([call["headers"] for call in self.store.calls])
        self.assertNotIn(RELAY_TOKEN, sent)
        self.assertNotIn(GHOST_TOKEN, json.dumps(self.lines), "never logged")
        self.assertNotIn(rotated, json.dumps(self.lines), "never logged")

    def test_the_inbox_forwards_to_the_stores_ghost_inbox(self):
        grant = self.grant()
        self.store.inbox = {"resolutions": [{"tenant_seq": 41, "state": "answered", "request_id": "req_x", "short_id": "Q-1", "choice": "house"}], "next": 41}
        status, raw = self.call("GET", "/v1/session/inbox?after=40&wait=25", grant)
        self.assertEqual((status, json.loads(raw)), (200, self.store.inbox))
        call = self.store.calls[-1]
        self.assertEqual((call["method"], call["url"], call["body"]), ("GET", f"{INBOX}?after=40&wait=25", None))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {GHOST_TOKEN}")
        self.assertGreater(call["timeout"], 25, "longer than the store may hold the answer")
        self.assertEqual(self.call("GET", "/v1/session/inbox?after=&wait=", grant)[0], 200)
        self.assertEqual(self.store.calls[-1]["url"], f"{INBOX}?after=0&wait=0")
        for query in ("wait=26", "after=-1", "after=1&after=2", "since=4", "after=x", "after=" + "9" * 20):
            self.assertEqual(self.call("GET", f"/v1/session/inbox?{query}", grant)[0], 400, query)
        self.store.down = True
        self.assertEqual(self.call("GET", "/v1/session/inbox", grant), broker.UNAVAILABLE)


class Listener(SessionCase):
    """The media listener with both grants: small session requests beside the
    heavy slots media had."""

    def test_heavy_slots(self):
        server = broker.Server(("127.0.0.1", 0), self.port, **broker.MEDIA_LIMITS)
        self.addCleanup(server.server_close)
        heavy = broker.MEDIA_LIMITS["heavy_bytes"] + 1
        self.assertTrue(all(server.take_heavy("source-a", 100) for _ in range(50)), "a small body never needs a slot")
        self.assertTrue(server.take_heavy("source-a", heavy))
        self.assertTrue(server.take_heavy("source-a", heavy))
        self.assertFalse(server.take_heavy("source-a", heavy), "two heavy bodies from one address")
        self.assertTrue(server.take_heavy("source-b", heavy))
        self.assertFalse(server.take_heavy("source-c", heavy), "three in all, as media had connections")
        server.leave_heavy("source-a")
        self.assertTrue(server.take_heavy("source-c", heavy))
        self.assertEqual(broker.MEDIA_LIMITS["heavy_connections"], 3)
        self.assertGreater(broker.MEDIA_LIMITS["max_connections"], broker.MEDIA_LIMITS["heavy_connections"])

    def test_over_http(self):
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(MEDIA), {"example", "empty"}), "", send=FakeLab())
        media = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        server = broker.Server(("127.0.0.1", 0), broker.GrantPort(media, self.port), **broker.MEDIA_LIMITS)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        grant = self.grant()

        def request(method, target, body=b"", headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            connection.request(method, target, body=body, headers=headers or {})
            response = connection.getresponse()
            data = response.read()
            connection.close()
            return response.status, data

        status, data = request("POST", "/v1/session/ask", json.dumps(ASK).encode(), {"Authorization": f"Bearer {grant}", "Content-Type": "application/json"})
        self.assertEqual((status, json.loads(data)["short_id"]), (200, "Q-1"))
        status, data = request("GET", "/v1/session/grant", headers={"Authorization": f"Bearer {grant}"})
        self.assertEqual((status, json.loads(data)["asks"]["used"]), (200, 1))
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        connection.putrequest("POST", "/v1/session/report")
        connection.putheader("Authorization", f"Bearer {grant}")
        connection.putheader("Content-Length", str(broker.MAX_SESSION_BODY_BYTES + 1))
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 413)
        connection.close()


if __name__ == "__main__":
    unittest.main()


class Sending(SessionCase):
    """Slice 2b: a ghost's notes to another session of its business, and
    its hook saying a note reached a turn. Information, never an order."""

    NOTE = {"key": "ping-1", "to": "GS-214", "kind": "note", "text": "The schema change is merged; rebase before you push."}

    def test_a_note_goes_to_the_store_as_the_ghost_writer_from_its_own_session(self):
        grant = self.grant(run_id="555", run_attempt="1")
        status, answer = self.call("POST", "/v1/session/send", grant, self.NOTE)
        self.assertEqual((status, answer["status"], answer["state"]), (200, "sent", "queued"), answer)
        (call,) = [c for c in self.store.calls if c["url"] == SEND]
        self.assertEqual((call["headers"]["Session-Tenant"], call["headers"]["Session-Anchor"], call["headers"]["Authorization"]),
                         ("example", ANCHOR, f"Bearer {GHOST_TOKEN}"))
        sent = json.loads(call["body"])
        self.assertEqual((sent["key"], sent["to"]), ("run/555.1/ping-1", "GS-214"))
        self.assertNotIn("expires_in", sent, "without one the store decides: a note to a ghost's work waits for its next run")
        self.assertNotIn("anchor", sent, "the session it comes from is the grant's, never the shell's")
        # A retry is the same request; another body on the key is a conflict.
        self.assertEqual(self.call("POST", "/v1/session/send", grant, self.NOTE)[1]["status"], "duplicate")
        self.assertEqual(self.call("POST", "/v1/session/send", grant, {**self.NOTE, "text": "other"})[0], 409)

    def test_the_other_work_by_its_ticket_and_when_its_ghost_reads_it(self):
        """A ghost names the work it waits on by its ticket or pull request; the store finds the
        ghost on it, and the answer says when that ghost reads it."""
        grant = self.grant(run_id="556", run_attempt="1")
        for n, to in enumerate(("bromigos-org/app#14", "ticket 360", "plane:ticket 360")):
            status, answer = self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": f"t{n}", "to": to, "kind": "ask", "expires_in": 7200})
            self.assertEqual((status, answer["state"], answer["delivery"]["when"]), (200, "queued", "next_run"), answer)
            self.assertIn("next run", answer["delivery"]["say"])
        sent = [json.loads(c["body"]) for c in self.store.calls if c["url"] == SEND]
        self.assertEqual([(s["to"], s["kind"], s["expires_in"]) for s in sent],
                         [("bromigos-org/app#14", "ask", 7200), ("ticket 360", "ask", 7200), ("plane:ticket 360", "ask", 7200)])
        for bad in ("app#14", "bromi-360", "ticket 0", "@builder"):
            self.assertEqual(self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": "bad", "to": bad})[0], 400, bad)

    def test_shapes_limits_and_the_stores_refusals(self):
        grant = self.grant()
        for bad in ({**self.NOTE, "to": "bromigos/GS-1"}, {**self.NOTE, "kind": "order"}, {**self.NOTE, "text": ""}, {**self.NOTE, "text": "x" * 2001},
                    {**self.NOTE, "expires_in": 86401}, {**self.NOTE, "reply_to": "msg_x"}, {**self.NOTE, "tenant": "other"}, {**self.NOTE, "key": "Bad Key"}):
            self.assertEqual(self.call("POST", "/v1/session/send", grant, bad)[0], 400, bad)
        status, answer = self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": "far", "to": "ses_" + "9" * 26})
        self.assertEqual((status, answer["reason"]), (404, "not_found"), "another company's session: the store's 404, no more")
        self.store.refuse = "round_cap"
        status, answer = self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": "hop4"})
        self.assertEqual((status, answer["reason"]), (409, "round_cap"))
        self.store.refuse = None
        for index in range(broker.MAX_SESSION_SENDS - 2):  # the two refused above still count
            self.assertEqual(self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": f"n{index}"})[0], 200, index)
        status, answer = self.call("POST", "/v1/session/send", grant, {**self.NOTE, "key": "one-more"})
        self.assertEqual((status, answer["reason"], answer["max"]), (429, "send_limit", 30))
        self.store.down = True
        self.assertEqual(self.call("POST", "/v1/session/send", self.grant(run_id="777"), self.NOTE), broker.UNAVAILABLE)

    def test_delivered(self):
        grant = self.grant()
        message = "msg_" + "d" * 26
        status, answer = self.call("POST", f"/v1/session/notes/{message}/delivered", grant)
        self.assertEqual((status, answer["state"]), (200, "delivered"))
        (call,) = [c for c in self.store.calls if c["url"].startswith(NOTES)]
        self.assertEqual((call["url"], call["headers"]["Session-Anchor"]), (f"{NOTES}{message}/delivered", ANCHOR))
        self.assertEqual(self.call("POST", f"/v1/session/notes/{message}/delivered", "B" * 43), broker.FORBIDDEN)


class TickNotes(SessionCase):
    """POST /v1/sessions/notes (docs/sessions.md, "Ghost-to-ghost messages"):
    the tick's identity only; each note into the receiver's mailbox as a
    note from the sender's session, by the store's own messages route, keyed
    by the sending run so that the store keeps each once."""

    NOTE = {"run": "9100", "key": "msg.1", "anchor": ANCHOR, "to": "ses_" + "a" * 26, "text": "question from Redline about ACME-7: does it?"}

    def notes(self, notes, token=None):
        body = notes if isinstance(notes, bytes) else json.dumps({"notes": notes}).encode()
        return self.broker.handle("POST", "/v1/sessions/notes", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def test_a_note_from_the_senders_session_and_once(self):
        status, answer = self.notes([self.NOTE])
        self.assertEqual((status, answer["results"]), (200, [{"run": "9100", "key": "msg.1", "result": "sent", "why": "queued"}]))
        call = self.store.calls[-1]
        self.assertEqual((call["url"], call["headers"]["Session-Anchor"], call["headers"]["Session-Tenant"]), (SEND, ANCHOR, "example"))
        sent = json.loads(call["body"])
        self.assertEqual((sent["key"], sent["to"], sent["kind"], sent["text"]), ("run/9100.1/msg.1", self.NOTE["to"], "note", self.NOTE["text"]))
        self.assertEqual(self.notes([self.NOTE])[1]["results"][0]["result"], "present", "the store keeps each key once")

    def test_only_the_ticks_identity_and_a_strict_body(self):
        self.assertEqual(self.notes([self.NOTE], token=sign(claims())), (403, {"error": "forbidden"}))
        for bad in ([], [dict(self.NOTE, kind="ask")], [dict(self.NOTE, anchor="x")], [dict(self.NOTE, to="me")], [dict(self.NOTE, run="x")],
                    [dict(self.NOTE, text="x" * 601)], [self.NOTE, self.NOTE], [self.NOTE] * 11):
            self.assertEqual(self.notes(bad)[0], 400, bad)
        self.assertFalse([c for c in self.store.calls if c["url"] == SEND])

    def test_a_refusal_is_failed(self):
        status, answer = self.notes([dict(self.NOTE, to="ses_" + "9" * 26)])
        self.assertEqual((status, answer["results"][0]["result"]), (200, "failed"))
