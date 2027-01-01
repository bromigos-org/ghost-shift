"""Founder questions at the broker (docs/linear.md and docs/lead.md, "Questions for the founders").

When a tracker item waits on a founder, the lead asks one question about it; the answer flows back to the item.
The broker's part: Linear's open issues that are not handed to the ghosts (`waiting` on the items route), the
ready label and the repository's label added on a founder's "go" (an update's `ready`, Linear and Plane), and
the lead's request of kind `question` that carries the founder's signed answer to the tick."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker as base  # noqa: E402
import test_groom_backlog as G  # noqa: E402
import test_linear as L  # noqa: E402
from test_broker import ANSWER_SIG, lead_answer, lead_request  # noqa: E402


def setUpModule():
    base.setUpModule()


ITEM = "7b243f2e-a447-4a6a-9d68-8a08b53a10aa"
RESOLUTION_GO = {"v": 1, "tenant": "example", "request_id": "req_" + "0123456789abcdefghjkmnpqrs", "short_id": "Q-41", "version": 1,
                 "choice": "go_us", "option_kind": "choose", "answered_by": "sub-1234", "role": "owner", "via": "phone", "device": "pixel-9",
                 "answered_at": "2027-01-15T07:58:00Z", "event": {"session_id": "ses_" + "0123456789abcdefghjkmnpqrs", "seq": 57}}


def question(**changes) -> dict:
    """The lead's request carrying a founder's answer to its question."""
    resolution = changes.pop("resolution", RESOLUTION_GO)
    out = {**lead_request(kind="question", repo="app", title="Nick answered the question on ENG-42", body="Nick chose: Launch in the US.",
                          paths=[], size=1, source={"provenance": "lead_question", "quote": "Q-41: Launch in the US"}),
           "target": "question", "key": f"linear/{ITEM}", "decision": "go", "resolution": dict(resolution), "sig": ANSWER_SIG}
    out.update(changes)
    return out


def parsed(request) -> dict | None:
    return broker.parse_lead_request(json.dumps(request).encode(), "example")


class QuestionRequest(unittest.TestCase):
    def test_a_founders_answer_is_carried_with_its_resolution(self):
        self.assertIsNotNone(parsed(question()))
        self.assertIsNotNone(parsed(question(key=f"plane/{ITEM}", repo="", decision="decline",
                                             resolution={**RESOLUTION_GO, "choice": "not_now", "option_kind": "decline"})))
        several = {**RESOLUTION_GO, "choices": ["go_us", "go_eu"], "role": "member", "relayed_by": "brodec"}
        self.assertIsNotNone(parsed(question(resolution=several)), "several choices, by a member, through the bridge")
        self.assertIsNotNone(parsed(question(decision="other", resolution={**RESOLUTION_GO, "choice": "other", "option_kind": "alternative"})))

    def test_refused(self):
        cases = {
            "no resolution": {k: v for k, v in question().items() if k not in ("resolution", "sig")},
            "the lead answered": question(resolution={**RESOLUTION_GO, "role": "lead"}),
            "another business": question(resolution={**RESOLUTION_GO, "tenant": "other"}),
            "choices not led by the choice": question(resolution={**RESOLUTION_GO, "choices": ["go_eu", "go_us"]}),
            "an unknown option kind": question(resolution={**RESOLUTION_GO, "option_kind": "approve"}),
            "a signature of another shape": question(sig="ed25519:short"),
            "a key of another tracker": question(key=f"jira/{ITEM}"),
            "an unknown decision": question(decision="maybe"),
            "another provenance": question(source={"intake_id": "b" * 32, "provenance": "lead_triage", "quote": "x"}),
            "paths": question(paths=["src/x.py"]),
            "a repository that is not a name": question(repo="../etc"),
        }
        for why, request in cases.items():
            with self.subTest(why=why):
                self.assertIsNone(parsed(request))

    def test_the_leads_open_question_for_its_item(self):
        asked = {k: v for k, v in question(repo="", decision="asked", body="Question for the founders (Q-41): Which markets first?").items()
                 if k not in ("resolution", "sig")}
        self.assertIsNotNone(parsed(asked))
        for why, bad in (("with an answer", {**asked, "resolution": dict(RESOLUTION_GO), "sig": ANSWER_SIG}), ("a repository", {**asked, "repo": "app"}),
                         ("paths", {**asked, "paths": ["src/x.py"]}),
                         ("another provenance", {**asked, "source": {"intake_id": "b" * 32, "provenance": "lead_triage", "quote": "x"}}),
                         ("a key of another tracker", {**asked, "key": f"jira/{ITEM}"}), ("reask not true", {**asked, "reask": False}),
                         ("reask as text", {**asked, "reask": "yes"})):
            with self.subTest(why=why):
                self.assertIsNone(parsed(bad))
        # The post of a question asked again for its item's `reask` label (docs/lead.md, "Asking again").
        self.assertIs(parsed({**asked, "reask": True})["reask"], True)
        # The item's title rewritten for its figures (docs/lead.md, "The item's title").
        retitle = {"was": "Priced below COGS ($675/mo)", "title": "Priced below COGS (not available yet)"}
        self.assertEqual(parsed({**asked, "retitle": retitle})["retitle"], retitle)
        for bad in ({"was": "x", "title": "x"}, {"title": "x"}, {"was": "a", "title": "b\nc"}, "x"):
            self.assertIsNone(parsed({**asked, "retitle": bad}), bad)

    def test_vectors_own_decision(self):
        # docs/lead.md, "Who decides": an item that waits on a founder but is not theirs alone is VECTOR's. No signed
        # answer: the tick acts only on an item VECTOR decides, by code.
        decided = {k: v for k, v in question(body="VECTOR decided: The US.\nWhy: The US list is ready.").items() if k not in ("resolution", "sig")}
        decided["by"] = "lead"
        self.assertIsNotNone(parsed(decided))
        self.assertIsNotNone(parsed({**decided, "repo": "", "decision": "later"}))
        for why, bad in (("by someone else", {**decided, "by": "owner"}), ("with an answer", {**decided, "resolution": dict(RESOLUTION_GO), "sig": ANSWER_SIG}),
                         ("asked", {**decided, "decision": "asked"}), ("an unknown decision", {**decided, "decision": "maybe"}),
                         ("paths", {**decided, "paths": ["src/x.py"]}), ("a key of another tracker", {**decided, "key": f"jira/{ITEM}"}),
                         ("another provenance", {**decided, "source": {"intake_id": "b" * 32, "provenance": "lead_triage", "quote": "x"}})):
            with self.subTest(why=why):
                self.assertIsNone(parsed(bad))

    def test_other_kinds_still_need_their_own_shape(self):
        self.assertIsNotNone(broker.parse_lead_request(json.dumps(lead_answer()).encode(), "example"))
        self.assertIsNone(broker.parse_lead_request(json.dumps(lead_request(resolution=RESOLUTION_GO, sig=ANSWER_SIG)).encode(), "example"),
                          "a start request with a resolution still needs an answer's provenance")


class Updates(unittest.TestCase):
    def test_ready_is_a_label_name(self):
        update = {"project": L.TEAM, "item": ITEM, "key": "question/" + "a" * 16, "text": "Nick chose: go.", "links": [], "state": "", "ready": "ghost-ready",
                  "repo": "app"}
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())
        self.assertEqual((shaped["ready"], shaped["repo"]), ("ghost-ready", "app"))
        self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [dict(update, ready="<b>")]}).encode()))
        self.assertEqual(broker.parse_plane_updates(json.dumps({"updates": [{k: v for k, v in update.items() if k != "ready"}]}).encode())[0]["ready"], "")


FOUNDER = "22222222-2222-4222-8222-22222222222f"
REASK = "44444444-4444-4444-8444-44444444444e"
LABELS = dict(L.LABELS, **{FOUNDER: ("needs-founder", L.TEAM, None), REASK: ("reask", None, None)})


class WaitingFake(L.FakeLinear):
    """The fake Linear, with the founders' queries: the open issues changed lately, labels by name, a label added."""

    def __init__(self, now):
        super().__init__(now)
        self.added, self.removed, self.changes = [], [], 0
        self.issues.append(self.issue(L.ISSUE_E, 11, "Pick the launch markets", "We need a founder's decision: US or EU first?", L.TRIAGE, [L.BUG],
                                      created=now - 600, updated=now - 300))

    def answer(self, operation, variables):
        if operation == "GhostWaitingLabeled":
            wanted = set(variables["names"])
            nodes = [self.shown_waiting(i) for i in sorted(self.issues, key=lambda i: i["updatedAt"], reverse=True)
                     if i["team"] == variables["team"] and L.STATES[i["state"]][1] not in ("completed", "canceled")
                     and {LABELS[label][0] for label in i["labels"]} & wanted]
            return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if operation == "GhostWaiting":
            nodes = []
            for issue in sorted(self.issues, key=lambda i: i["updatedAt"], reverse=True):
                if issue["team"] != variables["team"] or L.STATES[issue["state"]][1] in ("completed", "canceled"):
                    continue
                shown = self.shown(issue)
                shown.update(identifier=f"ENG-{issue['number']}", url=f"https://linear.app/acme/issue/ENG-{issue['number']}/x",
                             assignee={"id": L.MEMBER, "name": "Nick", "displayName": "nick"} if issue["id"] == L.ISSUE_E else None, delegate=None)
                nodes.append(shown)
            return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if operation == "GhostLabelsNamed":
            wanted = {n.casefold() for n in variables["names"]}
            return {"issueLabels": {"nodes": [{"id": i, "name": n, "isGroup": n == "repo", "team": {"id": t} if t else None, "parent": {"name": p} if p else None}
                                              for i, (n, t, p) in LABELS.items() if n.casefold() in wanted]}}
        if operation == "GhostIssueComments":
            # Every comment on the issue, the app's ones marked as Linear marks them (`user.app`).
            nodes = [{"id": ident, "body": given["body"], "createdAt": given.get("createdAt", "2027-01-15T08:00:00.000Z"),
                      "user": {"app": given.get("app", True)}} for ident, given in self.comments.items() if given["issueId"] == variables["id"]]
            return {"issue": {"comments": {"nodes": nodes}}}
        if operation == "GhostCommentUpdate":
            self.edits = getattr(self, "edits", []) + [variables["id"]]
            self.comments[variables["id"]] = dict(self.comments[variables["id"]], body=variables["input"]["body"])
            return {"commentUpdate": {"success": True}}
        if operation == "GhostTitle":
            self.titles = getattr(self, "titles", []) + [(variables["id"], variables["input"]["title"])]
            return {"issueUpdate": {"success": True}}
        if operation == "GhostLabelsChange":
            # One change: Linear adds and removes by id, every other label stays.
            self.changes += 1
            self.added += [(variables["id"], label) for label in variables["input"].get("addedLabelIds", [])]
            self.removed += [(variables["id"], label) for label in variables["input"].get("removedLabelIds", [])]
            return {"issueUpdate": {"success": True}}
        return super().answer(operation, variables)

    def shown(self, issue):
        shown = super().shown(dict(issue, labels=[label for label in issue["labels"] if label in L.LABELS]))
        shown["labels"] = {"nodes": [{"id": i, "name": LABELS[i][0], "parent": {"name": LABELS[i][2]} if LABELS[i][2] else None} for i in issue["labels"]]}
        return shown

    def shown_waiting(self, issue):
        shown = self.shown(issue)
        shown.update(identifier=f"ENG-{issue['number']}", url=f"https://linear.app/acme/issue/ENG-{issue['number']}/x", assignee=None, delegate=None,
                     comments={"nodes": issue.get("people_comments", [])})
        return shown


