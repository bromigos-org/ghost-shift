"""An answer on a stopped ticket whose form alone is wrong is not thrown away
(lead/unsticking.py; docs/lead.md, "Moving stopped work on"). Until
26 December 2026 it was: in a day 109 answers for their reason, 195 for their
"Done when", and two tickets were read 26 times each without a move.

    python3 -m unittest discover -s lead/tests -p test_unstick_form.py -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import unsticking  # noqa: E402
from agentlib import decisionnote, groom, unstick  # noqa: E402
from test_unsticking import KEY, Unstick, reading, ticket  # noqa: E402

DONE = "The parser test for a file without a final newline passes."
LONG = ("The reviewer asks for the empty file too, which the issue never names. " * 12).strip()     # 850 characters


def read(answer, **changes):
    return unsticking.read_answer(answer, T.lead.strict_object, T.lead.text_ok, ticket(why_chars=600, **changes))


# "Done when" lines the lab's model wrote for real tickets, each refused by the word list alone.
NAMED = (
    "helm/vllm-qwen/launch.sh does not send disable_eagle_block_drop, and the services start successfully on a pinned 0.35.x image.",
    "helm/vllm-qwen/launch.sh is updated to remove the disable_eagle_block_drop key.",
    "The file .github/workflows/cancel-stale-line.yml exists in the repository with the logic to cancel jobs older than 20 minutes.",
    "The ticket records whether the checkout supports it and captures the current text of PR #71's description.",
    "The ticket records the alert rule, the failed Job's status and the logs with secrets redacted, and identifies the cause.",
    "A report identifies the one step that turned the listed tickets down.",
    "`parser.toml` holds the new limit, and nothing else in it is changed.",
)
# Nothing in these can be looked up; some name a file or a number all the same.
VAGUE = (
    "Everything is better and nicer than before.",
    "It is done when everyone is happy with how it looks overall.",
    "The code is clean and easy to follow for the next person.",
    "The parser works well for all the usual files people have.",
    "scripts/parser.py works well and is much cleaner than before.",
    "scripts/parser.py contains a better way of doing the same thing.",
    "scripts/parser.py is good enough for the team to go on with.",
    "The file docs/parser.md is updated to be clearer and nicer.",
    "The 3 slow parts of the parser are improved as needed.",
    "The setup starts smoothly and correctly on all 4 machines.",
    "Users feel that the product has become more pleasant.",
    "The report contains good information about the problem.",
    "All the reviewer's concerns are dealt with in this change.",
    "The team agrees that the design is the right one.",
    "The quality of the documentation has gone up a lot.",
    "Performance is acceptable under normal circumstances.",
    "The problem from the ticket no more bothers anybody.",
    "The agent identifies the cause of the trouble and commits a fix.",
    "Error handling is robust and appropriate everywhere.",
    "The feature is finished and behaves as intended.",
)


class DoneWhen(unittest.TestCase):
    def both(self, text):
        said = unsticking.done_problem(text), groom.done_shape(text)
        self.assertEqual(bool(said[0]), bool(said[1]), text)
        return said[1]

    def test_a_line_that_names_a_thing_and_how_it_stands_is_checkable(self):
        for text in NAMED:
            self.assertEqual(self.both(text), "", text)

    def test_twenty_vague_lines_are_still_refused(self):
        self.assertEqual(len(VAGUE), 20)
        for text in VAGUE:
            self.assertEqual(self.both(text), groom.NOT_CHECKABLE, text)


class Reason(unittest.TestCase):
    def test_a_reason_of_600_characters_is_taken_whole(self):
        why = LONG[:599] + "."
        for move, done in (("rule", ""), ("narrow", DONE), ("drop", "")):
            answer = dict(json.loads(reading(move, why, done)), **({"same": False} if move == "drop" else {}))
            found, wrong = read(json.dumps(answer))
            self.assertEqual((wrong, found and found["why"]), ("", why), move)
            self.assertNotIn("cut_from", found)

    def test_past_it_only_a_reason_that_people_alone_read_is_cut_at_a_word(self):
        found, _ = read(reading("narrow", LONG, DONE))
        self.assertLessEqual(len(found["why"]), 600)
        self.assertTrue(found["why"].endswith("…"))
        self.assertTrue(LONG.startswith(found["why"][:-1] + " "), "at a word")
        self.assertEqual((found["cut_from"], found["done_when"]), (LONG, DONE), "all of it is kept beside, and nothing else is cut")
        # The next attempt follows a ruling; code reads the ticket a drop names.
        for move in ("rule", "drop", "done"):
            self.assertNotIn(move, unsticking.CUT_REASON)
            self.assertEqual(read(reading(move, LONG), moves=["rule", "drop", "done"]), (None, "why"), move)

    def test_a_done_when_is_never_cut_for_its_length(self):
        self.assertEqual(read(reading("narrow", "The issue asks for less than that.", "The parser test passes " + "x" * 400)), (None, "done_when"))

    def test_an_engine_from_before_takes_300(self):
        found, _ = unsticking.read_answer(reading("narrow", LONG, DONE), T.lead.strict_object, T.lead.text_ok, ticket())
        self.assertLessEqual(len(found["why"]), 300)
        for odd in ("600", True, 40, 9000, None):
            self.assertEqual(unsticking.reason_most({"why_chars": odd}), 300, odd)

    def test_the_engine_takes_what_the_lead_sends_with_a_decisions_note_too(self):
        self.assertEqual((unstick.REASON_CHARS, unsticking.NOTE_CHARS), (600, unstick.NOTE_CHARS))
        for note in (decisionnote.note, decisionnote.stays, decisionnote.against):
            self.assertLess(len(note("CR-1234", "2026-12-26")) + 1, unstick.NOTE_CHARS)
        body = {"why": "w" * unstick.WHY_CHARS, "done_when": "", "title": ""}
        self.assertEqual(len(unstick.parse_body("rule", json.dumps(body), groom.done_shape)[0]["why"]), 760)
        self.assertIsNone(unstick.parse_body("rule", json.dumps(dict(body, why="w" * 761)), groom.done_shape)[0])


class Told(Unstick):
    """The model is told once what was refused, and only that text is taken from what it then writes."""

    def setUp(self):
        super().setUp()
        self.for_unstick = [ticket(why_chars=600, moves=["rule", "narrow", "drop"])]
        self.again, self.asked = lambda told: (200, json.dumps({"text": DONE})), []
        first, frontier = self.local, self.frontier

        def local(body):
            system = body["messages"][0]["content"]
            if "only its form was refused" not in system:
                return first(body)
            self.asked.append((body["model"], system, body["messages"][1]["content"]))
            return self.again(system)

        def far(model, body):
            if "only its form was refused" not in body["instructions"]:
                return frontier(model, body)
            self.asked.append((model, body["instructions"], ""))
            return self.again(body["instructions"])
        self.local, self.frontier = local, far
        self.far = lambda answer: setattr(self, "frontier", lambda model, body: far(model, body) if "only its form" in body["instructions"] else (200, answer))

    def log(self):
        with open(self.settings.log_path, encoding="ascii") as handle:
            return [json.loads(line) for line in handle]

    # The tests of the class this one stands on run there.
    def test_the_done_when_is_asked_again_and_only_it_is_taken(self):
        self.first = self.second = lambda: (200, reading("narrow", "The issue asks for less than that.", "The parser is simply better than before."))
        self.lead.unsticking.pass_once()
        (sent,) = self.taken
        self.assertEqual((sent["decision"], json.loads(sent["body"])["done_when"], json.loads(sent["body"])["why"]),
                         ("narrow", DONE, "The issue asks for less than that."))
        model, told, shown = self.asked[0]
        self.assertEqual(model, "hive")
        self.assertIn('"done_when" is refused: it says what somebody does', told)
        self.assertNotIn("drops a file's last line", shown, "the ticket itself is not sent again")
        found = next(line for line in self.log() if line["event"] == "unstick")
        self.assertEqual((found["local_form"], found["local_again"]), ("not_checkable", "mended"))
        self.assertNotIn("local_empty", found)

    def test_a_long_ruling_is_shortened_by_the_model_never_by_code(self):
        short = "The finding is about the empty file, which the issue never names; the code stands."
        self.first = self.second = lambda: (200, reading("rule", LONG))
        self.far("no reading at all")
        self.again = lambda told: (200, json.dumps({"text": short}))
        self.lead.unsticking.pass_once()
        self.assertEqual(json.loads(self.taken[0]["body"])["why"], short)
        self.assertIn("in at most 66 words", self.asked[0][1])
        self.assertIn(f'"why" has {len(LONG)} characters, 600 are allowed.', self.asked[0][1])

    def test_a_shortened_reason_keeps_every_ticket_and_file_it_named(self):
        long = LONG + " It is done in app#40, see scripts/parser.py."
        answer = json.dumps(dict(json.loads(reading("drop", long)), same=False))
        entry = ticket(why_chars=600)
        for text, kept in (("Done already in app#40, see scripts/parser.py.", True), ("Done already in app#41, see scripts/parser.py.", False), ("It is done already.", False)):
            found = unsticking.mend("why", answer, json.dumps({"text": text}), T.lead.strict_object, T.lead.text_ok, entry)
            self.assertEqual(found is not None, kept, text)

    def test_the_whole_answer_given_back_counts_for_the_refused_text_alone(self):
        answer = reading("narrow", "The issue asks for less than that.", "The parser is simply better than before.")
        said = reading("drop", "Something else.", DONE, "Another title for it")
        found = unsticking.mend("done_when", answer, said, T.lead.strict_object, T.lead.text_ok, ticket(why_chars=600))
        self.assertEqual((found["move"], found["why"], found["done_when"], found["title"]), ("narrow", "The issue asks for less than that.", DONE, ""))

    def test_it_is_told_once_and_what_is_still_wrong_is_no_reading(self):
        self.first = self.second = lambda: (200, reading("narrow", "The issue asks for less than that.", "The parser is simply better than before."))
        self.again = lambda told: (200, json.dumps({"text": "It is really a lot better than it was."}))
        self.lead.unsticking.pass_once()
        self.assertEqual([model for model, _, _ in self.asked], ["hive", "gpt-6.2-sol"] if not self.settings.second_model else ["hive", "hive"])
        found = next(line for line in self.log() if line["event"] == "unstick")
        self.assertEqual((found["local_empty"], found["local_again"]), ("done_when", "still"))

    def test_the_frontiers_answer_is_asked_again_of_the_frontier(self):
        self.first = lambda: (200, reading())
        self.second = lambda: (200, reading("narrow", "The issue asks for less than that.", DONE))
        self.far(reading("narrow", "The issue asks for less than that.", "The parser is simply better than before."))
        self.lead.unsticking.pass_once()
        self.assertEqual([model for model, _, _ in self.asked], ["gpt-6.2-sol"])
        self.assertEqual((self.taken[0]["decision"], json.loads(self.taken[0]["body"])["done_when"]), ("narrow", DONE))

    def test_an_answer_with_nothing_wrong_and_one_that_never_came_are_not_asked_again(self):
        self.lead.unsticking.pass_once()
        self.assertEqual(self.asked, [])
        self.for_unstick = [ticket(key=KEY.replace("#12", "#13"), card="app#13", why_chars=600)]
        self.first = self.second = lambda: (503, "")
        self.lead.unsticking.pass_once()
        self.assertEqual(self.asked, [])

    def test_a_broken_object_is_given_again_word_for_word_or_not_at_all(self):
        whole = reading("narrow", "The issue asks for less than that.", DONE)
        for said, taken in ((whole, True), (whole.replace("less", "much more"), False), (whole.replace("narrow", "rule"), False)):
            found = unsticking.mend("shape", whole[:-1], said, T.lead.strict_object, T.lead.text_ok, ticket(why_chars=600))
            self.assertEqual(found is not None, taken, said)

    def test_what_is_cut_stands_whole_in_the_leads_own_log(self):
        self.first = self.second = lambda: (200, reading("narrow", LONG, DONE))
        self.lead.unsticking.pass_once()
        sent = json.loads(self.taken[0]["body"])["why"]
        (found,) = [line for line in self.log() if line["event"] == "unstick_cut"]
        self.assertEqual((found["text"], found["key"]), (LONG, KEY))
        said = next(json.loads(line) for line in self.lines if "unstick_cut" in line)
        self.assertEqual((said["chars"], said["kept"]), (len(LONG), len(sent)))
        self.assertNotIn("text", said, "the process's log never holds a text")
        self.assertEqual(self.asked, [], "no call for what code can do")


for _name in [name for name in dir(Unstick) if name.startswith("test_") and name not in vars(Told)]:
    setattr(Told, _name, None)

del Unstick     # or the loader runs it here again

if __name__ == "__main__":
    unittest.main()
