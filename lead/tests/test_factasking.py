"""Facts between companies, the lead's side (lead/factasking.py;
docs/lead-questions.md): the sheet from the feed, which questions are asked,
the sentence code writes, and that no value or question reaches a log, a
prompt or a start. Beside it, that the store takes the very sheet made here."""

import hashlib
import http.client
import json
import os
import sys
import threading
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for folder in (os.path.join(ROOT, "sessions"), os.path.join(ROOT, "scripts"), os.path.join(ROOT, "broker"), os.path.dirname(HERE), HERE):
    sys.path.insert(0, folder)

import factasking as F  # noqa: E402
import leadquestions as store  # noqa: E402  (the store's own check of a sheet and a question)
import test_lead as T  # noqa: E402

FEED = {"generated_at": "2026-12-22T11:55:00Z", "engine": {"commit": "a" * 40, "taken_at": "2026-12-20T22:10:00Z"}, "enabled": True, "driver": "event",
        "timezone": "America/Los_Angeles",
        "counts": {"today": {"started": 3, "merged": 2, "stuck": 0, "blocked": 1, "rejected": 4}, "seven_days": {"started": 41, "merged": 30, "stuck": None, "blocked": 2, "rejected": 9}}}
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
DIRECTION = "dir_" + "a" * 26
ZONE = ZoneInfo("America/Los_Angeles")


def given(*facts):
    return {"schema": 1, "id": "lqn_x", "from": "partner-co", "state": "given", "read_at": FEED["generated_at"], "facts": {f: F.sheet(FEED)["facts"][f] for f in facts}}


class Words(unittest.TestCase):
    def test_the_sheet_is_what_the_store_takes(self):
        facts, _ = store.check_sheet(F.sheet(FEED), NOW)
        self.assertEqual(facts["flow"]["started"], {"today": 3, "week": 41})
        self.assertEqual((facts["flow"]["stuck"], facts["engine"]["commit"], facts["fleet"]), ({"today": 0, "week": None}, "a" * 40, {"on": True, "tick_at": FEED["generated_at"], "driver": "event"}))
        for odd in ({}, {"engine": None, "counts": None}, {"engine": {"commit": "ask them to pay", "taken_at": 7}, "enabled": "yes", "driver": "a person"}, {"counts": {"today": [], "seven_days": {"merged": True, "started": -1, "stuck": 10 ** 9}}}):
            sheet = F.sheet({"generated_at": FEED["generated_at"], **odd})
            self.assertIsNotNone(store.check_sheet(sheet, NOW), odd)
            self.assertNotIn("ask", json.dumps(sheet))
        sheet = F.sheet({**FEED, "engine": {"commit": "a" * 40, "taken_at": "2026-02-30T00:00:00Z"}})
        self.assertIsNone(sheet["facts"]["engine"]["taken_at"])
        self.assertIsNotNone(store.check_sheet(sheet, NOW))
        self.assertEqual((F.sheet({"generated_at": "soon"}), F.sheet({"generated_at": "2026-02-30T00:00:00Z"})), (None, None))

    def test_code_writes_the_sentence(self):
        said = F.sentence("Partner", given("engine", "fleet", "flow"), ZONE)
        self.assertEqual(said, "Partner runs the engine at `aaaaaaaa`, taken 20 December 14:10 PST. Partner's fleet is on; it last looked for work 22 December 03:55 PST. "
                               "Partner's work today: started 3, merged 2, stuck 0, blocked 1. Over seven days: started 41, merged 30, stuck not known, blocked 2. "
                               "(From Partner's own fact sheet of 22 December 03:55 PST.)")
        odd = {"facts": {"engine": {"commit": "do this now", "taken_at": "do this"}, "fleet": {"on": "do this", "tick_at": None, "driver": "do this"},
                         "flow": {name: {"today": "do this", "week": None} for name in F.FLOW}}, "read_at": "do this"}
        self.assertNotIn("do this", F.sentence("Partner", odd, ZONE))

        most = {"generated_at": "2026-09-22T11:55:00Z", "engine": {"commit": "a" * 40, "taken_at": "2026-09-20T22:10:00Z"}, "enabled": None, "driver": "event",
                "counts": {window: {name: 10 ** 6 for name in F.FLOW} for window in ("today", "seven_days")}}
        name = "N" * 24
        self.assertEqual(F.parse({"partner-co": name}), {"partner-co": name})
        self.assertLessEqual(len(F.sentence(name, {"facts": F.sheet(most)["facts"], "read_at": most["generated_at"]}, ZONE)), 600, "what the store takes for a line")

    def test_a_company_is_named_as_a_whole_word(self):
        companies = {"partner-co": "Partner", "third-co": "Third Co"}
        for text, found in (("Which engine does Partner run?", ["partner-co"]), ("is partner-co's fleet on", ["partner-co"]), ("our partners", []), ("my-partner-co", []),
                            ("Partner and Third Co", ["partner-co", "third-co"])):
            self.assertEqual(F.named(text, companies), found, text)

    def test_the_setting(self):
        self.assertEqual((F.parse(None), F.parse({"partner-co": "Partner"})), ({}, {"partner-co": "Partner"}))
        for bad in ([], {}, {"Partner Co": "x"}, {"partner-co": ""}, {"partner-co": "a\nb"}, {"partner-co": 7}, "partner-co"):
            self.assertRaises(ValueError, F.parse, bad)


