"""The lead's poll of the session store's answers (lead/resolutions.py;
docs/lead.md, "Answers to requests"): a copy of every answer in the log,
one start request for an answer that says to carry on, never two, the
owner's and a member's provenance apart, a cursor that survives a restart,
and a store or a broker that is away waited for, never crashed on.

The store and the broker are stand-in HTTP servers on 127.0.0.1, as in
test_lead.py.

    python3 -m unittest discover -s lead/tests -v
"""

import base64
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import lead  # noqa: E402
import resolutions  # noqa: E402
from test_lead import Base, Server  # noqa: E402

try:  # Only where it is installed (the broker's tests have it; the lead's image does not).
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:  # pragma: no cover
    Ed25519PrivateKey = None

WRITER_TOKEN = "writer-token-" + "w" * 40
REQ = "req_" + "0123456789abcdefghjkmnpqrs"
SES = "ses_" + "0123456789abcdefghjkmnpqrs"
SIG = "ed25519:" + "A" * 86 + "=="
ORIGINAL = "e" * 32  # a start request of the lead's own, in its log
NOW = "2027-01-15T07:58:00Z"  # two minutes before the tests' clock


def answer(seq, option_kind="choose", role="owner", anchor=f"lead:{ORIGINAL}", issue="example-org/app#12", category="direction", carry_on=True,
           request_id=REQ, version=2, tenant="example-co", answered_at=NOW, note="Use the house track, please.", sig=SIG, **more) -> dict:
    """One item of GET /v1/resolutions (docs/sessions.md)."""
    resolution = {"v": 1, "tenant": tenant, "request_id": request_id, "short_id": "Q-41", "version": version, "choice": "house",
                  "option_kind": option_kind, "answered_by": "sub-1234", "role": role, "via": "phone", "device": "pixel-9", "answered_at": answered_at,
                  "event": {"session_id": SES, "seq": 57}, **more}
    return {"tenant_seq": seq, "resolution": resolution, "sig": sig, "note": note,
            "request": {"request_id": request_id, "short_id": "Q-41", "session_id": SES, "short_session": "GS-214", "anchor": anchor, "issue": issue,
                        "category": category, "continue": carry_on, "choice_label": "House track"}}