class LinearWaiting(L.LinearCase):
    def setUp(self):
        super().setUp()
        self.fake = WaitingFake(self.now)
        self.broker.linear = linear.LinearDesk(self.broker.linear.sites, self.linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)

    def test_the_issues_not_handed_over_come_with_waiting(self):
        plain = self.document()
        self.assertNotIn("waiting", plain["projects"][0], "only when asked")
        self.assertFalse(any(c[0] == "GhostWaiting" for c in self.fake.calls))
        document = self.document(body=json.dumps({"projects": ["ENG"], "label": "ghost-ready", "waiting": True}).encode())
        [team] = document["projects"]
        self.assertEqual([i["id"] for i in team["items"]], [L.ISSUE_A, L.ISSUE_D], "the ready issues are as before")
        waiting = {i["id"]: i for i in team["waiting"]}
        self.assertEqual(set(waiting), {L.ISSUE_B, L.ISSUE_E}, "not the ready ones, not the done one")
        found = waiting[L.ISSUE_E]
        self.assertEqual((found["ref"], found["url"], found["name"], found["assignee"]), ("ENG-11", "https://linear.app/acme/issue/ENG-11", "Pick the launch markets", "nick"))
        self.assertEqual((found["state"], found["labels"], found["created_by"]), ({"name": "Triage", "group": "backlog"}, ["Bug"],
                                                                                         {"id": L.MEMBER, "name": "nick", "role": 15, "app": False}))
        self.assertIn("founder's decision", found["description"])
        self.assertEqual(team["waiting_more"], 0)
        self.assertFalse(any(c[0] == "GhostHistory" and c[2].get("id") == L.ISSUE_E for c in self.fake.calls), "nobody handed it over: no history read")

    def test_the_founders_labels_come_first_however_old(self):
        # NORTHWIND, 2026-12-09: ticket 7, ticket 2414 and ticket 2418 fell out of the issues changed lately once new issues came.
        old = "66666666-6666-4666-8666-66666666666f"
        self.fake.issues.append(self.fake.issue(old, 7, "Decide the pricing tiers", "Old, still waiting.", L.TRIAGE, [FOUNDER],
                                                created=self.now - 90 * 86400, updated=self.now - 80 * 86400))
        body = {"projects": ["ENG"], "label": "ghost-ready", "waiting": ["needs-founder", "money-alert"]}
        self.assertEqual(broker.parse_plane_items_request(json.dumps(body).encode())[2]["waiting"], ("needs-founder", "money-alert"))
        with mock.patch.object(linear, "WAITING_ITEMS", 1):
            [team] = self.document(body=json.dumps(body).encode())["projects"]
        self.assertEqual([i["id"] for i in team["waiting"]], [old], "first, though changed 80 days ago and the room is one")
        self.assertEqual(team["waiting"][0]["labels"], ["needs-founder"])
        self.assertGreaterEqual(team["waiting_more"], 1)
        for bad in ([], ["<b>"], ["x"] * 31, [7]):
            self.assertIsNone(broker.parse_plane_items_request(json.dumps(dict(body, waiting=bad)).encode()), bad)

    def test_a_plane_request_ignores_waiting(self):
        self.assertEqual(broker.parse_plane_items_request(json.dumps({"projects": ["ENG"], "label": "ghost-ready", "waiting": True}).encode())[2]["waiting"], True)
        self.assertIsNone(broker.parse_plane_items_request(json.dumps({"projects": ["ENG"], "label": "ghost-ready", "waiting": "yes"}).encode()))

    def test_a_go_adds_the_ready_label_and_the_repository_after_the_comment(self):
        update = L.linear_update(item=L.ISSUE_E, key="question/" + "b" * 16, text="Nick chose: Launch in the US.", links=[], state="", ready="ghost-ready",
                                 repo="app")
        status, answer = self.update([update])
        self.assertEqual(status, 200, answer)
        (result,) = answer["results"]
        self.assertEqual((result["result"], result["ready"]), ("posted", "ok"), result)
        self.assertEqual(self.fake.added, [(L.ISSUE_E, L.READY), (L.ISSUE_E, L.REPO_APP)], "the workspace's ready label, then `repo` › `app`")
        self.assertEqual((self.fake.removed, self.fake.changes), ([], 1))
        # Said once: the same key again adds nothing.
        self.update([update])
        self.assertEqual(len(self.fake.added), 2)

    def test_a_go_takes_needs_founder_off_in_the_same_change(self):
        update = L.linear_update(item=L.ISSUE_E, key="question/" + "9" * 16, text="Nick chose: go.", links=[], state="", ready="ghost-ready",
                                 repo="app", drop=["needs-founder"])
        (result,) = self.update([update])[1]["results"]
        self.assertEqual(result["ready"], "ok", result)
        self.assertEqual((self.fake.added, self.fake.removed, self.fake.changes),
                         ([(L.ISSUE_E, L.READY), (L.ISSUE_E, L.REPO_APP)], [(L.ISSUE_E, FOUNDER)], 1), "one issueUpdate: added and removed by id")
        bad = dict(update, drop=["needs-founder"], ready="")
        self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [bad]}).encode()), "a label is taken off only with a go")

    def test_no_ready_label_adds_nothing(self):
        update = L.linear_update(item=L.ISSUE_E, key="question/" + "c" * 16, text="Nick chose: go.", links=[], state="", ready="ghosts-go")
        (result,) = self.update([update])[1]["results"]
        self.assertEqual(result["ready"], "no_label")
        self.assertEqual(self.fake.added, [])

    def test_decline_and_not_now_are_states(self):
        self.update([L.linear_update(item=L.ISSUE_E, key="question/" + "d" * 16, text="Nick chose: Not now.", links=[], state="group:backlog")])
        self.assertEqual(self.fake.states[L.ISSUE_E], L.TRIAGE, "Linear's triage is the backlog group")
        self.update([L.linear_update(item=L.ISSUE_B, key="question/" + "e" * 16, text="Nick chose: Decline.", links=[], state="group:cancelled")])
        self.assertEqual(self.fake.states[L.ISSUE_B], L.GONE)


    def test_an_issue_comes_with_its_newest_comments_people_wrote(self):
        # A figure its title quoted may have moved since (docs/lead.md, "Figures in a question").
        old = "66666666-6666-4666-8666-66666666666e"
        issue = self.fake.issue(old, 7, "Pricing check: $388 MRR against $675 COGS", "Is it worth it?", L.TRIAGE, [FOUNDER],
                                created=self.now - 150 * 86400, updated=self.now - 80 * 86400)
        issue["people_comments"] = [
            {"body": "These numbers need a refresh.", "createdAt": "2026-11-20T18:00:00.000Z", "user": {"app": False}},
            {"body": "Question for the founders (Q-43): old words", "createdAt": "2026-12-09T08:00:00.000Z", "user": {"app": True}},
            {"body": "COGS is now above $1,000 a month.", "createdAt": "2026-12-08T18:00:00.000Z", "user": {"app": False}},
            {"body": "From an integration", "createdAt": "2026-12-09T09:00:00.000Z", "user": None}]
        self.fake.issues.append(issue)
        body = {"projects": ["ENG"], "label": "ghost-ready", "waiting": ["needs-founder"]}
        [team] = self.document(body=json.dumps(body).encode())["projects"]
        found = next(i for i in team["waiting"] if i["id"] == old)
        self.assertEqual(found["comments"], [{"at": "2026-12-08T18:00:00.000Z", "text": "COGS is now above $1,000 a month."},
                                             {"at": "2026-11-20T18:00:00.000Z", "text": "These numbers need a refresh."}],
                         "people's, newest first; never the system's own")

    def test_asked_again_the_question_comment_is_edited_in_place(self):
        first = L.linear_update(item=L.ISSUE_E, key="asked/" + "1" * 16, text="Question for the founders (Q-43): a 3rd Studio [name taken out] sub?",
                                links=[], state="", replace="asked")
        self.assertEqual(self.update([first])[1]["results"][0]["result"], "posted", "none yet: a new comment")
        again = dict(first, key="asked/" + "2" * 16, text="Question for the founders (Q-43): a 3rd Studio Max sub, now $612 MRR?")
        (result,) = self.update([again])[1]["results"]
        self.assertEqual((result["result"], result["why"]), ("edited", "edited_in_place"), result)
        mine = [c for c in self.fake.comments.values() if c["issueId"] == L.ISSUE_E]
        self.assertEqual(len(mine), 1, "one comment, never a second")
        self.assertIn("Studio Max", mine[0]["body"])
        self.assertEqual(self.fake.edits, [linear.comment_id(L.ISSUE_E, "asked/" + "1" * 16)])
        self.assertEqual(self.update([again])[1]["results"][0]["result"], "present", "said once")
        # A person's comment that starts the same way is never edited.
        self.fake.comments["0" * 8 + "-0000-4000-8000-" + "0" * 12] = {"issueId": L.ISSUE_B, "body": "Question for the founders (Q-9): mine", "app": False}
        (result,) = self.update([dict(again, item=L.ISSUE_B, key="asked/" + "3" * 16)])[1]["results"]
        self.assertEqual(result["result"], "posted")

    def test_the_reask_label_comes_off_once_the_question_is_on_the_issue(self):
        # docs/lead.md, "Asking again": a founder's `reask` label had the lead write it again.
        update = L.linear_update(item=L.ISSUE_E, key="asked/" + "4" * 16, text="Question for the founders (Q-43): a 3rd Studio Max sub?", links=[],
                                 state="", replace="asked", unlabel=["reask"])
        (result,) = self.update([update])[1]["results"]
        self.assertEqual((result["result"], result["unlabel"]), ("posted", "ok"), result)
        self.assertEqual((self.fake.added, self.fake.removed), ([], [(L.ISSUE_E, REASK)]), "only the reask label, by id; every other label stays")
        (result,) = self.update([update])[1]["results"]
        self.assertEqual((result["result"], result["unlabel"]), ("present", "ok"), "the same words already there: the label still comes off")
        (result,) = self.update([dict(update, key="asked/" + "5" * 16, unlabel=["no-such-label"])])[1]["results"]
        self.assertEqual(result["unlabel"], "unchanged")
        for bad in (dict(update, unlabel="reask"), dict(update, unlabel=["<b>"]), dict(update, unlabel=["a", "b", "c", "d", "e", "f"])):
            self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [bad]}).encode()), bad)

    def test_a_rewritten_title_goes_on_with_its_one_comment(self):
        # docs/lead.md, "The item's title": the comment saying the old title once, the title set after it.
        update = L.linear_update(item=L.ISSUE_E, key="retitled/" + "6" * 16, links=[], state="", title="Studio Max is priced below COGS (not available yet)",
                                 text="The system rewrote this item's title so its figures say what is known now. It was:\n"
                                      "Studio Max is priced below COGS ($675/mo)")
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())
        self.assertEqual(shaped["title"], update["title"])
        (result,) = self.update([update])[1]["results"]
        self.assertEqual((result["result"], result["title"]), ("posted", "ok"), result)
        (result,) = self.update([update])[1]["results"]
        self.assertEqual((result["result"], result["title"]), ("present", "ok"), "sent again: the title again, the comment never twice")
        self.assertEqual(len([c for c in self.fake.comments.values() if c["issueId"] == L.ISSUE_E]), 1, "one comment")
        self.assertEqual(self.fake.titles, [(L.ISSUE_E, update["title"])] * 2)
        for bad in (dict(update, title="two\nlines"), dict(update, title="x" * 256), dict(update, title=7)):
            self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [bad]}).encode()), bad)

    def test_replace_is_only_the_question_family(self):
        update = L.linear_update(item=L.ISSUE_E, key="asked/" + "1" * 16, text="Question for the founders (Q-43): x?", links=[], state="", replace="asked")
        self.assertEqual(broker.parse_plane_updates(json.dumps({"updates": [update]}).encode())[0]["replace"], "asked")
        for bad in (dict(update, replace="done"), dict(update, key="question/" + "1" * 16), dict(update, replace=True)):
            self.assertIsNone(broker.parse_plane_updates(json.dumps({"updates": [bad]}).encode()), bad)


