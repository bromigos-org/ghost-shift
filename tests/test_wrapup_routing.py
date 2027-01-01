"""Who does each action from a call (docs/meetings.md, "What the digest
holds"; agentlib/wrapup.py `routing`): a replayed call (the
synthetic record of tests/fixtures/portable and the canned model answers of
test_wrapup, read through the real parser) puts every action item and
automation ask in exactly one group: work a ghost can do, a founder the
call named, or unresolved with one yes-or-no question for the founders.
A founder is only one the record says it had (its `founders` list or the
broker's attendance). Fixtures only."""

from __future__ import annotations

import json
import unittest

import test_wrapup as tw
import test_wrapup_placement as tp
from agentlib import wrapup


def replay(owners: dict | None = None, record: dict | None = None):
    """The file step on the fixture call: build, reconcile what was heard
    live, propose, route and render, as scripts/schedule.py runs it."""
    record = record or tp.FOUNDED
    built = wrapup.build(tw.answer(*tp.parts(owners)), tw.RECORD_TEXT, {"ABC-3", "ABC-40"})
    wrapup.reconcile(built, tp.HEARD, tw.RECORD_TEXT)
    entries = wrapup.tracker_entries(record, built, 1, company="Acme")
    return built, wrapup.routing(record, built), wrapup.render(record, built, entries)


def one(quote: str, owner, founders=("Casey", "Morgan"), **more):
    """One cited action through the real parser: its row and the digest."""
    record = {"date": "2026-12-19", "title": "Founders call", "text": quote}
    if founders is not None:
        record["founders"] = list(founders)
    entry = dict({"type": "action", "title": "Update the release notes", "line": 1, "quote": quote, "owner": owner}, **more)
    built = wrapup.build("Part 1:\n```json\n" + json.dumps({"items": [entry]}) + "\n```", quote, set())
    [row] = wrapup.routing(record, built)
    return row, wrapup.render(record, built, [])


def asks(built: dict) -> list:
    return [i for i in built["items"] if i["type"] in ("action", "automation") and not i.get("superseded_by")]


class EveryActionHasOneGroup(unittest.TestCase):
    def setUp(self):
        self.built, self.rows, self.digest = replay()
        self.by_title = {r["title"]: r for r in self.rows}

    def test_every_ask_is_in_exactly_one_group(self):
        self.assertGreaterEqual(len(asks(self.built)), 6)
        self.assertEqual([(r["line"], r["title"]) for r in self.rows], [(i["line"], i["title"]) for i in asks(self.built)])
        for row in self.rows:
            self.assertIn(row["route"], wrapup.ROUTES, row)
            extra = {"ghost": set(), "founder": {"founder"}, "unresolved": {"question"}}[row["route"]]
            self.assertEqual(set(row) - {"line", "title", "type", "route", "why"}, extra, row)
            self.assertTrue(row["why"], row)
        self.assertEqual({r["route"] for r in self.rows}, set(wrapup.ROUTES), "the replayed call exercises all three groups")

    def test_the_founder_the_call_named_gets_the_human_work(self):
        self.assertEqual(self.by_title["Add the offer to trial reminder emails"]["route"], "founder")
        self.assertEqual(self.by_title["Add the offer to trial reminder emails"]["founder"], "Founder A")
        self.assertEqual([r["founder"] for r in self.rows if r["route"] == "founder"], ["Founder A"])

    def test_ghost_work_is_automation_and_actions_nobody_was_named_for(self):
        self.assertEqual(self.by_title["Build a 15% sample offer"]["route"], "ghost", "nobody was named, and its ticket does not change who does it")
        for row in self.rows:
            if row["type"] == "automation":
                self.assertEqual(row["route"], "ghost", row)

    def test_an_outward_action_nobody_was_named_for_is_a_question(self):
        outward = self.by_title["Message everyone who said the trigger word"]
        self.assertEqual(outward["route"], "unresolved")
        self.assertIn("outward", outward["why"])
        self.assertEqual(outward["question"], 'Should "Message everyone who said the trigger word" go ahead, with a founder named to send it?')

    def test_the_digest_shows_each_actions_group_with_its_source_lines(self):
        section = self.digest.split("## Who does each action")[1].split("\n## ")[0]
        lines = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), len(self.rows))
        for line, row in zip(lines, self.rows):
            self.assertRegex(line, r"\[src: L[0-9]{4}\]")
            self.assertIn({"ghost": "[goes to a ghost: ", "founder": f"[goes to founder {row.get('founder')}]",
                           "unresolved": "[unresolved: "}[row["route"]], line)
        self.assertIn("[goes to founder Founder A]", section)
        self.assertIn('asks: Should "Message everyone who said the trigger word" go ahead', section)
        self.assertEqual(self.digest.count("## Who does each action"), 1)