class Answers(Base):
    def setUp(self):
        super().setUp()
        self.store_items = []
        self.store_status = 200
        self.store_raw = None
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write(WRITER_TOKEN + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.write_original()
        self.lead = self.make()

    def write_original(self):
        """The outcome line the lead wrote when it left its own request."""
        with open(self.settings.log_path, "a", encoding="ascii") as handle:
            handle.write(json.dumps({"event": "outcome", "time": lead.utc(1800000000.0 - 3600), "intake_id": "c" * 32, "outcome": "starting",
                                     "line": "Starting: ...", "request_id": ORIGINAL, "repo": "app", "kind": "fix", "agreement": "agreed",
                                     "paths": ["src/parser.py", "tests/test_parser.py"], "title": "Fix the parser on empty input", "size": 30}) + "\n")

    def answer_store(self, method, path, body):
        if not path.startswith("/v1/resolutions?") or method != "GET":
            return 404, b"{}", "application/json"
        if self.store_status != 200:
            return self.store_status, b'{"error":{"code":"unavailable","message":"x"}}', "application/json"
        if self.store_raw is not None:
            return 200, self.store_raw, "application/json"
        query = dict(part.split("=", 1) for part in path.split("?", 1)[1].split("&"))
        after, limit = int(query["after"]), int(query["limit"])
        page = [item for item in self.store_items if item["tenant_seq"] > after][:limit]
        return 200, json.dumps({"schema": 1, "resolutions": page, "next": page[-1]["tenant_seq"] if page else after}).encode(), "application/json"

    def poll(self, answers=None):
        return (answers or self.lead.answers).poll()

    def entries(self, event):
        return [e for e in self.log_entries() if e.get("event") == event]

    def cursor(self):
        with open(self.settings.resolutions_cursor_path, encoding="ascii") as handle:
            return json.load(handle)["after"]


class Copies(Answers):
    def test_every_answer_is_copied_whatever_its_kind(self):
        self.store_items = [answer(3, "choose"), answer(5, "decline", request_id="req_" + "1" * 26), answer(8, "owner_does_it", request_id="req_" + "2" * 26),
                            answer(9, "alternative", request_id="req_" + "3" * 26, carry_on=False)]
        self.assertEqual(self.poll(), "done")
        copies = self.entries("resolution")
        self.assertEqual([c["tenant_seq"] for c in copies], [3, 5, 8, 9])
        for copy, item in zip(copies, self.store_items):
            self.assertEqual((copy["resolution"], copy["sig"], copy["note"], copy["about"]), (item["resolution"], item["sig"], item["note"], item["request"]))
            self.assertEqual((copy["request"], copy["version"]), (item["resolution"]["request_id"], 2))
        # One JSON line each in the log, and each answer's outcome after it.
        self.assertEqual([(a["tenant_seq"], a["outcome"], a["why"]) for a in self.entries("answer")],
                         [(3, "filed", "queued"), (5, "nothing", "decline"), (8, "nothing", "owner_does_it"), (9, "nothing", "no_follow_up")])
        self.assertEqual(self.store.seen[-1]["authorization"], f"Bearer {WRITER_TOKEN}")

    def test_another_businesss_answer_is_copied_and_starts_nothing(self):
        self.store_items = [answer(1, tenant="other-co")]
        self.poll()
        self.assertEqual(len(self.entries("resolution")), 1)
        self.assertEqual((self.entries("answer")[0]["outcome"], self.taken), ("not_ours", []))


class Files(Answers):
    def test_an_owners_choice_in_the_leads_own_session_reuses_its_request(self):
        self.store_items = [answer(4)]
        self.poll()
        (start,) = self.taken
        self.assertEqual(start["request_id"], resolutions.start_request_id("example-co", REQ, 2))
        self.assertEqual((start["business"], start["kind"], start["repo"], start["paths"], start["size"], start["agreement"]),
                         ("example-co", "fix", "app", ["src/parser.py", "tests/test_parser.py"], 30, "agreed"))
        self.assertEqual(start["source"], {"intake_id": resolutions.answer_intake_id("example-co", REQ), "provenance": "request_answer_owner",
                                           "quote": "Q-41: House track"})
        self.assertEqual(start["title"], "Q-41: House track (Fix the parser on empty input)")
        self.assertEqual((start["resolution"], start["sig"]), (self.store_items[0]["resolution"], SIG), "the signed resolution, unchanged")
        self.assertEqual(start["decided_at"], NOW)
        for part in ("## Goal", f"the lead's request {ORIGINAL}", "## The answer", "Q-41 (" + REQ + "), version 2, category `direction`",
                     "Chosen: `house` (choose): House track.", "Answered by the owner on the phone at " + NOW, "Their note: Use the house track, please.",
                     f"Session: GS-214 ({SES}, event 57).", "This change may touch only: `src/parser.py`, `tests/test_parser.py`.", "About 30 changed lines."):
            self.assertIn(part, start["body"])
        self.assertNotIn("sub-1234", start["body"], "the account id is not written into the brief")
        (logged,) = self.entries("answer")
        self.assertEqual((logged["outcome"], logged["start_request"], logged["provenance"], logged["repo"], logged["kind"], logged["broker"]),
                         ("filed", start["request_id"], "request_answer_owner", "app", "fix", "queued"))

    def test_a_members_answer_is_a_members(self):
        self.store_items = [answer(4, role="member", option_kind="alternative")]
        self.poll()
        self.assertEqual(self.taken[0]["source"]["provenance"], "request_answer_member")
        self.assertIn("Answered by a member", self.taken[0]["body"])

    def test_decline_and_owner_does_it_start_nothing(self):
        for n, kind in enumerate(("decline", "owner_does_it"), 1):
            self.store_items.append(answer(n, kind, request_id=f"req_{str(n) * 26}"))
        self.store_items.append(answer(3, "choose", carry_on=False, request_id="req_" + "3" * 26))
        self.poll()
        self.assertEqual(self.taken, [])
        self.assertEqual([a["outcome"] for a in self.entries("answer")], ["nothing"] * 3)

    def test_a_session_the_lead_did_not_start_files_a_follow_up_a_person_starts(self):
        self.store_items = [answer(4, anchor="github:123456#12", issue="example-org/site#12")]
        self.poll()
        (start,) = self.taken
        self.assertEqual((start["kind"], start["repo"], start["paths"], start["size"]), ("follow-up", "site", [], 400))
        self.assertEqual(start["title"], "Q-41: House track (example-org/site#12)")
        self.assertIn("No paths are declared: a person decides what it may touch.", start["body"])
        # The lead's own anchor, but a request the log does not hold: the same.
        self.store_items.append(answer(6, anchor="lead:" + "f" * 32, request_id="req_" + "6" * 26))
        self.poll()
        self.assertEqual((self.taken[1]["kind"], self.taken[1]["repo"]), ("follow-up", "app"))

    def test_a_reserved_request_is_followed_only_by_a_person(self):
        self.store_items = [answer(4, "alternative", category="money")]
        self.poll()
        self.assertEqual((self.taken[0]["kind"], self.taken[0]["repo"], self.taken[0]["paths"]), ("follow-up", "app", ["src/parser.py", "tests/test_parser.py"]))

    def test_no_repository_files_nothing(self):
        self.store_items = [answer(4, anchor="assistant:vector", issue=None)]
        self.poll()
        self.assertEqual((self.taken, self.entries("answer")[0]["outcome"], self.entries("answer")[0]["why"]), ([], "unfiled", "no_repository"))

    def test_the_request_passes_the_planners_check(self):
        """What the lead sends is a request policy.py takes (and the broker,
        where its dependencies are installed)."""
        scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts")
        sys.path.insert(0, scripts)
        from agentlib import policy

        self.store_items = [answer(4), answer(5, role="member", anchor="github:1#2", request_id="req_" + "5" * 26, relayed_by="bridge")]
        self.poll()
        for start in self.taken:
            self.assertEqual(policy.parse_request(json.loads(json.dumps(start))), start)
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(scripts), "broker"))
            import broker
        except ImportError:
            return
        for start in self.taken:
            self.assertEqual(broker.parse_lead_request(json.dumps(start).encode(), "example-co"), start)


