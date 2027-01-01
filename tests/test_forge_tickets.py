"""The tickets of a repository on the lab forge (agentlib/forgetickets.py):
the same meaning as GitHub's, on what a real Forgejo answered
(tests/forge_tickets_proof.py keeps it), and never a guess."""
import json
import os
import re
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import forgetickets, moved  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.forgetickets import ForgeTickets, digest  # noqa: E402
from test_forge_read import Asked, Recorded, asked  # noqa: E402,F401

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "forge-tickets-15.0.13.json")
PEOPLE = {2: "nick", 3: "carol[bot]"}         # the proof's `owner` and `author`; its `writer` is nobody the business knows
KEY = f"\n<!-- agent-write key={'a' * 64} by=tick.yml#123 -->"
READY, LONG_AGO = "agent-ready", "2020-01-01T00:00:00Z"


def client(ask, edits=None, **more):
    return ForgeTickets(ask, "acme", people=PEOPLE, edits=edits, first=1, **more)


def meaning(t: unittest.TestCase, forge, n: dict) -> None:
    """What each read says of the story the proof tells the forge."""
    story, dropped, done, long, pull = n["story"], n["dropped"], n["done"], n["long"], n["pull"]
    one = forge.issue("acme", "app", story)
    t.assertEqual((one["number"], one["title"], one["body"], one["state"], one["state_reason"], one["user"]["login"], one["comments"]),
                  (story, "One, renamed", "second\r\n  \ttab \u00e9", "open", None, "carol[bot]", 2))
    t.assertEqual([label["name"] for label in one["labels"]], [READY])
    t.assertNotIn("pull_request", one)
    t.assertEqual(one["assignees"], [])
    t.assertRegex(one["created_at"], r"\A20[0-9-]{8}T[0-9:]{8}Z\Z")
    # Who labelled it, when, and who renamed it: oldest first.
    events = forge.issue_events("acme", "app", story)
    t.assertEqual([(e["event"], e["actor"]["login"], (e.get("label") or {}).get("name")) for e in events],
                  [("labeled", "nick", READY), ("unlabeled", "writer@forge", READY), ("labeled", "nick", READY), ("renamed", "writer@forge", None)])
    t.assertEqual(events[-1]["rename"], {"from": "One", "to": "One, renamed"})
    t.assertEqual(sorted(e["created_at"] for e in events), [e["created_at"] for e in events])
    # Its comments, without the broker's own last line; who wrote one stays who opened it, whoever changed it since.
    said = forge.comments("acme", "app", story)
    t.assertEqual([(c["user"]["login"], c["body"]) for c in said], [("carol[bot]", "changed by another"), ("nick", "from the broker")])
    t.assertTrue(all(c["issue_url"].endswith(f"/issues/{story}") for c in said))
    t.assertEqual(forge.comments("acme", "app", story, since="2040-01-01T00:00:00Z"), [])
    t.assertEqual(len(forge.comments("acme", "app", long)), 60)
    # A label that decides something is the organisation's or none: `hold` is one of the repository's own here. Past a page of the timeline too.
    for number in (long, n["open pull"]):
        found = forge.issue("acme", "app", number)
        t.assertEqual(({label["name"] for label in found["labels"]}, found["labels_by_jobs"]), ({"nice", READY}, [{"label": "hold", "did": "lookalike"}]))
        t.assertEqual({(e["event"], e["actor"]["login"], e["label"]["name"]) for e in forge.issue_events("acme", "app", number) if "label" in e}, {("labeled", "nick", "nice"), ("labeled", "nick", READY)})
    t.assertEqual({label["name"] for label in forge.pull("acme", "app", n["open pull"])["labels"]}, {"nice", READY})
    t.assertEqual([{label["name"] for label in p["labels"]} for p in forge.open_pulls("acme", "app")], [{"nice", READY}])
    t.assertEqual(set(forge.comments_many("acme", [("app", story), ("app", long), ("app", 9999)])), {("app", story), ("app", long)})
    every = forge.repo_comments("acme", "app", LONG_AGO)
    t.assertEqual(len(every), 63 + 45)           # the pull requests' too, as on GitHub
    t.assertEqual([c["updated_at"] for c in every], sorted(c["updated_at"] for c in every))
    # Closed: as not needed, as done, by whom.
    t.assertEqual([(i["state"], i["state_reason"], i["closed_by"]["login"]) for i in (forge.issue("acme", "app", k) for k in (dropped, done))],
                  [("closed", "not_planned", "nick"), ("closed", "completed", "nick")])         # the merge closed it, as on GitHub
    t.assertEqual([e["event"] for e in forge.issue_history("acme", "app", done)], ["closed", "reopened", "closed"])
    # A pull request is an item too, and says so.
    item = forge.issue("acme", "app", pull)
    t.assertTrue(item["pull_request"]["merged_at"])
    # Its number of comments counts the two reviews there were when its one comment came. They are not listed with it.
    t.assertEqual((item["comments"], [c["body"] for c in forge.comments("acme", "app", pull)]), (3, ["on a pull request"]))
    # Lists: whole over pages, open ones with the pull requests, tickets alone, by label.
    openly = forge.open_items("acme", "app")
    t.assertEqual(len(openly), n["open"])
    t.assertEqual({i["number"] for i in openly if "pull_request" in i}, {n["open pull"]})
    t.assertEqual([i["number"] for i in openly], sorted((i["number"] for i in openly), reverse=True))
    t.assertEqual({i["number"] for i in forge.issues("acme", "app", labels=READY)}, {story, long})
    t.assertEqual({i["number"] for i in forge.issues("acme", "app", labels=READY, state="all")}, {story, long})
    t.assertEqual(forge.issues("acme", "app", labels="hold"), [])
    t.assertEqual([i["number"] for i in forge.issues("acme", "app", labels="nice")], [long])
    t.assertEqual(forge.issues("acme", "app", labels="no-such-label"), [])
    t.assertEqual(forge.issues("acme", "app", labels=f"{READY},no-such-label"), [])
    t.assertEqual({i["number"] for i in forge.issues("acme", "app", state="closed")}, {dropped, done})
    t.assertEqual({i["number"] for i in forge.closed_items("acme", "app", LONG_AGO)}, {dropped, done, pull})
    t.assertEqual(len(forge.items_since("acme", "app", LONG_AGO)), n["open"] + 3)
    t.assertEqual(forge.items_since("acme", "app", "2040-01-01T00:00:00Z"), [])
    t.assertEqual([number for number, _, _ in forge.labelled_issue_numbers_graphql("acme", "app", READY)], [long, story])
    t.assertEqual({label["name"] for label in forge.repo_labels("acme", "app")}, {"hold", "nice"})
    t.assertEqual([m["title"] for m in forge.open_milestones("acme", "app")], ["Soon"])
    # What closes a ticket.
    t.assertEqual([(p["number"], p["state"], p["head"], p["repo"]) for p in forge.closing_pulls("acme", "app", done)], [(pull, "merged", "agent/issue-3", "acme/app")])
    t.assertEqual(forge.closing_pulls("acme", "app", story), [])
    closed = {c["number"]: (c["reason"], c["by"], (c["closer"] or {}).get("number")) for c in forge.closed_issues("acme", "app", LONG_AGO)}
    t.assertEqual(closed, {dropped: ("not_planned", "nick", None), done: ("completed", "nick", pull)})
    read = forge.issue_reads("acme", "app", [story, 9999], ["agent/issue-3"])
    t.assertEqual((list(read["events"]), len(read["events"][story]), [p["number"] for p in read["pulls"]["agent/issue-3"]]), ([story], 4, [pull]))
    # Who changed the texts: from the forge's own events.
    t.assertEqual([e["editor"] for e in forge.issue_edits("acme", "app", story)], ["writer@forge"])
    t.assertEqual(forge.issue_edits("acme", "app", done), [])
    trust = forge.issue_trust("acme", "app", story)
    t.assertEqual((trust["author"], trust["editors"], [(c["author"], c["editors"]) for c in trust["comments"]]),
                  ("carol", ["writer@forge"], [("carol", ["writer@forge"]), ("nick", [])]))
    # What isn't there.
    with t.assertRaises(ForgeError) as caught:
        forge.issue("acme", "app", 9999)
    t.assertEqual(caught.exception.status, 404)


