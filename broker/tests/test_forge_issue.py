"""A moved repository's ticket writes, through the broker (broker/forgewrites.py,
POST /v1/forge/issue). The forge is a fake that keeps tickets, comments,
labels and milestones as Forgejo 15.0.13 answers them, with its two
differences from GitHub: a label added by a name the repository lacks is
answered 200 and not added, and there is no `state_reason`. The run's
identity (`Broker.prove_run`) and the homes (homes.py) are fakes too: each
is its own builder's.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import time
import types
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker as broker_mod  # noqa: E402
import state as statefile  # noqa: E402
import forgetokens  # noqa: E402
import forgewrites  # noqa: E402
import runpass  # noqa: E402
import test_forge_tokens  # noqa: E402

KEY = "a" * 64
OTHER = "b" * 64


def setUpModule():
    test_forge_tokens.setUpModule()


class Forge:
    """One repository's tickets, as the forge keeps them."""

    def __init__(self):
        self.issues = {100001: {"id": 9001, "number": 100001, "title": "A ticket", "body": "Do it.", "state": "open", "labels": [],
                                "assignees": [], "user": {"login": "owner-person"}, "html_url": "f/100001"}}
        self.comments = []
        # The repository's own labels: none that decides anything (those are the organisation's).
        self.labels = [{"id": 1, "name": "doctor", "color": "00ff00"}]
        # The organisation's labels (Forgejo: /orgs/<owner>/labels), any repository's tickets may carry them: every
        # label that decides something (broker/forgewrites.py `deciding`), made there by a person.
        self.org_labels = [{"id": 800 + i, "name": name, "color": "00ff00"} for i, name in enumerate(
            ("agent-start", "agent-working", "agent-ready", "agent-plane", "agent-filed", "agent-hold", "not planned"))]
        self.milestones = [{"id": 31, "title": "Q1"}]
        self.calls, self.down, self.lose = [], {}, set()
        self.timeline = {}
        self.now = lambda: 1766400000.0
        self.next = 100002

    def _issue(self, number):
        return self.issues.get(int(number))

    def __call__(self, method, url, headers, body, timeout):
        split = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(split.query))
        if urllib.parse.unquote(split.path).endswith("/api/v1/orgs/example-org/labels") and method == "GET":
            self.calls.append((method, "orgs/example-org/labels", headers.get("Sudo", ""), None))
            return self._page(self.org_labels, query)
        path = urllib.parse.unquote(split.path).split("/api/v1/repos/", 1)[1]
        data = json.loads(body) if body else None
        speaker = headers.get("Sudo") or "forge-engine"
        self.calls.append((method, path, headers.get("Sudo", ""), data))
        owner, name, rest = path.split("/", 2)
        if (owner, name) != ("example-org", "app"):
            return 404, b"{}"
        for (m, start), status in self.down.items():
            if m == method and rest.startswith(start):
                return status, b"{}"
        answer = self._route(method, rest, query, data, speaker)
        if (method, rest) in self.lose:
            self.lose.discard((method, rest))
            raise OSError("the answer was lost")
        return answer

    def _page(self, items, query):
        if "page" not in query:
            return 200, json.dumps(items).encode()
        limit, page = int(query.get("limit", 50)), int(query.get("page", 1))
        return 200, json.dumps(items[(page - 1) * limit:page * limit]).encode()

    def _route(self, method, rest, query, data, speaker):
        parts = rest.split("/")
        if rest == "labels":
            if method == "GET":
                return self._page(self.labels, query)
            if any(label["name"] == data["name"] for label in self.labels):
                return 409, b"{}"
            label = {"id": len(self.labels) + 1, "name": data["name"], "color": data["color"].lstrip("#"), "description": data.get("description", "")}
            self.labels.append(label)
            return 201, json.dumps(label).encode()
        if rest == "milestones":
            return self._page(self.milestones, query)
        if rest == "issues" and method == "GET":
            found = [i for i in self.issues.values() if i["user"]["login"] == query.get("created_by", i["user"]["login"])]
            return self._page(found, query)
        if rest == "issues" and method == "POST":
            labels = [label for label in self.labels + self.org_labels if label["id"] in data.get("labels", [])]
            issue = {"id": 9000 + self.next, "number": self.next, "title": data["title"], "body": data["body"], "state": "open", "labels": labels,
                     "assignees": [{"login": login} for login in data.get("assignees", [])], "user": {"login": speaker},
                     "milestone": next(({"id": m["id"], "title": m["title"]} for m in self.milestones if m["id"] == data.get("milestone")), None),
                     "html_url": f"f/{self.next}",
                     "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now()))}
            issue["updated_at"] = issue["created_at"]
            self.issues[self.next] = issue
            self.next += 1
            return 201, json.dumps(issue).encode()
        if parts[:2] == ["issues", "comments"]:
            comment = next((c for c in self.comments if c["id"] == int(parts[2])), None)
            if comment is None:
                return 404, b"{}"
            if method == "PATCH":
                comment["body"] = data["body"]
            return 200, json.dumps(comment).encode()
        if parts[0] == "issues" and len(parts) >= 2:
            issue = self._issue(parts[1])
            if issue is None:
                return 404, b"{}"
            tail = parts[2:]
            events = self.timeline.setdefault(issue["number"], [])
            if tail == ["timeline"]:
                return self._page(events, query)
            if method in ("PATCH", "POST", "DELETE") and tail != ["comments"]:
                issue["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now()))
            if not tail:
                if method == "PATCH":
                    if "state" in data:
                        issue["state"] = data["state"]
                    if "body" in data:
                        issue["body"] = data["body"]
                    if "title" in data:
                        issue["title"] = data["title"]
                    if "assignees" in data:
                        before = {a["login"] for a in issue["assignees"]}
                        issue["assignees"] = [{"login": login} for login in data["assignees"]]
                        events += [{"type": "assignees", "removed_assignee": True, "assignee": {"login": login}} for login in before - set(data["assignees"])]
                return 200, json.dumps(issue).encode()
            if tail == ["comments"]:
                if method == "GET":
                    # Forgejo 15.0.13: all of them since `since`, whatever page is asked (`ListIssueComments` has no pages). Cut where the transport stops.
                    since = query.get("since", "")
                    return 200, json.dumps([c for c in self.comments if c["issue"] == issue["number"] and c.get("at", "9") >= since]).encode()[:forgetokens.MAX_ANSWER + 1]
                comment = {"id": 500 + len(self.comments), "issue": issue["number"], "body": data["body"], "user": {"login": speaker}, "html_url": "c"}
                # As Forgejo says where it is: one of the two, the other empty.
                on_pull = bool(issue.get("pull_request"))
                comment.update(issue_url="" if on_pull else f"https://forge/example-org/app/issues/{issue['number']}",
                               pull_request_url=f"https://forge/example-org/app/pulls/{issue['number']}" if on_pull else "")
                self.comments.append(comment)
                return 201, json.dumps(comment).encode()
            if tail == ["labels"] and method == "POST":
                # Forgejo: an id the repository lacks is passed over, and the answer is 200.
                for label in self.labels + self.org_labels:
                    if label["id"] in data["labels"] and label not in issue["labels"]:
                        issue["labels"].append(label)
                        events.append({"type": "label", "body": "1", "label": {"name": label["name"]}})
                return 200, json.dumps(issue["labels"]).encode()
            if tail == ["labels"] and method == "PUT":
                # Forgejo: the ticket's labels become exactly these (a repository's or the organisation's).
                kept = [label for label in self.labels + self.org_labels if label["id"] in data["labels"]]
                events += [{"type": "label", "body": "", "label": {"name": label["name"]}} for label in issue["labels"] if label not in kept]
                issue["labels"] = kept
                return 200, json.dumps(issue["labels"]).encode()
            if tail[0] == "labels" and method == "DELETE":
                before = len(issue["labels"])
                if tail[1].isdigit():
                    # Forgejo 15: an organisation's label by its number is "label does not exist" for the repository.
                    if any(label["id"] == int(tail[1]) for label in self.org_labels):
                        return 422, json.dumps({"message": "label does not exist"}).encode()
                    gone = [label for label in issue["labels"] if label["id"] == int(tail[1])]
                else:
                    gone = [label for label in issue["labels"] if label["name"].lower() == tail[1].lower()][:1]
                issue["labels"] = [label for label in issue["labels"] if label not in gone]
                events += [{"type": "label", "body": "", "label": {"name": label["name"]}} for label in gone]
                return (204 if len(issue["labels"]) < before else 404), b""
        return 404, b"{}"


class Writes(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = Forge()
        self.fake.now = lambda: self.now
        self.tokens.http = self.fake
        self.writer = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)

    def write(self, action, key=KEY, speaker="engine", **fields):
        return self.writer.write("example", "example-org/app", {"repo": "app", "action": action, "key": key, "as": speaker, **fields}, "tick.yml#4242")

    def labels(self, number=100001):
        return {label["name"] for label in self.fake.issues[number]["labels"]}

    def test_a_comment_once_with_its_key_and_the_text_given_back(self):
        answer, why = self.write("comment", issue=100001, text="Started.")
        self.assertEqual((why, answer["body"], answer["user"]["login"]), ("written", "Started.", "forge-engine"))
        ask = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "Started."}
        self.assertEqual(self.fake.comments[0]["body"], "Started." + forgewrites.mark(forgewrites.bound_key(ask, "tick.yml"), "tick.yml#4242"))
        # The same ask again, from a broker that forgot it (a restart): found, not written twice.
        answer, why = self.write("comment", issue=100001, text="Started.")
        self.assertEqual((why, answer["id"], len(self.fake.comments)), ("there", 500, 1))
        self.assertEqual(self.write("comment", key=OTHER, issue=100001, text="Started.")[1], "written", "another key is another comment")

    def test_a_lost_answer_is_found_on_the_next_ask(self):
        self.fake.lose = {("POST", "issues/100001/comments")}
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "away"))
        self.assertEqual(self.write("comment", issue=100001, text="x")[1], "there")
        self.assertEqual(len(self.fake.comments), 1)

    def test_a_ticket_with_any_number_of_comments_takes_one_more(self):
        """The forge gives all of a ticket's comments whatever page is asked. Asked ten at a time, a ticket with ten had no last page, and every
        comment on it was refused as `too_many` (found 27 December 2026 with 300 tickets on a real Forgejo). Nothing was sent then: the
        look for an earlier try comes before the write."""
        for many in (0, 9, 10, 11, 50, 120):
            self.fake.comments = [{"id": 500 + n, "issue": 100001, "body": f"{n}", "user": {"login": "x"}, "html_url": "c"} for n in range(many)]
            self.fake.calls.clear()
            key = f"{many:064x}"
            self.assertEqual(self.write("comment", key=key, issue=100001, text="One more.")[1], "written", many)
            self.assertEqual(len([c for c in self.fake.calls if c[0] == "GET" and c[1].endswith("issues/100001/comments")]), 1, "asked once")
            self.assertEqual(self.write("comment", key=key, issue=100001, text="One more.")[1], "there", many)
            # Its answer was lost, so nobody knows whether it was written: the next ask finds it behind all the others.
            self.fake.lose = {("POST", "issues/100001/comments")}
            self.assertEqual(self.write("comment", key="f" + key[1:], issue=100001, text="Lost.")[1], "away")
            self.fake.lose = set()
            self.assertEqual(self.write("comment", key="f" + key[1:], issue=100001, text="Lost.")[1], "there", many)
            self.assertEqual(len(self.fake.comments), many + 2)

    def test_a_ticket_longer_than_one_answer_can_still_be_written_on(self):
        """30 days of comments too long to read at once: two days of them are read, so a run's retry still finds its own."""
        self.fake.comments = [{"id": 500 + n, "issue": 100001, "body": "x" * 60000, "user": {"login": "x"}, "html_url": "c", "at": "2025-12-10T00:00:00Z"} for n in range(80)]
        self.assertEqual(self.write("comment", key="a" * 64, issue=100001, text="One more.")[1], "written")
        self.fake.lose = {("POST", "issues/100001/comments")}
        self.assertEqual(self.write("comment", key="b" * 64, issue=100001, text="Lost.")[1], "away")
        self.fake.lose = set()
        self.assertEqual(self.write("comment", key="b" * 64, issue=100001, text="Lost.")[1], "there")
        self.assertEqual(len(self.fake.comments), 82)
        for comment in self.fake.comments:
            comment.pop("at", None)                 # and when two days are as long: refused, nothing sent, and said by its name
        self.assertEqual(self.write("comment", key="c" * 64, issue=100001, text="One more.")[1], "too_long")
        self.assertEqual(len(self.fake.comments), 82)

    def test_a_list_that_ignores_the_page_ends_with_what_it_has(self):
        rows = [{"id": n, "name": f"label-{n}"} for n in range(25)]
        asked = []
        self.writer._get = lambda business, path, absent=False: asked.append(path) or rows
        self.assertEqual((list(self.writer._pages("example", "x/labels", {})), len(asked)), (rows, 2))

    def test_a_ghosts_words_are_its_own_accounts(self):
        answer, _ = self.write("comment", speaker="ghost-builder", issue=100001, text="Handed back.")
        self.assertEqual(answer["user"]["login"], "ghost-builder")
        self.assertEqual(self.fake.calls[-1][2], "ghost-builder")

    def test_a_missing_label_is_made_first_and_checked(self):
        # A label that decides nothing: made in the repository when it lacks one (a deciding one never: test_forge_org_labels).
        answer, _ = self.write("add_labels", issue=100001, labels=["agent-start", "docs"])
        self.assertEqual(self.labels(), {"agent-start", "docs"})
        self.assertIn("docs", {label["name"] for label in self.fake.labels})
        self.assertEqual({label["name"] for label in answer["labels"]}, {"agent-start", "docs"})
        self.assertEqual(self.write("add_labels", key=OTHER, issue=100001, labels=["docs"])[1], "written")
        self.assertEqual(len([c for c in self.fake.calls if c[1].endswith("/labels") and c[0] == "POST" and c[1].startswith("example-org/app/labels")]), 1)

    def test_a_label_the_forge_did_not_add_is_a_failure(self):
        original = self.fake._route

        def drops(method, rest, query, data, speaker):
            if rest == "issues/100001/labels" and method == "POST":
                return 200, json.dumps(self.fake.issues[100001]["labels"]).encode()
            return original(method, rest, query, data, speaker)
        self.fake._route = drops
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "label_not_added"))

    def test_a_label_is_taken_off_never_deleted(self):
        self.write("add_labels", issue=100001, labels=["agent-start"])
        self.assertEqual(self.write("remove_label", key=OTHER, issue=100001, label="agent-start"), ({"removed": True}, "written"))
        self.assertEqual(self.write("remove_label", key="c" * 64, issue=100001, label="agent-start"), ({"removed": False}, "there"))
        self.assertIn("agent-start", {label["name"] for label in self.fake.org_labels})
        self.assertFalse([c for c in self.fake.calls if c[0] == "DELETE" and c[1].startswith("example-org/app/labels")])

    def test_not_planned_goes_on_before_the_close_and_off_after_the_reopen(self):
        answer, _ = self.write("close", issue=100001, reason="not_planned")
        self.assertEqual((answer["state"], answer["state_reason"]), ("closed", "not_planned"))
        order = [(c[0], c[1].split("/", 2)[2]) for c in self.fake.calls if c[0] in ("POST", "PATCH")]
        self.assertLess(order.index(("POST", "issues/100001/labels")), order.index(("PATCH", "issues/100001")))
        answer, _ = self.write("reopen", key=OTHER, issue=100001)
        self.assertEqual((answer["state"], answer["state_reason"], self.labels()), ("open", None, set()))
        answer, _ = self.write("close", key="c" * 64, issue=100001, reason="completed")
        self.assertEqual((answer["state"], answer["state_reason"]), ("closed", "completed"))

    def test_a_ticket_filed_once_with_its_labels_and_milestone(self):
        answer, why = self.write("create", title="Fix the doctor", text="Why.", labels=["agent-start", "doctor"], assignees=[], milestone="Q1")
        self.assertEqual((why, answer["number"], answer["body"], answer["state_reason"]), ("written", 100002, "Why.", None))
        self.assertEqual(self.labels(100002), {"agent-start", "doctor"})
        self.assertEqual(self.fake.issues[100002]["milestone"], {"id": 31, "title": "Q1"})
        self.assertEqual(self.write("create", title="Fix the doctor", text="Why.", labels=["agent-start", "doctor"], assignees=[], milestone="Q1")[1], "there")
        self.assertEqual(len(self.fake.issues), 2)
        # The same key with something else asked is another write: it never finds, or changes, the first.
        self.assertEqual(self.write("create", title="Fix the doctor", text="Why.", labels=["agent-start"], assignees=["ghost-builder"], milestone="")[1],
                         "written")
        self.assertEqual((len(self.fake.issues), self.fake.issues[100002]["assignees"]), (3, []))
        self.assertEqual(self.write("create", key=OTHER, title="t", text="", labels=[], assignees=[], milestone=99), (None, "no_milestone"))

    def test_a_persons_text_and_comments_are_never_replaced(self):
        self.assertEqual(self.write("edit", issue=100001, text="Mine now."), (None, "not_ours"))
        self.fake.comments.append({"id": 77, "issue": 100001, "body": "A person said this.", "user": {"login": "owner-person"}})
        self.assertEqual(self.write("edit_comment", key=OTHER, comment=77, text="x"), (None, "not_ours"))
        answer, _ = self.write("comment", key="c" * 64, issue=100001, text="v1")
        self.assertEqual(self.write("edit_comment", key="d" * 64, comment=answer["id"], text="v2")[0]["body"], "v2")
        self.assertEqual(self.write("edit_comment", key="d" * 64, comment=answer["id"], speaker="ghost-builder", text="v3"), (None, "not_ours"),
                         "a ghost edits only its own, even with a key it saw")
        # The edit kept the line it was written with: the first write, asked again, finds it.
        self.assertEqual(self.write("comment", key="c" * 64, issue=100001, text="v1")[1], "there")
        self.assertEqual(len([c for c in self.fake.comments if c["issue"] == 100001]), 2)
        filed, _ = self.write("create", key="f" * 64, title="t", text="v1", labels=[], assignees=[], milestone="")
        self.assertEqual(self.write("edit", key="1" * 64, issue=filed["number"], text="v2")[0]["body"], "v2")
        self.assertEqual(self.write("create", key="f" * 64, title="t", text="v1", labels=[], assignees=[], milestone="")[1], "there")
        # An engine ticket without the line (filed by hand as the engine, or before this) is not the engine's to rewrite.
        self.fake.issues[100001]["user"] = {"login": "forge-engine"}
        self.assertEqual(self.write("edit", key="2" * 64, issue=100001, text="x"), (None, "not_ours"))

    def test_a_forged_key_never_makes_a_write_look_done(self):
        ask = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "Started."}
        line = forgewrites.mark(forgewrites.bound_key(ask, "tick.yml"), "tick.yml#4242")
        self.fake.comments.append({"id": 88, "issue": 100001, "body": "Looks done." + line, "user": {"login": "owner-person"}})
        self.fake.comments.append({"id": 89, "issue": 100001, "body": "So does this." + line, "user": {"login": "ghost-builder"}})
        self.assertEqual(self.write("comment", issue=100001, text="Started.")[1], "written", "nobody else's line counts")
        self.assertEqual(self.write("comment", issue=100001, text="Started.")[1], "there")
        self.assertEqual([c["id"] for c in self.fake.comments if c["user"]["login"] == "forge-engine"], [502], "written once, as the engine")
        made = {"repo": "app", "action": "create", "key": OTHER, "as": "engine", "title": "Real", "text": "y", "labels": [], "assignees": [], "milestone": ""}
        self.fake.issues[100005] = {"id": 1, "number": 100005, "title": "Forged", "body": "x" + forgewrites.mark(forgewrites.bound_key(made, "tick.yml"), "tick.yml#1"),
                                    "state": "open",
                                    "labels": [], "assignees": [], "user": {"login": "owner-person"}}
        answer, why = self.write("create", key=OTHER, title="Real", text="y", labels=[], assignees=[], milestone="")
        self.assertEqual((why, answer["title"]), ("written", "Real"))

    def test_another_workflow_with_a_seen_key_never_reaches_the_first_write(self):
        answer, _ = self.write("create", title="t", text="b", labels=[], assignees=[], milestone="")
        ask = {"repo": "app", "action": "create", "key": KEY, "as": "engine", "title": "t", "text": "b", "labels": [], "assignees": [], "milestone": ""}
        again, why = self.writer.write("example", "example-org/app", ask, "planner-watch.yml#9")
        self.assertEqual((why, again["number"] != answer["number"]), ("written", True))

    def test_an_assignment_the_forge_ignores_is_not_done(self):
        original = self.fake._route

        def ignores(method, rest, query, data, speaker):
            if method == "PATCH" and data and "assignees" in data:
                data = {k: v for k, v in data.items() if k != "assignees"}
            return original(method, rest, query, data, speaker)
        self.fake._route = ignores
        self.assertEqual(self.write("assign", issue=100001, assignees=["ghost-builder"]), (None, "not_assigned"))

    def test_a_close_whose_answer_and_reread_both_fail_is_not_done(self):
        self.fake.lose = {("PATCH", "issues/100001")}
        original = self.fake._route
        state = {"reads": 0}

        def blind(method, rest, query, data, speaker):
            if method == "GET" and rest == "issues/100001":
                state["reads"] += 1
                if state["reads"] == 2:
                    return 500, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = blind
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "away"))

    def test_a_failed_close_retried_takes_a_reason_left_behind_off(self):
        self.write("close", key=OTHER, issue=100001, reason="not_planned")
        self.write("reopen", key="c" * 64, issue=100001)
        self.fake.issues[100001]["labels"].append(next(l for l in self.fake.org_labels if l["name"] == forgewrites.NOT_PLANNED))
        self.fake.down = {("PATCH", "issues/100001"): 500}
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "forge_500"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("open", set()))

    def test_a_reason_whose_answer_was_lost_comes_off_an_open_ticket(self):
        self.fake.lose = {("POST", "issues/100001/labels")}
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "away"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("open", set()))

    def test_a_reopen_whose_answer_was_lost_still_takes_the_reason_off(self):
        self.write("close", key=OTHER, issue=100001, reason="not_planned")
        self.fake.lose = {("PATCH", "issues/100001")}
        answer, why = self.write("reopen", issue=100001)
        self.assertEqual((why, answer["state"], self.labels()), ("written", "open", set()))

    def test_a_completed_close_is_done_only_with_its_reason(self):
        self.write("close", key=OTHER, issue=100001, reason="not_planned")
        planned = next(l for l in self.fake.org_labels if l["name"] == forgewrites.NOT_PLANNED)
        self.fake.down = {("DELETE", f"issues/100001/labels/{planned['name']}"): 500}     # the organisation's: by its name
        self.assertEqual(self.write("close", issue=100001, reason="completed"), (None, "forge_500"))

    def test_a_replay_never_changes_the_ticket_and_says_one_left_incomplete(self):
        original = self.fake._route
        state = {"fail": True}

        def no_labels(method, rest, query, data, speaker):
            if rest == "issues" and method == "POST":
                data = {**data, "labels": []}
            if rest.startswith("issues/") and rest.endswith("/labels") and method == "POST" and state["fail"]:
                return 500, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = no_labels
        ask = dict(title="t", text="b", labels=["agent-start"], assignees=[], milestone="")
        self.assertEqual(self.write("create", **ask), (None, "incomplete"), "never added after the ticket was made")
        self.assertFalse([c for c in self.fake.calls if c[0] == "POST" and c[1].endswith("/100002/labels")])
        state["fail"] = False
        self.assertEqual(self.write("create", **ask), (None, "incomplete"), "said, not mended")
        self.assertEqual(self.labels(100002), set())
        self.fake._route = original
        # One that took whole, whose start was taken off since: the replay leaves it off and says so.
        done, _ = self.write("create", key=OTHER, **ask)
        self.write("remove_label", key="c" * 64, issue=done["number"], label="agent-start")
        self.assertEqual(self.write("create", key=OTHER, **ask), (None, "incomplete"))
        self.assertEqual(self.labels(done["number"]), set())
        self.assertEqual(len(self.fake.issues), 3)

    def test_a_label_still_on_after_its_removal_is_a_failure(self):
        self.write("add_labels", issue=100001, labels=["agent-start"])
        original = self.fake._route

        def keeps(method, rest, query, data, speaker):
            if method == "DELETE" and rest.startswith("issues/100001/labels/"):
                return 404, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = keeps
        self.assertEqual(self.write("remove_label", key=OTHER, issue=100001, label="agent-start"), (None, "label_not_removed"))

    def test_a_close_or_reopen_the_forge_ignored_is_not_done(self):
        original = self.fake._route

        def ignores(method, rest, query, data, speaker):
            if method == "PATCH" and rest == "issues/100001":
                return 200, json.dumps(self.fake.issues[100001]).encode()
            return original(method, rest, query, data, speaker)
        self.fake._route = ignores
        self.assertEqual(self.write("close", issue=100001, reason="completed"), (None, "not_closed"))
        self.assertEqual(self.write("close", key="c" * 64, issue=100001, reason="not_planned"), (None, "not_closed"))
        self.assertEqual(self.labels(), set(), "an open ticket keeps no reason of ours")
        planned = next(l for l in self.fake.org_labels if l["name"] == forgewrites.NOT_PLANNED)
        self.fake.issues[100001].update(state="closed", labels=[planned])
        self.assertEqual(self.write("reopen", key=OTHER, issue=100001), (None, "not_reopened"))
        self.assertEqual(self.labels(), {forgewrites.NOT_PLANNED}, "a closed ticket keeps the reason it has")

    def test_an_edit_the_forge_ignored_is_not_done(self):
        filed, _ = self.write("create", key="f" * 64, title="t", text="v1", labels=[], assignees=[], milestone="")
        said, _ = self.write("comment", key="e" * 64, issue=filed["number"], text="v1")
        original = self.fake._route

        def ignores(method, rest, query, data, speaker):
            if method == "PATCH":
                return 200, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = ignores
        self.assertEqual(self.write("edit", issue=filed["number"], text="v2"), (None, "not_edited"))
        self.assertEqual(self.write("edit_comment", key=OTHER, comment=said["id"], text="v2"), (None, "not_edited"))

    def test_a_ticket_the_forge_made_without_its_mark_or_milestone_is_said(self):
        original = self.fake._route

        def strips(method, rest, query, data, speaker):
            if rest == "issues" and method == "POST":
                data = {**data, "body": forgewrites.strip(data["body"])}
            return original(method, rest, query, data, speaker)
        self.fake._route = strips
        self.assertEqual(self.write("create", title="t", text="b", labels=[], assignees=[], milestone=""), (None, "not_marked"))
        self.fake._route = original

        def drops(method, rest, query, data, speaker):
            if rest == "issues" and method == "POST":
                data = {k: v for k, v in data.items() if k != "milestone"}
            return original(method, rest, query, data, speaker)
        self.fake._route = drops
        self.assertEqual(self.write("create", key=OTHER, title="t", text="b", labels=[], assignees=[], milestone="Q1"), (None, "incomplete"))
        self.fake._route = original
        self.assertEqual(self.write("create", key=OTHER, title="t", text="b", labels=[], assignees=[], milestone="Q1"), (None, "incomplete"),
                         "a retry finds it without its milestone and says so")
        self.fake._route = strips
        self.assertEqual(self.write("comment", key="c" * 64, issue=100001, text="x")[1], "written", "a comment's mark is kept here")

        def strips_comment(method, rest, query, data, speaker):
            if rest == "issues/100001/comments" and method == "POST":
                data = {**data, "body": forgewrites.strip(data["body"])}
            return original(method, rest, query, data, speaker)
        self.fake._route = strips_comment
        self.assertEqual(self.write("comment", key="d" * 64, issue=100001, text="y"), (None, "not_marked"))

    def test_a_ticket_closed_meanwhile_keeps_its_reason(self):
        planned_close = self.write("close", key=OTHER, issue=100001, reason="not_planned")[0]
        self.assertEqual(planned_close["state_reason"], "not_planned")
        original = self.fake._route
        state = {"reads": 0}

        def closes_meanwhile(method, rest, query, data, speaker):
            if method == "DELETE" and rest.startswith("issues/100001/labels/"):
                self.fake.issues[100001]["state"] = "closed"     # a person closes it between the read and the removal
            return original(method, rest, query, data, speaker)
        self.fake._route = closes_meanwhile
        self.assertEqual(self.write("reopen", issue=100001), (None, "changed_meanwhile"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("closed", {forgewrites.NOT_PLANNED}))

    def test_a_lost_removal_answer_on_a_ticket_closed_meanwhile_puts_the_reason_back(self):
        self.write("close", key=OTHER, issue=100001, reason="not_planned")
        self.write("reopen", key="c" * 64, issue=100001)
        planned = next(l for l in self.fake.org_labels if l["name"] == forgewrites.NOT_PLANNED)
        self.fake.issues[100001]["labels"].append(planned)
        original = self.fake._route

        def closes_and_loses(method, rest, query, data, speaker):
            if method == "DELETE" and rest.startswith("issues/100001/labels/"):
                self.fake.issues[100001]["state"] = "closed"
                original(method, rest, query, data, speaker)
                raise OSError("the answer was lost")
            return original(method, rest, query, data, speaker)
        self.fake._route = closes_and_loses
        self.assertEqual(self.write("reopen", key="d" * 64, issue=100001), (None, "changed_meanwhile"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("closed", {forgewrites.NOT_PLANNED}))

    def test_a_failed_close_whose_ticket_a_person_closed_meanwhile_says_so(self):
        original = self.fake._route

        def person_closes(method, rest, query, data, speaker):
            if method == "PATCH" and rest == "issues/100001":
                return 500, b"{}"
            if method == "DELETE" and rest.startswith("issues/100001/labels/"):
                self.fake.issues[100001]["state"] = "closed"
            return original(method, rest, query, data, speaker)
        self.fake._route = person_closes
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "changed_meanwhile"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("closed", {forgewrites.NOT_PLANNED}))

    def test_a_close_that_fails_takes_its_reason_off_again(self):
        self.fake.down = {("PATCH", "issues/100001"): 500}
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "forge_500"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("open", set()))

    def test_a_close_whose_answer_was_lost_keeps_its_reason(self):
        self.fake.lose = {("PATCH", "issues/100001")}
        answer, why = self.write("close", issue=100001, reason="not_planned")
        self.assertEqual((why, answer["state"], answer["state_reason"]), ("written", "closed", "not_planned"))

    def test_a_ticket_whose_assignees_did_not_take_is_not_done(self):
        original = self.fake._route

        def no_assignees(method, rest, query, data, speaker):
            if method in ("POST", "PATCH") and data and "assignees" in data:
                data = {**data, "assignees": []}
            return original(method, rest, query, data, speaker)
        self.fake._route = no_assignees
        self.assertEqual(self.write("create", title="t", text="b", labels=[], assignees=["ghost-builder"], milestone=""), (None, "incomplete"))

    def test_a_repository_the_forge_work_list_leaves_out_is_off(self):
        self.tokens.repos = {"example": frozenset({"example-org/other"})}
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "off"))
        self.assertEqual(self.fake.calls, [])

    def test_a_set_to_value_write_is_done_once_per_key_even_across_a_restart(self):
        self.write("add_labels", issue=100001, labels=["agent-start"])
        self.write("remove_label", key=OTHER, issue=100001, label="agent-start")      # a start took it
        # The first ask again (its answer was lost): never put back.
        restarted = forgewrites.DoneKeys(lambda: self.now)
        restarted.restore(self.writer.done.snapshot(self.now), self.now)
        self.writer.done = restarted
        answer, why = self.write("add_labels", issue=100001, labels=["agent-start"])
        self.assertEqual((why, answer["done"], answer["labels"]), ("there", True, []), "the ticket as it is now")
        self.assertEqual(self.labels(), set())
        # A removal's replay keeps what the first try said.
        self.assertEqual(self.write("remove_label", key=OTHER, issue=100001, label="agent-start")[0]["removed"], True)
        # Close, reopen and close again in one run are three asks, three keys: it ends closed.
        for key, action, fields in (("1" * 64, "close", {"reason": "completed"}), ("2" * 64, "reopen", {}), ("3" * 64, "close", {"reason": "completed"})):
            self.write(action, key=key, issue=100001, **fields)
        self.assertEqual(self.fake.issues[100001]["state"], "closed")

    def test_a_comment_whose_post_landed_late_is_never_written_twice(self):
        original = self.fake._route
        late = []

        def lands_late(method, rest, query, data, speaker):
            if method == "POST" and rest == "issues/100001/comments" and not late:
                late.append((method, rest, query, data, speaker))
                raise OSError("timed out")       # the forge took it, and writes it a moment later
            return original(method, rest, query, data, speaker)
        self.fake._route = lands_late
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "away"))
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "pending"), "not yet there: not written")
        original(*late[0])                                                     # it lands
        self.assertEqual(self.write("comment", issue=100001, text="x")[1], "there")
        self.assertEqual(len(self.fake.comments), 1)

    def test_on_disk_before_the_forge_is_asked_and_never_without_it(self):
        state = statefile.StateFile(os.path.join(self.dir.name, "state"), {"forge_writes": self.writer.done}, clock=lambda: self.now)
        self.assertTrue(state.acquire())
        self.writer.persist = state.durable
        self.fake.lose = {("POST", "issues/100001/labels")}
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "away"))
        # The broker dies here. A new one reads the file: the key is there, and the retry is not done.
        restarted = forgewrites.DoneKeys(lambda: self.now)
        statefile.StateFile(os.path.join(self.dir.name, "state"), {"forge_writes": restarted}, clock=lambda: self.now).load()
        self.writer.done = restarted
        self.write("remove_label", key=OTHER, issue=100001, label="agent-start")
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "uncertain"))
        self.assertEqual(self.labels(), set())
        # No state file, or one that cannot be written: nothing is sent.
        sent = len(self.fake.calls)
        for persist in (lambda: False, None):
            self.writer.persist = persist if persist else (lambda: (_ for _ in ()).throw(OSError("disk")))
            self.assertEqual(self.write("add_labels", key="c" * 64, issue=100001, labels=["agent-start"]), (None, "no_state"))
            self.assertEqual(self.write("comment", key="d" * 64, issue=100001, text="x"), (None, "no_state"))
        self.assertFalse([c for c in self.fake.calls[sent:] if c[0] != "GET"], "only reads, nothing written")

    def test_a_history_that_could_not_be_read_back_writes_nothing_for_a_day(self):
        folder = os.path.join(self.dir.name, "state2")
        os.makedirs(folder)
        with open(os.path.join(folder, statefile.STATE_NAME), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        restarted = forgewrites.DoneKeys(lambda: self.now)
        statefile.StateFile(folder, {"forge_writes": restarted}, clock=lambda: self.now).load()
        self.writer.done = restarted
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "no_state"))
        self.assertTrue([n for n in os.listdir(folder) if n.startswith(statefile.STATE_NAME + ".unreadable-")], "set aside for a person, never written over")
        # Said at once on /healthz (the shift doctor's `forge_writes`).
        self.broker.forge_done = restarted
        status, health = self.broker.handle("GET", "/healthz", {}, "127.0.0.1", b"")
        self.assertEqual((status, health["forge_writes"]["off"]), (200, True))
        # A restart that reads a readable file ends it.
        again = forgewrites.DoneKeys(lambda: self.now)
        statefile.StateFile(folder, {"forge_writes": restarted}, clock=lambda: self.now).write_once()
        statefile.StateFile(folder, {"forge_writes": again}, clock=lambda: self.now).load()
        self.assertFalse(again.blind())
        # Or a day, when every key it could have held has expired.
        self.now += forgewrites.DONE_FOR.total_seconds() + 1
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"])[1], "written")

    def test_a_start_with_only_a_set_aside_file_is_a_lost_history(self):
        folder = os.path.join(self.dir.name, "state4")
        os.makedirs(folder)
        with open(os.path.join(folder, statefile.STATE_NAME + ".unreadable-1"), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        restarted = forgewrites.DoneKeys(lambda: self.now)
        statefile.StateFile(folder, {"forge_writes": restarted}, clock=lambda: self.now).load()
        self.assertTrue(restarted.blind())

    def test_a_label_made_for_a_ghost_is_made_as_it(self):
        self.write("ensure_label", speaker="ghost-builder", name="made-here", color="ededed", description="")
        made = [c for c in self.fake.calls if c[0] == "POST" and c[1] == "example-org/app/labels"]
        self.assertEqual([c[2] for c in made], ["ghost-builder"])
        self.write("add_labels", key=OTHER, speaker="ghost-builder", issue=100001, labels=["brand-new"])
        made = [c for c in self.fake.calls if c[0] == "POST" and c[1] == "example-org/app/labels"]
        self.assertEqual([c[2] for c in made], ["ghost-builder", "ghost-builder"])

    def test_a_store_entry_of_the_wrong_shape_is_a_lost_history(self):
        folder = os.path.join(self.dir.name, "state3")
        os.makedirs(folder)
        with open(os.path.join(folder, statefile.STATE_NAME), "w", encoding="utf-8") as handle:
            json.dump({"version": statefile.VERSION, "stores": {"forge_writes": None}}, handle)
        restarted = forgewrites.DoneKeys(lambda: self.now)
        statefile.StateFile(folder, {"forge_writes": restarted}, clock=lambda: self.now).load()
        self.assertTrue(restarted.blind())

    def test_a_ticket_the_forge_made_is_never_made_again_whatever_the_checks_after(self):
        original = self.fake._route
        state = {"fail": True}

        def blind_after(method, rest, query, data, speaker):
            if method == "POST" and rest == "issues":
                data = {**data, "body": forgewrites.strip(data["body"])}
            if method == "GET" and rest == "issues/100002" and state["fail"]:
                return 500, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = blind_after
        ask = dict(title="t", text="b", labels=[], assignees=[], milestone="")
        self.assertEqual(self.write("create", **ask), (None, "forge_500"))
        state["fail"] = False
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.write("create", **ask), ({"done": True}, "there"))
        self.assertEqual(len(self.fake.issues), 2)

    def test_a_made_ticket_whose_answer_is_cut_short_is_never_made_again(self):
        original = self.fake._route

        def cut(method, rest, query, data, speaker):
            status, raw = original(method, rest, query, data, speaker)
            if method == "POST" and rest in ("issues", "issues/100001/comments"):
                return status, raw[:20]
            return status, raw
        self.fake._route = cut
        ask = dict(title="t", text="b", labels=[], assignees=[], milestone="")
        self.assertEqual(self.write("create", **ask), (None, "forge_answer"))
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "forge_answer"))
        self.fake._route = original
        self.fake.issues.pop(100002)
        self.fake.comments.clear()
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.write("create", **ask), ({"done": True}, "there"))
        self.assertEqual(self.write("comment", issue=100001, text="x"), ({"done": True}, "there"))
        self.assertEqual((len(self.fake.issues), self.fake.comments), (1, []))

    def test_an_uncertain_close_still_takes_its_reason_off_an_open_ticket(self):
        original = self.fake._route
        state = {"down": True}

        def blind(method, rest, query, data, speaker):
            if state["down"] and method == "PATCH" and rest == "issues/100001":
                return 500, b"{}"
            if state["down"] and method == "GET" and rest == "issues/100001" and any(c[0] == "PATCH" for c in self.fake.calls):
                return 500, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = blind
        self.assertEqual(self.write("close", issue=100001, reason="not_planned")[0], None)
        state["down"] = False
        self.assertEqual(self.write("close", issue=100001, reason="not_planned"), (None, "uncertain"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("open", set()))

    def test_an_uncertain_reopen_still_takes_the_reason_off_an_open_ticket(self):
        self.write("close", key=OTHER, issue=100001, reason="not_planned")
        original = self.fake._route
        state = {"down": True}

        def blind(method, rest, query, data, speaker):
            if state["down"] and method == "GET" and rest == "issues/100001" and any(c[0] == "PATCH" and c[3] == {"state": "open"} for c in self.fake.calls):
                return 500, b"{}"
            return original(method, rest, query, data, speaker)
        self.fake._route = blind
        self.assertIsNone(self.write("reopen", issue=100001)[0])
        state["down"] = False
        self.assertEqual(self.write("reopen", issue=100001), (None, "uncertain"))
        self.assertEqual((self.fake.issues[100001]["state"], self.labels()), ("open", set()))

    def test_a_create_that_cannot_be_kept_on_disk_changes_nothing(self):
        self.writer.persist = lambda: False
        self.assertEqual(self.write("create", title="t", text="b", labels=["brand-new"], assignees=[], milestone=""), (None, "no_state"))
        self.assertNotIn("brand-new", {l["name"] for l in self.fake.labels})

    def test_a_ticket_made_not_as_asked_is_never_made_again(self):
        original = self.fake._route

        def strips(method, rest, query, data, speaker):
            if rest == "issues" and method == "POST":
                data = {**data, "body": forgewrites.strip(data["body"])}
            return original(method, rest, query, data, speaker)
        self.fake._route = strips
        ask = dict(title="t", text="b", labels=[], assignees=[], milestone="")
        self.assertEqual(self.write("create", **ask), (None, "not_marked"))
        self.fake._route = original
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.write("create", **ask), ({"done": True}, "there"))
        self.assertEqual(len(self.fake.issues), 2)

    def test_a_clock_set_back_keeps_every_key(self):
        self.write("add_labels", issue=100001, labels=["agent-start"])
        kept = self.writer.done.snapshot(self.now)
        restarted = forgewrites.DoneKeys(lambda: self.now - 3600)
        self.assertEqual(restarted.restore(kept, self.now - 3600), 1)

    def test_full_is_refused_never_forgotten(self):
        self.writer.done = forgewrites.DoneKeys(lambda: self.now)
        for n in range(forgewrites.MAX_DONE):
            self.writer.done.put("%064x" % n, "done")
        self.assertEqual(self.write("add_labels", key=OTHER, issue=100001, labels=["agent-start"]), (None, "busy"))

    def test_a_done_comment_or_ticket_is_never_written_again_even_if_it_is_gone(self):
        said, _ = self.write("comment", issue=100001, text="x")
        self.fake.comments.clear()                                       # someone deleted it
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.write("comment", issue=100001, text="x"), ({"done": True}, "there"))
        self.assertEqual(self.fake.comments, [])
        filed, _ = self.write("create", title="t", text="b", labels=[], assignees=[], milestone="")
        del self.fake.issues[filed["number"]]
        self.assertEqual(self.write("create", title="t", text="b", labels=[], assignees=[], milestone=""), ({"done": True}, "there"))

    def test_one_businesss_keys_never_meet_anothers(self):
        self.write("add_labels", issue=100001, labels=["agent-start"])
        self.write("remove_label", key=OTHER, issue=100001, label="agent-start")
        ask = {"repo": "app", "action": "add_labels", "key": KEY, "as": "engine", "issue": 100001, "labels": ["agent-start"]}
        self.assertEqual(self.writer.write("example", "example-org/APP2", ask, "tick.yml#4242")[1], "no_issue",
                         "the same key on another repository is its own write")

    def test_a_write_that_may_have_taken_is_never_done_again_under_its_key(self):
        self.fake.lose = {("POST", "issues/100001/labels")}
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "away"))
        self.write("remove_label", key=OTHER, issue=100001, label="agent-start")      # it had taken, and a start took it
        self.assertEqual(self.write("add_labels", issue=100001, labels=["agent-start"]), (None, "uncertain"))
        self.assertEqual(self.labels(), set())

    def test_a_name_like_a_ghosts_is_not_a_ghost(self):
        self.assertIsNone(forgewrites.read_issue(json.dumps({"repo": "app", "action": "comment", "key": KEY, "as": "ghost-impostor",
                                                             "issue": 1, "text": "x"}).encode()))
        self.assertFalse(forgewrites.allowed("tick.yml", "comment", "ghost-impostor"))

    def test_assignees_are_added_as_on_github(self):
        self.write("assign", issue=100001, assignees=["ghost-builder"])
        answer, why = self.write("assign", key=OTHER, issue=100001, assignees=["ghost-builder", "ghost-reviewer"])
        self.assertEqual([a["login"] for a in answer["assignees"]], ["ghost-builder", "ghost-reviewer"])
        self.assertEqual(self.write("assign", key="c" * 64, issue=100001, assignees=["ghost-builder"])[1], "there")

    def test_a_pull_request_takes_comments_and_labels_but_no_ticket_change(self):
        self.fake.issues[100001]["pull_request"] = {"merged": False}
        self.assertEqual(self.write("comment", issue=100001, text="x")[1], "written", "a comment on a pull request, as on GitHub")
        self.assertEqual(self.write("close", key=OTHER, issue=100001), (None, "no_issue"), "closing one is not a ticket's change")
        self.assertEqual(self.write("comment", key="e" * 64, issue=5, text="x"), (None, "no_issue"))

    def test_a_forge_that_fails_is_unavailable_and_nothing_half_done_is_remembered(self):
        self.fake.down = {("POST", "issues/100001/comments"): 500}
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "forge_500"))
        self.fake.down = {}
        self.assertEqual(self.write("comment", issue=100001, text="x"), (None, "pending"), "it may still land: not written again yet")
        self.now += forgewrites.SETTLE.total_seconds()
        self.assertEqual(self.write("comment", issue=100001, text="x")[1], "written", "settled with no sign of it: written")
        self.assertEqual(len(self.fake.comments), 1)


