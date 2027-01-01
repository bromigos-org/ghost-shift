"""forgehooks.py: who changed a text on the lab forge, and the ticket events
of a repository that lives there (docs/events.md, "The lab forge's events";
docs/sessions.md, "Who edited what on the lab forge"). The deliveries are
real: what Forgejo 15.0.13 sent an org webhook on 2026-12-22 for each step
named below (forgejo_ticket_webhooks.json, trimmed). No network."""

import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_forge_hooks as H  # noqa: E402
from test_forge_hooks import forgehooks  # noqa: E402

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "forgejo_ticket_webhooks.json"), encoding="utf-8") as _handle:
    REAL = json.load(_handle)
D = forgehooks.digest
AUTHOR, OWNER, WRITER = {"id": 3, "login": "author"}, {"id": 2, "login": "owner"}, {"id": 4, "login": "writer"}
RULES = [{"when": {"type": ["issue.opened", "issue.labeled"]}, "then": ["tick"]}]


class Texts(H.Intake):
    """`H.Intake`'s own tests run here again, beside a store that also takes texts."""

    def setUp(self):
        super().setUp()
        self.rows, self.refuse = [], False
        store, append = self.broker.sessions, self.broker.sessions.send

        def send(url, headers, body, timeout):
            if not url.endswith("/v1/forge/text"):
                return append(url, headers, body, timeout)
            self.assertEqual((url, headers["Session-Tenant"]), ("http://sessions.example:8091/v1/forge/text", "acme"))
            self.rows.append(json.loads(body))
            return (503, b"{}") if self.refuse else (200, b'{"schema": 1, "result": "kept"}')
        store.send = send

    def test_who_wrote_and_who_changed_each_text(self):
        for delivery in REAL:
            self.assertEqual(self.post(delivery)[0], 200)
        comments = sorted({row["comment"] for row in self.rows} - {0})
        self.assertEqual(len(comments), 2)
        said = [(row["number"], comments.index(row["comment"]) + 1 if row["comment"] else 0, row["editor"], row["before"], row["after"]) for row in self.rows]
        self.assertEqual(said, [
            (1, 0, AUTHOR, None, D("first")), (2, 0, AUTHOR, None, D("")),
            (1, 0, OWNER, D("first"), D("first")), (1, 0, OWNER, D("first"), D("first")),        # a label given, and taken
            (1, 0, WRITER, D("first"), D("second")), (1, 0, WRITER, D("second"), D("third")), (1, 0, WRITER, D("third"), D("")),
            (1, 1, AUTHOR, None, D("ready: yes")), (1, 1, WRITER, D("ready: yes"), D("changed")),
            (3, 0, WRITER, None, D("pb")), (3, 0, OWNER, D("pb"), D("pb2")),
            (3, 2, AUTHOR, None, D("hello")), (3, 2, WRITER, D("hello"), D("hello2")),
            (3, 0, OWNER, D("pb2"), D("pb2"))])
        self.assertEqual({row["repo"] for row in self.rows}, {"app"})
        self.assertEqual(len({row["delivery"] for row in self.rows}), len(self.rows))
        self.assertEqual([row.get("text") for row in self.rows if row["number"] == 1], ["first", "first", "first", "second", "third", "", None, None], "a ticket's own words go to the store, no comment's")
        self.assertTrue(all(D(row["text"]) == row["after"] for row in self.rows if "text" in row))
        kept = json.dumps(self.broker.lines) + json.dumps(self.broker.sessions.batches)
        for word in ("second", "ready: yes", "hello", "x.invalid", "noreply"):
            self.assertNotIn(word, kept, word)
        self.assertNotIn("writer", json.dumps(self.broker.lines) + json.dumps(self.broker.sessions.batches), "an account's name is for the store's own table alone")

    def test_the_tickets_events_reach_the_bus(self):
        self.setup(H.registry(dict(H.FORGE, rules=RULES)))
        rang = {}
        for delivery in REAL:
            self.post(delivery)
            rang.setdefault(delivery["body"]["action"], self.rang())
        kinds = [(e["payload"]["type"], e["payload"]["subject"]) for e in self.events()]
        one = "forge/acme/app/issue/1"
        self.assertEqual(kinds, [("issue.opened", one), ("issue.opened", "forge/acme/app/issue/2"), ("issue.labeled", one), ("issue.labeled", one)] + [("issue.edited", one)] * 5
                         + [("comment.created", one), ("issue.closed", one), ("issue.reopened", one), ("pull_request.opened", "forge/acme/app/pull/3"),
                            ("pull_request.edited", "forge/acme/app/pull/3"), ("comment.created", "forge/acme/app/pull/3")])
        self.assertEqual({k: v for k, v in rang.items() if v}, {"opened": rang["opened"], "label_updated": rang["label_updated"]})
        self.assertEqual(self.facts(self.events()[2]), {"repo": "acme/app", "sender": "person", "state": "open"})

    def test_a_ticket_that_closed_lets_its_kept_work_go_once(self):
        self.setup(H.registry(dict(H.FORGE, rules=RULES)))
        told = []
        self.broker.run_chain = types.SimpleNamespace(ticket_closed=lambda *a: told.append(a))
        for delivery in REAL + REAL:
            self.post(delivery)
        self.assertEqual(told, [("acme", "app", "1")], "opened, edited and reopened ones keep it, and so does the same event again")

    def test_never_earlier_than_it_was_heard(self):
        body = json.loads(json.dumps(next(d for d in REAL if "changes" in d["body"] and "body" in d["body"]["changes"])["body"]))
        for said, at in (("2020-01-01T00:00:00Z", H.NOW), ("2026-12-22T10:00:00+02:00", None), ("nonsense", H.NOW), (None, H.NOW)):
            body["issue"]["updated_at"] = said
            row = forgehooks.text_row(body, "forge-" + "0" * 32, H.NOW, "acme")
            self.assertEqual(row["at"], forgehooks._iso(at or max(H.NOW, 1_797_926_400)), said)

    def test_the_words_of_closed_and_deleted_tickets_are_forgotten(self):
        asked, reads = [], []
        lists = {"app": [[{"number": n} for n in range(1, 51)], [{"number": 77}]], "away": None}

        def send(url, headers, body, _timeout):
            asked.append(json.loads(body))
            self.assertEqual((url.rpartition("8091")[2], headers["Session-Tenant"]), ("/v1/forge/texts/forget", "acme"))
            return 200, json.dumps({"schema": 1, "result": "forgotten", "count": 2, "repos": ["app", "away", "gone"]}).encode()

        class There:
            on = staticmethod(lambda business: business == "acme")

            def _read(self, business, path, absent=()):
                reads.append(path)
                repo, _, more = path.removeprefix("/repos/Acme/").partition("/")
                if not more:
                    return (None, "") if repo == "gone" else ({"full_name": repo}, "")
                return (None, "away") if lists[repo] is None else (lists[repo][int(path.rpartition("page=")[2]) - 1], "")
        self.broker.sessions.send = send
        self.broker.egress = mock.Mock(forge=There())
        lines = []
        forgehooks.Forgetter(self.broker, {"acme": "Acme"}, log=lambda **line: lines.append(line), clock=lambda: 0).run_once("acme")
        self.assertEqual([(a["repo"], len(a["open"]), a["before"]) for a in asked],
                         [(None, 0, "1970-01-01T00:00:00Z"), ("app", 51, "1970-01-01T00:00:00Z"), ("gone", 0, "1970-01-01T00:00:00Z")],
                         "a list not read whole forgets nothing; a repository that is gone, all of it")
        self.assertEqual([(line["repo"], line["reason"]) for line in lines], [("app", "closed_or_gone"), ("away", "not_read"), ("gone", "closed_or_gone")])
        asked.clear()
        forgehooks.Forgetter(self.broker, {"other": "Other"}, log=print).run_once("other")
        self.assertEqual(asked, [], "a business with no forge")

    def test_words_too_long_to_keep_stay_behind(self):
        body = json.loads(json.dumps(REAL[0]["body"]))
        for text, goes in (("x" * forgehooks.MOST_TEXT, True), ("x" * (forgehooks.MOST_TEXT + 1), False), ("a\0b", False)):
            body["issue"]["body"] = text
            row = forgehooks.text_row(body, "forge-" + "0" * 32, H.NOW, "acme")
            self.assertEqual(("text" in row, row["after"]), (goes, D(text)), "its digest is kept all the same")

    def test_only_what_lives_there(self):
        body = json.loads(json.dumps(REAL[0]["body"]))
        for name in ("acme-work/app", "other/app", "acme/app/x", None):
            body["repository"]["full_name"] = name
            self.assertIsNone(forgehooks.text_row(body, "forge-" + "0" * 32, H.NOW, "acme"), name)
        body["repository"]["full_name"] = "acme/app"
        self.assertIsNone(forgehooks.text_row(body, "forge-" + "0" * 32, H.NOW, ""))
        for wrong in ({"sender": {"id": 0.5, "login": "x"}}, {"sender": {"id": 4, "login": "a b"}}, {"sender": None}, {"issue": {"number": "1", "body": "x"}},
                      {"issue": {"number": 1, "body": None}}, {"action": "edited"}, {"action": "edited", "changes": {"title": {"from": "x"}}},
                      {"action": "edited", "changes": {"body": {"from": None}}}, {"action": "deleted"}):
            self.assertIsNone(forgehooks.text_row({**body, **wrong}, "forge-" + "0" * 32, H.NOW, "acme"), wrong)

    def test_a_copys_push_is_not_the_companys(self):
        push = json.loads(json.dumps(next(d for d in H.REAL if d["headers"]["x-forgejo-event-type"] == "push")))
        push["body"]["repository"]["full_name"] = "acme/app"
        self.assertEqual(self.post(push), forgehooks.IGNORED)

    def test_a_store_that_does_not_keep_it_is_said(self):
        self.refuse = True
        self.assertEqual(self.post(REAL[0]), forgehooks.AWAY)
        self.assertEqual([line["reason"] for line in self.broker.lines if line.get("event") == "forge_webhook"], ["text_not_kept", "appended"], "the tick is still rung")

    def test_the_digest_is_the_engines(self):
        self.assertEqual(D("second\r\n  \ttab \u00e9"), __import__("hashlib").sha256("second\r\n  \ttab \u00e9".encode()).hexdigest()[:32])


if __name__ == "__main__":
    unittest.main()