class Meaning(unittest.TestCase):
    maxDiff = None

    def test_every_read_means_what_github_means(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            kept = json.load(handle)
        meaning(self, client(Recorded(kept["asks"]), lambda repo, number: kept["edits"].get(str(number), [])), kept["numbers"])


HOME = {"full_name": "acme/app", "default_branch": "main"}


def ticket(number: int = 7, **more) -> dict:
    return {"id": number, "number": number, "title": "t", "body": "text", "state": "open", "comments": 0, "labels": [], "user": {"login": "owner", "id": 2}, "pull_request": None,
            "created_at": "2026-12-22T07:00:00Z", "updated_at": "2026-12-22T07:00:00Z", "closed_at": None, "repository": {"full_name": "acme/app"}, **more}


def comment(number: int = 1, on: int = 7, body: str = "c", **more) -> dict:
    return {"id": number, "body": body, "user": {"login": "owner", "id": 2}, "issue_url": f"http://f/acme/app/issues/{on}", "pull_request_url": "",
            "created_at": "2026-12-22T07:00:00Z", "updated_at": "2026-12-22T07:00:00Z", **more}


def row(before, after, comment=None, editor=(2, "owner"), at="2026-12-22T07:00:00Z") -> dict:
    editor = editor and {"id": editor[0], "login": editor[1]}
    return {"comment": comment, "at": at, "editor": editor, "before": digest(before) if before is not None else None, "after": digest(after)}


AT = "repos/acme/app/issues/7"


class TheEnginesRecords(unittest.TestCase):
    """In a job on the forge the engine's one account has GitHub's two names: github-actions[bot] on its own records in the control repository, the App's everywhere else."""
    APP, OURS = {"login": "author", "id": 3}, "github-actions[bot]"

    def asked(self, there, history, by=None):
        """The forge with this issue, one comment on it, and `history` its label events: [(label, on, whose number)]."""
        path, said = "repos/acme/app/issues", comment(user=by or self.APP)
        rows = [] if isinstance(history, tuple) else [given(n, *event[:2], who=event[2]) for n, event in enumerate(history, 1)] + [{"id": 99, "type": "comment", "user": self.APP, "created_at": "2026-12-22T07:00:00Z"}]
        return Asked({"repos/acme/app": (200, HOME), path: (200, [there], 1), f"{path}/7": (200, there), f"{path}/7/comments": (200, [said], 1), f"{path}/comments": (200, [said], 1),
                      f"{path}/7/timeline": history if isinstance(history, tuple) else (200, rows, len(rows))})

    def who(self, repo="app", records=True, on=None, by=None, name="agent-state", history=None):
        """Who wrote the issue, and the comment on it, by each way there is to read them. Without `history`: the engine gave it its label."""
        state = label(21, name)
        there = ticket(**{"labels": [state], "user": self.APP, "comments": 1, **(on or {})})
        ask = self.asked(there, [(state, True, 3)] if history is None else history(state), by)
        new = lambda: client(ask, records=(repo, moved.is_record, "carol[bot]") if records else None)  # noqa: E731
        issues = {new().issue("acme", "app", 7)["user"]["login"], *(i["user"]["login"] for i in new().state_list("acme", "app", "agent-state"))}
        said = {c["user"]["login"] for c in (*new().comments("acme", "app", 7), *new().repo_comments("acme", "app", LONG_AGO))}
        self.assertEqual((len(issues), len(said)), (1, 1), "every way says the same")
        return issues.pop(), said.pop()

    def test_its_records_and_what_it_says_on_them_have_the_name_every_reader_looks_for(self):
        self.assertEqual(self.who(), (self.OURS, self.OURS))
        self.assertEqual(self.who(name="digest"), (self.OURS, self.OURS))
        self.assertEqual(self.who(history=lambda s: [(s, True, 3), (s, False, 2), (s, True, 3)]), (self.OURS, self.OURS), "given back by the engine")
        self.assertEqual(self.who(history=lambda s: [(s, True, 3), (s, False, -2), (s, True, -2)]), (self.OURS, self.OURS), "a job took it off and put it back: the engine's still stands")

    def test_the_label_makes_a_record_only_when_the_engine_gave_it_as_the_organisations(self):
        """On an ordinary ticket the engine's account posts what a ghost wrote. A record's label on one would make that the engine's own word."""
        carol = ("carol[bot]", "carol[bot]")
        self.assertEqual(self.who(history=lambda s: [(s, True, -2)]), carol, "a job's token gave it")
        self.assertEqual(self.who(history=lambda s: [(s, True, 2)]), carol, "a person gave it")
        self.assertEqual(self.who(history=lambda s: [(s, True, 3), (s, False, 3), (s, True, -2)]), carol, "the engine took it off, and a job put it on")
        self.assertEqual(self.who(history=lambda _s: []), carol, "nobody is known to have given it")
        for name in ("agent-state", "digest", "schedule:x"):
            own = label(21, name, org=False)
            self.assertEqual(self.who(on={"labels": [own]}, history=lambda _s, own=own: [(own, True, 3)]), carol, "the repository's own label of that name")

    def test_a_history_that_cant_be_read_is_an_error_and_never_no_record(self):
        for away in ((500, {}), (404, {}), (200, [], 3)):
            with self.assertRaises(ForgeError):
                self.who(history=lambda _s, away=away: away)

    def test_a_record_that_lost_its_label_is_found_before_another_is_made(self):
        state = label(21, "agent-state")

        def lost(labels, history, title="Shift doctor", **more):
            there = ticket(**{"labels": labels, "user": self.APP, "comments": 1, "title": "Shift doctor", **more})
            forge = client(self.asked(there, history), records=("app", moved.is_record, "carol[bot]"))
            return forge.lost_record("acme", "app", title)
        self.assertEqual(lost([], [(state, True, 3), (state, False, 2)]), 7, "a person took it off")
        self.assertEqual(lost([], [(state, True, 3), (state, False, -2)]), 7, "a job took it off")
        self.assertEqual(lost([state], [(state, True, 3), (state, False, 3), (state, True, -2)]), 7, "it has the label, and a job's doing")
        self.assertIsNone(lost([state], [(state, True, 3)]), "it is a record: no list missed it")
        self.assertIsNone(lost([], [], title="Runs"))
        self.assertIsNone(lost([], [], user={"login": "owner", "id": 2}), "a person's issue of that title is no record of ours")

    def test_nobody_else_and_nothing_else_gets_that_name(self):
        carol = ("carol[bot]", "carol[bot]")
        self.assertEqual(self.who(on={"labels": []}), carol, "a ticket")
        self.assertEqual(self.who(name="nice"), carol, "a ticket with another label of the organisation's, which the engine gave it")
        self.assertEqual(self.who(repo="other"), carol, "another repository than the control repository")
        self.assertEqual(self.who(records=False), carol, "a job on GitHub")
        self.assertEqual(self.who(on={"user": {"login": "owner", "id": 2}}), ("nick", "carol[bot]"), "a person's issue with a record's label")
        self.assertEqual(self.who(by={"login": "owner", "id": 2}), (self.OURS, "nick"), "a person's comment on a record")
        self.assertEqual(self.who(on={"user": {"login": "author", "id": 9}}), ("author@forge", "carol[bot]"), "another account of that name")


class NeverAGuess(unittest.TestCase):
    def refused(self, answers: dict, read, edits=None, **more) -> None:
        with self.assertRaises(ForgeError) as caught:
            read(ForgeTickets(Asked({"repos/acme/app": (200, HOME), **answers}), "acme", people=PEOPLE, edits=edits, first=1, **more))
        self.assertNotEqual(caught.exception.status, 404)

    def test_a_number_from_before_the_move_asks_for_nothing(self):
        asked = Asked({"repos/acme/app": (200, HOME), AT: (200, ticket())})
        for number in (7, 100000, "100001", True, None):
            with self.assertRaises(ForgeError) as caught:
                ForgeTickets(asked, "acme").issue("acme", "app", number)
            self.assertNotEqual(caught.exception.status, 404)
        self.assertEqual(asked.seen, [])

    def test_a_stranger_is_never_the_one_of_that_name(self):
        for user, name in (({"login": "nick", "id": 9}, "nick@forge"), ({"login": "owner", "id": 9}, "owner@forge"), ({"login": "owner"}, "owner@forge"),
                           ({"login": "owner", "id": True}, "owner@forge"), ({"login": "renamed", "id": 2}, "nick")):
            asked = Asked({AT: (200, ticket(user=user)), f"{AT}/timeline": (200, [], 0)})
            self.assertEqual(client(asked).issue("acme", "app", 7)["user"], {"login": name})

    def test_an_old_number_in_a_list_is_refused_too(self):
        lists = {"repos/acme/app": (200, HOME), "repos/acme/app/issues": (200, [ticket()], 1), "repos/acme/app/issues/comments": (200, [comment()], 1)}
        for read in (lambda f: f.open_items("acme", "app"), lambda f: f.repo_comments("acme", "app", LONG_AGO)):
            with self.assertRaises(ForgeError):
                read(ForgeTickets(Asked(lists), "acme"))

    def test_another_ticket_or_one_in_part(self):
        for found in (ticket(8), ticket(repository={"full_name": "acme/other"}), ticket(state="?"), ticket(labels=[{}]), ticket(created_at=None), ticket(comments=None), [], None,
                      {k: v for k, v in ticket().items() if k != "pull_request"}):
            self.refused({AT: (200, found)}, lambda f: f.issue("acme", "app", 7))

    def test_a_hidden_repository_is_not_a_ticket_that_is_not_there(self):
        self.refused({"repos/acme/app": (404, {})}, lambda f: f.issue("acme", "app", 7))

    def test_fewer_comments_than_the_ticket_has(self):
        for rows, total in (([comment()], 1), ([comment(1), comment(2)], 3), ([comment(1), comment(2, on=8)], 2)):
            self.refused({AT: (200, ticket(comments=2)), f"{AT}/comments": (200, rows, total)}, lambda f: f.comments("acme", "app", 7))
        self.refused({AT: (200, ticket(comments=2)), f"{AT}/timeline": (200, [{"type": "comment"}], 1)}, lambda f: f.issue_events("acme", "app", 7))

    def test_a_pull_request_s_number_counts_its_reviews_and_no_comment_goes_missing_behind_them(self):
        def answers(told, listed, seen, total=None, **more):
            return {AT: (200, ticket(comments=told, **{"pull_request": {"merged": False}, **more})), f"{AT}/comments": (200, [comment(n) for n in listed], len(listed)),
                    f"{AT}/timeline": (200, [{"id": n, "type": kind} for n, kind in seen], len(seen) if total is None else total)}
        said, review, later = (1, "comment"), (2, "review"), (3, "review")
        for told, seen in ((2, [said, review]), (2, [said, review, later]), (1, [said, review])):
            found = client(Asked({"repos/acme/app": (200, HOME), **answers(told, [1], seen)})).comments("acme", "app", 7)
            self.assertEqual([c["id"] for c in found], [1])
        for case in (answers(2, [1], [said]), answers(3, [1], [said, review]), answers(2, [1], [said, (2, "comment")]), answers(2, [1], [said, (2, "comment"), later]),
                     answers(2, [1], [review, later]), answers(2, [1], [said, review], 3), answers(0, [1], [said, review]), answers(2, [1], [said, review], pull_request=None)):
            self.refused(case, lambda f: f.comments("acme", "app", 7))

    def test_a_label_nobody_put_on(self):
        self.refused({AT: (200, ticket()), f"{AT}/timeline": (200, [{"id": 1, "type": "label", "body": "1", "user": None, "label": {"name": READY}, "created_at": "2026-12-22T07:00:00Z"}], 1)},
                     lambda f: f.issue_events("acme", "app", 7))

    def test_a_text_that_changed_and_nobody_saw(self):
        body = {AT: (200, ticket(body="now"))}
        read = lambda f: f.issue_edits("acme", "app", 7)  # noqa: E731
        self.refused(body, read)                                                                    # nothing keeps them
        for kept in ([], [row(None, "was")],                                                        # never opened, or changed since
                     [row("was", "now")], [row(None, "a"), row("b", "now")],                        # a link missing
                     [row(None, "now", comment=3)], None, [{}], [row(None, "was"), row("was", "now", editor=None)],
                     [row(None, "now"), row("a", "b"), row("b", "a")]):                             # two that lead round, from nowhere it was
            self.refused(body, read, lambda repo, number, kept=kept: kept)

    def edits(self, *kept):
        return [(e["editor"], e["at"][-3:-1]) for e in client(Asked({AT: (200, ticket(body="now"))}), lambda repo, number: list(kept)).issue_edits("acme", "app", 7)]

    def test_edits_in_whatever_order_they_were_told(self):
        first, second = row("was", "x", editor=(4, "writer")), row("x", "now", at="2026-12-22T07:00:05Z")
        for kept in ((first, second), (second, first)):
            # Each a second later than the forge says: one in the second of a label is after it.
            self.assertEqual(self.edits(row(None, "was"), *kept), [("writer@forge", "01"), ("nick", "06")])
        self.assertEqual(self.edits(row(None, "now")), [])

    def test_an_edit_nobody_saw_is_somebody_s_from_when_the_broker_said_so(self):
        gap = row(None, "now", editor=None, at="2026-12-22T07:00:30Z")
        self.assertEqual(self.edits(row(None, "was"), gap), [(forgetickets.NOBODY, "31")])
        self.assertEqual(self.edits(gap), [(forgetickets.NOBODY, "31")])
        self.assertEqual(self.edits(row(None, "was"), row(None, "x", editor=None), row("x", "now", at="2026-12-22T07:00:40Z")),
                         [(forgetickets.NOBODY, "01"), ("nick", "41")])

    def test_an_edit_told_of_late_explains_the_gap(self):
        gap, late = row(None, "now", editor=None), row("was", "now", editor=(4, "writer"), at="2026-12-22T07:00:31Z")
        self.assertEqual(self.edits(row(None, "was"), gap, late), [("writer@forge", "32")])
        self.assertEqual(self.edits(late, row(None, "was")), [("writer@forge", "32")], "its opening told of after it")
        # Now as it was opened, but seen otherwise in between: who did that is not known.
        self.assertEqual(self.edits(row(None, "now"), row(None, "x", editor=None), row(None, "now", editor=None)), [(forgetickets.NOBODY, "01")] * 2)

    def test_a_label_given_to_a_text_whose_edit_never_came(self):
        self.assertEqual(self.edits(row(None, "now"), row("now", "now")), [], "a label is no edit")
        with self.assertRaises(forgetickets.Unseen):
            self.edits(row(None, "now"), row("x", "x"))

    def test_what_is_not_known_yet_names_the_text(self):
        with self.assertRaises(forgetickets.Unseen) as caught:
            self.edits(row(None, "was"))
        self.assertEqual((caught.exception.repo, caught.exception.number, caught.exception.comment, caught.exception.now), ("app", 7, None, digest("now")))

    def test_a_text_given_out_and_then_put_back(self):
        texts = iter(("other", "now"))
        forge = client(Asked({AT: lambda p: (200, ticket(body=next(texts))), f"{AT}/timeline": (200, [], 0)}), lambda repo, number: [row(None, "now")])
        self.assertEqual(forge.issue("acme", "app", 7)["body"], "other")
        with self.assertRaises(ForgeError):
            forge.issue_edits("acme", "app", 7)

    def test_a_rename_in_a_label_s_second_is_after_it(self):
        at = "2026-12-22T07:00:00Z"
        rows = [{"id": 1, "type": "change_title", "user": {"login": "x", "id": 9}, "created_at": at}, {"id": 2, "type": "label", "body": "1", "user": {"login": "x", "id": 9}, "label": label(1, READY), "created_at": at},
                {"id": 3, "type": "change_title", "user": {"login": "x", "id": 9}, "created_at": at}]
        found = client(Asked({AT: (200, ticket()), f"{AT}/timeline": (200, rows, 3)})).issue_events("acme", "app", 7)
        self.assertEqual([e["created_at"][-3:-1] for e in found], ["00", "00", "01"])

    def test_who_reviewed_a_pull_request_or_wrote_on_a_line_of_it(self):
        rows = [{"id": n, "type": kind, "user": {"login": "x", "id": who}, "created_at": "2026-12-22T07:00:00Z"} for n, (kind, who) in enumerate(
            (("comment", 9), ("review", 9), ("code", next(iter(PEOPLE))), ("close", 9)), 1)]
        found = client(Asked({AT: (200, ticket()), f"{AT}/timeline": (200, rows, 4)}))
        with mock.patch.object(found, "_raw", return_value=(AT, {"pull_request": {}, "comments": 1})):
            self.assertEqual([row["user"]["login"] for row in found.pull_reviews("acme", "app", 7)], ["x@forge", next(iter(PEOPLE.values()))])

    def test_a_ticket_reopened_while_it_was_read(self):
        rows = [{"id": n, "type": kind, "user": {"login": "x", "id": 9}, "created_at": "2026-12-22T07:00:00Z"} for n, kind in ((1, "close"), (2, "reopen"))]
        self.refused({AT: (200, ticket(state="closed")), f"{AT}/timeline": (200, rows, 2)}, lambda f: f.issue("acme", "app", 7))

    def test_a_comment_nobody_saw_made_holds_the_whole_ticket(self):
        answers = {AT: (200, ticket(comments=1)), f"{AT}/comments": (200, [comment(3)], 1)}
        self.refused(answers, lambda f: f.issue_trust("acme", "app", 7), lambda repo, number: [row(None, "text")])
        found = client(Asked(answers), lambda repo, number: [row(None, "text"), row(None, "c", comment=3)]).issue_trust("acme", "app", 7)
        self.assertEqual(found["comments"][0]["editors"], [])

    def test_only_the_broker_s_own_last_line_is_left_out(self):
        self.assertEqual(forgetickets.said(f"text{KEY}"), "text")
        for text in (f"text{KEY}\nmore", KEY[1:], f"text{KEY.replace('a' * 64, 'a' * 63)}", f"text{KEY}\n"):
            self.assertEqual(forgetickets.said(text), text)

    def test_what_says_it_closes_a_ticket(self):
        import re
        says = lambda text: bool(re.search(forgetickets._CLOSES.format(full=re.escape("acme/app"), home=re.escape("https://forge.example/acme/app"), number=7), text, re.IGNORECASE))  # noqa: E731
        self.assertTrue(all(map(says, ("Closes #7", "fixed: #7.", "Resolves acme/app#7", "closes https://forge.example/acme/app/issues/7"))))
        self.assertFalse(any(map(says, ("Closes #70", "see #7", "Fixes 7", "closes https://elsewhere.example/acme/app/issues/7", "Closes acme/other#7", "discloses #7", "closes https://forge.example/acme/other/issues/7"))))


def label(number: int, name: str, org: bool = True) -> dict:
    return {"id": number, "name": name, "description": "", "url": f"http://f/api/v1/{'orgs/acme' if org else 'repos/acme/app'}/labels/{number}"}


def given(number: int, what: dict, on: bool = True, who: int = 2) -> dict:
    """A label's event; `who` -2: a job's own token."""
    return {"id": number, "type": "label", "body": "1" if on else "", "user": {"login": "forgejo-actions" if who == -2 else "owner", "id": who}, "label": what, "created_at": "2026-12-22T07:00:00Z"}


NOW = "2026-12-22T08:00:00+00:00"


class WhoGaveALabel(unittest.TestCase):
    """A job may give, take, make and rename labels in its repository, as `forgejo-actions` (tried on 15.0.13)."""
    READY, HOLD, NICE = label(1, READY), label(2, "hold"), label(3, "nice", org=False)

    def client(self, labels, rows, state="open", **more):
        one = ticket(labels=labels, state=state, **more)
        self.asked = Asked({"repos/acme/app": (200, HOME), AT: (200, one), "repos/acme/app/issues": (200, [one], 1), f"{AT}/timeline": rows if isinstance(rows, tuple) else (200, rows, len(rows))})
        return client(self.asked, now=lambda: forgetickets.datetime.fromisoformat(NOW), deciding=frozenset({"ours"}))

    def both(self, labels, rows):
        """(the names, what jobs did) as the ticket alone and as the list have it: the same."""
        out = []
        for read in (lambda f: f.issue("acme", "app", 7), lambda f: f.open_items("acme", "app")[0]):
            found = read(self.client(labels, rows))
            out.append(({row["name"] for row in found["labels"]}, [(row["label"], row["did"]) for row in found.get("labels_by_jobs", [])]))
        self.assertEqual(*out)
        return out[0]

    def test_as_someone_other_than_a_job_left_it(self):
        ready, hold = self.READY, self.HOLD
        for labels, rows, want in (
                ([ready], [given(1, ready)], ({READY}, [])),
                ([ready], [given(1, ready, who=-2)], (set(), [(READY, "added")])),
                ([ready], [given(1, ready), given(2, ready, False), given(3, ready, who=-2)], (set(), [(READY, "added")])),
                ([ready], [given(1, ready, who=-2), given(2, ready, False, who=-2), given(3, ready)], ({READY}, [])),
                ([], [given(1, hold), given(2, hold, False, who=-2)], ({"hold"}, [("hold", "removed")])),
                ([], [given(1, hold), given(2, hold, False, who=-2), given(3, hold, False)], (set(), [])),
                ([hold], [given(1, hold), given(2, hold, False, who=-2), given(3, hold, who=-2)], ({"hold"}, [])),
                ([], [given(1, ready), given(2, ready, False)], (set(), [])),
                ([ready], [], ({READY}, []))):                          # its label was deleted once: a label nobody put on, which starts nothing
            self.assertEqual(self.both(labels, rows), want, rows)

    def test_a_look_alike_decides_nothing_and_a_plain_label_is_left_alone(self):
        fake, ours = label(4, READY, org=False), label(5, "Ours", org=False)
        self.assertEqual(self.both([fake, ours, self.NICE], [given(1, fake), given(2, ours), given(3, self.NICE, who=-2)]), ({"nice"}, [(READY, "lookalike"), ("Ours", "lookalike")]))
        for url in (None, "http://f/api/v1/orgs/other/labels/1", "http://f/api/v1/orgs/acme/labels/2", "http://f/api/v1/repos/orgs/acme/labels/1"):
            self.assertEqual(self.both([{**self.READY, "url": url}], [])[1], [(READY, "lookalike")], url)

    def test_the_events_are_of_those_who_may(self):
        rows = [given(1, self.READY), given(2, self.READY, False, who=-2), given(3, self.READY, who=-2), given(4, label(4, "hold", org=False)), given(5, self.NICE, who=-2)]
        found = self.client([self.READY], rows).issue_events("acme", "app", 7)
        self.assertEqual([(e["event"], e["actor"]["login"], e["label"]["name"]) for e in found], [("labeled", "nick", READY), ("labeled", "forgejo-actions@forge", "nice")])

    def test_a_history_that_cant_be_read_leaves_only_what_holds(self):
        forge = self.client([self.READY, self.HOLD, self.NICE], (500, {}))
        (found,) = forge.open_items("acme", "app")
        self.assertEqual(([row["name"] for row in found["labels"]], found["labels_by_jobs"]), (["hold", "nice"], [{"label": READY, "did": "unread"}]))
        with self.assertRaises(ForgeError):
            forge.issue("acme", "app", 7)

    def test_a_list_asks_only_where_a_job_could_have_done_something(self):
        timeline = lambda: [path for path, *_ in self.asked.seen if path.endswith("timeline")]  # noqa: E731
        for labels, more, times in (([], {"updated_at": "2026-12-19T07:00:00Z"}, 0), ([], {}, 1), ([self.READY], {"updated_at": "2026-12-19T07:00:00Z"}, 1), ([self.READY], {"state": "closed", "closed_at": "2026-12-22T07:00:00Z"}, 0)):
            forge = self.client(labels, [], **more)
            forge._tickets("acme", "app"), forge._tickets("acme", "app")
            self.assertEqual(len(timeline()), times, "once, however often it is listed")

    def test_whose_each_label_is(self):
        ready, hold, fake = self.READY, self.HOLD, label(4, "agent-state", org=False)
        at = "2026-12-22T07:00:00+00:00"
        for labels, rows, want in (
                ([ready], [given(1, ready)], {READY: {"by": {"login": "owner", "id": 2}, "at": at}}),
                ([ready], [given(1, ready, who=-2)], {}),
                ([ready], [given(1, ready), given(2, ready, False, who=-2), given(3, ready, who=-2)], {READY: {"by": {"login": "owner", "id": 2}, "at": at}}),
                ([ready], [given(1, ready), given(2, ready, False), given(3, ready, who=-2)], {}),
                ([ready, fake, self.NICE], [given(1, fake), given(2, self.NICE)], {}),             # nobody is known to have given `ready`: it was deleted once
                ([hold], [given(1, ready), given(2, hold, who=7)], {"hold": {"by": {"login": "owner", "id": 7}, "at": at}})):
            forge = self.client(labels, rows)
            self.assertEqual({name: {**row, "at": row["at"].replace("Z", "+00:00")} for name, row in forge.trusted_labels("acme", "app", ticket(labels=labels)).items()}, want, rows)
        for answer in ((500, {}), (404, {}), (200, [], 3)):
            with self.assertRaises(ForgeError):
                self.client([ready], answer).trusted_labels("acme", "app", ticket(labels=[ready]))

    def test_one_a_job_took_the_label_off_is_still_in_that_labels_list(self):
        forge = self.client([], [given(1, self.READY), given(2, self.READY, False, who=-2)])
        self.assertEqual([i["number"] for i in forge.issues("acme", "app", labels=READY)], [7])


class ManyTickets(unittest.TestCase):
    """A repository of hundreds of tickets: a request each, a few side by side, and nothing asked twice (2026-12-27: agents' 317
    would have cost a Plan about 1,070 requests one after the other, nine minutes)."""
    SIZE = 65

    def world(self, state="open", **answers):
        """SIZE tickets with a start label, each given by another account. `answers`: path's end -> another answer."""
        ready = label(1, READY)
        rows = {n: ticket(number=n, labels=[ready], state=state, comments=1, closed_at="2026-12-22T07:00:00Z" if state == "closed" else None) for n in range(1, self.SIZE + 1)}
        self.seen, self.most, self.going, self.rows, lock = [], 0, 0, rows, threading.Lock()

        def ask(path, params):
            with lock:
                self.seen.append(path)
                self.going += 1
                self.most = max(self.most, self.going)
            time.sleep(0.001)
            try:
                rest = path.split("/issues", 1)[-1] if "/issues" in path else path
                if rest in answers:
                    status, found = answers[rest].pop(0) if len(answers[rest]) > 1 else answers[rest][0]
                elif rest == "":
                    page = [row for row in rows.values()][(params["page"] - 1) * params["limit"]:][:params["limit"]]
                    return 200, {"X-Total-Count": str(len(rows))}, json.dumps(page).encode()
                elif path.endswith("/pulls"):
                    status, found = 200, []
                else:
                    number, _, what = rest[1:].partition("/")
                    said = {"id": 1000 + int(number), "body": "word", "user": {"id": 3, "login": "x"}, "created_at": "2026-12-22T07:00:00Z", "updated_at": "2026-12-22T07:00:00Z",
                            "html_url": "", "issue_url": f"https://forge/acme/app/issues/{number}", "pull_request_url": ""}
                    status, found = 200, {"": rows[int(number)], "comments": [said], "timeline": [
                        {**given(1, ready), "user": {"login": f"a{100 + int(number)}", "id": 100 + int(number)}}, {**said, "type": "comment"}, *([{**given(2, ready), "type": "close"}] if state == "closed" else [])]}[what]
                return status, {"X-Total-Count": str(len(found))} if isinstance(found, list) else {}, json.dumps(found).encode()
            finally:
                with lock:
                    self.going -= 1
        kept = lambda _repo, number: [{"comment": which, "at": "2026-12-22T07:00:00Z", "editor": {"id": 3, "login": "x"}, "before": None, "after": digest(text)}  # noqa: E731
                                      for which, text in ((None, rows[number]["body"]), (1000 + number, "word"))]
        return client(ask, kept)

    def timelines(self):
        return [path for path in self.seen if path.endswith("/timeline")]

    def test_the_list_and_the_batch_after_it_ask_once_and_say_what_each_says_alone(self):
        forge, every = self.world(), range(1, self.SIZE + 1)
        self.assertEqual([i["number"] for i in forge.open_items("acme", "app")], list(every))
        self.assertEqual(len(self.timelines()), self.SIZE)
        self.assertEqual((self.most > 1, self.most <= forgetickets.AT_ONCE), (True, True), self.most)
        asked_ = len(self.seen)
        found = forge.issue_reads("acme", "app", list(every), [])["events"]
        self.assertEqual(len(self.seen), asked_, "the list read them")
        alone = self.world()
        self.assertEqual(found, {n: alone.issue_events("acme", "app", n) for n in every})
        self.assertEqual({found[n][0]["actor"]["login"] for n in every}, {f"a{100 + n}@forge" for n in every}, "each its own")

    def test_one_that_fails_holds_itself_alone(self):
        forge = self.world(**{"/4/timeline": [(500, {})]})
        found = {i["number"]: [row["name"] for row in i["labels"]] for i in forge.open_items("acme", "app")}
        self.assertEqual({n for n, names in found.items() if names != [READY]}, {4})
        self.assertEqual(found[4], [])
        self.assertNotIn(4, forge.issue_reads("acme", "app", [3, 4], [])["events"])

    def test_who_wrote_many_says_what_each_says_alone(self):
        forge = self.world(**{"/6/comments": [(500, {})]})
        found = forge.who_wrote_many("acme", "app", {n: n % 2 == 0 for n in range(1, 41)})
        self.assertEqual(set(found), set(range(1, 41)) - {6}, "one that can't be read is left out")
        self.assertLessEqual(self.most, forgetickets.AT_ONCE)
        alone = self.world()
        for n, said in found.items():
            one = alone.issue("acme", "app", n)
            want = {**{name: one[name] for name in ("title", "body", "updated_at")}, "issue_edits": alone.issue_edits("acme", "app", n)}
            self.assertEqual(said, {**want, "issue_trust": alone.issue_trust("acme", "app", n)} if n % 2 == 0 else want)

    def test_what_was_asked_ahead_and_not_used_is_gone(self):
        """Its ticket couldn't be read, so its comments were never held to it: who asks for that ticket later asks the forge."""
        six = [(500, {})]
        forge = self.world(**{"/6": six})
        self.assertNotIn(6, forge.who_wrote_many("acme", "app", {n: True for n in range(1, 11)}))
        six[0] = (200, self.rows[6])
        del self.seen[:]
        self.assertEqual(len(forge.issue_trust("acme", "app", 6)["comments"]), 1)
        self.assertEqual([path.split("/issues")[1] for path in self.seen if "/issues/" in path], ["/6", "/6/comments"])
        for name, breaks, read in (("the list", "_ticket", lambda f: f.open_items("acme", "app")), ("closed ones", "_told", lambda f: f.closed_issues("acme", "app", LONG_AGO)),
                                   ("who wrote", "_ticket", lambda f: f.who_wrote_many("acme", "app", {1: True, 2: True}))):
            with self.subTest(name):
                forge = self.world("closed" if name == "closed ones" else "open")
                with mock.patch.object(forge, breaks, side_effect=RuntimeError("the step's time is up")), self.assertRaises(RuntimeError):
                    read(forge)
                self.assertEqual(forge._ahead, {})

    def test_the_events_of_a_ticket_as_it_was_are_not_the_batchs_answer(self):
        """It changed, and its timeline can't be read any more: the batch leaves it out, as it leaves out one it never read."""
        ready = label(1, READY)
        was = [given(1, ready), {"id": 2, "type": "comment", "body": "word", "user": {"id": 3, "login": "x"}, "created_at": "2026-12-22T07:00:00Z"}]
        forge = self.world(**{"/4/timeline": [(200, was), (500, {})]})
        forge.open_items("acme", "app")
        self.assertIn(4, forge.issue_reads("acme", "app", [3, 4], [])["events"])
        self.rows[4]["updated_at"] = "2026-12-22T07:30:00Z"
        forge.open_items("acme", "app")
        self.assertEqual(set(forge.issue_reads("acme", "app", [3, 4], [])["events"]), {3})

    def test_a_closed_one_written_on_since_the_list_is_asked_for_again(self):
        """Its timeline has a comment more than the list says it has: only that one is read whole."""
        more = [given(1, label(1, READY)), *({"id": k, "type": "comment", "body": "word", "user": {"id": 3, "login": "x"}, "created_at": "2026-12-22T07:00:00Z"} for k in (5, 6)),
                {**given(9, label(1, READY), who=2), "type": "close"}]
        now = ticket(number=8, labels=[label(1, READY)], state="closed", comments=2, closed_at="2026-12-22T07:00:00Z")
        forge = self.world("closed", **{"/8/timeline": [(200, more)], "/8": [(200, now)]})
        found = forge.closed_issues("acme", "app", LONG_AGO)
        self.assertEqual([row["number"] for row in found], list(range(1, self.SIZE + 1)))
        self.assertEqual({row["by"] for row in found}, {"nick"})
        self.assertEqual([path for path in self.seen if re.search(r"/issues/[0-9]+\Z", path)], ["repos/acme/app/issues/8"])
        self.assertLessEqual(self.most, forgetickets.AT_ONCE)


class EveryCommentSince(unittest.TestCase):
    def test_no_newer_one_is_dropped(self):
        """The forge gives them in one answer; the newer ones past 300 were dropped until 2026-12-24."""
        rows = [{"id": n, "body": f"word {n}", "user": {"id": 2, "login": "x"}, "created_at": "2026-12-20T00:00:00Z", "updated_at": "2026-12-20T00:00:00Z",
                 "html_url": f"https://forge/acme/app/issues/7#issuecomment-{n}", "issue_url": "https://forge/acme/app/issues/7", "pull_request_url": ""} for n in range(1, 302)]
        found = client(Asked({"repos/acme/app/issues/comments": (200, rows, 301)})).repo_comments("acme", "app", LONG_AGO)
        self.assertEqual([c["id"] for c in found], list(range(1, 302)))


if __name__ == "__main__":
    unittest.main()