class OnceOnly(Answers):
    def test_a_second_poll_files_nothing_again(self):
        self.store_items = [answer(4)]
        self.poll()
        self.assertEqual(self.cursor(), 4)
        self.assertEqual(self.poll(), "empty")
        self.assertIn("after=4&", self.store.seen[-1]["path"])
        self.assertEqual(len(self.taken), 1)

    def test_a_restart_keeps_the_cursor(self):
        self.store_items = [answer(4)]
        self.poll()
        restarted = self.make()
        self.assertFalse(restarted.answers.cursor.fresh)
        self.store_items.append(answer(7, request_id="req_" + "7" * 26))
        self.poll(restarted.answers)
        self.assertIn("after=4&", self.store.seen[-1]["path"])
        self.assertEqual([t["request_id"] for t in self.taken], [resolutions.start_request_id("example-co", r, 2) for r in (REQ, "req_" + "7" * 26)])

    def test_a_lost_cursor_files_nothing_twice(self):
        self.store_items = [answer(4), answer(5, "decline", request_id="req_" + "5" * 26)]
        self.poll()
        os.remove(self.settings.resolutions_cursor_path)
        again = self.make()
        self.assertTrue(again.answers.cursor.fresh)
        self.poll(again.answers)
        self.assertEqual(len(self.taken), 1, "the log says it was handled")
        self.assertEqual(len(self.entries("resolution")), 2, "and copied: not copied again")
        self.assertEqual(self.cursor(), 5)

    def test_a_lost_cursor_and_log_file_the_same_id(self):
        """Even with nothing left of the lead's volume, the same answer is
        the same request id: the broker takes it once, and the tick answers
        an id in its Lead ledger as recorded."""
        self.store_items = [answer(4)]
        self.poll()
        os.remove(self.settings.resolutions_cursor_path)
        os.remove(self.settings.log_path)
        self.poll(self.make().answers)
        self.assertEqual(len(self.taken), 2)
        self.assertEqual(self.taken[0]["request_id"], self.taken[1]["request_id"])
        self.assertEqual(self.taken[0]["source"]["intake_id"], self.taken[1]["source"]["intake_id"])

    def test_a_fresh_start_does_not_file_old_answers(self):
        os.remove(self.settings.log_path)
        fresh = self.make()
        self.store_items = [answer(2, answered_at="2027-01-10T08:00:00Z"), answer(4, request_id="req_" + "4" * 26, anchor="github:1#2")]
        self.poll(fresh.answers)
        self.assertEqual([a["outcome"] for a in self.entries("answer")], ["too_old", "filed"])
        self.assertEqual(len(self.entries("resolution")), 2, "both copied")
        # With a cursor, an old answer is filed: it is one this lead had not
        # read yet, not history.
        later = self.make()
        self.store_items.append(answer(6, request_id="req_" + "6" * 26, answered_at="2027-01-10T08:00:00Z", anchor="github:1#2"))
        self.poll(later.answers)
        self.assertEqual(self.entries("answer")[-1]["outcome"], "filed")


