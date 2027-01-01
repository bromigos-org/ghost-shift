import json
import unittest

from test_lead import Base, Server
import lead


class GhostCoordination(Base):
    def setUp(self):
        super().setUp()
        self.request_number = 0

    def ask(self, receipt):
        self.request_number += 1
        server = Server(self, lambda method, path, body: (200, json.dumps(receipt).encode(), "application/json"))
        app = self.make(lead.parse_settings(json.dumps(self.settings_dict(
            sessions_url=server.url, sessions_token_file=self.settings.broker_token_file))))
        return app.intake({"text": "Nudge them", "ref": f"$receipt-{self.request_number}", "provenance": "owner_verified", "channel": "brodec-dm",
                           "received_at": "2026-12-03T20:00:00Z"})

    def test_malformed_receipts_never_claim_coordination(self):
        for rows in ([None], [{"http_status": 200}], [{"http_status": 200, "state": "queued", "message_id": "m1", "delivery": "now"}],
                     [{"http_status": 200, "state": "queued", "message_id": "m1", "delivery": {"when": "unknown"}}]):
            with self.subTest(rows=rows):
                answer = self.ask({"schema": 1, "command_id": "a" * 64, "receipts": rows, "recipients": 1,
                                   "counts": dict(active=1, next_run=0, pending=0, ended=0, refused=0, inactive=0)})
                self.assertEqual(answer["outcome"], "kept")
        self.assertEqual(self.gateway.seen, [])
        self.assertEqual(self.broker.seen, [])

    def test_held_and_refused_messages_are_not_counted_as_delivered(self):
        rows = [{"http_status": 200, "state": "held", "delivery": {"when": "now"}},
                {"http_status": 409, "error": "not_enabled"}, {"http_status": 200, "state": "expired"}]
        answer = self.ask({"schema": 1, "command_id": "a" * 64, "receipts": rows, "recipients": 114,
                           "counts": dict(active=0, next_run=0, pending=111, ended=0, refused=2, inactive=1)})
        self.assertEqual(answer["outcome"], "coordinated")
        self.assertIn("0 active recipients", answer["line"])
        self.assertIn("0 queued for their next run", answer["line"])
        self.assertIn("2 held or refused", answer["line"])
        self.assertIn("1 no longer deliverable", answer["line"])
        self.assertIn("111 awaiting delivery", answer["line"])


class Restart(Base):
    """A founder's "restart GS-n": the store says which ticket
    that session of this company works on, and one `restart` request goes to
    the broker; the tick does the rest."""

    def setUp(self):
        super().setUp()
        self.asked, self.n = [], 0
        self.store = lambda body: (200, json.dumps({"schema": 1, "session": "GS-41", "ticket": "example-org/app#7"}).encode(), "application/json")

    def say(self, text="restart GS-41", provenance="owner_verified", channel="brodec-dm"):
        self.n += 1

        def answer(method, path, body):
            self.asked.append((method, path, json.loads(body or b"{}")))
            return self.store(body)
        server = Server(self, answer)
        app = self.make(lead.parse_settings(json.dumps(self.settings_dict(sessions_url=server.url, sessions_token_file=self.settings.broker_token_file))))
        return app.intake({"text": text, "ref": f"$restart-{self.n}", "provenance": provenance, "channel": channel, "received_at": "2026-12-03T20:00:00Z"})

    def test_restart_gs_n_asks_the_store_then_leaves_one_request(self):
        answer = self.say("Please restart gs-41.")
        self.assertEqual(answer["outcome"], "starting", answer)
        self.assertIn("Restarting GS-41 (example-org/app#7)", answer["line"])
        self.assertEqual(self.asked, [("POST", "/v1/session/ticket", {"ref": "GS-41"})])
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["decision"], sent["session"], sent["ticket"], sent["repo"], sent["paths"], sent["size"]),
                         ("restart", "restart", "restart", "GS-41", "example-org/app#7", "app", [], 1))
        self.assertRegex(sent["key"], r"^restart/app#7/[0-9]{8}T[0-9]{2}$")
        self.assertEqual(sent["source"]["provenance"], "lead_restart")
        self.assertEqual(self.gateway.seen, [], "no model reads it")

    def test_only_a_founders_verified_message_and_only_this_companys_session(self):
        self.assertEqual(self.say(provenance="member_said")["outcome"], "kept")
        self.assertEqual(self.say(channel="matrix")["outcome"], "kept")
        self.store = lambda body: (404, b'{"error":"not_found"}', "application/json")
        answer = self.say()
        self.assertEqual(answer["outcome"], "kept")
        self.assertIn("not a ticket's session of this company", answer["line"])
        self.store = lambda body: (200, json.dumps({"schema": 1, "session": "GS-99", "ticket": "example-org/app#7"}).encode(), "application/json")
        self.assertEqual(self.say()["outcome"], "kept", "an answer about another session")
        self.assertEqual(self.taken, [])

    def test_other_words_are_not_a_restart(self):
        self.assertIsNone(lead.ghostcoord.restart(self.make(), lead.Job("a" * 32, "restart the whole lab please", "owner_verified", "brodec-dm", "$x",
                                                                         "2026-12-03T20:00:00Z")))


if __name__ == "__main__":
    unittest.main()