class PlaneReady(unittest.TestCase):
    """Plane: a founder's "go" puts the ready label (found, never made) and the repository's label on the item."""

    setUp = G.Backlog.setUp

    def go(self, n, ready="ghost-ready", repo="app"):
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(n), "key": "question/" + "f" * 16,
                                                                         "ready": ready, "repo": repo, "links": [], "state": "", "lane": "none",
                                                                         "text": "Nick chose: Launch in the US."}]}).encode())
        return self.desk.updates("example", [shaped])[0]

    def test_the_ready_label_and_the_repository(self):
        self.plane.add(1)
        result = self.go(1)
        self.assertEqual((result["result"], result["ready"], result["repo"]), ("posted", "ok", "ok"), result)
        self.assertEqual(sorted(self.plane.items[G.wid(1)]["labels"]), sorted([G.READY, G.REPO_APP]))
        self.plane.add(2)
        self.assertEqual(self.go(2, ready="no-such-label")["ready"], "no_label", "never made")
        self.assertNotIn("no-such-label", self.plane.labels.values())

    def test_asked_again_the_question_comment_is_edited_in_place(self):
        self.plane.add(1)
        work = G.wid(1)

        def ask(key, text):
            (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": work, "key": key, "links": [], "state": "",
                                                                             "text": text, "replace": "asked"}]}).encode())
            return self.desk.updates("example", [shaped])[0]

        self.assertEqual(ask("asked/" + "1" * 16, "Question for the founders (Q-43): first words?")["result"], "posted")
        comment_id = "eeeeeeee-eeee-4eee-8eee-000000000001"
        self.plane.comments[work][0]["id"] = comment_id
        edits = []
        plane = self.plane

        def send(method, url, headers, body, timeout):
            if method == "PATCH" and url.endswith(f"/work-items/{work}/comments/{comment_id}/"):
                edits.append(json.loads(body))
                plane.comments[work][0].update(json.loads(body))
                return 200, b"{}"
            return plane(method, url, headers, body, timeout)

        self.desk._send = send
        result = ask("asked/" + "2" * 16, "Question for the founders (Q-43): a 3rd Studio Max sub?")
        self.assertEqual((result["result"], result["why"]), ("edited", "edited_in_place"), result)
        self.assertEqual(len(self.plane.comments[work]), 1, "one comment, never a second")
        self.assertEqual(edits[0]["external_id"], f"{work}/asked/" + "2" * 16)
        self.assertIn("Studio Max", edits[0]["comment_html"])

    def test_the_reask_label_comes_off_once_the_question_is_on_the_item(self):
        reask = "33333333-3333-4333-8333-000000000009"
        self.plane.labels[reask] = "reask"
        self.plane.add(1, labels=[reask, G.REPO_APP])
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(1), "key": "asked/" + "1" * 16,
                                                                         "links": [], "state": "", "text": "Question for the founders (Q-43): x?",
                                                                         "replace": "asked", "unlabel": ["reask"]}]}).encode())
        result = self.desk.updates("example", [shaped])[0]
        self.assertEqual((result["result"], result["unlabel"]), ("posted", "ok"), result)
        self.assertEqual(self.plane.items[G.wid(1)]["labels"], [G.REPO_APP], "only the reask label taken off")

    def test_a_rewritten_title_goes_on_after_its_comment(self):
        self.plane.add(1)
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(1), "key": "retitled/" + "1" * 16,
                                                                         "links": [], "state": "", "title": "A new title",
                                                                         "text": "The system rewrote this item's title. It was:\nAn old title"}]}).encode())
        result = self.desk.updates("example", [shaped])[0]
        self.assertEqual((result["result"], result["title"]), ("posted", "ok"), result)
        self.assertEqual(self.plane.items[G.wid(1)]["name"], "A new title")

    def test_the_texts_of_the_items_that_wait_on_a_founder(self):
        owner = "33333333-3333-4333-8333-000000000009"
        self.plane.labels[owner] = "needs-owner"
        self.plane.add(1, labels=[owner])                    # a person's, waits on a founder: its text, for the question
        self.plane.add(2, labels=[owner], system=True)       # the system's proposal: its own card, no text here
        self.plane.add(3, labels=[owner], state=G.DOING)     # started: not a question
        self.plane.add(4)                                    # waits for nobody: read as before
        self.plane.add(5, labels=[owner], system=True, key="unstick/app/7/follow2")    # left over from a ticket: the tick may take its question back
        self.plane.add(6, labels=[owner], system=True, key="unstick/app/7")            # that ticket filed again: no leftover
        items = lambda: self.desk.items("example", ("ACME",), "ghost-ready", accounts={"ghosts": "ghosts@ghosts.acme.invalid"},  # noqa: E731
                                        start=("ghosts",), backlog=True)
        (project,) = items()["projects"]
        rows = {row["sequence_id"]: row for row in project["backlog"]}
        self.assertEqual(sorted(n for n, row in rows.items() if "description_html" in row), [1, 4, 5])
        self.assertEqual(rows[1]["description_html"], "<p>Text of 1.</p>")
        reads = len([c for c in self.plane.calls if c[1] == f"projects/{G.PROJECT}/work-items/{G.wid(1)}/" and c[0] == "GET"])
        (project,) = items()["projects"]
        self.assertEqual({row["sequence_id"]: row.get("description_html") for row in project["backlog"]}[1], "<p>Text of 1.</p>")
        self.assertEqual(len([c for c in self.plane.calls if c[1] == f"projects/{G.PROJECT}/work-items/{G.wid(1)}/" and c[0] == "GET"]), reads,
                         "unchanged: from the broker's memory, no call")