class Shape(unittest.TestCase):
    def ask(self, **changes):
        data = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 7, "text": "hi", **changes}
        return forgewrites.read_issue(json.dumps({k: v for k, v in data.items() if v is not ...}).encode())

    def test_each_action_held_to_its_fields(self):
        self.assertIsNotNone(self.ask())
        for bad in ({"repo": "o/app"}, {"repo": "app.git"}, {"key": "A" * 64}, {"key": "a" * 63}, {"as": "owner-person"}, {"as": "ghost-"},
                    {"issue": 0}, {"issue": True}, {"text": " "}, {"text": "x" * (forgewrites.MAX_TEXT + 1)}, {"extra": 1}, {"text": ...},
                    {"action": "merge"}, {"action": "delete_label"}, {"action": ["comment"]}, {"action": {"a": 1}}):
            self.assertIsNone(self.ask(**bad), bad)
        close = {"action": "close", "issue": 7, "text": ..., "reason": "not_planned"}
        self.assertIsNotNone(self.ask(**close))
        self.assertIsNone(self.ask(**{**close, "reason": "duplicate"}))
        label = {"action": "add_labels", "issue": 7, "text": ..., "labels": ["a b"]}
        self.assertIsNotNone(self.ask(**label))
        for bad in ([], ["a", "a"], [" a"], ["x" * 51], [forgewrites.NOT_PLANNED], [["a"]], [{"a": 1}], [1]):
            self.assertIsNone(self.ask(**{**label, "labels": bad}), bad)
        self.assertIsNone(self.ask(action="remove_label", issue=7, text=..., label=forgewrites.NOT_PLANNED), "only close and reopen move it")

    def test_who_may_take_which_action(self):
        self.assertTrue(forgewrites.allowed("tick.yml", "create", "ghost-vector"))
        self.assertTrue(forgewrites.allowed("review.yml", "comment", "ghost-reviewer"))
        self.assertFalse(forgewrites.allowed("review.yml", "close", "engine"))
        self.assertFalse(forgewrites.allowed("planner-watch.yml", "comment", "ghost-vector"))
        self.assertFalse(forgewrites.allowed("ci.yml", "comment", "engine"))
        self.assertFalse(forgewrites.allowed("tick.yml", "comment", "owner-person"))

    def test_the_mark_is_stripped_exactly(self):
        text = "Hello\n" + forgewrites.mark(KEY, "work.yml#12")
        self.assertEqual(forgewrites.strip(text), "Hello\n")
        self.assertEqual(forgewrites.key_of(text), KEY)
        self.assertEqual(forgewrites.strip("a <!-- agent-write key=" + KEY + " by=x#1 --> b"), "a <!-- agent-write key=" + KEY + " by=x#1 --> b")


