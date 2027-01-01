"""The facts behind a ticket's worth (agentlib/ticketfacts.py; docs/lead.md,
"The facts on a ticket"): what is asked, what code checks, what is written."""

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

from agentlib import feed, goalkeeper, goals, groom, planner, ticketfacts as tf, trackers

import test_groom as tg
import test_plane as tp
import test_work_order_tick as tw

GOALS = {"O1": "More visitors pay", "O2": "Those who pay stay"}
TEXT = """## What this is

Visitors with a European card cannot pay. The sale starts on January 2, 2027.

## Details

Who raised it: the owner, 2026-12-10: "fix this now"
Priority: urgent
It waits for ACME-12, and ACME-30 is like it.
"""
FIELDS = groom.parse_text("Take every card", TEXT)
ROW = {"id": tp.uid(21), "ref": "ACME-21", "name": "Take every card", "labels": ["repo:app"]}


def answer(row=ROW, fields=FIELDS, known=GOALS, **changes) -> str:
    return json.dumps({"goal": "O1", "quote": "Visitors with a European card cannot pay", "impact": "big", "size": "S", "due": "2027-01-02",
                       "due_quote": "The sale starts on January 2, 2027", "waits": ["ACME-12"], "read": tf.fingerprint(row["name"], fields, known),
                       "was": tf.labels_in(row["labels"]), **changes})