class CommentWords(unittest.TestCase):
    """NORTHWIND, 2026-12-09: the question's comment on Linear read "\\(Q\\-12\\)\\: ..." with every backslash shown. Only what
    would change the rendering is escaped; ordinary punctuation and addresses stay as written, on Linear and on Plane."""

    BODY = ("Question for the founders (Q-12): Which markets first? See https://linear.app/acme/issue/ticket 7/pick_markets (the list).\n"
            "- The US (VECTOR recommends)\n- Not now: it goes back to the backlog\n"
            "Answer it in BRODEC: Ghosts, Needs you, card Q-12. Only a founder's answer there counts; a reply here is not read.")

    def test_linear_shows_the_words_as_written(self):
        markdown = linear.comment_markdown(self.BODY, [{"title": "ticket 7: Pick (markets)", "url": "https://linear.app/acme/issue/ticket 7"}])
        self.assertEqual(markdown, self.BODY.replace("\n", "\n\n") + "\n\n- [ticket 7: Pick (markets)](https://linear.app/acme/issue/ticket 7)")
        for shown in ("\\(", "\\)", "\\-", "\\:", "\\.", "\\?", "\\'", "\\_"):
            self.assertNotIn(shown, markdown, shown)

    def test_linear_still_escapes_what_would_be_markup(self):
        said = linear.comment_markdown("[click](https://evil.example) ![x](https://evil.example/i.png) @everyone <b>x</b> *loud* `code` ~gone~ _it_", [])
        self.assertEqual(said, "\\[click\\](https://evil.example) !\\[x\\](https://evil.example/i.png) \\@everyone \\<b>x\\</b> \\*loud\\* "
                               "\\`code\\` \\~gone\\~ \\_it\\_")
        self.assertEqual(linear.comment_markdown("mail nick@example.com about snake_case and a\\b", []),
                         "mail nick@example.com about snake_case and a\\\\b", "an address and a word's own underscore are not markup")

    def test_plane_shows_the_words_as_written(self):
        html_ = broker.plane_comment_html(self.BODY + " It's \"done\" & <b>.", [])
        self.assertIn("Question for the founders (Q-12): Which markets first? See https://linear.app/acme/issue/ticket 7/pick_markets (the list).", html_)
        self.assertIn("It's \"done\" &amp; &lt;b&gt;.", html_)
        self.assertNotIn("&#x27;", html_)
        self.assertNotIn("&quot;", html_)


