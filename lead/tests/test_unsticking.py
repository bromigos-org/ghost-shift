"""The lead's moves on stopped tickets (lead/unsticking.py; docs/lead.md,
"Moving stopped work on"): the tickets from the feed's `for_unstick`, two
lab readings each (the local model and `second_model`), an `unstick` request
when both name the same move, in the shape the broker and the tick take; the
frontier only as the tie-breaker, and when it does not settle it the most
concrete move any reading named, but never one that ends the ticket: that
takes two model families, and until then the ticket stays as it is. The stand-in gateway and broker are the lead's tests'
own (test_lead.py)."""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import passtime  # noqa: E402
import unsticking  # noqa: E402

KEY = "unstick/app#12/20270115T06"


def ticket(**changes) -> dict:
    base = {"key": KEY, "card": "app#12", "class": "review_cap", "title": "Keep the parser's last line", "text": "The parser drops a file's last line.",
            "stop": "The reviewer has reviewed this ticket 6 times over all its attempts, which is the cap.",
            "findings": ["The pull request's description names the wrong test file."], "reviews": {"used": 6, "cap": 6}, "starts": 2,
            "writer": "claude", "moves": ["rule", "narrow", "drop"], "refiled": False,
            "task_card": "app#12", "task_hash": "a" * 32, "task_at": "2027-01-15T06:00:00Z"}
    base.update(changes)
    return base


def reading(move="rule", why="The finding is about the pull request's own text and every check is green; the code stands.", done="", title=""):
    return json.dumps({"move": move, "why": why, "done_when": done, "title": title})


DROP = reading("drop", "Nothing narrower would pass; drop it and file the parser part alone.",
               "The parser test for a file without a final newline passes.", "Keep a file's last line")
DONE = reading("done", "Pull request #40 did everything the ticket asks; nothing is left.")