class Away(Answers):
    def test_a_store_that_is_down_is_waited_for(self):
        self.store_items = [answer(4)]
        for status in (503, 500, 404):
            self.store_status = status
            self.assertEqual(self.poll(), "kept")
        self.store.server.shutdown()
        self.store.server.server_close()
        self.assertEqual(self.poll(), "kept")
        self.assertEqual((self.taken, self.entries("resolution")), ([], []))
        self.assertFalse(os.path.exists(self.settings.resolutions_cursor_path))
        self.assertTrue(any(line.find('"resolutions"') >= 0 and '"kept"' in line for line in self.lines))

    def test_a_page_that_is_not_one_is_waited_for(self):
        for raw in (b'{"schema":1,"resolutions":"x","next":0}', b'{"schema":1,"resolutions":[]}', b"not json", b"[]"):
            self.store_raw = raw
            self.assertEqual(self.poll(), "kept", raw)

    def test_no_token_is_waited_for(self):
        os.remove(os.path.join(self.dir.name, "writer"))
        self.store_items = [answer(4)]
        self.assertEqual(self.poll(), "kept")
        self.assertEqual(self.taken, [])

    def test_a_broker_that_is_away_keeps_the_answer_for_the_next_poll(self):
        self.store_items = [answer(4), answer(6, request_id="req_" + "6" * 26)]
        self.broker_status = 503
        self.assertEqual(self.poll(), "kept")
        self.assertFalse(os.path.exists(self.settings.resolutions_cursor_path), "the cursor did not move past it")
        self.assertEqual(len(self.entries("resolution")), 1, "copied once already")
        self.broker_status = 200
        self.assertEqual(self.poll(), "done")
        self.assertEqual(len(self.taken), 2)
        self.assertEqual(len(self.entries("resolution")), 2, "not copied twice")
        self.assertEqual(self.cursor(), 6)

    def test_a_request_the_broker_refuses_is_not_asked_again(self):
        self.store_items = [answer(4)]
        self.broker_status = 400
        self.assertEqual(self.poll(), "done")
        self.assertEqual(self.entries("answer")[0]["outcome"], "not_taken")
        self.assertEqual(self.cursor(), 4)

    def test_the_poll_never_stops_the_lead(self):
        calls = []

        def broken():
            calls.append(1)
            if len(calls) >= 2:
                stop.set()
            raise RuntimeError("boom")

        stop = threading.Event()
        self.lead.answers.poll = broken
        resolutions.MAX_BACKOFF_SECONDS, saved = 0.01, resolutions.MAX_BACKOFF_SECONDS
        self.addCleanup(setattr, resolutions, "MAX_BACKOFF_SECONDS", saved)
        thread = threading.Thread(target=self.lead.answers.run, args=(stop,), daemon=True)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(len(calls), 2, "it polled again after an error")
        self.assertTrue(any('"error"' in line for line in self.lines))


class Settings(Answers):
    def test_the_cursor_lives_beside_the_log(self):
        self.assertEqual(self.settings.resolutions_cursor_path, os.path.join(self.dir.name, "resolutions-cursor.json"))
        moved = lead.parse_settings(json.dumps(self.settings_dict(resolutions_cursor_path="/data/elsewhere.json")))
        self.assertEqual(moved.resolutions_cursor_path, "/data/elsewhere.json")
        with self.assertRaises(lead.SettingsError):
            lead.parse_settings(json.dumps(self.settings_dict(resolutions_cursor_path="relative.json")))

    def test_without_a_store_nothing_is_polled(self):
        plain = self.make(lead.parse_settings(json.dumps(self.settings_dict())))
        self.assertFalse(plain.answers.enabled)

    def test_the_leads_outcome_keeps_what_a_follow_up_reuses(self):
        self.process()
        (outcome,) = [e for e in self.log_entries() if e.get("event") == "outcome" and e.get("request_id") != ORIGINAL]
        self.assertEqual((outcome["title"], outcome["size"]), ("Fix the parser on empty input", 30))
        self.assertIsNotNone(self.lead.answers.record_of(outcome["request_id"]))


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography is not installed here")
class Signature(Answers):
    def test_the_signature_still_checks_after_the_trip(self):
        """The store signs canonical(R); what reaches the broker is R as the
        store sent it, so the signature checks against it there."""
        key = Ed25519PrivateKey.generate()
        item = answer(4, relayed_by="bridge", note="a <note> & `ticks` @someone")
        canonical = json.dumps(item["resolution"], separators=(",", ":"), ensure_ascii=True, sort_keys=True).encode("ascii")
        item["sig"] = "ed25519:" + base64.b64encode(key.sign(b"org.bromigos.sessions.resolution:v1\n" + canonical)).decode("ascii")
        self.store_items = [item]
        self.poll()
        (start,) = self.taken
        arrived = json.dumps(start["resolution"], separators=(",", ":"), ensure_ascii=True, sort_keys=True).encode("ascii")
        key.public_key().verify(base64.b64decode(start["sig"][8:]), b"org.bromigos.sessions.resolution:v1\n" + arrived)


if __name__ == "__main__":
    unittest.main()