class FoundersAndAgents(unittest.TestCase):
    def test_founder_by_an_assignment_in_the_cited_words(self):
        row, section = one("Casey will take this.", None)
        self.assertEqual((row["route"], row.get("founder")), ("founder", "Casey"))
        self.assertIn("[goes to founder Casey]", section.split("## Who does each action")[1])

    def test_founder_is_never_a_speaker_the_record_does_not_list(self):
        _, rows, _ = replay(record=dict(tw.RECORD, founders=["Founder B"]))
        row = {r["title"]: r for r in rows}["Add the offer to trial reminder emails"]
        self.assertEqual(row["route"], "unresolved")
        self.assertNotIn("founder", row)
        self.assertIn('"Founder A", which names no single founder', row["why"])
        self.assertEqual(row["question"], 'Should Founder B take "Add the offer to trial reminder emails"?', "the call's only founder is asked")

    def test_founder_unknown_when_the_record_names_no_founders(self):
        # The cited words name Casey, but no founders list can show Casey is one:
        # the assignment stays visible as unresolved, never ghost work.
        row, _ = one("Casey will take this.", None, founders=None)
        self.assertEqual(row["route"], "unresolved")
        self.assertIn('given in the cited words to "Casey", but the record names no founders to check it against', row["why"])
        self.assertEqual(row["question"], 'Should Casey take "Update the release notes"?')
        row, _ = one("Update the release notes.", "Casey", founders=None)
        self.assertEqual(row["route"], "unresolved")
        self.assertIn('owner said as "Casey", but the record names no founders to check it against', row["why"])
        self.assertEqual(row["question"], 'Should Casey take "Update the release notes"?')

    def test_founder_not_listed_named_in_the_cited_words_is_unresolved(self):
        row, _ = one("Jordan will take this.", None)
        self.assertEqual(row["route"], "unresolved")
        self.assertIn('given in the cited words to "Jordan", which names no single founder', row["why"])
        self.assertNotIn("founder", row)
        self.assertRegex(row["question"], r'^Should [^?]+\?$')

    def test_founder_agents_named_in_the_cited_words_is_ghost_work(self):
        row, _ = one("VECTOR will take this.", None)
        self.assertEqual(row["route"], "ghost")

    def test_founder_agents_are_ghost_work_not_the_founders(self):
        _, rows, _ = replay(owners={"Build a 15% sample offer": "Founder B's agents"})
        row = {r["title"]: r for r in rows}["Build a 15% sample offer"]
        self.assertEqual(row["route"], "ghost")
        self.assertIn("Founder B's agents", row["why"])

    def test_founder_named_for_an_automation_leaves_it_with_the_ghosts(self):
        _, rows, _ = replay(owners={"Compare reach on automated posts with the baseline": "Founder A"})
        self.assertEqual({r["title"]: r for r in rows}["Compare reach on automated posts with the baseline"]["route"], "ghost")

    def test_founder_named_for_an_outward_action_takes_it(self):
        _, rows, _ = replay(owners={"Message everyone who said the trigger word": "Founder B"})
        row = {r["title"]: r for r in rows}["Message everyone who said the trigger word"]
        self.assertEqual((row["route"], row["founder"]), ("founder", "Founder B"))

    def test_founder_shown_as_meet_calls_them(self):
        record = {"date": "2026-12-19", "title": "Founders call", "text": "Casey will take this.", "founders": ["Casey"],
                  "called": {"Casey": ["Casey Q."]}}
        built = wrapup.build("Part 1:\n```json\n" + json.dumps({"items": [{"type": "action", "title": "Update the release notes", "line": 1,
                                                                          "quote": "Casey will take this.", "owner": "Casey Q."}]}) + "\n```",
                             record["text"], set())
        [row] = wrapup.routing(record, built)
        self.assertEqual((row["route"], row["founder"]), ("founder", "Casey Q."))

    def test_system_work_goes_to_the_ghosts(self):
        built = wrapup.build(tw.answer(*tp.parts({"Add the offer to trial reminder emails": "Founder A"})), tw.RECORD_TEXT, {"ABC-3"})
        for item in built["items"]:
            if item["title"] == "Add the offer to trial reminder emails":
                item["system"] = True
        row = {r["title"]: r for r in wrapup.routing(tp.FOUNDED, built)}["Add the offer to trial reminder emails"]
        self.assertEqual(row["route"], "ghost")
        self.assertIn("agent system", row["why"])


class UnresolvedQuestions(unittest.TestCase):
    def test_question_after_a_declined_assignment_asks_the_other_founder(self):
        row, _ = one("Casey won't take this.", "Casey")
        self.assertEqual(row["route"], "unresolved")
        self.assertIn("Casey declined it", row["why"])
        self.assertEqual(row["question"], 'Should Morgan take "Update the release notes"?')

    def test_question_for_two_founders_together_asks_the_first_named(self):
        _, rows, _ = replay(owners={"Build a 15% sample offer": "Founder B and Founder A"})
        row = {r["title"]: r for r in rows}["Build a 15% sample offer"]
        self.assertEqual(row["route"], "unresolved")
        self.assertEqual(row["question"], 'Should Founder B take "Build a 15% sample offer"?')

    def test_question_for_a_team_asks_whether_a_ghost_may_take_it(self):
        _, rows, _ = replay(owners={"Build a 15% sample offer": "Marketing"})
        row = {r["title"]: r for r in rows}["Build a 15% sample offer"]
        self.assertEqual(row["route"], "unresolved")
        self.assertEqual(row["question"], 'Should a ghost take "Build a 15% sample offer"?')

    def test_question_for_an_outward_action_asks_the_founder_who_said_it(self):
        row, _ = one("Send the launch note to partners.", None, outward=True, speaker="Morgan")
        self.assertEqual(row["route"], "unresolved")
        self.assertEqual(row["question"], 'Should Morgan take "Update the release notes"?')

    def test_question_is_one_yes_or_no_question_and_only_for_unresolved(self):
        cases = [replay(owners=o)[1] for o in ({}, {"Build a 15% sample offer": "Marketing"},
                                                {"Build a 15% sample offer": "Founder A and Founder B"})]
        cases.append([one("Casey won't take this.", "Casey")[0], one('Ship the "big" one.', None, outward=True, title='Ship the "big" one.')[0]])
        seen = 0
        for rows in cases:
            for row in rows:
                if row["route"] != "unresolved":
                    self.assertNotIn("question", row)
                    continue
                seen += 1
                q = row["question"]
                self.assertRegex(q, r"^Should [^?]+\?$", "one question, asking whether: answered yes or no")
                self.assertEqual(q.count('"'), 2, q)
        self.assertGreaterEqual(seen, 5)


if __name__ == "__main__":
    unittest.main()