class Unstick(T.Base):
    def test_narrow_snapshot_is_copied_by_serializer_not_the_model(self):
        answer = reading("narrow", done="The parser test for a file without a final newline passes.")
        self.first = self.second = lambda: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        payload = json.loads(sent["body"])
        self.assertEqual({key: payload[key] for key in ("task_card", "task_hash", "task_at")},
                         {"task_card": "app#12", "task_hash": "a" * 32, "task_at": "2027-01-15T06:00:00Z"})
        forged = dict(json.loads(answer), task_hash="f" * 32, task_at="2099-01-01T00:00:00Z")
        self.assertIsNone(unsticking.parse_reading(json.dumps(forged), T.lead.strict_object, T.lead.text_ok, ticket()))
        from agentlib import groom, policy, unstick
        import broker as broker_mod
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        self.assertEqual(policy.parse_request(sent)["decision"], "narrow")
        self.assertEqual(unstick.parse_body("narrow", sent["body"], groom.done_shape)[0]["task_hash"], "a" * 32)

    def test_an_open_carries_what_the_lead_read_copied_from_the_feed_never_from_the_model(self):
        from agentlib import groom, unstick
        import broker as broker_mod
        held = dict(moves=["open", "narrow"], path="tests/test_parser.py", open_path="tests/test_parser.py", open_epoch="20270115T050000Z", **{"class": "needs_file"})
        self.for_unstick = [ticket(**held)]
        answer = reading("open", why="The ticket asks for a test of the empty-file case in the existing parser test.")
        self.first = self.second = lambda: (200, answer)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        fields, problem = unstick.parse_body("open", sent["body"], groom.done_shape)
        self.assertEqual(problem, "")
        self.assertEqual({k: fields[k] for k in ("task_card", "task_hash", "open_path", "open_epoch")},
                         {"task_card": "app#12", "task_hash": "a" * 32, "open_path": "tests/test_parser.py", "open_epoch": "20270115T050000Z"})
        forged = json.dumps(dict(json.loads(answer), open_path="tests/test_auth.py"))
        self.assertIsNone(unsticking.parse_reading(forged, T.lead.strict_object, T.lead.text_ok, ticket(**held)), "a file the model names is no answer")
        for missing in ("open_path", "open_epoch", "task_hash"):
            self.setUp()
            self.for_unstick = [{k: v for k, v in ticket(**held).items() if k != missing}]
            self.first = self.second = lambda: (200, answer)
            self.frontier = lambda model, body: (200, answer)
            self.lead.unsticking.pass_once()
            self.assertEqual(self.taken, [], f"without {missing} there is no open")

    def test_an_open_with_a_done_when_and_no_title_opens_all_the_same(self):
        """2026-12-25: 6 of 68 openings were refused whole for it, and the ticket was asked about again hours later without `open`."""
        from agentlib import groom, unstick
        why = "The ticket asks for a test of the empty-file case in the existing parser test."
        for done in ("The parser test for a file without a final newline passes.", "It works."):
            with self.subTest(done=done):
                self.setUp()
                self.for_unstick = [ticket(moves=["open", "narrow"], path="tests/test_parser.py", open_path="tests/test_parser.py",
                                           open_epoch="20270115T050000Z", **{"class": "needs_file"})]
                self.first = self.second = lambda done=done: (200, reading("open", why=why, done=done))
                said = []
                self.lead.log.say = lambda **fields: said.append(fields)
                self.assertEqual(self.lead.unsticking.pass_once(), 1)
                (sent,) = self.taken
                self.assertEqual((sent["decision"], json.loads(sent["body"])["done_when"]), ("open", ""))
                self.assertNotIn("left_out", json.loads(sent["body"]))
                self.assertEqual([line.get("reason") for line in said if line.get("result") == "left_out"], ["done_when"], "and it says so")
                # And from a lead that still sends it.
                fields, problem = unstick.parse_body("open", json.dumps({**json.loads(sent["body"]), "done_when": done}), groom.done_shape)
                self.assertEqual((problem, fields["done_when"], fields["open_path"], fields["left_out"]), ("", "", "tests/test_parser.py", "done_when"))
        # What is left over, named with its title, stays as it was: with a "Done when" anyone can check.
        named = {**json.loads(sent["body"]), "title": "Test the empty file in the lines parser too"}
        self.assertIn("Done when", unstick.parse_body("open", json.dumps({**named, "done_when": "It works."}), groom.done_shape)[1])
        kept, _ = unstick.parse_body("open", json.dumps({**named, "done_when": "The parser test for a file without a final newline passes."}), groom.done_shape)
        self.assertTrue(kept["done_when"] and kept["title"])

    def test_a_narrowing_names_the_closed_files_it_needs_out_of_those_the_ticket_offers(self):
        """2026-12-24: every narrowing ended the permission for a file, and the narrower ticket still needed it 14 times in 37."""
        from agentlib import groom, unstick
        import broker as broker_mod
        done = "The parser test for a file without a final newline passes."
        offers = ticket(files=["tests/test_parser.py", "tests/test_lines.py"])

        def said(files, move="narrow", entry=offers):
            return unsticking.parse_reading(json.dumps({**json.loads(reading(move, done=done if move == "narrow" else "")), "files": files}),
                                            T.lead.strict_object, T.lead.text_ok, entry)
        self.assertEqual(said(["tests/test_parser.py", "scripts/work.py", "tests/test_parser.py"])["files"], ["tests/test_parser.py"], "only what it was offered, once")
        for nothing in (said([]), said(["tests/test_auth.py"]), said(["tests/test_parser.py"], entry=ticket()), said(["tests/test_parser.py"], move="rule"),
                        unsticking.parse_reading(reading("narrow", done=done), T.lead.strict_object, T.lead.text_ok, offers)):
            self.assertNotIn("files", nothing)
        self.assertIsNone(said("tests/test_parser.py"))
        both = json.dumps({**json.loads(reading("narrow", done=done, title="Keep the first line too")), "same": True, "files": ["tests/test_parser.py"]})
        self.assertEqual({k: v for k, v in unsticking.parse_reading(both, T.lead.strict_object, T.lead.text_ok, offers).items() if k in ("same", "files")},
                         {"same": True, "files": ["tests/test_parser.py"]})
        self.for_unstick = [offers]
        self.first = self.second = lambda: (200, both)
        self.frontier = lambda model, body: (200, both)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        fields, problem = unstick.parse_body("narrow", sent["body"], groom.done_shape)
        self.assertEqual((problem, fields["files"]), ("", ["tests/test_parser.py"]))
        self.assertLessEqual(unsticking.FILES_MOST, unstick.FILES_MOST)

    def test_an_open_names_the_files_own_tests_out_of_those_the_ticket_offers(self):
        """22 to 26 December 2026: 18 openings were for an existing test of a file VECTOR had opened before."""
        from agentlib import groom, unstick
        import broker as broker_mod
        offers = [{"path": f"broker/tests/test_{name}.py", "why": "imports it"} for name in ("acts", "undo", "verbs")]
        held = ticket(moves=["open", "narrow"], path="broker/acts.py", open_path="broker/acts.py", open_epoch="20270115T050000Z", tests=offers, **{"class": "needs_file"})
        why = "The ticket asks for a new kind of act, and the module it is about decides which there are."

        def answer(*files, move="open"):
            return json.dumps({**json.loads(reading(move, why=why)), "files": list(files)})

        def said(text, entry=held):
            return unsticking.parse_reading(text, T.lead.strict_object, T.lead.text_ok, entry)
        names = [test["path"] for test in offers]
        self.assertEqual(said(answer("scripts/work.py", *names))["files"], names[:2], "only what it was offered, and two beside the file")
        self.assertLess(len(names[:2]), unstick.FILES_MOST)
        for nothing in (said(answer()), said(answer("scripts/work.py")), said(answer(*names), {k: v for k, v in held.items() if k != "tests"}), said(reading("open", why=why))):
            self.assertNotIn("files", nothing)
        asked = []
        self.for_unstick = [held]
        self.first = self.second = lambda: (200, answer(names[2]))
        real = self.lead.gateway.chat
        self.lead.gateway.chat = lambda model, prompt, user, *a, **k: (asked.append(user), real(model, prompt, user, *a, **k))[1]
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertTrue(asked and all(names[0] in user for user in asked), "the model reads them")
        (sent,) = self.taken
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        fields, problem = unstick.parse_body("open", sent["body"], groom.done_shape)
        self.assertEqual((problem, fields["open_path"], fields["files"]), ("", "broker/acts.py", [names[2]]))

    def test_recorded_outputs_are_read_and_opened_as_the_one_list_of_the_card(self):
        """PC-Principal#96, 26 December 2026: eight golden files, and an opening was one."""
        from agentlib import groom, unstick
        import broker as broker_mod
        rows = [{"path": f"testdata/{name}.golden", "added": 1, "removed": 0, "lines": [f"+GET /channels/{n}"]} for n, name in enumerate(("chat", "guild"))]
        held = ticket(moves=["open", "narrow"], path=rows[0]["path"], open_path=rows[0]["path"], open_epoch="20270115T050000Z", outputs=rows, open_outputs="b" * 32,
                      **{"class": "needs_file"})
        asked = []
        self.for_unstick = [held]
        self.first = self.second = lambda: (200, reading("open", why="Each file only gains the channel read that the guard has to make first."))
        real = self.lead.gateway.chat
        self.lead.gateway.chat = lambda model, prompt, user, *a, **k: (asked.append(user), real(model, prompt, user, *a, **k))[1]
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertTrue(asked and all("+GET /channels/1" in user and rows[1]["path"] in user for user in asked), "the model reads what changes in each")
        (sent,) = self.taken
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
        fields, problem = unstick.parse_body("open", sent["body"], groom.done_shape)
        self.assertEqual((problem, fields["open_path"], fields["open_outputs"]), ("", rows[0]["path"], "b" * 32))
        self.assertNotEqual(unsticking.basis(held), unsticking.basis(dict(held, open_outputs="c" * 32)), "asked again when the patch is another")
        self.assertEqual(unsticking.basis(ticket()), unsticking.basis(ticket(open_outputs="")), "every other card's stays as it was")
        self.assertIsNone(unstick.parse_body("open", json.dumps({**json.loads(sent["body"]), "open_outputs": "x"}), groom.done_shape)[0])

    def test_a_pass_that_read_the_lab_opens_no_file_with_a_narrowing_either(self):
        """A log can say what someone wrote into it (`with_lab`)."""
        uns = self.lead.unsticking
        offers = ticket(files=["tests/test_parser.py"])
        self.assertEqual(uns.with_lab(offers)[0]["files"], ["tests/test_parser.py"], "no lab reads: as it came")
        for looked, kept in ((None, True), (mock.Mock(where={}, facts=[]), False), (mock.Mock(where={"look_namespace": "web"}, facts=[]), False)):
            uns.lab = mock.Mock(look=mock.Mock(return_value=looked))
            self.assertEqual("files" in uns.with_lab(offers)[0], kept, looked)
        uns.lab = mock.Mock(look=mock.Mock(side_effect=OSError("broke half-way")))
        self.assertNotIn("files", uns.with_lab(offers)[0])

    def test_a_ticket_changed_unseen_is_the_same_only_when_two_families_say_so(self):
        from agentlib import groom, unstick
        import broker as broker_mod
        same, changed = (reading(move, why=f"The one word that differs says {words} thing as before.") for move, words in (("same", "the same"), ("changed", "another")))
        asked = []
        for first, second, third, move in ((same, same, same, "same"), (same, same, changed, "changed"), (same, same, "no answer", None), (same, changed, None, "changed"),
                                           (changed, same, None, "changed"), (changed, changed, None, "changed"), (same, "no answer", None, None), ("no answer", changed, None, "changed")):
            with self.subTest(first=first[:20], second=second[:20], third=str(third)[:20]):
                self.setUp()
                self.for_unstick = [ticket(moves=["same", "changed"], findings=["before: the [ last ] line -- now: the [ final ] line"], **{"class": "not_told"})]
                self.first, self.second = lambda: (200, first), lambda: (200, second)
                asked.clear()
                self.frontier = lambda model, body: (asked.append(model), (200, third or same))[1]
                self.lead.unsticking.pass_once()
                self.assertEqual([sent["decision"] for sent in self.taken], [move] if move else [])
                self.assertEqual(bool(asked), third is not None, "the frontier is asked only when the lab's two, one family, both say `same`")
                if move:
                    (sent,) = self.taken
                    self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
                    fields, problem = unstick.parse_body(move, sent["body"], groom.done_shape)
                    self.assertEqual((problem, fields["task_hash"]), ("", "a" * 32))
        self.assertIsNone(unsticking.parse_reading(same, T.lead.strict_object, T.lead.text_ok, ticket()), "no other ticket's move")

    def test_a_drop_says_whether_it_is_the_same_work_and_may_name_nothing(self):
        from agentlib import groom, unstick
        import broker as broker_mod
        done, title = "The parser test for a file without a final newline passes.", "Keep a file's last line"
        for same, done_when, name in ((True, done, title), (False, done, title), (False, "", "")):
            with self.subTest(same=same, name=name):
                self.setUp()
                answer = json.dumps({**json.loads(reading("drop", done=done_when, title=name)), "same": same})
                self.first = self.second = lambda: (200, answer)
                self.frontier = lambda model, body: (200, answer)       # a drop takes two families
                self.assertEqual(self.lead.unsticking.pass_once(), 1)
                (sent,) = self.taken
                self.assertIs(json.loads(sent["body"])["same"], same)
                self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]))
                self.assertIs(unstick.parse_body("drop", sent["body"], groom.done_shape)[0]["same"], same)
        def parsed(move, **more):
            return unsticking.parse_reading(json.dumps({**json.loads(reading(move)), **more}), T.lead.strict_object, T.lead.text_ok, ticket())
        self.assertIsNone(parsed("drop"), "an answer without `same` names the ticket that replaces it")
        self.assertIsNone(parsed("drop", same=True), "the same work has its new words")
        self.assertIsNone(parsed("drop", same="yes"))
        self.assertNotIn("same", parsed("rule", same=False), "a drop's word, or a follow-up's")
        self.assertIs(parsed("rule", done_when=done, title=title, same=False)["same"], False)

    def test_a_follow_up_says_whether_it_fits_this_ticket_only_to_an_engine_that_asks(self):
        from agentlib import groom, unstick
        answer = json.dumps({**json.loads(reading("rule", done="The settings screen test for an empty name passes.",
                                                  title="Check an empty name on the settings screen")), "same": False})
        for more, sent_same in (({"leftovers": True}, False), ({}, None)):
            with self.subTest(more=more):
                self.setUp()
                self.for_unstick = [ticket(**more)]
                self.first = self.second = lambda: (200, answer)
                # The lab's two are one family: the frontier settles it, with the same answer.
                self.frontier = lambda model, body: (200, answer)
                self.assertEqual(self.lead.unsticking.pass_once(), 1)
                (sent,) = self.taken
                self.assertIs(json.loads(sent["body"]).get("same"), sent_same)
                self.assertIs(unstick.parse_body("rule", sent["body"], groom.done_shape)[0].get("same"), sent_same)

    def test_a_look_is_no_move_without_the_lab_reads(self):
        if self.lead.unsticking.lab is not None:
            return                          # test_labreading.py runs these tests with them on
        self.for_unstick = [ticket(moves=["rule", "look"])]
        answer = reading("look")
        self.first = self.second = lambda: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])

    def tickets(self, n):
        out = []
        for k in range(n):
            entry = ticket()
            entry["key"] = f"unstick/app#{100 + k}/20270115T08"
            entry["card"] = f"app#{100 + k}"
            out.append(entry)
        return out

    def test_several_tickets_read_at_once_each_moved_once(self):
        """2026-12-20: one ticket at a time, about 65 s each, while the lab's model server had none waiting."""
        import threading as th
        import time as tm

        uns = self.lead.unsticking
        self.for_unstick = self.tickets(6)
        lock, now, most, moved, three = th.Lock(), [0], [0], [], th.Event()
        original = uns.move

        def move(entry):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
                if now[0] == 3:
                    three.set()
            three.wait(20)       # until three are in here together: on a busy machine the third may start late
            tm.sleep(0.05)       # and long enough for a fourth, if one were let in
            with lock:
                now[0] -= 1
            moved.append(entry["key"])
            return original(entry)

        uns.move = move
        self.assertEqual(uns.at_once, 3)
        self.assertEqual(uns.pass_once(), 6)
        self.assertEqual(sorted(moved), sorted(t["key"] for t in self.for_unstick), "each ticket moved once")
        self.assertEqual(sorted(sent["key"] for sent in self.taken), sorted(moved))
        self.assertEqual(most[0], 3, "three at once, never more than the setting")
        uns.move = original
        self.assertEqual(uns.pass_once(), 0, "read once a window, as before")

    def test_a_slow_answer_lowers_nothing_and_a_quick_pass_brings_one_more(self):
        """2026-12-23: one ticket of 170 s in a pass put the lead back to one at a time, for the rest of the evening."""
        import time as tm
        from unittest import mock

        uns = self.lead.unsticking
        uns.clock = tm.monotonic
        self.for_unstick = self.tickets(2)
        with mock.patch.object(unsticking, "QUICK_SECONDS", 0.04):
            uns.move = lambda entry: (tm.sleep(0.06), "queued")[1]
            uns.pass_once()
            self.assertEqual(uns.at_once, 3, "slow is not refused")
            uns.at_once = 2
            uns.pass_once()
            self.assertEqual(uns.at_once, 2, "nor does a slow pass raise it")
            uns.move = lambda entry: "queued"
            uns.pass_once()
            self.assertEqual(uns.at_once, 3, "one more after a quick pass")
            uns.pass_once()
            self.assertEqual(uns.at_once, 3, "never past the setting")

    def test_a_failed_reading_backs_off_and_never_ends_the_pass(self):
        uns = self.lead.unsticking
        self.for_unstick = self.tickets(2)
        calls = []
        original = uns.move

        def move(entry):
            calls.append(entry["key"])
            if len(calls) == 1:
                raise RuntimeError("the lab went away")
            return original(entry)

        uns.move = move
        self.assertEqual(uns.pass_once(), 1, "the other ticket still moved")
        self.assertEqual(uns.at_once, 2)

    def test_a_full_pass_starts_the_next_without_the_wait(self):
        uns = self.lead.unsticking
        self.for_unstick = self.tickets(5)
        ticks = iter(range(0, 100000, 200))         # each look at the clock is 200 s on: the first ones fill the pass
        uns.passes.clock = lambda: float(next(ticks))
        uns.pass_once()
        self.assertEqual(uns.passes.ended, "time")
        self.assertEqual(uns.passes.wait(unsticking.POLL_SECONDS), passtime.AGAIN_SECONDS)
        uns.passes = passtime.PassTime()
        uns.pass_once()
        self.assertEqual((uns.passes.ended, uns.passes.wait(unsticking.POLL_SECONDS)), ("all", unsticking.POLL_SECONDS))

    def test_a_cut_short_reading_is_the_models_not_the_labs(self):
        """2026-12-20, the first pass live: every reading counted as failed and the lead went back to one at a time,
        though 7 of 8 tickets moved. An answer cut short or unreadable is the model's; only the lab refusing counts."""
        import io
        import urllib.error

        import lead as lead_mod

        class Answer(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener_of(kind):
            def opener(request, timeout):
                if kind == "503":
                    raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, io.BytesIO(b""))
                if kind == "timeout":
                    raise TimeoutError("slow")
                if kind == "no connection":
                    raise urllib.error.URLError(ConnectionRefusedError("away"))
                finish = "length" if kind.startswith("length") else "stop"
                return Answer(json.dumps({"choices": [{"message": {"content": None if "thinking" in kind else "{}"}, "finish_reason": finish}]}).encode())
            return opener

        for kind, why in (("stop", ""), ("length", "length"), ("length in its thinking", "length"), ("503", "capacity"), ("timeout", "late"), ("no connection", "capacity")):
            with self.subTest(kind=kind):
                gateway = lead_mod.Gateway(self.settings, opener=opener_of(kind))
                gateway._key = lambda: "k"
                answer = gateway.chat("hive", "system", "user")
                self.assertEqual(gateway.chat_failure(), why)
                self.assertEqual(answer is None, kind != "stop")
                self.lead.gateway = gateway
                self.assertEqual(self.lead.unsticking._capacity_failed(answer), why in ("capacity", "late"))

    def test_the_second_reading_has_time_for_its_whole_budget(self):
        """2026-12-20: at the lab model's 0.04 s a token, a second reading that used most of its 2000 tokens
        ran past the lead's 90 s, counted as the lab refusing, and halved how many were read at once."""
        timeouts = {}
        real_opener = self.lead.gateway.opener

        def opener(request, timeout):
            if request.full_url.endswith("/v1/chat/completions"):
                timeouts.setdefault(json.loads(request.data)["model"], timeout)
            return real_opener(request, timeout)

        self.lead.gateway.opener = opener
        self.lead.unsticking.pass_once()
        self.assertEqual(timeouts["qwen3.8-flash-next"], 240.0, "2000 tokens at 0.1 s, and 40 s of room")
        self.assertEqual(timeouts["hive"], 180.0, "the quick one is mostly the wait for its first token")
        with mock.patch.object(unsticking, "SECOND_MAX_TOKENS", 3000):
            self.assertEqual(self.lead.unsticking.second_seconds(), 340.0, "it follows the budget")
        import dataclasses
        with mock.patch.object(self.lead, "settings", dataclasses.replace(self.lead.settings, model_seconds=300.0)):
            self.assertEqual(self.lead.unsticking.second_seconds(), 300.0, "never under the lead's own")
            self.assertEqual(passtime.lab_seconds(self.lead.settings), 300.0)

    def test_a_thinking_reading_cut_short_gets_more_room_next_time(self):
        """2026-12-23: one in ten ended at 2000 tokens with no answer, and the ticket got the same 2000 an hour later."""
        asked, ends = [], "length"

        def rig(lead):
            real = lead.gateway.chat

            def chat(model, *a, **k):
                lead.gateway.cut = ""
                if model == "hive":
                    return real(model, *a, **k)
                asked.append((k["max_tokens"], k["seconds"]))
                lead.gateway.cut = ends
                return None if ends else real(model, *a, **k)
            lead.gateway.chat, lead.gateway.chat_failure = chat, lambda: lead.gateway.cut
            return lead

        def window(lead, hour, card="app#12"):
            self.for_unstick = [ticket(key=f"unstick/{card}/20270115T{hour:02d}", card=card, moves=["rule", "narrow", "drop"], stop=f"Stopped at {hour}.")]
            lead.unsticking.pass_once()
            return asked[-1]

        lead = rig(self.lead)
        self.assertEqual(window(lead, 1), (2000, 240.0))
        self.assertEqual(window(lead, 2), (4000, 440.0), "the same room again would end the same way")
        self.assertEqual(window(lead, 3, "app#13"), (2000, 240.0), "another ticket is not touched")
        ends = "capacity"
        self.assertEqual(window(rig(self.make()), 4), (4000, 440.0), "remembered over a restart")
        self.assertEqual(window(lead, 5), (4000, 440.0))
        self.assertEqual(window(lead, 6), (4000, 440.0), "one given up says nothing about its length")
        ends = ""
        self.assertEqual(window(lead, 7), (4000, 440.0))
        self.assertEqual(window(lead, 8), (2000, 240.0), "it answered: back to the usual")

    def test_a_reading_given_up_is_no_word_on_the_ticket(self):
        """2026-12-23: four tickets in a row were `unsure` because the lab's model was slow, and waited an hour for their next window."""
        key, late = self.for_unstick[0]["key"], lambda: (503, "")
        drop = lambda: (200, DROP)  # noqa: E731
        self.frontier = lambda model, body: (429, "")
        for first, second in ((late, late), (drop, late), (late, drop)):
            self.first, self.second = first, second
            self.lead.unsticking.pass_once()
            self.assertEqual(self.taken, [])
            self.assertIn('"result":"no_reading"', "".join(self.lines).replace(" ", ""))
            for lead in (self.lead, self.make()):          # the next pass, and one after a restart
                self.assertEqual([e["key"] for e in lead.unsticking.waiting()], [key], "asked again, with nothing used up")
        self.first, self.second = (lambda: (200, reading("narrow", done="The parser test for a file without a final newline passes."))), late
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual([sent["decision"] for sent in self.taken], ["narrow"], "what the other reading names goes on as before")

    def test_the_log_says_when_the_thinking_reading_was_cut_short(self):
        self.lead.gateway.chat_failure = lambda: "length"
        original = self.second
        self.second = lambda: (200, "")
        real_chat = self.lead.gateway.chat

        def chat(model, *a, **k):
            answer = real_chat(model, *a, **k)
            return None if model == "qwen3.8-flash-next" else answer

        self.lead.gateway.chat = chat
        self.lead.unsticking.pass_once()
        self.second = original
        self.assertIn('"second_empty":"length"', open(self.settings.log_path).read())

    def test_a_reading_that_comes_back_empty_backs_off(self):
        # The gateway answers None on a refusal, a timeout or a spent route: never raised, still a failure.
        uns = self.lead.unsticking
        self.for_unstick = self.tickets(2)
        self.first = lambda: (429, "")
        uns.pass_once()
        self.assertEqual(uns.at_once, 2, "a 429 from the lab is the lab's")
        import dataclasses
        for others, most, stays in ((2, 3, 2), (3, 3, 2), (4, 1, 1)):
            uns.lead.settings = dataclasses.replace(uns.lead.settings, unstick_at_once=most)
            self.for_unstick = [dict(t, key=t["key"].replace("#1", f"#{others}"), card=t["card"].replace("#1", f"#{others}")) for t in self.tickets(2)]
            before = uns._failed_readings
            uns.pass_once()
            self.assertGreater(uns._failed_readings, before)
            self.assertEqual(uns.at_once, stays, "never below two, unless the setting itself says one")

    def test_a_reading_whose_time_was_up_lowers_nothing(self):
        uns = self.lead.unsticking
        self.for_unstick = self.tickets(2)
        real, said = self.lead.gateway.opener, []

        def opener(request, timeout):
            if request.full_url.endswith("/v1/chat/completions") and json.loads(request.data)["model"] == "qwen3.8-flash-next":
                raise TimeoutError("still answering")
            return real(request, timeout)

        self.lead.gateway.opener = opener
        self.lead.log.say = lambda **fields: said.append(fields)
        uns.pass_once()
        self.assertEqual(uns.at_once, 3)
        [line] = [line for line in said if line["event"] == "unstick_pass"]
        self.assertEqual((line["failed"], line["late"]), (0, 2))

    def test_a_key_twice_in_one_feed_is_moved_once(self):
        self.for_unstick = [ticket(), ticket()]
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual(len(self.taken), 1)

    def test_a_card_answered_is_read_again_only_when_it_changed_or_its_retry_time_passed(self):
        """2026-12-21, 21:34 to 03:55 UTC: 67 answers on 35 cards, 32 of them
        a card answered before. 15 were a narrow the tick held each hour
        (brodec#1044: six narrows in six hours, none taken), 12 a card whose
        move still waited for a tick, offered again under the next window's
        key. The window alone is no change."""
        uns, now = self.lead.unsticking, [1800000000.0]
        uns.clock = lambda: now[0]
        narrow = reading("narrow", done="The parser test for a file without a final newline passes.")
        self.first = self.second = lambda: (200, narrow)
        cap = "The reviewer has reviewed this ticket 6 times over all its attempts, which is the cap (waited {} h)."
        self.for_unstick = [ticket(moves=["narrow", "drop"], state="0123456789abcdef", stop=cap.format(1))]
        self.assertEqual(uns.pass_once(), 1)
        self.assertEqual(len(self.taken), 1)
        # The next window, nothing changed (the tick held the narrow, or has not decided it yet): not read.
        now[0] += 3600
        self.for_unstick = [ticket(key="unstick/app#12/20270115T07", moves=["narrow", "drop"], state="0123456789abcdef",
                                   task_at="2027-01-15T07:00:00Z", reviews={"used": 5, "cap": 6},
                                   stop=cap.format(2.5))]
        self.assertEqual(uns.waiting(), [])
        self.assertEqual(uns.pass_once(), 0)
        self.assertEqual(uns.unchanged, 1)
        self.assertIn('"unchanged":1', open(self.settings.log_path).read() + "".join(map(str, self.lines)), "said, though nothing was read")
        self.assertEqual(len(self.taken), 1, "no second read, no second request")
        # Past the retry time on the same basis: read again, without the move the tick did not take.
        now[0] += unsticking.REANSWER_SECONDS
        self.for_unstick[0]["key"] = "unstick/app#12/20270115T10"
        (offered,) = uns.waiting()
        self.assertEqual(offered["moves"], ["narrow", "drop"], "a drop is never the one answer left")
        drop = json.dumps({**json.loads(reading("drop", done="The parser keeps a file's last line in its own test.", title="Keep a file's last line")),
                           "same": True})
        self.first = self.second = lambda: (200, drop)
        self.frontier = lambda model, body: (200, drop)       # a drop takes two families
        self.assertEqual(uns.pass_once(), 1)
        self.assertEqual([t["decision"] for t in self.taken], ["narrow", "drop"])
        # Every move answered on this basis: all of them again after the retry time, never none.
        now[0] += unsticking.REANSWER_SECONDS
        self.for_unstick[0]["key"] = "unstick/app#12/20270115T14"
        self.assertEqual(uns.waiting()[0]["moves"], ["narrow", "drop"])

    def test_what_changes_a_cards_basis(self):
        """A new stop, a new finding, another start, an edit of the ticket, or
        the tick's state (its pull request, a comment, the hold's start):
        read again at once. The window, the snapshot's time, the moves and
        a duration in the stop's words: not."""
        uns = self.lead.unsticking
        self.first = self.second = lambda: (200, reading())
        self.for_unstick = [ticket(state="0123456789abcdef")]
        self.assertEqual(uns.pass_once(), 1)
        same = {"key": "unstick/app#12/20270115T09", "task_at": "2027-01-15T09:00:00Z", "moves": ["rule", "drop"], "reviews": None}
        changed = {"stop": "The agent says this cannot be done honestly as asked, and why: the fixture is missing.", "class": "blocked",
                   "findings": ["The test asserts nothing."], "starts": 3, "task_hash": "b" * 32, "text": "The parser drops the last line and the first.",
                   "state": "fedcba9876543210"}
        for name, value in changed.items():
            with self.subTest(changed=name):
                self.for_unstick = [ticket(**same, **{"state": "0123456789abcdef", name: value})]
                self.assertEqual(len(uns.waiting()), 1, f"{name} changed: read again")
        self.for_unstick = [ticket(**same, state="0123456789abcdef")]
        self.assertEqual(uns.waiting(), [])
        self.assertNotEqual(unsticking.basis(ticket(stop="Held: too large (812 lines)")), unsticking.basis(ticket(stop="Held: too large (640 lines)")),
                            "a count in the stop is the stop")
        self.assertEqual(unsticking.basis(ticket(stop="Waited 3 h since 2027-01-15T06:00:00Z.")),
                         unsticking.basis(ticket(stop="Waited 4.5 hours since 2027-01-15T09:30:00Z.")), "the clock is not")
        self.assertEqual(unsticking.basis(ticket(stop="Stopped 2 h ago.")), unsticking.basis(ticket(stop="Stopped 5 hours ago.")))
        self.assertNotEqual(unsticking.basis(ticket(stop="The timeout must be 30 seconds.")), unsticking.basis(ticket(stop="The timeout must be 60 seconds.")),
                            "a number that is not elapsed time is the stop's own")
        self.assertNotEqual(unsticking.basis(ticket(stop="Needs a split: 3 days of work.")), unsticking.basis(ticket(stop="Needs a split: 9 days of work.")))
        for limit in ("The job must time out after {} minutes.", "Hold the lock for {} hours.", "Keep {} days of logs."):
            self.assertNotEqual(unsticking.basis(ticket(stop=limit.format(3))), unsticking.basis(ticket(stop=limit.format(9))), limit)
        self.assertEqual(unsticking.basis(ticket(stop="Waited for 3 h.")), unsticking.basis(ticket(stop="Waited for 7 hours.")))

    def test_a_state_that_goes_back_keeps_its_time_and_moves_across_a_restart(self):
        """The review of this change: A, then B, then A again within the
        retry time is still A answered; after it, A's moves are left out."""
        uns, now = self.lead.unsticking, [1800000000.0]
        uns.clock = lambda: now[0]
        self.first = self.second = lambda: (200, reading())
        a, b = "0123456789abcdef", "fedcba9876543210"
        self.for_unstick = [ticket(state=a)]
        self.assertEqual(uns.pass_once(), 1)
        now[0] += 600
        self.for_unstick = [ticket(key="unstick/app#12/20270115T07", state=b)]
        self.assertEqual(uns.pass_once(), 1, "B is a change")
        for lead_ in (self.lead, self.make()):
            lead_.unsticking.clock = lambda: now[0]
            self.for_unstick = [ticket(key="unstick/app#12/20270115T08", state=a)]
            self.assertEqual(lead_.unsticking.waiting(), [], "back to A within its retry time")
        now[0] += unsticking.REANSWER_SECONDS
        again = self.make()
        again.unsticking.clock = lambda: now[0]
        self.assertEqual(again.unsticking.waiting()[0]["moves"], ["narrow", "drop"], "A's rule left out after its retry time")

    def test_a_retry_never_leaves_only_a_move_the_entry_cannot_carry(self):
        """The review of this change: with no task snapshot a narrow is no move
        (`_narrowable`), so after an answered drop it is not "another": the
        retry offers every move again rather than only one that always fails."""
        uns, now = self.lead.unsticking, [1800000000.0]
        uns.clock = lambda: now[0]
        bare = {k: v for k, v in ticket(moves=["narrow", "drop"]).items() if k not in ("task_card", "task_hash", "task_at")}
        drop = json.dumps({**json.loads(reading("drop", done="The parser keeps a file's last line in its own test.", title="Keep a file's last line")),
                           "same": True})
        self.first = self.second = lambda: (200, drop)
        self.frontier = lambda model, body: (200, drop)       # a drop takes two families
        self.for_unstick = [bare]
        self.assertEqual(uns.pass_once(), 1)
        now[0] += unsticking.REANSWER_SECONDS
        self.for_unstick = [dict(bare, key="unstick/app#12/20270115T10")]
        self.assertEqual(uns.waiting()[0]["moves"], ["narrow", "drop"])

    def test_a_restarted_lead_remembers_what_it_answered(self):
        self.first = self.second = lambda: (200, reading())
        self.for_unstick = [ticket()]
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        again = self.make()
        self.for_unstick = [ticket(key="unstick/app#12/20270115T07")]
        self.assertEqual(again.unsticking.waiting(), [], "the log says it answered this card on this basis")
        self.for_unstick = [ticket(key="unstick/app#12/20270115T07", starts=3)]
        self.assertEqual(len(again.unsticking.waiting()), 1)

    def test_a_full_pass_that_moved_nothing_waits_as_before(self):
        uns = self.lead.unsticking
        self.for_unstick = self.tickets(14)
        uns.move = lambda entry: "full"
        uns.pass_once()
        self.assertEqual(uns.passes.ended, "queue_full")
        self.assertLessEqual(uns.passes.read, 2 * unsticking.passtime.REFUSALS, "the tickets being read when it said so, no more")
        self.assertEqual(uns.passes.wait(unsticking.POLL_SECONDS), unsticking.POLL_SECONDS, "no quick loop of refusals")

    def test_the_frontier_is_asked_one_at_a_time(self):
        import threading as th
        import time as tm

        uns = self.lead.unsticking
        lock, now, most = th.Lock(), [0], [0]

        def respond(*a, **k):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            tm.sleep(0.03)
            with lock:
                now[0] -= 1
            return None

        uns.lead.gateway.respond = respond
        threads = [th.Thread(target=uns.tie_break, args=(ticket(),)) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(most[0], 1, "its spent-route state is written one answer at a time")

    def test_the_setting_is_one_to_six(self):
        import lead as lead_mod
        self.assertEqual(lead_mod.Settings.unstick_at_once, 3)
        self.assertEqual(lead_mod.parse_settings(json.dumps(self.settings_dict(unstick_at_once=5))).unstick_at_once, 5)
        for bad in (0, 7, True, "3"):
            with self.subTest(bad=bad), self.assertRaises(lead_mod.SettingsError):
                lead_mod.parse_settings(json.dumps(self.settings_dict(unstick_at_once=bad)))

    def test_the_second_reading_thinks_briefly(self):
        """2026-12-20: the 8000-token second reading timed out on 12 of 30 replayed tickets; brief, in 2000, none did."""
        self.lead.unsticking.pass_once()
        second = [json.loads(call["body"]) for call in self.gateway.seen if json.loads(call["body"])["model"] == "qwen3.8-flash-next"]
        self.assertTrue(second)
        self.assertEqual(second[0]["max_tokens"], unsticking.SECOND_MAX_TOKENS)
        self.assertEqual(unsticking.SECOND_MAX_TOKENS, 2000)
        self.assertTrue(second[0]["messages"][0]["content"].endswith(unsticking.SECOND_BRIEF))
        hive = [json.loads(call["body"]) for call in self.gateway.seen if json.loads(call["body"])["model"] == "hive"]
        self.assertNotIn(unsticking.SECOND_BRIEF, hive[0]["messages"][0]["content"], "the first reading as before")

    def test_the_second_readings_thinking_ends_in_time_for_its_answer(self):
        """2026-12-27: in a day 70 of 357 second readings ran out of their 2,000 tokens still thinking, with no answer."""
        self.lead.unsticking.pass_once()
        sent = [json.loads(call["body"]) for call in self.gateway.seen]
        second = next(body for body in sent if body["model"] == "qwen3.8-flash-next")
        self.assertEqual(second["thinking_token_budget"], unsticking.SECOND_THINKING_TOKENS)
        self.assertGreaterEqual(second["max_tokens"] - second["thinking_token_budget"], 500, "an answer took 185 tokens at most in 19 of 20")
        for body in sent:
            if body["model"] == "hive":
                self.assertFalse({"thinking_token_budget", "response_format"} & set(body), "it doesn't think: sent as before")
        shape = second["response_format"]["json_schema"]["schema"]
        self.assertEqual(shape["properties"]["move"]["enum"], self.for_unstick[0]["moves"], "only a move this ticket allows")
        self.assertEqual(set(shape["required"]), unsticking.KEYS | {"same"}, "no files are asked for where the ticket offers none")

    def test_the_answers_form_has_files_only_where_the_ticket_offers_some(self):
        for extra in ({"files": ["scripts/review.py"]}, {"tests": [{"path": "tests/test_parse.py"}]}):
            with self.subTest(extra=extra):
                shape = unsticking.answer_shape(ticket(**extra))
                self.assertEqual(shape["properties"]["files"]["maxItems"], unsticking.FILES_MOST)
                self.assertIn("files", shape["required"])
        self.assertNotIn("files", unsticking.answer_shape(ticket())["properties"])

    def test_old_feed_without_snapshot_cannot_request_a_narrowing(self):
        self.for_unstick = [ticket(task_hash=None)]
        answer = reading("narrow", done="The parser test for a file without a final newline passes.")
        self.first = self.second = lambda: (200, answer)
        self.frontier = lambda model, body: (200, answer)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])

    def setUp(self):
        self.for_unstick = [ticket()]
        self.pad = ""
        super().setUp()
        self.first = lambda: (200, reading())
        self.second = lambda: (200, reading(why="Only the description's wording is wrong; fix it in one run, the code stands."))
        self.local = lambda body: self.first() if body["model"] == "hive" else self.second()
        self.frontier = lambda model, body: (200, reading(why="The frontier says the code stands and only the description is wrong."))

    def models(self):
        """The models asked, in the order of the requests the gateway saw."""
        return [json.loads(call["body"])["model"] for call in self.gateway.seen]

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_unstick": self.for_unstick, **({"pad": self.pad} if self.pad else {})}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_what_vector_asked_for_goes_first_and_sooner_than_its_window(self):
        ask, told = "vra_" + "a" * 24, []

        def store(method, path, body=None):
            told.append((method, path, body))
            return 200, {"asks": [{"id": ask}]}
        self.lead.asks.store = store
        self.for_unstick = [dict(ticket(), key=f"unstick/app#{n}/20270115T06", card=f"app#{n}") for n in range(100, 115)] + [ticket(ask=ask)]
        self.lead.unsticking.at_once = 1
        # Read before and still waiting: such a one goes after the rest (passtime.py), but not one VECTOR asked for.
        self.lead.unsticking.passes._before = {KEY: 3}
        self.local_reported = "hive"
        two = mock.patch.object(unsticking.families, "second_reading", return_value=True)     # the two readings alone decide
        two.start()
        self.addCleanup(two.stop)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken[0]["key"], KEY, "the last of sixteen in the feed")
        line = "The Lead chose to let its change stand and go on: Only the description's wording is wrong; fix it in one run, the code stands."
        self.assertEqual(told[-1], ("POST", f"/v1/vector/asks/{ask}/done", {"schema": 1, "result": "done", "line": line}))
        # Asked again just after: that move is on its way. Half an hour on, it is read again, without the move that didn't help.
        self.for_unstick, sent = [ticket(ask=ask)], len(self.taken)
        self.lead.unsticking.pass_once()
        self.assertEqual((len(self.taken), told[-1][2]["line"]), (sent, "The Lead has just chosen to let its change stand and go on and asked for it."))
        self.lead.unsticking.clock = lambda: self.lead.clock() + unsticking.ASKED_REANSWER_SECONDS + 1
        (entry,) = self.lead.unsticking.waiting()
        self.assertEqual(entry["moves"], ["narrow", "drop"])
        self.for_unstick = [ticket()]
        self.assertEqual(self.lead.unsticking.waiting(), [], "nobody asked: it waits for its own time")

    def test_a_ticket_no_model_could_read_is_answered_so(self):
        told = []
        self.lead.asks.store = lambda method, path, body=None: (told.append(body), (200, {"asks": [{"id": "vra_" + "a" * 24}]}))[1]
        self.frontier = lambda model, body: (500, "")
        self.for_unstick = [ticket(ask="vra_" + "a" * 24)]
        for answer, line in (((500, ""), unsticking.NOT_READ), ((200, "I would rather think about it."), "The Lead read it and could not settle on a step.")):
            self.first = self.second = lambda answer=answer: answer
            self.lead.unsticking.pass_once()
            self.assertEqual((told[-1]["result"], told[-1]["line"]), ("refused", line))

    def test_both_agree_and_the_request_has_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["paths"]),
                         ("unstick", "unstick", KEY, "rule", "", []))
        # The lab's two are one family: the frontier settles it, in its words.
        self.assertEqual(json.loads(sent["body"])["why"], "The frontier says the code stands and only the description is wrong.")
        self.assertEqual(sorted(self.models()), ["gpt-6.2-sol", "hive", "qwen3.8-flash-next"])
        import broker as broker_mod
        from agentlib import groom, policy, unstick
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "rule", "and the tick")
        self.assertEqual(unstick.parse_body("rule", sent["body"], groom.done_shape)[1], "", "and its words")
        self.assertEqual(self.lead.unsticking.pass_once(), 0, "read once a window")
        self.assertEqual(self.make().unsticking.waiting(), [], "a restart remembers it from the log")

    def test_two_lab_readings_of_one_family_are_one_reading(self):
        """hive and a second lab model agree: one family, so the frontier is asked, whatever route was set."""
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertIn("gpt-6.2-sol", self.models(), "the frontier was asked: the lab's two are one reading")
        log = open(self.settings.log_path).read()
        self.assertIn('"how":"frontier"', log)
        self.assertNotIn('"how":"agreed"', log)

    def test_a_second_route_another_family_answered_is_two(self):
        """The families of the models that answered decide, not the routes asked: of two families, the lab pair's agreement stands."""
        self.local_reported = "hive"
        with mock.patch.object(unsticking.families, "second_reading", return_value=True) as check:
            self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertNotIn("gpt-6.2-sol", self.models(), "two families agreed: no frontier")
        self.assertEqual(check.call_args.args[0], "hive", "the local reply's model, against the second reply's")

    def test_a_local_reply_naming_no_model_is_never_taken_for_the_route(self):
        """Who answered the local reading unknown: never two readings, whatever the second reply names."""
        with mock.patch.object(unsticking.families, "second_reading", return_value=True):
            self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertIn("gpt-6.2-sol", self.models(), "the frontier was asked")

    def test_the_frontier_breaks_a_tie_between_the_lab_readings(self):
        self.second = lambda: (200, reading("drop", "Nothing narrower would pass; drop it and file the parser part alone.",
                                            "The parser test for a file without a final newline passes.", "Keep a file's last line"))
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual(sent["decision"], "rule", "the frontier named the local model's move")
        self.assertEqual(json.loads(sent["body"])["why"], "The frontier says the code stands and only the description is wrong.")
        self.assertIn("gpt-6.2-sol", self.models(), "asked only for the tie")
        self.assertIn('"how":"frontier"', open(self.settings.log_path).read())

    def test_unsure_takes_the_most_concrete_move_at_once_never_another_window(self):
        """2026-12-12: 37% of VECTOR's readings were unsure and each ticket
        was offered again an hour later. Now a split or a narrowing goes
        first, a ruling last, in the same window."""
        split = reading("narrow", "The line parser alone can be done; the second parser is its own ticket.",
                        "The parser test for a file without a final newline passes.", "Add the second parser on its own")
        self.second = lambda: (200, split)
        self.frontier = lambda model, body: (429, "")
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["title"]), ("narrow", "Add the second parser on its own"))
        (line,) = [json.loads(line) for line in open(self.settings.log_path) if '"how":"fallback"' in line]
        self.assertEqual((line["local"], line["second"], "frontier" in line), ("rule", "narrow", False), "whose move it was can be read")
        self.assertEqual(unsticking.fallback([None, json.loads(DROP), json.loads(reading())])["move"], "rule", "never a drop, whatever comes first")
        self.assertIsNone(unsticking.fallback([json.loads(DROP), {"move": "done"}]), "nor a done")
        self.assertEqual(unsticking.fallback([json.loads(reading("writer", "The other writer reads the parser differently and may pass it.")),
                                              json.loads(reading())])["move"], "writer")
        self.assertIsNone(unsticking.fallback([None, None, None]))

    def ends(self, third, **changes):
        """Both lab readings end the ticket; `third` is what the frontier says."""
        self.setUp()
        self.for_unstick = [ticket(**changes)]
        end = changes.get("end") or (DONE if changes.get("class") == "pr_merged" else DROP)
        self.first = self.second = lambda: (200, end)
        self.frontier = lambda model, body: third
        self.lead.unsticking.pass_once()

    def test_a_ticket_ends_only_when_two_families_say_so(self):
        """2026-12-23, the plans used up: 24 drops and 2 dones went out on the lab model's word alone, its two readings of one
        family; 12 of the 25 tickets should have stayed, two of them the owner's own asks."""
        merged = {"class": "pr_merged", "moves": ["done", "narrow"]}
        for name, changes, third, sent in (
                ("a drop, no second family", {}, (429, ""), []), ("a done, no second family", merged, (429, ""), []),
                ("a drop both name", {}, (200, DROP), ["drop"]), ("a done both name", merged, (200, DONE), ["done"]),
                ("the other family would go on", {}, (200, reading()), ["rule"]),
                ("an answer of the other family that is none", {}, (200, "I would close it."), [])):
            with self.subTest(name):
                self.ends(third, **changes)
                self.assertEqual([t["decision"] for t in self.taken], sent)
                self.assertEqual('"result":"held"' in open(self.settings.log_path).read(), not sent)

    def test_an_end_the_frontier_alone_names_is_not_taken(self):
        """The other family says drop, the lab's two do not: their move goes on, and one family's end is no end."""
        self.first = self.second = lambda: (200, reading("narrow", done="The parser test for a file without a final newline passes."))
        self.frontier = lambda model, body: (200, DROP)
        self.lead.unsticking.pass_once()
        self.assertEqual([t["decision"] for t in self.taken], ["narrow"])
        self.setUp()
        self.first = self.second = lambda: (500, "")
        self.frontier = lambda model, body: (200, DROP)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [], "the only answer there was: one family")

    def test_two_kinds_of_end_are_no_agreement(self):
        self.for_unstick = [ticket(**{"class": "pr_merged", "moves": ["done", "drop"]})]
        self.first = self.second = lambda: (200, DONE)
        self.frontier = lambda model, body: (200, DROP)
        self.lead.unsticking.pass_once()
        self.assertEqual(self.taken, [])
        self.assertIn("they did not agree", self.said("held")["says"])

    def test_one_family_still_opens_narrows_and_rules(self):
        """They lead to work a reviewer of another family checks."""
        narrow = reading("narrow", done="The parser test for a file without a final newline passes.")
        held = dict(moves=["open", "narrow", "drop"], path="tests/test_parser.py", open_path="tests/test_parser.py", open_epoch="20270115T050000Z",
                    **{"class": "needs_file"})
        opened = reading("open", why="The ticket asks for a test of the empty-file case in the existing parser test.")
        for answer, changes, move in ((reading(), {}, "rule"), (narrow, {}, "narrow"), (opened, held, "open")):
            with self.subTest(move):
                self.setUp()
                self.for_unstick = [ticket(**changes)]
                self.first, self.second = lambda answer=answer: (200, answer), lambda: (200, DROP)
                self.frontier = lambda model, body: (429, "")
                self.lead.unsticking.pass_once()
                self.assertEqual([t["decision"] for t in self.taken], [move])

    def said(self, result):
        """The log line a person reads, of the last ticket with this result."""
        found = [entry for entry in map(json.loads, self.lines) if entry.get("event") == "unstick" and entry.get("result") == result]
        return found[-1] if found else None

    def test_a_held_ticket_is_asked_again_when_a_second_family_has_room(self):
        uns = self.lead.unsticking
        now = [1_800_000_000.0]
        uns.clock = lambda: now[0]
        self.first = self.second = lambda: (200, DROP)
        spent = self.lead.gateway.spent
        for model in self.settings.frontier_models:
            spent.mark(model, 7 * 86400)
        self.assertEqual(uns.pass_once(), 1)
        self.assertEqual((self.taken, self.frontier_calls()), ([], []), "nothing sent, and no third question to nobody")
        self.assertIn("The Lead asks again when a second one has room.", self.said("held")["says"])
        asked = len(self.models())

        def window(hour, **changes):
            now[0] += 3601
            self.for_unstick = [ticket(key=f"unstick/app#12/20270115T{hour:02d}", **changes)]
            return uns.waiting()
        self.assertEqual((window(7), uns.held, uns.pass_once(), len(self.models())), ([], 1, 0, asked), "not read again while no second family has room")
        again = self.make()
        again.unsticking.clock = uns.clock
        self.assertEqual(again.unsticking.waiting(), [], "a restart remembers it")
        self.assertEqual(len(window(8, text="The parser drops a file's last line and its first.")), 1, "a change on the ticket is read at once")
        self.for_unstick = [ticket(key="unstick/app#12/20270115T09")]
        spent.until.clear()
        self.frontier = lambda model, body: (200, DROP)
        self.assertEqual(uns.pass_once(), 1)
        self.assertEqual([t["decision"] for t in self.taken], ["drop"], "two families now")
        self.assertEqual(uns._held, {})

    def test_a_held_ticket_vector_asked_about_is_answered_in_plain_words(self):
        told = []
        self.lead.asks.answer = lambda ask, result, line: told.append((result, line))
        self.lead.asks.first = lambda entries: entries
        self.for_unstick = [ticket(ask="ask-1")]
        self.first = self.second = lambda: (200, DROP)
        self.frontier = lambda model, body: (429, "")
        for model in self.settings.frontier_models:
            self.lead.gateway.spent.mark(model, 7 * 86400)
        self.lead.unsticking.pass_once()
        self.lead.unsticking.pass_once()
        self.assertEqual(told, [("refused", unsticking.HELD_ONE)] * 2, "asked twice, answered twice, read once")

    def test_the_third_question_never_goes_to_the_labs_own_model(self):
        """The chain ends on `hive`, the local model itself: its answer counted for nothing and took about 24 s a ticket."""
        import dataclasses
        lead_ = self.make(dataclasses.replace(self.settings, frontier_models=(*self.settings.frontier_models, "hive")))
        lead_.unsticking.waiting()
        self.first = self.second = lambda: (200, DROP)
        self.frontier = lambda model, body: (429, "")
        lead_.unsticking.pass_once()
        self.assertNotIn("hive", [call["model"] for call in self.frontier_calls()])
        self.assertTrue(lead_.gateway.other_family_has_room("unstick"))
        paid = lead_.settings.frontier_models[0]
        lead_.gateway.settings = dataclasses.replace(lead_.settings, only_for={model: ("triage",) for model in lead_.settings.frontier_models if model != "hive"})
        self.assertFalse(lead_.gateway.other_family_has_room("unstick"), "a model kept for other questions is no room")
        self.assertTrue(lead_.gateway.other_family_has_room("triage"), paid)

    def test_an_unsure_line_says_why_each_answer_was_no_move(self):
        self.for_unstick = [{k: v for k, v in ticket().items() if k != "task_hash"}]
        self.first = lambda: (200, "I would rather think about it.")
        self.second = lambda: (200, reading("narrow", done="The parser test for a file without a final newline passes."))
        self.frontier = lambda model, body: (200, reading("writer"))
        self.lead.unsticking.pass_once()
        line = self.said("unsure")
        self.assertEqual((line["local_empty"], line["second_empty"], line["frontier_empty"]), ("shape", "no_snapshot", "move_not_offered"))
        for bad, why in ((reading(why="too short"), "why"), (reading("narrow"), "done_when"), (reading(done="The parser test passes on it."), "title"),
                         (json.dumps({**json.loads(DROP), "same": "yes"}), "same")):
            self.assertEqual(unsticking.read_answer(bad, T.lead.strict_object, T.lead.text_ok, ticket()), (None, why))

    def test_only_a_ticket_no_model_could_read_waits_for_the_next_window(self):
        self.first = self.second = lambda: (200, "I would rather think about it.")
        self.frontier = lambda model, body: (429, "")
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertEqual((self.taken, self.lead.unsticking.waiting()), ([], []))
        self.assertIn('"result":"unsure"', open(self.settings.log_path).read())
        self.for_unstick = [ticket(key="unstick/app#12/20270115T08")]
        self.first = lambda: (200, reading())
        self.lead.unsticking.pass_once()
        (sent,) = self.taken
        self.assertEqual(sent["decision"], "rule", "one reading is enough once the others are down")

    def test_an_empty_second_model_is_the_older_pair(self):
        lead_ = self.make(T.lead.parse_settings(json.dumps(self.settings_dict(second_model=""))))
        self.assertEqual(lead_.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual(json.loads(sent["body"])["why"], "The frontier says the code stands and only the description is wrong.")
        self.assertNotIn("qwen3.8-flash-next", self.models())
        with self.assertRaises(T.lead.SettingsError):
            T.lead.parse_settings(json.dumps(self.settings_dict(second_model="not a model!")))

    def test_a_reasoning_block_before_the_answer_is_left_out(self):
        self.second = lambda: (200, "<think>The finding is only about the description.</think>\n" + reading())
        # Taken as answered by another family, so the two readings alone decide: the block is left out of the reading.
        self.local_reported = "hive"
        with mock.patch.object(unsticking.families, "second_reading", return_value=True):
            self.assertEqual(self.lead.unsticking.pass_once(), 1)
        self.assertNotIn("gpt-6.2-sol", self.models(), "the two readings agreed")

    def test_all_sixteen_offered_are_read_in_one_pass(self):
        """ticket 1243 and 2026-12-12: the feed offered sixteen stopped
        tickets and a pass read twelve (6 until then), whatever time it had left."""
        self.for_unstick = [ticket(key=f"unstick/app#{n}/20270115T06", card=f"app#{n}") for n in range(20, 36)]
        self.assertEqual(len(self.lead.unsticking.waiting()), 16)
        self.assertEqual(self.lead.unsticking.pass_once(), 16)
        self.assertEqual(sorted(t["key"] for t in self.taken), sorted(e["key"] for e in self.for_unstick))
        self.assertEqual(self.lead.unsticking.pass_once(), 0)

    def test_a_feed_over_a_mebibyte_is_still_read(self):
        """The broker takes a feed of 4 MiB and serves it with `<>&@` and the
        backtick as six-byte escapes: the lead reads an answer that large,
        where until 3 Dec 2026 it took 1 MiB at most."""
        self.pad = "x" * (1536 * 1024)
        self.assertEqual([e["key"] for e in self.lead.unsticking.waiting()], [KEY])
        self.assertGreaterEqual(T.lead.MAX_FEED_ANSWER_BYTES, 6 * 4194304 + 1024)

    def test_answers_are_read_strictly(self):
        def parse(text, **over):
            return unsticking.parse_reading(text, T.lead.strict_object, T.lead.text_ok, ticket(**over))
        self.assertIsNotNone(parse(reading()))
        for bad in ('{"move": "rule"}', reading("hold"), reading("writer"), reading(why="too short"), reading("narrow"),
                    reading("drop", done="The parser test for a file without a final newline passes."),
                    reading(done="The parser test for a file without a final newline passes."), "not json"):
            self.assertIsNone(parse(bad), bad)
        self.assertIsNone(parse(reading(), moves=["drop"]), "a move the ticket does not allow")
        follow = parse(reading(done="The settings test for an empty name passes.", title="Check an empty name on settings"))
        self.assertEqual(follow["title"], "Check an empty name on settings", "a ruling may name a follow-up")

    def test_a_blocked_ticket_is_reshaped_narrow_first(self):
        """ticket 1243: for a ticket the agent could not do honestly, the
        prompt prefers `narrow` (the doable part, the rest its own ticket),
        `rule` only for a settled objection, `drop` only when no honest
        version is worth doing; once restarted, only narrow or drop."""
        with open(os.path.join(os.path.dirname(HERE), "prompts", "unstick.md"), encoding="utf-8") as handle:
            prompt = " ".join(handle.read().split())
        for words in ('the agent cannot do it honestly as asked', 'Prefer "narrow"', 'the rest named in "title" when it is still wanted',
                      'Choose "rule" only when the agent\'s objection is already settled', 'Choose "drop" only when no honest version',
                      'its moves are only "narrow" or "drop"'):
            self.assertIn(words, prompt)
        # The owner, 2026-12-21: a ticket about an engine file is opened, never narrowed away from it.
        for words in ("Never because the work changes one of the engine's own closed or gated files", 'For a closed or gated engine file, "open" is the usual answer',
                      'When "open" is not one of "moves", narrow it to the part that does not need the file', 'keep it in "done_when" and name the file there by its path'):
            self.assertIn(words, prompt)
        self.assertNotIn("person merges a gated", prompt)
        blocked = ticket(**{"class": "blocked", "moves": ["narrow", "drop"], "stop": "The agent says this cannot be done honestly as asked."})
        self.for_unstick = [blocked]
        split = reading("narrow", "The line parser alone can be done honestly; the second parser is its own ticket.",
                        "The parser test for a file without a final newline passes.", "Add the second parser on its own")
        self.first = self.second = lambda: (200, split)
        self.assertEqual(self.lead.unsticking.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["title"]), ("narrow", "Add the second parser on its own"))
        self.assertIsNone(unsticking.parse_reading(reading(), T.lead.strict_object, T.lead.text_ok, blocked), "no second ruling")

    def test_a_merged_pull_requests_ticket_is_closed_as_done(self):
        """ticket 2426: `done` for a ticket whose pull request merged (class
        `pr_merged`), only where the ticket allows it; a follow-up only with
        its title, as for a ruling."""
        merged = ticket(**{"class": "pr_merged", "moves": ["done", "narrow"], "stop": "Waiting: pull request #40 was merged after the label went on."})
        done = reading("done", "Pull request #40 did everything the ticket asks; nothing is left.")
        self.assertEqual(unsticking.parse_reading(done, T.lead.strict_object, T.lead.text_ok, merged)["move"], "done")
        self.assertIsNone(unsticking.parse_reading(done, T.lead.strict_object, T.lead.text_ok, ticket()), "not a move of a review stop")
        self.assertIsNone(unsticking.parse_reading(reading("done", "Pull request #40 did it; the rest is a follow-up of its own.",
                                                           "The settings test for an empty name passes."),
                                                   T.lead.strict_object, T.lead.text_ok, merged), "a follow-up needs its title")
        readings = [unsticking.parse_reading(done, T.lead.strict_object, T.lead.text_ok, merged), {"move": "narrow", "why": "w", "done_when": "d", "title": ""}]
        self.assertEqual(unsticking.fallback(readings)["move"], "narrow", "unsure, the readings keep what is left open")


