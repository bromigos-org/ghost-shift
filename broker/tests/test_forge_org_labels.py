"""On the lab forge a label that decides something (a start, a hold, a merge, a tier, a
model, an account) counts only as the organisation's, by its number (broker/forgewrites.py
`deciding`): a job's token can rename a repository's label into one, never an organisation's.
The broker puts, takes and checks such a label by the organisation's number, and never makes
one in a repository."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_forge_issue  # noqa: E402
import test_forge_tokens  # noqa: E402
from test_forge_issue import KEY  # noqa: E402

import forgewrites  # noqa: E402


def setUpModule():
    test_forge_tokens.setUpModule()


class OrgLabels(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = test_forge_issue.Forge()
        self.fake.now = lambda: self.now
        self.tokens.http = self.fake
        self.writer = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)
        self.fake.org_labels = [{"id": 900, "name": "agent-ready", "color": "00ff00"}, {"id": 901, "name": "agent-hold", "color": "ff0000"},
                                {"id": 902, "name": "agent-start", "color": "00ff00"}]

    write = test_forge_issue.Writes.write

    def ids(self, number=100001):
        return {label["id"] for label in self.fake.issues[number]["labels"]}

    def test_a_deciding_label_is_the_organisations_and_never_made_in_the_repository(self):
        # A look-alike in the repository (a renamed one): never used.
        self.fake.labels.append({"id": 7, "name": "agent-ready", "color": "00ff00"})
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-ready", "agent-start"])[1], "written")
        self.assertEqual(self.ids(), {900, 902})
        self.assertNotIn(("POST", "example-org/app/labels"), [(c[0], c[1]) for c in self.fake.calls])

    def test_one_the_organisation_lacks_is_refused_never_made(self):
        self.fake.org_labels = []
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-ready"]), (None, "no_org_label"))
        self.assertEqual(self.write("ensure_label", key="b" * 64, name="agent-hold", color="ff0000", description=""), (None, "no_org_label"))
        self.assertFalse(any(label["name"] in ("agent-ready", "agent-hold") for label in self.fake.labels))

    def test_ensure_label_names_the_organisations(self):
        answer, why = self.write("ensure_label", name="agent-hold", color="ff0000", description="")
        self.assertEqual((why, answer["id"]), ("there", 901))

    def test_taking_one_off_takes_the_organisations_alone(self):
        look_alike = {"id": 7, "name": "agent-ready", "color": "00ff00"}
        self.fake.labels.append(look_alike)
        self.fake.issues[100001]["labels"] = [look_alike]
        self.assertEqual(self.write("remove_label", issue=100001, label="agent-ready"), ({"removed": False}, "there"),
                         "a repository's label of that name is not it")
        self.assertEqual(self.ids(), {7})
        self.fake.issues[100001]["labels"] = [look_alike, self.fake.org_labels[0]]
        self.assertEqual(self.write("remove_label", key="b" * 64, issue=100001, label="agent-ready")[1], "written")
        self.assertEqual(self.ids(), {7}, "the organisation's taken off, the look-alike left")
        puts = [c for c in self.fake.calls if c[0] == "PUT"]
        self.assertEqual(len(puts), 1, "with a look-alike on it: the set but the organisation's, by number")

    def test_the_organisations_label_comes_off_by_its_name(self):
        """Forgejo 15 answers 422 to an organisation's label by its number: it goes by its name."""
        self.fake.issues[100001]["labels"] = [self.fake.org_labels[0], {"id": 1, "name": "doctor", "color": "00ff00"}]
        self.assertEqual(self.write("remove_label", issue=100001, label="agent-ready")[1], "written")
        self.assertEqual(self.ids(), {1})
        self.assertIn(("DELETE", "example-org/app/issues/100001/labels/agent-ready"), [(c[0], c[1]) for c in self.fake.calls])

    def test_a_new_ticket_carries_the_organisations_and_a_look_alike_never_counts(self):
        self.fake.labels.append({"id": 7, "name": "agent-ready", "color": "00ff00"})
        answer, why = self.write("create", title="T", text="B.", labels=["agent-ready"], assignees=[], milestone="")
        self.assertEqual(why, "written")
        self.assertEqual({label["id"] for label in self.fake.issues[answer["number"]]["labels"]}, {900})
        # A ticket an earlier try made that holds only the look-alike: incomplete, said.
        self.fake.issues[answer["number"]]["labels"] = [self.fake.labels[-1]]
        self.assertEqual(self.write("create", title="T", text="B.", labels=["agent-ready"], assignees=[], milestone="")[1], "incomplete")