class RateLimits(L.LinearCase):
    """The posts are paced by the trackers' own rate limits only: a limited call waits and is made again while the
    request's time allows; past it, the update fails and is said (no count of the broker's own)."""

    def limited(self, times, answer=(429, b'{"errors":[{"message":"Rate limit exceeded","extensions":{"code":"RATELIMITED"}}]}')):
        real, left = self.fake, {"n": times}

        def send(url, headers, body, timeout):
            if "GhostCommentCreate" in json.loads(body)["query"] and left["n"] > 0:
                left["n"] -= 1
                return answer
            return real(url, headers, body, timeout)
        return send

    def desk(self, send):
        slept = []
        self.broker.linear = linear.LinearDesk(self.broker.linear.sites, self.linear_dir, send=send, clock=lambda: self.now,
                                               monotonic=lambda: self.mono, sleep=slept.append)
        return slept

    def test_linear_waits_out_its_limit_and_posts(self):
        for answer in ((429, b"{}"), (400, b'{"errors":[{"message":"Rate limit exceeded","extensions":{"code":"RATELIMITED"}}]}')):
            with self.subTest(status=answer[0]):
                slept = self.desk(self.limited(3, answer))
                key = f"asked/{answer[0]}"
                (result,) = self.update([L.linear_update(key=key, links=[], state="")])[1]["results"]
                self.assertEqual(result["result"], "posted", result)
                self.assertEqual(slept, [linear.RATE_WAIT_SECONDS * 2 ** n for n in range(3)])

    def test_linear_past_the_deadline_the_update_fails_and_is_said(self):
        slept = self.desk(self.limited(1000))
        (result,) = self.update([L.linear_update(key="asked/late", links=[], state="")])[1]["results"]
        self.assertEqual((result["result"], result["why"]), ("failed", "rate_limited"))
        self.assertLess(sum(slept), linear.DEADLINE_SECONDS)