if __name__ == "__main__":
    unittest.main()


class TickWords(unittest.TestCase):
    """2026-12-08 and 09: the tick refused 152 of VECTOR's moves for their
    words, each ticket left stuck another hour. The lead mends or drops a
    reading the tick would refuse, by the tick's own rule."""

    SAMPLES = ("The parser test passes on an empty file.", "x" * 19, "Done. " * 2 + "The test passes. It runs. It shows the page.",
               "The page at https://example.com loads.", "Everything is better and nicer than before.",
               "The command `ghost status` prints the fleet within a minute.", "A ghost reads /srv/notes and the test passes.")

    def test_the_lead_and_the_tick_say_the_same_of_every_done_when(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
        from agentlib import groom
        for text in self.SAMPLES:
            self.assertEqual(bool(unsticking.done_problem(text)), bool(groom.done_shape(text)), text)

    def test_a_long_done_when_is_cut_to_three_sentences_and_a_vague_one_dropped(self):
        long = "The parser test passes. The empty file reads. The page loads. The log shows no error. The suite runs green."
        parsed = unsticking.parse_reading(json.dumps({"move": "narrow", "why": "The reviewer asked for less; the rest is a follow-up.",
                                                      "done_when": long, "title": ""}),
                                          T.lead.strict_object, T.lead.text_ok, ticket(moves=["narrow", "drop"]))
        self.assertEqual(parsed["done_when"], "The parser test passes. The empty file reads. The page loads.")
        vague = json.dumps({"move": "narrow", "why": "The reviewer asked for less; the rest is a follow-up.",
                            "done_when": "Everything is better and nicer than before.", "title": ""})
        self.assertIsNone(unsticking.parse_reading(vague, T.lead.strict_object, T.lead.text_ok, ticket(moves=["narrow", "drop"])))
