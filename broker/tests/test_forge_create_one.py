"""A tracker item's ticket on the lab forge is one per key (broker/forgewrites.py
`ask_key`, the ask's `one`): asked again after a lost answer, with the item's
text edited since, it finds the first ticket and brings it up to date while no
one has started on it, instead of filing a second for the same work."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_forge_issue  # noqa: E402
from test_forge_issue import KEY, OTHER  # noqa: E402

import forgewrites  # noqa: E402
import test_forge_tokens  # noqa: E402


def setUpModule():
    test_forge_tokens.setUpModule()


class One(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = test_forge_issue.Forge()
        self.fake.now = lambda: self.now
        self.tokens.http = self.fake
        self.writer = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)

    write = test_forge_issue.Writes.write

    def create(self, key=KEY, **fields):
        ask = {"title": "Fix the parser (ACME-7)", "text": "Body.", "labels": ["agent-filed", "agent-plane"], "assignees": [], "milestone": "", "one": True}
        ask.update(fields)
        return self.write("create", key=key, **ask)

    def test_a_lost_answer_then_an_edited_item_finds_the_first_and_mends_it(self):
        self.fake.lose = {("POST", "issues")}
        self.assertEqual(self.create(), (None, "away"))
        self.fake.lose = set()
        (number,) = list(self.fake.issues)[-1:]
        # The item was edited before the next ask (by a member, or VECTOR).
        answer, why = self.create(title="Fix the parser now (ACME-7)", text="Body, edited.")
        self.assertEqual((why, answer["number"]), ("written", number))
        self.assertEqual(sum(1 for i in self.fake.issues.values() if i["title"].startswith("Fix the parser")), 1, "one ticket for the item")
        issue = self.fake.issues[number]
        self.assertEqual((issue["title"], forgewrites.strip(issue["body"])), ("Fix the parser now (ACME-7)", "Body, edited."))
        self.assertEqual(forgewrites.key_of(issue["body"]), forgewrites.ask_key({"repo": "app", "action": "create", "key": KEY, "as": "engine", "one": True}, "tick.yml"),
                         "its line stays: a later ask still finds it")
        self.assertEqual(self.create(title="Fix the parser now (ACME-7)", text="Body, edited.")[1], "there", "nothing to mend")

    def test_once_started_it_is_taken_as_it_is(self):
        number = self.create()[0]["number"]
        self.fake.issues[number]["labels"].append({"id": 99, "name": "agent-working"})
        answer, why = self.create(text="Body, edited.")
        self.assertEqual((why, answer["number"]), ("there", number))
        self.assertEqual(forgewrites.strip(self.fake.issues[number]["body"]), "Body.", "a ghost's ticket is never changed under it")
        self.fake.issues[number]["labels"].pop()
        self.fake.issues[number]["comments"] = 1
        self.assertEqual(self.create(text="Body, edited again.")[1], "there")
        self.assertEqual(forgewrites.strip(self.fake.issues[number]["body"]), "Body.")

    def test_a_person_s_edit_or_a_label_taken_off_is_never_undone(self):
        number = self.create()[0]["number"]
        issue = self.fake.issues[number]
        # A person edits its text, keeping the line (Forgejo stamps the change).
        self.now += 60
        issue["body"] = "A person's words." + forgewrites.MARK_RE.search(issue["body"]).group(0)
        issue["updated_at"] = test_forge_issue.time.strftime("%Y-%m-%dT%H:%M:%SZ", test_forge_issue.time.gmtime(self.now))
        self.assertEqual(self.create(text="Body, edited.")[1], "there")
        self.assertEqual(forgewrites.strip(issue["body"]), "A person's words.")
        # Asking with the working label too never makes a started ticket look unstarted.
        self.assertEqual(self.create(key=OTHER)[1], "written")
        other = max(self.fake.issues)
        self.fake.issues[other]["labels"].append({"id": 98, "name": "agent-working"})
        self.now += 60
        self.fake.issues[other]["updated_at"] = test_forge_issue.time.strftime("%Y-%m-%dT%H:%M:%SZ", test_forge_issue.time.gmtime(self.now))
        self.assertEqual(self.create(key=OTHER, labels=["agent-filed", "agent-plane", "agent-working"], text="X.")[1], "there")
        self.assertEqual(forgewrites.strip(self.fake.issues[other]["body"]), "Body.")

    def test_a_label_it_lacks_is_said_never_put_back(self):
        number = self.create()[0]["number"]
        self.fake.issues[number]["labels"] = [label for label in self.fake.issues[number]["labels"] if label["name"] != "agent-plane"]
        self.assertEqual(self.create(text="Body, edited."), (None, "incomplete"))
        self.assertEqual(forgewrites.strip(self.fake.issues[number]["body"]), "Body.")

    def test_one_is_asked_with_no_assignee_and_no_milestone(self):
        base = {"repo": "app", "action": "create", "key": KEY, "as": "engine", "title": "T", "text": "", "labels": [], "assignees": [], "milestone": "", "one": True}
        self.assertIsNone(forgewrites.read_issue(test_forge_issue.json.dumps({**base, "assignees": ["ghost-builder"]}).encode()))
        self.assertIsNone(forgewrites.read_issue(test_forge_issue.json.dumps({**base, "milestone": "Q1"}).encode()))


if __name__ == "__main__":
    unittest.main()