class Check(unittest.TestCase):
    def check(self, body=None, row=ROW, **known):
        return tf.check(body or answer(row), row, FIELDS, GOALS, known.get("open_refs", {"ACME-12", "ACME-30"}), known.get("waiting"))

    def test_the_model_never_sees_who_filed_it_or_how_pressing_it_was_called(self):
        said = tf.entry(ROW, FIELDS, GOALS)
        self.assertIn("European card", said["text"])
        for hidden in ("owner", "fix this now", "urgent"):
            self.assertNotIn(hidden, said["text"])

    def test_a_checked_answer(self):
        self.assertEqual(self.check(), {"labels": ["goal:O1", "impact:big", "size:S"], "goal": "O1", "quote": "Visitors with a European card cannot pay",
                                        "impact": "big", "size": "S", "due": "2027-01-02", "due_quote": "The sale starts on January 2, 2027", "waits": ["ACME-12"], "goal_by": "reading"})

    def test_a_core_services_fix_is_never_of_little_worth_and_what_somebody_gave_it_stays(self):
        """2026-12-21: "Fix the session store: restarting" was read as `impact:little` and lay in Backlog all day."""
        for said in ({"impact": "little"}, {"impact": "", "goal": "none", "quote": ""}):
            found = tf.check(answer(**said), ROW, FIELDS, GOALS, core=True)
            self.assertEqual((found["impact"], found["goal"]), ("big", "upkeep" if said.get("goal") else "O1"))
            self.assertIn("impact:big", found["labels"])
            self.assertIn("Impact on it: big, whatever was read", tf.words(found, GOALS, False))
        self.assertEqual(tf.check(answer(impact="little"), ROW, FIELDS, GOALS)["impact"], "little", "any other ticket: as it was read")
        given = {**ROW, "labels": ["repo:app", "impact:some"]}
        self.assertNotIn("impact:big", tf.check(answer(given, impact="little"), given, FIELDS, GOALS, core=True)["labels"])

    def test_what_is_refused(self):
        for why, changes in (("no O9", {"goal": "O9"}), ("not in the ticket", {"quote": "it moves the goal a great deal"}), ("none there is", {"impact": "huge"}),
                             ("changed since", {"read": "0" * 12}), ("somebody changed", {"was": ["goal:O2"]}), ("keys", {"score": 9})):
            with self.assertRaisesRegex(tf.FactsError, why):
                self.check(answer(**changes))

    def test_a_date_needs_the_words_that_name_it(self):
        for changes in ({"due": "2027-01-03"}, {"due_quote": "due January 2, 2027"}, {"due": "soon"}, {"due_quote": ""}):
            self.assertEqual(self.check(answer(**changes))["due"], "", changes)
        for quote, day, yes in (("by 2 Jan", "2027-01-02", True), ("by 2027-01-02", "2027-01-02", True), ("on Jan. 2nd", "2027-01-02", True), ("on 1/2", "2027-01-02", True),
                                ("January 2, 2026", "2027-01-02", False), ("January 21", "2027-01-02", False), ("11/2", "2027-01-02", False), ("2 of them", "2027-01-02", False)):
            self.assertEqual(tf.names_day(quote, day), yes, quote)

    def test_what_it_waits_on_is_named_open_and_makes_no_loop(self):
        self.assertEqual(self.check(answer(waits=["ACME-12", "ACME-99", "ACME-21"]))["waits"], ["ACME-12"])
        self.assertEqual(self.check(open_refs=set())["waits"], [])
        self.assertEqual(self.check(waiting={"ACME-21": ["ACME-30"], "ACME-30": ["ACME-12"]})["waits"], [], "ACME-12 waits on it already, through another")

    def test_what_somebody_gave_it_stays(self):
        row = {**ROW, "labels": ["goal:O2"]}
        body = answer(row, read=tf.fingerprint(ROW["name"], FIELDS, GOALS, "O2"), goal="O2", quote="")
        self.assertEqual(self.check(body, row)["labels"], ["impact:big", "size:S"])
        with self.assertRaisesRegex(tf.FactsError, "given the goal O2"):
            self.check(answer(row, read=tf.fingerprint(ROW["name"], FIELDS, GOALS, "O2")), row)
        row = {**ROW, "labels": ["goal:O2", "impact:little", "size:L"]}
        self.assertEqual(self.check(answer(row), row)["labels"], ["goal:O1", "impact:big", "size:S"], "a whole set is read again")

    def test_the_audits_goal_is_the_one_read_against_and_the_comment_says_so(self):
        seed = {"ACME-21": "O2", "ACME-22": "O9", "ACME-23": "P1"}
        self.assertEqual(tf.entry(ROW, FIELDS, GOALS, seed)["goal"], "O2")
        self.assertEqual(tf.entry({**ROW, "ref": "ACME-22"}, FIELDS, GOALS, seed)["goal"], "", "a goal goals.md does not have is no seed")
        self.assertEqual(tf.given_goal(["goal:O1"], seed, "ACME-21"), ("O1", "label"), "a label wins over the audit")
        body = answer(read=tf.fingerprint(ROW["name"], FIELDS, GOALS, "O2"), goal="O2", quote="not its words at all")
        found = tf.check(body, ROW, FIELDS, GOALS, {"ACME-12"}, None, seed)
        self.assertEqual((found["labels"], found["quote"]), (["goal:O2", "impact:big", "size:S"], ""))
        self.assertIn('"Those who pay stay" (from the backlog audit of 17 December).', tf.words(found, GOALS, False))

    def test_a_seed_file_is_read_to_its_shape_and_a_business_without_one_has_none(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "seed.json")
            self.assertEqual(tf.load_seed(path), {})
            with open(path, "w", encoding="utf-8") as out:
                json.dump({"schema": 1, "goals": {"ACME-1": "O2", "ACME-2": "upkeep", "ACME-3": "P1", "acme": "O1", "ACME-4": 3}}, out)
            self.assertEqual(tf.load_seed(path), {"ACME-1": "O2", "ACME-2": "upkeep"})

    def test_the_comment_says_it_in_plain_words(self):
        said = tf.words(self.check(), GOALS, False)
        self.assertIn('- Goal: "More visitors pay". Its words: "Visitors with a European card cannot pay".', said)
        self.assertIn("Not set as the due date", said)
        self.assertNotIn("O1", said)

    def test_the_goal_keeper_counts_what_names_its_goal_not_what_was_read(self):
        self.assertEqual(goalkeeper.names_of("It serves goal O3 (x)", labels=["goal:O1", "impact:some", "size:M"]), {"O3"})
        self.assertEqual(goalkeeper.names_of("x", labels=["goal:O1"]), {"O1"})