class Route(test_forge_tokens.ForgeCase):
    """The route: proven run, allowed action, moved repository, token once."""

    def setUp(self):
        super().setUp()
        self.fake = Forge()
        self.tokens.http = self.fake
        self.broker.forge_issues = forgewrites.TicketWriter(self.tokens, self.forge_dir, clock=lambda: self.now, persist=lambda: True)
        self.homes = {"example-org/app": "forge", "example-org/web": "github"}
        self.broker.homes = types.SimpleNamespace(home_of=lambda business, repository, now: self.homes.get(repository.lower()))
        self.proven = {"workflow": "tick.yml", "refuse": None, "spend": 0}
        self.broker.prove_writer = self.prove

    def prove(self, token, route, now):
        self.assertEqual(route, "forge_issue")
        if self.proven["refuse"] == "unavailable":
            raise broker_mod.Unavailable()
        if self.proven["refuse"]:
            raise broker_mod.Refused(self.proven["refuse"], {})
        self.proven["spend"] += 1
        return types.SimpleNamespace(business=self.broker.settings.businesses[0], place="github", repository="example-org/agents", workflow=self.proven["workflow"],
                                     run_id="4242", run_attempt="1", claims={"exp": now + 300, "jti": token}, **({"scope": self.proven["scope"], "spend": None} if "scope" in self.proven else {"spend": f"jti-{token}"}))

    def ask(self, token="a.b.c", **changes):
        data = {"repo": "app", "action": "comment", "key": KEY, "as": "engine", "issue": 100001, "text": "hi", **changes}
        return self.broker.handle("POST", forgewrites.ISSUE_ROUTE, {"authorization": f"Bearer {token}"}, "192.0.2.61", json.dumps(data).encode())

    def test_written_and_answered_in_githubs_shape(self):
        status, answer = self.ask()
        self.assertEqual((status, answer["result"], answer["answer"]["body"]), (200, "written", "hi"))
        self.assertTrue(self.fake.comments[0]["body"].endswith(" by=tick.yml#4242 -->"))
        self.assertEqual(self.ask()[0], 403, "a token is spent once")
        self.assertEqual(self.ask(token="d.e.f")[1]["result"], "there", "a new token, the same ask: not written twice")
        self.assertEqual(len(self.fake.comments), 1)

    def test_a_pass_learns_nothing_of_a_repository_it_does_not_name(self):
        """Moved, on GitHub or not there at all: one answer, before anything is looked up."""
        self.proven.update(workflow="work.yml", scope=runpass.Scope(("app",), issue=7))
        self.assertEqual({self.ask(repo=name)[1]["error"] for name in ("web", "not-there", "other")}, {"out_of_scope"})
        self.assertEqual(self.fake.calls, [])

    def test_a_reviews_report_writes_on_its_pull_request_and_never_on_its_ticket(self):
        """A chain's pass names both; the comment goes on the pull request alone."""
        self.fake.issues[100003] = {**self.fake.issues[100001], "id": 3, "number": 100003, "pull_request": {"merged": False}}
        for subject in (None, "APP-12"):
            self.proven.update(workflow="review-report.yml", scope=runpass.Scope(("app",), issue=None if subject else 100001, pull=100003, subject=subject))
            self.assertEqual(self.ask(issue=100001, key="b" * 64), (409, {"error": "out_of_scope"}))
            self.assertEqual(self.ask(repo="web", issue=100003), (409, {"error": "out_of_scope"}))
        self.assertEqual(self.fake.comments, [])
        self.assertEqual(self.ask(issue=100003)[0], 200)
        self.assertEqual(len(self.fake.comments), 1)
        self.proven["scope"] = runpass.Scope(("app",), issue=100001)
        self.assertEqual(self.ask(issue=100001, key="c" * 64)[0], 403, "a review of no pull request writes nothing")
        self.assertEqual(len(self.fake.comments), 1)

    def test_only_a_moved_repository(self):
        self.assertEqual(self.ask(repo="web"), (409, {"error": "not_moved"}))
        self.assertEqual(self.ask(token="g.h.i", repo="other"), (409, {"error": "home_unknown"}))
        self.assertEqual(self.fake.calls, [])

    def test_a_run_that_does_not_prove_itself_or_may_not(self):
        for refuse, status in (("wrong_workflow", 403), ("unavailable", 503)):
            self.proven["refuse"] = refuse
            self.assertEqual(self.ask()[0], status, refuse)
        self.proven["refuse"] = None
        self.proven["workflow"] = "review.yml"
        self.assertEqual(self.ask(action="close", text=None, reason="completed")[0], 400, "held to its shape first")
        data = {"repo": "app", "action": "close", "key": KEY, "as": "engine", "issue": 100001, "reason": "completed"}
        status = self.broker.handle("POST", forgewrites.ISSUE_ROUTE, {"authorization": "Bearer x.y.z"}, "192.0.2.61", json.dumps(data).encode())[0]
        self.assertEqual(status, 403, "review.yml may not close a ticket")
        self.assertEqual(self.ask(token="m.n.o", **{"as": "owner-person"})[0], 400)
        self.assertEqual(self.broker.handle("POST", forgewrites.ISSUE_ROUTE, {}, "192.0.2.61", b"{}")[0], 403)
        self.assertEqual(self.fake.calls, [])

    def test_a_lost_history_gets_out_without_the_forge(self):
        """The shift doctor's ticket about it would be a forge write, refused meanwhile: the broker's
        own Connections list carries it to the store, which makes it the company's must-see alert."""
        import importlib.util
        import connections
        spec = importlib.util.spec_from_file_location("outbound", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                                                               "sessions", "outbound.py"))
        outbound = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(outbound)
        self.assertFalse([r for r in connections.catalogue(self.broker, "example") if r["id"] == "forge.tickets"], "nothing while writes are on")
        self.broker.forge_done.lost(self.now)
        rows = [r for r in connections.catalogue(self.broker, "example") if r["id"] == "forge.tickets"]
        self.assertEqual([(r["group"], r["state"]) for r in rows], [("code", "refused")])
        self.assertIn("restart the broker", rows[0]["detail"])
        self.assertEqual(outbound.credential_alert(rows[0]), "The forge.tickets connection was refused by its service. The lab cannot fix this itself.")
        self.broker.forge_issues.done = self.broker.forge_done
        self.assertEqual(self.ask(token="q.r.s"), (503, {"error": "unavailable"}), "and the write itself is refused (no_state, in the log)")

    def test_off_without_its_parts(self):
        for part in ("homes", "forge_issues"):
            with self.subTest(part=part):
                kept = getattr(self.broker, part)
                setattr(self.broker, part, None)
                self.assertEqual(self.ask()[0], 404)
                setattr(self.broker, part, kept)
        self.assertEqual(self.broker.handle("GET", forgewrites.ISSUE_ROUTE, {}, "192.0.2.61", b"")[0], 405)
        self.assertEqual(self.broker.body_limit("POST", forgewrites.ISSUE_ROUTE), forgewrites.MAX_ISSUE_BODY)


if __name__ == "__main__":
    unittest.main()
