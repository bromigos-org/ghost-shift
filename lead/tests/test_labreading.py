"""How the lab is, for a stopped ticket (lead/labreading.py; docs/lab-reads.md):
code picks what is asked, state goes to the readings as facts, a log to one
model of the lab's alone, and the move `look` where a cause is not enough. The
stand-in gateway and broker are the lead's tests' own (test_lead.py)."""

import json
import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import labreading  # noqa: E402
import test_lead as T  # noqa: E402
import test_unsticking as U  # noqa: E402

LAB = {"model": "lab-only", "answers_as": ["vendor/lab-only-1"], "logs": ["merge-queue", "git-mirror"], "state": ["board"]}
TEXT = "The checks fail since the merge-queue stopped; the board is late too."
PLANTED = "xyzzy the queue's own words"
POD = "merge-queue-7d9f-abcde"
PODS = {"more": False, "pods": [
    {"name": "merge-queue-1", "trouble": True, "phase": "Running", "containers": [{"name": "web", "ready": True, "restarts": 1, "reason": "Completed", "exit_code": 0}]},
    {"name": POD, "trouble": True, "phase": "Running", "containers": [{"name": "queue", "ready": False, "restarts": 9, "reason": "CrashLoopBackOff", "exit_code": 1}]}]}
ANSWERS = {"apps": {"more": False, "apps": [{"name": "merge-queue", "sync": "Synced", "health": "Degraded", "phase": "Succeeded", "revision": "a" * 40, "since": "2027-01-15T07:00:00Z"}]},
           "pods": PODS, "events": {"more": False, "events": [{"reason": "BackOff", "kind": "Pod", "count": 40}]},
           "log": {"lines": ["it starts", PLANTED, "Traceback"], "cut": False, "masked": 0}}
LOOK = json.dumps({"move": "look", "why": "The queue ends at its start and its log gives no plain cause; find out why.", "done_when": "", "title": ""})