class Tick(tp.Base):
    """The tick asks, checks and writes."""

    def tick(self, *rows, requests=(), worth="trial", broker=True):
        self.cfg = tp.cfg(tp.PLANE + (f"\nworth: {worth}\n" if worth else ""))
        doc, policy = {**tg.document(*rows), **({"facts": True} if broker else {})}, tg.pol()
        with mock.patch.object(goals, "load", return_value=goals.parse(tw.GOALS)), mock.patch.object(planner._Planner, "recent_digests", lambda self: []), \
                mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, fx.NOW, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def request(self, row, **changes) -> dict:
        known = tf.goals_of(goals.parse(tw.GOALS))
        fields = groom.parse_text(row["name"], row["description_html"])
        words = " ".join(fields["plain"].split())[:60]
        body = json.loads(answer({**row, "ref": "ACME-21"}, fields, known, quote=words, due="", due_quote="", waits=[]))
        return {"request_id": "d" * 32, "business": "acme", "kind": "words", "repo": "", "title": "What ACME-21 is worth", "body": json.dumps({**body, **changes}),
                "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_words", "quote": "x"}, "agreement": "agreed",
                "decided_at": fx.NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "target": "words", "key": f"plane/{row['id']}", "decision": "facts"}

    def test_it_asks_for_what_has_no_facts_and_writes_what_it_checked(self):
        row, done = tg.row(21), tg.row(22, labels=["goal:O1", "impact:some", "size:S"], updated_at="2026-01-01T00:00:00Z")
        p = self.tick(row, done)
        self.assertEqual([e["ref"] for e in p["facts_wanted"]], ["ACME-21"])
        (asked,) = feed._Feed(fx.cfg(), None, p, (), fx.NOW, True).for_facts()
        self.assertEqual((asked["key"], asked["was"], len(asked["read"])), (f"plane/{row['id']}", [], 12))
        self.assertIn("Worth: 1 of 2 open ticket(s) say their goal and impact.", p["groom_report"])
        p = self.tick(row, requests=[self.request(row)])
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("facts/")]
        self.assertEqual(update["facts"], ["goal:O1", "impact:big", "size:S"])
        self.assertEqual([r["rule"] for r in p["lead_results"]], ["facts.written"])
        self.assertEqual(p["facts_wanted"], [], "not asked for while it is written")

    def test_a_refused_answer_writes_nothing_and_says_why(self):
        row = tg.row(21)
        p = self.tick(row, requests=[self.request(row, quote="words that are not there at all")])
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("facts/")], [])
        self.assertEqual([r["rule"] for r in p["lead_results"]], ["facts.refused"])
        self.assertTrue(any("ACME-21: what the lead read of its worth was refused" in w for w in p["warnings"]), p["warnings"])

    def test_unused_or_with_a_broker_from_before_it_nothing_is_asked(self):
        for how in ({"worth": ""}, {"broker": False}):
            self.setUp()
            p = self.tick(tg.row(21), requests=[self.request(tg.row(21))], **how)
            self.assertEqual((p["facts_wanted"], [r["rule"] for r in p["lead_results"]]), ([], ["facts.off"]), how)

    def test_the_update_carries_one_of_each_kind(self):
        made = trackers.update(tp.uid(1), tp.PROJECT, "facts/1", "x", facts=["goal:O1", "size:S"], due="2027-01-02")
        self.assertEqual((made["facts"], made["due"]), (["goal:O1", "size:S"], "2027-01-02"))
        self.assertNotIn("facts", trackers.update(tp.uid(1), tp.PROJECT, "facts/1", "x", facts=["goal:O1", "goal:O2"]))


if __name__ == "__main__":
    unittest.main()