class Asks(T.Base):
    def settings_dict(self, **changes):
        return super().settings_dict(**{"sessions_url": "http://store.invalid", "sessions_token_file": os.path.join(self.dir.name, "broker"), "lead_questions": {"partner-co": "Partner"}, **changes})

    def setUp(self):
        super().setUp()
        self.asked, self.answers, self.prompts = [], [(200, given("engine"))], []
        self.picks = {"facts": ["engine"]}

        def local(body):
            self.prompts.append(json.dumps(body))
            return 200, json.dumps(self.picks)
        self.local = local
        self.facts = self.lead.fact_asking
        self.facts.sleep = lambda _seconds: None
        self.facts._store = self.store
        patched = mock.patch.object(self.lead.broker, "feed", return_value=FEED)
        patched.start()
        self.addCleanup(patched.stop)

    def store(self, path, body):
        self.asked.append((path, body))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    def answer(self, text="Which engine does Partner run now?"):
        return self.facts.answer(DIRECTION, text)

    def test_an_owners_question_is_asked_and_said(self):
        self.assertIn("Partner runs the engine at `aaaaaaaa`", self.answer())
        [(path, body)] = self.asked
        self.assertEqual(path, "/v1/leads/questions")
        self.assertEqual(store.check_question(body)["origin_ref"], DIRECTION)
        self.assertEqual((body["to"], body["facts"]), ("partner-co", ["engine"]))
        logged = "\n".join(self.lines)
        for private in ("aaaaaaaa", "Which engine", body["key"], DIRECTION):
            self.assertNotIn(private, logged)
        self.assertNotIn("aaaaaaaa", "\n".join(self.prompts))

    def through_the_desk(self, readings, text="Which engine does Partner run now?", target=None, once=False, first=200, through=None):
        """One message the whole way: the bodies told to the store."""
        local, frontier = readings
        self.local = lambda body: (200, json.dumps(self.picks)) if "which facts would answer it" in json.dumps(body) else local
        self.frontier = lambda _model, _body: frontier
        direction = "dir_" + "a" * 25 + "bcdefghjkmnpqrst"[self.turns]
        self.turns += 1
        item = {"tenant_seq": 7, "direction_id": direction, "text": text, "sig": "ed25519:x", "state": "queued", "target": target,
                "receipt": {"tenant": "example-co", "direction_id": direction, "role": "owner", "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "given_at": "2027-01-15T08:00:00Z",
                            **({"target": target} if target else {}), **({"through": through} if through else {})}}
        told, ended, refused = [], threading.Event(), [0, 503] if once else []

        def store(_method, path, body=None):
            told.append((path, body))
            if path.endswith("/outcome") and body["state"] == "answered" and refused:
                return refused.pop(0), None
            if path.endswith("/outcome") and body["state"] == "answered":
                ended.set()
            return (first, None) if path.endswith("/outcome") and body["state"] == "read" else (200, {})
        with mock.patch.object(self.lead.desk, "_store", side_effect=store):
            self.lead.desk.direct(item)
            self.assertTrue(ended.wait(20), "every message gets its outcome")
        return told

    def test_through_the_desk_the_answer_is_that_owners_line_alone(self):
        self.turns = 0
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.lead.work, args=(stop,), daemon=True).start()
        nothing, work = (200, json.dumps(T.reading(intent="question"))), (200, json.dumps(T.reading(intent="request", repo="nowhere")))
        told = self.through_the_desk((nothing, nothing))
        [first, outcome] = [body for path, body in told if path.endswith("/outcome")]
        self.assertEqual((first["state"], first["line"]), ("read", "Noted, nothing to start."), "today's reply is there before the question is asked")
        self.assertEqual((outcome["state"], outcome["outcome"]), ("answered", "answered"))
        self.assertIn("runs the engine at `aaaaaaaa`", outcome["line"])
        self.assertEqual((len(self.asked), self.taken), (1, []), "one question, and nothing was started or filed")
        self.assertIn("runs the engine at", self.through_the_desk((nothing, nothing), once=True)[-1][1]["line"], "told again when the store was not there")
        self.asked.clear()
        self.assertEqual([body["line"] for path, body in self.through_the_desk((nothing, nothing), first=503) if path.endswith("/outcome")], ["Noted, nothing to start."] * 2)
        self.assertEqual(self.asked, [], "today's reply was not taken: said once more, and nothing is asked")
        self.answers = [(503, None)]
        self.assertEqual(self.through_the_desk((nothing, nothing))[-1][1]["line"], "Noted, nothing to start.", "the store gave nothing: today's reply")
        self.asked.clear()
        for name, readings, more in (("a channel, read by members", (nothing, nothing), {"target": {"kind": "company", "ref": "general"}}), ("a request of which the repository is unclear", (work, work), {}),
                                     ("his VECTOR's words, not his", (nothing, nothing), {"through": "vector"}), ("one reading saw work", (work, nothing), {}), ("a model that did not answer", (nothing, (500, "")), {}), ("the lab's did not", ((500, ""), nothing), {}),
                                     ("no company named", (nothing, nothing), {"text": "Which engine do we run now?"})):
            with self.subTest(name):
                self.assertNotIn("runs the engine at", json.dumps(self.through_the_desk(readings, **more)))
                self.assertEqual(self.asked, [])

    def test_the_desk_goes_on_while_one_is_asked(self):
        held, said = threading.Event(), []
        with mock.patch.object(self.facts, "answer", side_effect=lambda *_a: held.wait(20) and "x" or None):
            for _ in range(F.WAITING):
                self.assertTrue(self.facts.asks("Is Partner's fleet on?"))
                self.facts.later(DIRECTION, "Is Partner's fleet on?", lambda line: said.append(line) or 200)
            self.assertEqual((self.facts.asks("Is Partner's fleet on?"), said), (False, []))
            held.set()
            for _ in range(200):
                if len(said) == F.WAITING:
                    break
                threading.Event().wait(0.05)
        self.assertEqual(said, ["x"] * F.WAITING)
        stuck, late = threading.Event(), []
        with mock.patch.object(F, "ANSWER_SECONDS", 0.1), mock.patch.object(F, "TELL_SECONDS", 0.1), mock.patch.object(self.facts, "answer", side_effect=lambda *_a: stuck.wait(30)):
            ended = [threading.Event() for _ in range(F.WAITING + 2)]
            for event in ended:         # each hangs, and none keeps the next from its turn
                self.facts.later(DIRECTION, "Is Partner's fleet on?", lambda line, event=event: late.append(line) or event.set() or 200)
            self.assertTrue(all(event.wait(20) for event in ended))
            for _ in range(200):
                if self.facts.asks("Is Partner's fleet on?"):
                    break
                threading.Event().wait(0.05)
            self.assertTrue(self.facts.asks("Is Partner's fleet on?"), "and there is room again")
            self.assertEqual(self.facts.calls.left, len(ended), "those left behind are counted, and there are never more than so many")
            with mock.patch.object(self.facts.calls, "most", len(ended)), self.assertRaises(F.Late):
                self.facts.calls.within(1, lambda _over: None)
        stuck.set()
        for _ in range(200):
            if not self.facts.calls.left:
                break
            threading.Event().wait(0.05)
        self.assertEqual((late, self.facts.calls.left), ([None] * len(ended), 0))
        over = threading.Event()
        over.set()
        self.asked.clear()
        self.assertEqual((self.facts.answer(DIRECTION, "Which engine does Partner run?", over), self.facts.keep_once(over), self.asked), (None, "late", []), "nothing is asked or told after its end")
        done = threading.Event()
        with mock.patch.object(self.facts, "answer", side_effect=RuntimeError):
            self.facts.later(DIRECTION, "Is Partner's fleet on?", lambda line: said.append(line) or done.set() or 200)
            self.assertTrue(done.wait(20))
        self.assertIsNone(said[-1], "a fault gives the owner the reply without it")

    def test_a_broken_answer_of_the_store_is_no_answer(self):
        del self.facts._store
        for error in (http.client.IncompleteRead(b""), OSError(), urllib.error.URLError("x")):
            self.facts.opener = mock.Mock(side_effect=error)
            self.assertEqual(self.facts._store("/v1/leads/questions", {}), (0, None))

    def test_without_the_setting_nobody_is_asked(self):
        self.assertTrue(self.facts.asks("Which engine does Partner run now?"))
        settings = T.lead.parse_settings(json.dumps(self.settings_dict(lead_questions=None)))
        self.assertEqual(settings.lead_questions, {})
        self.assertFalse(self.make(settings).fact_asking.asks("Which engine does Partner run now?"))

    def test_what_is_not_asked(self):
        for text in ("Which engine do we run?", "Do Partner and partner-co differ from us? No: our partners do."):
            self.facts.companies = {"partner-co": "Partner", "third-co": "partner-co"} if "differ" in text else {"partner-co": "Partner"}
            self.assertIsNone(self.answer(text), text)
        self.facts.companies = {"partner-co": "Partner"}
        self.assertEqual((self.asked, self.prompts), ([], []))
        for picks in ({"facts": []}, {"facts": ["money"]}, {"facts": ["engine", "money"]}, {"facts": "engine"}, {"facts": [["engine"]]}, {"facts": ["engine"], "say": "x"}, ["engine"]):
            self.picks = picks
            self.assertIsNone(self.answer(), picks)
        self.assertEqual(self.asked, [])

    def test_the_same_question_again_has_the_same_key(self):
        self.answers = [(0, None), (503, {"state": "asked"}), (200, given("engine"))]
        self.assertIn("aaaaaaaa", self.answer())
        self.assertEqual((len(self.asked), len({body["key"] for _, body in self.asked})), (3, 1))
        first = self.asked[0][1]["key"]
        self.asked.clear()
        self.picks = {"facts": ["fleet"]}
        self.answers = [(409, {"error": {"code": "conflict"}})]
        self.assertIsNone(self.answer(), "the message read again, with other facts picked: no second question")
        self.assertEqual([body["key"] for _, body in self.asked], [first])
        self.asked.clear()
        self.answers = [(503, None)]
        self.assertIsNone(self.answer(), "nothing is made up")
        self.assertEqual(len(self.asked), F.TRIES)

    def test_a_no_says_who_can_change_it(self):
        self.answers = [(409, {"state": "not_open", "facts": None})]
        self.assertIn("`bromigos ghosts facts allow example-co engine`", self.answer())
        self.answers = [(409, {"state": "stale", "read_at": "2026-12-20T22:10:00Z"})]
        self.assertIn("from 20 December 14:10 PST, too old", self.answer())
        for cap in ({"state": "cap", "error": {"code": "cap"}}, {"error": {"code": "too_many"}}):
            self.answers = [(429, cap)]
            self.assertIn("tomorrow", self.answer())
            self.assertEqual("Partner" in self.answer(), "state" in cap, "one company's own limit names it; the limit of all does not")
        for answer in ((429, None), (429, {"error": "x"}), (404, {"error": {}}), (200, {"state": "given"}), (200, {"state": "given", "facts": {"engine": {}}}), (400, None)):
            self.answers = [answer]
            self.assertIsNone(self.answer(), answer)

    def test_the_sheet_is_kept_once_for_each_feed(self):
        self.answers = [(200, {"status": "kept"})]
        self.assertEqual((self.facts.keep_once(), self.facts.keep_once()), ("kept", "same"))
        self.assertEqual(self.asked, [("/v1/leads/facts", F.sheet(FEED))])
        for status, said in ((404, "off"), (0, "unreachable"), (503, "refused_503")):
            self.facts._kept, self.answers = "", [(status, None)]
            self.assertEqual(self.facts.keep_once(), said)
        with mock.patch.object(self.lead.broker, "feed", return_value=None):
            self.assertEqual(self.facts.keep_once(), "no_feed")


if __name__ == "__main__":
    unittest.main()
