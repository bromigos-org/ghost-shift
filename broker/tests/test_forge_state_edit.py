"""A doctor's own state, kept in an issue of the control repository on the lab forge
(broker/forgewrites.py STATE_KEEPERS, `_state_edit`): the files that file what a scheduled
run found may replace that issue's text and no other's, over the very text they read.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import copy
import hashlib
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgewrites  # noqa: E402
import test_forge_issue  # noqa: E402
import test_forge_tokens  # noqa: E402
from test_forge_pass_scope import Scope  # noqa: E402

OWN, NUMBER = "example-org/app", 100001
ENGINE = {"id": 41, "login": "forge-engine"}
STATE = {"id": 900, "name": "agent-state", "color": "00ff00"}


def setUpModule():
    test_forge_tokens.setUpModule()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class StateEdit(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = test_forge_issue.Forge()
        self.fake.now = lambda: self.now
        self.fake.org_labels = [STATE]
        self.engine, self.keys, self.lost, self.late = ENGINE, 0, False, None

        def http(method, url, headers, body, timeout):
            if url.endswith("/api/v1/user"):
                self.assertNotIn("Sudo", headers)
                return 200, json.dumps(self.engine).encode()
            if method == "PATCH" and self.late == []:
                self.late.append(lambda: self.fake(method, url, headers, body, timeout))        # the forge has it, and takes its time
                raise OSError("no answer")
            answer = self.fake(method, url, headers, body, timeout)
            if method == "PATCH" and self.lost:
                self.lost = False
                raise OSError("the answer was lost")
            return answer
        self.tokens.http = http
        self.writer = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)
        self.writer.who = lambda *_: (200, {"schema": 1, "whole": True, "origin": None})
        self.issue = self.fake.issues[NUMBER]
        self.issue.update(user=dict(ENGINE), labels=[STATE], body="the state as read", assignees=[{"login": "owner-person"}])

    def edit(self, workflow="schedule-report.yml", own=OWN, key=None, speaker="engine", scope=Scope(["app"]), **changes):
        self.keys += 1
        ask = {"repo": "app", "action": "edit", "key": key or f"{self.keys:064x}", "as": speaker, "issue": NUMBER, "text": "the state now", "was": digest("the state as read"), **changes}
        ask = {name: value for name, value in ask.items() if value is not None}
        self.assertEqual(forgewrites.read_issue(json.dumps(ask).encode()), ask)
        return self.writer.write("example", OWN, ask, f"{workflow}#7", scope=scope, own=own)

    def patches(self):
        return [call[3] for call in self.fake.calls if call[0] == "PATCH"]

    def test_both_filing_files_may_and_the_job_with_the_reads_may_not(self):
        for workflow in ("schedule-file.yml", "schedule-report.yml"):
            self.assertTrue(forgewrites.allowed(workflow, "edit", "engine"))
            self.assertEqual(forgewrites.ISSUE_WRITERS[workflow][0] - {"edit"}, forgewrites.ISSUE_WRITERS["schedule.yml"][0])
            self.issue["body"] = "the state as read"
            self.assertEqual(self.edit(workflow)[1], "written")
            self.assertEqual(self.issue["body"], "the state now")
        self.assertFalse(forgewrites.allowed("schedule.yml", "edit", "engine"))

    def test_the_label_counts_by_the_organisations_number_never_by_its_name(self):
        self.issue["labels"] = [{**STATE, "id": 7}]                   # the repository's own, which a job's token can make or rename
        self.assertEqual(self.edit(), (None, "not_state"))
        self.issue["labels"] = []
        self.assertEqual(self.edit(), (None, "not_state"))
        self.fake.org_labels = []                                     # the organisation has none: no issue is a state
        self.now += forgewrites.ORG_LABELS_SECONDS + 1
        self.issue["labels"] = [{**STATE, "id": 7}]
        self.assertEqual(self.edit(), (None, "not_state"))
        self.assertEqual(self.patches(), [])

    def test_who_opened_it_is_the_engines_account_by_its_number_read_now(self):
        self.issue["user"] = {"id": 55, "login": "forge-engine"}      # another account that has the name
        self.assertEqual(self.edit(), (None, "not_ours"))
        self.issue["user"] = dict(ENGINE)
        self.assertEqual(self.edit()[1], "written")
        self.engine = {"id": 55, "login": "forge-engine"}             # asked for each edit, not kept
        self.assertEqual(self.edit(was=digest("the state now"), text="later"), (None, "not_ours"))
        for unknown in ({}, {"id": None}, {"id": True}, {"id": 0}, []):
            self.engine = unknown
            self.issue["user"] = {"id": unknown.get("id") if isinstance(unknown, dict) else None, "login": "forge-engine"}
            self.assertEqual(self.edit(), (None, "not_ours"), unknown)

    def test_a_persons_ticket_the_move_posted_as_the_engine_is_theirs(self):
        self.writer.who = lambda *_: (200, {"schema": 1, "whole": True, "origin": {"kind": "issue", "old": 5, "author": {"id": 2, "login": "somebody"}}})
        for scope in (Scope(["app"]), None):                          # by a pass, and by a token of the run's own
            self.assertEqual(self.edit(scope=scope), (None, "not_engines"))
        self.assertEqual(self.patches(), [])

    def test_only_its_text_changes(self):
        before = copy.deepcopy(self.issue)
        self.assertEqual(self.edit()[1], "written")
        self.assertEqual(self.patches(), [{"body": "the state now"}])
        self.assertEqual({k: v for k, v in self.issue.items() if k not in ("body", "updated_at")}, {k: v for k, v in before.items() if k not in ("body", "updated_at")})
        ask = {"repo": "app", "action": "edit", "key": "a" * 64, "as": "engine", "issue": NUMBER, "text": "x", "was": "b" * 64}
        for more in ({"title": "x"}, {"state": "closed"}, {"labels": []}, {"assignees": []}):
            self.assertIsNone(forgewrites.read_issue(json.dumps({**ask, **more}).encode()), more)

    def test_a_text_changed_since_it_was_read_stays(self):
        self.issue["body"] = "another doctor's state"
        self.assertEqual(self.edit(), (None, "changed_meanwhile"))
        self.assertEqual(self.issue["body"], "another doctor's state")
        self.assertEqual(self.edit(was=None), (None, "no_digest"))
        self.assertEqual(self.patches(), [])
        for bad in ("", "x", "A" * 64, 5, None):
            self.assertIsNone(forgewrites.read_issue(json.dumps({"repo": "app", "action": "edit", "key": "a" * 64, "as": "engine", "issue": 1, "text": "x", "was": bad}).encode()), bad)

    def test_the_digest_is_of_the_text_as_its_reader_has_it(self):
        line = forgewrites.mark("c" * 64, "schedule-report.yml#3")
        self.issue["body"] = "the state as read" + line
        self.assertEqual(self.edit()[1], "written")
        self.assertEqual(self.issue["body"], "the state now" + line, "the line a retry of its making finds it by stays")

    def test_a_lost_answer_may_be_asked_again(self):
        self.lost = True
        self.assertEqual(self.edit(key="d" * 64), (None, "away"))
        self.assertEqual(self.edit(key="d" * 64)[1], "there")
        self.assertEqual(len(self.patches()), 1)

    def test_no_other_is_sent_while_one_without_an_answer_may_still_land(self):
        self.late = []
        self.assertEqual(self.edit(text="the first"), (None, "away"))
        self.assertEqual(self.edit(text="the second"), (None, "pending"))
        self.late[0]()                                                # it lands: the second was made from a text that is gone
        self.assertEqual(self.edit(text="the second"), (None, "changed_meanwhile"))
        self.assertEqual(self.issue["body"], "the first")
        self.assertEqual(self.edit(text="the second", was=digest("the first")), (None, "pending"), "nobody saw it end")
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.edit(text="the second", was=digest("the first"))[1], "written")
        self.assertEqual(self.edit(text="the third", was=digest("the second"))[1], "written", "an answered one holds nobody up")

    def test_the_other_files_edits_are_as_they_were(self):
        self.issue["body"] += forgewrites.mark("c" * 64, "tick.yml#3")
        for workflow in ("tick.yml", "planner-watch.yml"):
            self.lost = True
            self.issue["body"] = "the state as read" + forgewrites.mark("c" * 64, "tick.yml#3")
            key = hashlib.sha256(workflow.encode()).hexdigest()
            self.assertEqual(self.edit(workflow, key=key), (None, "away"))
            self.assertEqual(self.edit(workflow, key=key), (None, "uncertain"), "never done again under its key")

    def test_the_control_repository_alone_and_the_engines_words_alone(self):
        for own in ("example-org/other", "other-org/app", ""):
            self.assertEqual(self.edit(own=own), (None, "not_control"), own)
        self.assertEqual(self.edit(speaker="ghost-shift-doctor"), (None, "not_ours"))
        self.assertEqual(self.edit(scope=Scope(["other"])), (None, "out_of_scope"))
        self.assertEqual(self.patches(), [])
        self.assertEqual(self.writer.refused["not_control"], 3)


if __name__ == "__main__":
    unittest.main()