class OrgFirst(OrgLabels):
    def test_a_name_the_organisation_has_is_its_own_even_one_that_decides_nothing(self):
        self.fake.org_labels.append({"id": 950, "name": "docs", "color": "0000ff"})
        self.fake.labels.append({"id": 8, "name": "docs", "color": "0000ff"})
        self.assertEqual(self.write("add_labels", issue=100001, labels=["docs"])[1], "written")
        self.assertEqual(self.ids(), {950})

    def test_a_name_that_decides_nothing_and_the_organisation_lacks_is_the_repositorys(self):
        self.assertEqual(self.write("add_labels", issue=100001, labels=["notes"])[1], "written")
        self.assertIn("notes", {label["name"] for label in self.fake.labels})


class Round2(OrgLabels):
    def test_names_are_taken_without_regard_to_case(self):
        self.fake.org_labels = [{"id": 960, "name": "Agent-Ready", "color": "00ff00"}, {"id": 961, "name": "Docs", "color": "0000ff"}]
        self.fake.labels.append({"id": 9, "name": "docs", "color": "0000ff"})
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-ready", "docs"])[1], "written")
        self.assertEqual(self.ids(), {960, 961}, "the organisation's, whatever the case; the repository's look-alike never")

    def test_a_look_alike_reason_is_no_reason(self):
        look_alike = {"id": 12, "name": forgewrites.NOT_PLANNED, "color": "cfd3d7"}
        self.fake.labels.append(look_alike)
        self.fake.org_labels.append({"id": 970, "name": forgewrites.NOT_PLANNED, "color": "cfd3d7"})
        self.fake.issues[100001].update(state="closed", labels=[look_alike])
        answer = self.writer._shaped("example", "/repos/example-org/app", self.fake.issues[100001])
        self.assertEqual(answer["state_reason"], "completed", "a repository's `not planned` says nothing")

    def test_a_reopen_where_the_organisation_has_no_reason_label_still_reopens(self):
        self.fake.issues[100001]["state"] = "closed"
        answer, why = self.write("reopen", issue=100001)
        self.assertEqual((why, answer["state"]), ("written", "open"))

    def test_the_reason_in_any_case_is_moved_by_close_and_reopen_alone(self):
        base = {"repo": "app", "key": KEY, "as": "engine"}
        dumps = test_forge_issue.json.dumps
        self.assertIsNone(forgewrites.read_issue(dumps({**base, "action": "add_labels", "issue": 1, "labels": ["Not Planned"]}).encode()))
        self.assertIsNone(forgewrites.read_issue(dumps({**base, "action": "remove_label", "issue": 1, "label": "NOT PLANNED"}).encode()))
        self.assertIsNone(forgewrites.read_issue(dumps({**base, "action": "create", "title": "T", "text": "", "labels": ["not Planned"],
                                                        "assignees": [], "milestone": ""}).encode()))

    def test_a_reopen_takes_off_the_organisations_reason_whatever_its_case(self):
        reason = {"id": 980, "name": "Not Planned", "color": "cfd3d7"}
        self.fake.org_labels.append(reason)
        self.fake.issues[100001].update(state="closed", labels=[reason])
        self.assertEqual(self.write("reopen", issue=100001)[1], "written")
        self.assertEqual(self.ids(), set())

    def test_the_organisations_labels_not_read_is_no_answer_never_none_there(self):
        self.fake.issues[100001]["labels"] = [self.fake.org_labels[0]]
        original = self.fake.__call__
        self.tokens.http = lambda method, url, headers, body, timeout: (500, b"{}") if "/orgs/" in url else original(method, url, headers, body, timeout)
        self.assertEqual(self.write("remove_label", issue=100001, label="agent-ready"), (None, "forge_500"))
        self.assertEqual(self.ids(), {900})

    def test_the_route_says_no_org_label_as_a_refusal(self):
        self.assertIn("no_org_label", forgewrites.REFUSALS, "409, the ask's fault: never 503 'try again'")


class SameList(unittest.TestCase):
    def test_the_broker_holds_the_engines_two_lists(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "scripts", "agentlib", "decidinglabels.py")
        if not os.path.exists(path):
            self.skipTest("scripts/agentlib/decidinglabels.py is not on this branch yet (a50f5d71's forge-labels)")
        scope: dict = {}
        with open(path, encoding="utf-8") as handle:
            exec(compile(handle.read(), path, "exec"), scope)  # noqa: S102 - our own file, read for its two constants
        self.assertEqual((forgewrites.DECIDING_NAMES, forgewrites.DECIDING_PREFIXES), (scope["NAMES"], scope["PREFIXES"]))
        for name in ("Agent-Ready", "model:gpt", "not planned", "Lab"):
            self.assertEqual(forgewrites.deciding(name), scope["decides"](name), name)


if __name__ == "__main__":
    unittest.main()