class Lab(U.Unstick):
    """The pass over stopped tickets with the lab reads on: every test of the pass without them holds too."""

    def setUp(self):
        self.asked, self.lab_answers, self.lab_status = [], json.loads(json.dumps(ANSWERS)), {}
        self.cause = lambda body: (200, json.dumps({"cause": "nothing_found", "lines": []}))
        self.answered_as = "vendor/lab-only-1"
        super().setUp()

    def settings_dict(self, **changes):
        return super().settings_dict(**{"lab_reads": LAB, **changes})

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/lab/read":
            asked = json.loads(body)
            self.asked.append(asked)
            status = self.lab_status.get(asked["op"], 200)
            return status, json.dumps(self.lab_answers[asked["op"]] if status == 200 else {"error": "x", "reason": "a_reason"}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def answer_gateway(self, method, path, body):
        if path == "/v1/chat/completions" and json.loads(body)["model"] == "lab-only":
            status, text = self.cause(json.loads(body))
            return status, json.dumps({"model": self.answered_as, "choices": [{"message": {"content": text}, "finish_reason": "stop"}]}).encode(), "application/json"
        return super().answer_gateway(method, path, body)

    def stopped(self, **changes):
        self.for_unstick = [U.ticket(**{"text": TEXT, "class": "checks", "moves": ["rule", "narrow", "drop", "look"], **changes})]

    def prompts(self):
        """What every model but the log's reader was given."""
        return "\n".join(call["body"].decode() for call in self.gateway.seen if json.loads(call["body"])["model"] != "lab-only")

    def readers(self):
        return [json.loads(call["body"]) for call in self.gateway.seen if json.loads(call["body"])["model"] == "lab-only"]

    def looked(self):
        [entry] = [e for e in self.log_entries() if e["event"] == "lab_look"]
        return entry

    def test_a_ticket_that_names_nothing_of_the_labs_asks_nothing(self):
        for text in ("The parser drops a line.", "my-merge-queue and board_two"):
            self.stopped(text=text)
            self.lead.unsticking._read.clear()
            self.lead.unsticking.pass_once()
        self.assertEqual((self.asked, self.readers()), ([], []))
        self.assertNotIn("One more move", self.prompts())
        self.assertNotIn("look", json.loads(json.loads(self.gateway.seen[0]["body"])["messages"][1]["content"].split("\n")[1])["moves"])

    def test_code_asks_and_the_log_goes_to_its_reader_alone(self):
        self.stopped()
        self.cause = lambda body: (200, json.dumps({"cause": "crash_in_code", "lines": [3]}))
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual([(a["op"], a["args"].get("namespace"), a["for"]) for a in self.asked],
                         [("apps", None, "app#12"), ("pods", "merge-queue", "app#12"), ("events", "merge-queue", "app#12"),
                          ("pods", "board", "app#12"), ("events", "board", "app#12"), ("log", "merge-queue", "app#12")])
        self.assertEqual(self.asked[-1]["args"], {"namespace": "merge-queue", "pod": POD, "container": "queue", "previous": True},
                         "the pod with the most restarts, and what it said before it ended")
        [reader] = self.readers()
        self.assertIs(reader["disable_fallbacks"], True)
        self.assertIn(PLANTED, reader["messages"][1]["content"])
        self.assertNotIn("checks fail", json.dumps(reader), "the reader is given nothing of the ticket")
        said = self.prompts()
        self.assertIn("the log of pod 2 of `merge-queue` reads as `crash_in_code`", said)
        self.assertIn("warning in `merge-queue`: BackOff on a Pod, 40 times", said)
        self.assertIn("application `merge-queue`: sync Synced, health Degraded", said)
        for hidden in (PLANTED, POD, "merge-queue-1", "Traceback"):
            self.assertNotIn(hidden, said)
        everything = json.dumps([self.log_entries(), self.lines, self.taken])
        self.assertNotIn(PLANTED, everything)
        self.assertEqual((self.looked()["cause"], self.looked()["lines"], self.looked()["look_pod"]), ("crash_in_code", [3], POD))

    def test_a_cause_that_is_not_enough_starts_a_run_that_reads_the_lines(self):
        from agentlib import groom, policy, unstick
        import broker as broker_mod
        self.stopped()
        self.first = self.second = lambda: (200, LOOK)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertIn("reads as `nothing_found`", self.prompts())
        (sent,) = self.taken
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        self.assertEqual(policy.parse_request(sent)["decision"], "look")
        fields, problem = unstick.parse_body("look", sent["body"], groom.done_shape)
        self.assertEqual((problem, fields["look_namespace"], fields["look_pod"]), ("", "merge-queue", POD))

    def test_one_reading_that_would_look_is_enough_when_they_differ(self):
        self.stopped()
        self.second = lambda: (200, LOOK)
        self.first = lambda: (200, U.reading("drop", done="The parser test for the last line passes.", title="Keep a file's last line"))
        self.frontier = lambda model, body: (200, U.reading("drop", done="The parser test for the last line passes.", title="Keep a file's last line"))
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken[0]["decision"], "look")
        self.assertEqual(self.frontier_calls(), [], "no third is asked")

    def test_a_look_needs_no_second_family_and_every_other_move_does(self):
        """The lab's two readings are one family, so one reading (docs/lead.md, "One reading is not two"). A look takes nothing away and
        is made on it; a drop the same two agree on still waits for the frontier."""
        drop = U.reading("drop", done="The parser test for the last line passes.", title="Keep a file's last line")
        for said, asked in ((LOOK, False), (drop, True)):
            with self.subTest(said=json.loads(said)["move"]):
                self.setUp()
                self.stopped()
                self.first = self.second = lambda said=said: (200, said)
                self.frontier = lambda model, body: (200, drop)
                self.lead.unsticking.pass_once()
                self.assertEqual((self.taken[0]["decision"], bool(self.frontier_calls())), (json.loads(said)["move"], asked))

    def test_a_ticket_that_changed_unseen_is_judged_by_its_text_alone(self):
        """`same` or `changed` (agentlib/reread.py): the lab says nothing of what a ticket asks for, and `look` is no move there."""
        same = U.reading("same")
        for first in (same, LOOK):
            with self.subTest(first=json.loads(first)["move"]):
                self.setUp()
                self.stopped(**{"class": "not_told", "moves": ["same", "changed"]})
                self.first, self.second = lambda first=first: (200, first), lambda: (200, same)
                self.frontier = lambda model, body: (200, same)
                self.lead.unsticking.pass_once()
                self.assertEqual((self.asked, self.readers()), ([], []))
                self.assertEqual([sent["decision"] for sent in self.taken], ["same"] if first is same else [])

    def test_what_vector_asked_for_hears_of_the_look(self):
        ask, told = "vra_" + "a" * 24, []
        self.lead.asks.store = lambda method, path, body=None: (told.append(body), (200, {"asks": [{"id": ask}]}))[1]
        self.stopped(ask=ask)
        self.first = self.second = lambda: (200, LOOK)
        self.lead.unsticking.pass_once()
        self.assertEqual((told[-1]["result"], told[-1]["line"][:62]), ("done", "The Lead chose to start it again to look at the lab first: " + json.loads(LOOK)["why"][:3]))

    def test_a_service_whose_pods_are_well_can_be_looked_at_too(self):
        self.stopped(text="The merge-queue merges nothing.")
        self.lab_answers["pods"] = {"more": False, "pods": []}
        self.first = self.second = lambda: (200, LOOK)
        self.lead.unsticking.pass_once()
        body = json.loads(self.taken[0]["body"])
        self.assertEqual((body["look_namespace"], body["look_pod"]), ("merge-queue", ""))
        self.assertIn("every pod is ready", self.prompts())
        self.assertEqual(self.readers(), [])

    def test_no_look_where_no_log_may_be_read(self):
        self.stopped(text="The board is late.")
        self.first = self.second = lambda: (200, LOOK)
        self.frontier = lambda model, body: (200, LOOK)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])
        self.assertEqual({a["op"] for a in self.asked}, {"apps", "pods", "events"})

    def test_a_ticket_held_for_a_file_is_judged_by_its_text_and_keeps_its_open(self):
        """25 December 2026: naming one of the lab's services cost such a ticket its `open`, and no pass that read the lab opened a file."""
        answer = U.reading("open", why="The ticket asks for a test of the empty-file case in the existing parser test.")
        self.first = self.second = lambda: (200, answer)
        self.stopped(moves=["open", "narrow"], path="tests/test_parser.py", files=["tests/test_parser.py"], open_path="tests/test_parser.py",
                     open_epoch="20270115T050000Z", **{"class": "needs_file"})
        entry = self.for_unstick[0]
        self.assertEqual(self.lead.unsticking.with_lab(entry), (entry, {}), "its moves and the files a narrow may open, as offered")
        self.lead.unsticking.pass_once()
        self.assertEqual((self.asked, self.readers()), ([], []), "no word of the lab's is in a pass that may open a file")
        self.assertEqual([sent["decision"] for sent in self.taken], ["open"])

    def test_naming_a_service_opens_no_file_but_the_one_the_ticket_is_held_for(self):
        """The text names `board`, and the answer another closed file than the one it was asked about: nothing opens, by an `open` or with a narrowing."""
        why = "The board's own token file has to change for this, so it is opened with the test."
        other = json.dumps({**json.loads(U.reading("open", why=why)), "open_path": "broker/broker.py"})
        narrow = json.dumps({**json.loads(U.reading("narrow", why=why, done="The parser test for a file without a final newline passes.")), "files": ["broker/broker.py"]})
        for answer, sent in ((other, []), (narrow, ["narrow"])):
            with self.subTest(sent=sent):
                self.setUp()
                self.first = self.second = lambda answer=answer: (200, answer)
                self.frontier = lambda model, body, answer=answer: (200, answer)
                self.stopped(moves=["open", "narrow"], path="tests/test_parser.py", files=["tests/test_parser.py"], open_path="tests/test_parser.py",
                             open_epoch="20270115T050000Z", **{"class": "needs_file"})
                self.lead.unsticking.pass_once()
                self.assertEqual([request["decision"] for request in self.taken], sent)
                self.assertNotIn("broker/broker.py", json.dumps(self.taken))

    def test_a_pass_that_read_the_lab_opens_no_file(self):
        held = dict(moves=["open", "narrow"], path="tests/test_parser.py", open_path="tests/test_parser.py", open_epoch="20270115T050000Z", **{"class": "blocked"})
        answer = U.reading("open", why="The ticket asks for a test of the empty-file case in the existing parser test.")
        self.first = self.second = lambda: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.stopped(**held)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])
        self.setUp()
        self.first = self.second = lambda: (200, answer)
        self.lab_status = dict.fromkeys(ANSWERS, 404)
        self.stopped(**held)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken[0]["decision"], "open", "nothing was read: as it was")

    def test_a_broker_that_says_no_leaves_the_pass_as_it_was(self):
        self.stopped()
        self.lab_status = dict.fromkeys(ANSWERS, 404)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual(self.taken[0]["decision"], "rule")
        self.assertNotIn("One more move", self.prompts())
        self.assertEqual(self.looked()["asked"]["apps"], "a_reason")

    def test_a_broker_that_does_not_answer_is_asked_once_for_all_the_pass(self):
        now, self.lead.clock = [1800000000.0], lambda: now[0]
        self.lab_status = dict.fromkeys(ANSWERS, 504)
        self.stopped()
        self.for_unstick += [dict(self.for_unstick[0], key=f"unstick/app#{n}/20270115T08", card=f"app#{n}") for n in (20, 21)]
        self.lead.unsticking.pass_once()
        self.assertEqual(([a["op"] for a in self.asked], len(self.taken)), (["apps"], 3))
        now[0] += labreading.REST_SECONDS + 1
        self.assertIsNone(self.lead.unsticking.lab.look(self.for_unstick[0]))
        self.assertEqual(len(self.asked), 2, "and again after a while")
        now[0] += labreading.REST_SECONDS + 1
        self.lab_status = dict.fromkeys(ANSWERS, 503)
        for _ in range(2):
            self.lead.unsticking.lab.look(self.for_unstick[0])
        self.assertEqual(len(self.asked), 3, "GitHub or the lab cannot answer: the same")

    def test_slow_answers_end_with_the_tickets_own_time(self):
        now, self.lead.clock = [1800000000.0], lambda: now[0]
        self.stopped()
        real = self.lead.broker.lab_read

        def slow(*args):
            now[0] += labreading.LAB_SECONDS - 5
            return real(*args)
        with mock.patch.object(self.lead.broker, "lab_read", side_effect=slow):
            self.lead.unsticking.lab.look(self.for_unstick[0])
            self.assertEqual(len(self.asked), 3, "each in its own time, but together no longer than one ticket has")
            self.lead.unsticking.lab.look(self.for_unstick[0])
        self.assertEqual(len(self.asked), 3, "and the others of the pass do not wait for as much again")

    def test_a_reader_that_does_not_answer_is_asked_once_for_all_the_pass(self):
        now, self.lead.clock = [1800000000.0], lambda: now[0]
        self.cause = lambda body: (503, "")
        self.stopped()
        self.for_unstick += [dict(self.for_unstick[0], key=f"unstick/app#{n}/20270115T08", card=f"app#{n}") for n in (20, 21)]
        self.lead.unsticking.pass_once()
        self.assertEqual((len(self.readers()), [a["op"] for a in self.asked].count("log"), len(self.taken)), (1, 1, 3))
        *_, last = [e for e in self.log_entries() if e["event"] == "lab_look"]
        self.assertEqual((last["asked"]["reader"], last["look_namespace"]), ("resting", "merge-queue"), "a run can still read the lines")
        now[0] += labreading.REST_SECONDS + 1
        self.lead.unsticking.lab.look(self.for_unstick[0])
        self.assertEqual(len(self.readers()), 2, "and again after a while")

    def test_a_look_counts_as_another_move_only_where_a_log_can_be_read(self):
        self.stopped(text="The board is late.", moves=["narrow", "look"])
        lab, entry = self.lead.unsticking.lab, self.for_unstick[0]
        self.assertFalse(lab.readable(entry))
        self.assertTrue(lab.readable({**entry, "text": TEXT}))
        self.lab_status = dict.fromkeys(ANSWERS, 503)
        lab.look({**entry, "text": TEXT})
        self.assertFalse(lab.readable({**entry, "text": TEXT}), "not while the lab is left alone")

    def test_an_answer_that_never_ends_is_left(self):
        """A socket's timeout is for each read: a byte now and then, in the headers or after, never meets it."""
        held = threading.Event()
        self.addCleanup(held.set)
        lab = self.lead.unsticking.lab
        self.stopped()
        with mock.patch.object(labreading, "LAB_SECONDS", 0.2), mock.patch.object(self.lead.broker, "lab_read", side_effect=lambda *_args: held.wait(30)) as asked:
            self.assertIsNone(lab.look(self.for_unstick[0]))
            self.assertEqual(asked.call_count, 1, "nor asked again")
        lab._rest = 0.0
        with mock.patch.object(labreading, "READER_SECONDS", 0.2), mock.patch.object(lab, "opener", side_effect=lambda *_args: held.wait(30)):
            self.assertEqual(lab.look(self.for_unstick[0]).cause, "nothing_found")
        self.assertGreater(lab._reader_rest, 0)
        self.assertFalse(lab._lock.locked())

    def test_a_read_that_broke_opens_no_file(self):
        held = dict(moves=["open", "narrow"], path="tests/test_parser.py", open_path="tests/test_parser.py", open_epoch="20270115T050000Z", **{"class": "blocked"})
        self.stopped(**held)
        self.lab_answers["pods"] = {"more": False, "pods": [7]}
        answer = U.reading("open", why="The ticket asks for a test of the empty-file case in the existing parser test.")
        self.first = self.second = lambda: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])

    def test_an_answer_of_another_shape_leaves_the_pass_as_it_was(self):
        self.stopped()
        self.lab_answers["pods"] = {"more": False, "pods": [7]}
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken[0]["decision"], "rule")

    def test_only_the_labs_own_model_names_a_cause(self):
        good = json.dumps({"cause": "disk_full", "lines": [1]})
        for change, why in (({"answered_as": "some/other-model"}, "another_model:some/other-model"), ({"answered_as": "words, not a name"}, "another_model"), ({"cause": lambda body: (503, "")}, "gateway_503"),
                            ({"cause": lambda body: (200, PLANTED)}, "not_a_cause"), ({"cause": lambda body: (200, json.dumps({"cause": PLANTED, "lines": []}))}, "not_a_cause"),
                            ({"cause": lambda body: (200, json.dumps({"cause": "disk_full", "lines": [4]}))}, "not_its_lines"),
                            ({"cause": lambda body: (200, json.dumps({"cause": "disk_full", "lines": [1, 2, 3, 1]}))}, "not_its_lines"),
                            ({"cause": lambda body: (200, json.dumps({"cause": "disk_full", "lines": [True]}))}, "not_its_lines")):
            self.setUp()
            self.stopped()
            self.cause = lambda body: (200, good)
            for name, value in change.items():
                setattr(self, name, value)
            self.lead.unsticking.pass_once()
            self.assertEqual((self.looked()["cause"], self.looked()["asked"]["reader"]), ("nothing_found", why))
            self.assertNotIn(PLANTED, self.prompts() + json.dumps(self.log_entries()))

    def test_the_settings(self):
        parse = lambda value: T.lead.parse_settings(json.dumps(self.settings_dict(lab_reads=value)))
        self.assertEqual(parse(LAB).lab_reads.logs, ("merge-queue", "git-mirror"))
        for bad in ([], {}, {**LAB, "more": 1}, {**LAB, "model": ""}, {**LAB, "answers_as": []}, {**LAB, "logs": ["Merge Queue"]}, {**LAB, "state": "board"}):
            with self.assertRaises(T.lead.SettingsError, msg=bad):
                parse(bad)
        plain = {k: v for k, v in self.settings_dict().items() if k != "lab_reads"}
        self.assertIsNone(T.lead.parse_settings(json.dumps(plain)).lab_reads)

    def test_a_card_with_only_a_look_left_costs_no_reading(self):
        self.stopped(text="nothing of the lab's", moves=["look"])
        self.lead.unsticking.pass_once()
        self.assertEqual((self.gateway.seen, self.taken), ([], []))

    def test_a_pod_that_is_gone_does_not_end_the_lab_reads(self):
        lab = self.lead.unsticking.lab
        self.stopped()
        for reason, rests in (("lab_not_found", False), ("", True)):
            with self.subTest(reason=reason), mock.patch.object(self.lead.broker, "lab_read", return_value=(404, {"error": "not found", **({"reason": reason} if reason else {})})):
                lab._rest = 0.0
                lab.look(self.for_unstick[0])
                self.assertEqual(lab._rest > 0, rests)

    def test_a_card_whose_look_could_not_be_read_keeps_the_moves_it_had(self):
        """An unchanged card comes back with only what is new to it, the look. When the lab gives nothing it is read as before, not left unread."""
        self.stopped()
        pass_ = self.lead.unsticking
        entry = {**self.for_unstick[0], "moves": ["look"], "before": ["rule", "narrow", "drop", "look", "open"]}
        self.assertEqual(pass_.with_lab(entry)[0]["moves"], ["look"])
        with mock.patch.object(pass_.lab, "look", return_value=None):
            self.assertEqual(pass_.with_lab(entry)[0]["moves"], ["rule", "narrow", "drop", "open"])
        with mock.patch.object(pass_.lab, "look", side_effect=ValueError):
            self.assertEqual(pass_.with_lab(entry)[0]["moves"], ["rule", "narrow", "drop"], "it may have read something: no file")

    def test_the_same_word_rule_as_the_brokers(self):
        import labreads
        for text in ("merge-queue", "a merge-queue.", "my-merge-queue", "merge-queue_b", "(Merge-Queue)", "merge-queues", "merge-queue/x"):
            self.assertEqual(labreading.names(text, "merge-queue"), labreads.names(text, "merge-queue"), text)


if __name__ == "__main__":
    unittest.main()