class PlaneRateLimit(unittest.TestCase):
    setUp = G.Backlog.setUp

    def test_plane_waits_as_long_as_it_says(self):
        slept, real, left = [], self.plane, {"n": 2}

        def send(method, url, headers, body, timeout):
            if url.endswith("/comments/") and method == "POST" and left["n"] > 0:
                left["n"] -= 1
                return 429, b'{"detail":"Request was throttled. Expected available in 3 seconds."}'
            return real(method, url, headers, body, timeout)

        desk = broker.PlaneDesk(self.desk.sites, self.dir.name, send=send, clock=lambda: G.NOW, monotonic=lambda: 0.0, sleep=slept.append)
        self.plane.add(1)
        (shaped,) = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(1), "key": "asked/" + "f" * 16,
                                                                         "links": [], "state": "", "text": "Question for the founders (Q-1): Go?"}]}).encode())
        (result,) = desk.updates("example", [shaped])
        self.assertEqual(result["result"], "posted", result)
        self.assertEqual(slept, [3.5, 3.5])


class QuestionPosts(base.LeadCase):
    """NORTHWIND, 2026-12-09: 20 questions open, 10 posted a tick. The posts of open questions (decision `asked`) wait in no
    count of ours: every one goes to the next tick, the other requests still in turn."""

    def post(self, n: int) -> dict:
        asked = {k: v for k, v in question(repo="", decision="asked", body=f"Question for the founders (Q-{n}): Which markets first?",
                                           key=f"linear/{n:08d}-a447-4a6a-9d68-8a08b53a10aa").items() if k not in ("resolution", "sig")}
        return {**asked, "request_id": f"{n:032x}"}

    def test_every_post_goes_to_the_next_tick(self):
        for n in range(1, broker.MAX_LEAD_PENDING + 31):
            self.assertEqual(self.send(self.post(n)), (200, {"status": "queued"}))
        for n in range(broker.MAX_LEAD_PENDING):
            self.assertEqual(self.send(lead_request(request_id=f"{n + 1000:032x}"))[0], 200, "the posts do not fill the queue")
        self.assertEqual(self.send(lead_request(request_id="f" * 32))[0], 429, "the other requests still wait in turn")
        served = self.waiting()
        posts = [r for r in served if r.get("decision") == "asked"]
        self.assertEqual(len(posts), broker.MAX_LEAD_PENDING + 30)
        self.assertEqual(len(served) - len(posts), broker.MAX_LEAD_SERVED)

    def test_the_tick_is_told_how_many_questions_are_open(self):
        # NORTHWIND, 2026-12-09: "0 waiting" with 20 open. The store's count, read as the relay, beside the requests.
        from test_session_grant import APPEND, RELAY_TOKEN
        relay_file = os.path.join(self.dir.name, "relay_token")
        with open(relay_file, "w", encoding="ascii") as handle:
            handle.write(RELAY_TOKEN + "\n")
        calls = []

        def send(url, headers, body, timeout, method="POST"):
            calls.append((url, method, headers["Session-Tenant"], headers["Authorization"]))
            return 200, b'{"schema":1,"open":20}'

        self.broker.sessions = broker.SessionsRelay(APPEND, relay_file, send)
        status, payload = self.pending()
        self.assertEqual((status, json.loads(payload)["founder_questions"]), (200, {"open": 20}))
        self.assertEqual(calls, [(APPEND.rsplit("/v1/", 1)[0] + "/v1/founder-questions/open", "GET", "example", f"Bearer {RELAY_TOKEN}")])
        self.broker.sessions = broker.SessionsRelay(APPEND, relay_file, lambda *a, **k: (503, b"{}"))
        self.assertNotIn("founder_questions", json.loads(self.pending()[1]), "unknown: left out, never a zero")

    def test_a_post_with_no_room_is_named_to_the_tick(self):
        for n in range(1, 6):
            self.send(self.post(n))
        size = len(json.dumps(self.post(1))) + 200
        with mock.patch.object(broker, "MAX_LEAD_SERVED_BYTES", broker.MAX_POSTS_LEFT_BYTES + 2 * size + 400):
            document = json.loads(self.pending()[1])
        served = {r["key"] for r in document["requests"]}
        self.assertTrue(served)
        self.assertEqual(sorted(served | set(document["posts_left"])), sorted(self.post(n)["key"] for n in range(1, 6)), "every post served or named")
        self.assertFalse(served & set(document["posts_left"]))

    def test_posts_survive_a_restart_as_posts(self):
        for n in range(1, 31):
            self.send(self.post(n))
        again = broker.LeadQueue()
        again.restore(json.loads(json.dumps(self.broker.lead.snapshot(self.now))), self.now)
        served = json.loads(again.pending("example", self.now))["requests"]
        self.assertEqual(len(served), 30)


if __name__ == "__main__":
    unittest.main()
