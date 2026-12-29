"""A ticket VECTOR's desk filed in a founders' call is tied to that call
: the call's `meeting:<date>` label and a link to the call's page,
where its notes are (agentlib/desk.py `call_tie`, `tie_tickets`; the finish
job, scripts/desk_finish.py `tied`; docs/meetings.md).

The issues below have the shape GitHub's REST API gives an issue (GET
/repos/{owner}/{repo}/issues/{number}, API version 2022-11-28,
https://docs.github.com/en/rest/issues/issues#get-an-issue, read
2026-12-25): `title`, `user.login`, `labels` as objects with a `name`,
`html_url`, and `pull_request` only on a pull request. The desk's call pages
are opened by the workflow as github-actions[bot] with the `desk-call` label
(agentlib/desk.py `find_call_issue`, `_ours`).
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import desk_finish  # noqa: E402
from agentlib import desk, ghosttickets, projects, ticketshape, wrapup  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

URL = "https://github.com/example-org/control/issues/4321"


def page(**over) -> dict:
    issue = {"number": 4321, "title": "Call 2026-11-29: VECTOR's desk", "user": {"login": "github-actions[bot]", "type": "Bot"},
             "labels": [{"id": 1, "name": "desk-call"}], "html_url": URL, "state": "open"}
    issue.update(over)
    return issue


class CallTie(unittest.TestCase):
    def test_the_call_page_gives_the_label_and_the_link(self):
        tie = desk.call_tie(page())
        self.assertEqual(tie["date"], "2026-11-29")
        self.assertEqual(tie["label"], "meeting:2026-11-29")
        self.assertEqual(tie["url"], URL)

    def test_the_label_is_the_wrapups_own(self):
        # The same label the wrap-up puts on what it files from that call, so
        # both are found together (agentlib/wrapup.py LABEL).
        self.assertEqual(desk.call_tie(page())["label"], wrapup.LABEL.format(date="2026-11-29"))

    def test_a_closed_call_page_still_counts(self):
        self.assertIsNotNone(desk.call_tie(page(state="closed")))

    def test_anyone_elses_issue_with_that_title_is_not_a_call_page(self):
        self.assertIsNone(desk.call_tie(page(user={"login": "someone", "type": "User"})))

    def test_an_issue_without_the_desk_label_is_not_a_call_page(self):
        self.assertIsNone(desk.call_tie(page(labels=[{"name": "digest"}])))

    def test_a_pull_request_is_not_a_call_page(self):
        self.assertIsNone(desk.call_tie(page(pull_request={"url": "https://api.github.com/repos/o/r/pulls/4321"})))

    def test_another_title_is_not_a_call_page(self):
        for title in ("Call 2026-11-29: VECTOR's desk (copy)", "Founders brief 2026-11-29", "Call 2026-13-40: VECTOR's desk", ""):
            with self.subTest(title=title):
                self.assertIsNone(desk.call_tie(page(title=title)))

    def test_no_link_without_an_https_page(self):
        for url in (None, "", "http://github.com/x", "javascript:alert(1)", "https://github.com/a b"):
            with self.subTest(url=url):
                self.assertIsNone(desk.call_tie(page(html_url=url)))

    def test_not_an_issue(self):
        for value in (None, [], "Call 2026-11-29: VECTOR's desk", {}):
            with self.subTest(value=value):
                self.assertIsNone(desk.call_tie(value))

    def test_the_limits_are_the_ticket_shapes(self):
        self.assertEqual((desk.TICKET_LABELS, desk.TICKET_EVIDENCE), (ticketshape.MAX_LABELS, ticketshape.MAX_EVIDENCE))


def ticket(**over) -> dict:
    entry = {"title": "Send the deck to the partner", "why": "Nick asked for it in the call, before Friday.",
             "acceptance": "The partner has the deck", "kind": "chore", "repo": "agents", "size": 10, "evidence": ["control#12"],
             "what": "Send the partner the deck the founders agreed on.", "if_accepted": "A ghost sends the deck by Friday.",
             "if_declined": "The partner waits for the deck.", "risk": "small: only a deck"}
    entry.update(over)
    made, why, _notes = ticketshape.check(entry, "")
    assert made is not None, why
    return made


TIE = {"date": "2026-11-29", "label": "meeting:2026-11-29", "url": URL}


class TieTickets(unittest.TestCase):
    def test_a_private_repositorys_ticket_gets_the_label_and_the_link(self):
        [tied] = desk.tie_tickets([ticket(labels=["engine"])], TIE, {"agents"})
        self.assertEqual(tied["labels"], ["engine", "meeting:2026-11-29"])
        self.assertEqual(tied["evidence"], ["control#12", URL])

    def test_a_public_repositorys_ticket_gets_neither(self):
        given = ticket(repo="bromigOS", labels=["engine"])
        [tied] = desk.tie_tickets([given], TIE, {"agents"})
        self.assertEqual(tied["labels"], ["engine"])
        self.assertEqual(tied["evidence"], ["control#12"])

    def test_no_call_page_ties_nothing(self):
        given = ticket()
        self.assertEqual(desk.tie_tickets([given], None, {"agents"}), [given])

    def test_the_given_tickets_are_left_as_they_were(self):
        given = ticket()
        desk.tie_tickets([given], TIE, {"agents"})
        self.assertEqual((given["labels"], given["evidence"]), ([], ["control#12"]))

    def test_tied_twice_is_tied_once(self):
        once = desk.tie_tickets([ticket()], TIE, {"agents"})
        self.assertEqual(desk.tie_tickets(once, TIE, {"agents"}), once)

    def test_a_full_ticket_makes_room_for_the_call(self):
        full = ticket(labels=[f"l{n}" for n in range(6)], evidence=[f"agents#{n}" for n in range(1, 6)])
        [tied] = desk.tie_tickets([full], TIE, {"agents"})
        self.assertEqual(tied["labels"], ["l0", "l1", "l2", "l3", "l4", "meeting:2026-11-29"])
        self.assertEqual(tied["evidence"], ["control#1", "control#2", "control#3", "control#4", URL])
        self.assertIsNotNone(ticketshape.check(tied, "")[0], "still of the ticket shape")


class FakeGitHub:
    """GitHub's issue lists as the client gives them (agentlib/github.py
    `issues`: GET /repos/{owner}/{repo}/issues?labels=..&state=.., which
    lists only the issues with that label; `labelled_issue_numbers_graphql`:
    [(number, createdAt, state)] of the same), or GitHubError as the client
    raises it for a list GitHub refused."""

    def __init__(self, issues: list, refuse: bool = False):
        self.listed, self.refuse = issues, refuse
        self.asked = []

    def _labelled(self, labels):
        return [i for i in self.listed if labels in {label["name"] for label in i.get("labels") or []}]

    def issues(self, owner, repo, labels=None, state="open", **_kwargs):
        self.asked.append((owner, repo, labels, state))
        if self.refuse:
            raise GitHubError(502, "GET", f"repos/{owner}/{repo}/issues", "Bad Gateway")
        return self._labelled(labels)

    def labelled_issue_numbers_graphql(self, owner, repo, labels, state):
        return [(i["number"], "2026-11-29T17:00:00Z", i["state"]) for i in self._labelled(labels)]


class Cfg:
    org, control_repo = "bromigos-org", "agents"


# This business's own projects.yml: agents is listed private, bromigOS public.
REGISTRY = projects.load()


class TheFinishJobTiesTheDesksTickets(unittest.TestCase):
    def test_the_desks_tickets_carry_the_call_through_the_tickets_line(self):
        gh = FakeGitHub([page()])
        tickets, note = desk_finish.tied(gh, Cfg, 4321, "2026-11-29", [ticket(), ticket(title="Fix the desktop's clock", repo="bromigOS")], REGISTRY)
        self.assertEqual(note, "")
        self.assertEqual(gh.asked, [("bromigos-org", "agents", "desk-call", "all")])
        # The line the tick reads them from (as the finish job writes it), read back as the tick reads it.
        line = ghosttickets.request_comment("agents", 4321, 0, 900, "desk", tickets)
        [entry] = ghosttickets.request_entries([{"user": {"login": "bot"}, "created_at": "2026-11-29T18:00:00Z", "body": line}], "bot")
        private, public = entry["items"]
        self.assertIn("meeting:2026-11-29", private["labels"])
        self.assertIn(URL, private["evidence"])
        self.assertNotIn("meeting:2026-11-29", public["labels"])
        self.assertNotIn(URL, public["evidence"])
        # The issue's body the tick files shows the link.
        body, _hidden = ghosttickets.ticket_body(private, "ghost/900/desk/1", {"source": "desk", "role": "lead"},
                                                 {"repo": "agents", "issue": 4321, "pr": 0, "run": 900}, 0, "propose", "ok", "")
        self.assertIn(URL, body)

    def test_a_repository_projects_yml_does_not_list_counts_as_public(self):
        tickets, _note = desk_finish.tied(FakeGitHub([page()]), Cfg, 4321, "2026-11-29", [ticket(repo="elsewhere")], REGISTRY)
        self.assertEqual(tickets[0]["labels"], [])
        tickets, _note = desk_finish.tied(FakeGitHub([page()]), Cfg, 4321, "2026-11-29", [ticket()], None)
        self.assertEqual(tickets[0]["labels"], [], "without projects.yml nothing is known to be private")

    def test_an_unreadable_page_ties_nothing_and_says_so(self):
        given = [ticket()]
        tickets, note = desk_finish.tied(FakeGitHub([page()], refuse=True), Cfg, 4321, "2026-11-29", given, REGISTRY)
        self.assertEqual(tickets, given)
        self.assertIn("could not be read", note)

    def test_an_issue_that_is_not_the_desks_page_ties_nothing_and_says_so(self):
        gh = FakeGitHub([page(user={"login": "someone", "type": "User"})])
        tickets, note = desk_finish.tied(gh, Cfg, 4321, "2026-11-29", [ticket()], REGISTRY)
        self.assertEqual(tickets[0]["labels"], [])
        self.assertIn("not the desk's page", note)

    def test_another_calls_page_ties_nothing(self):
        # CALL_ISSUE must be the page of the call of CALL_DATE.
        tickets, note = desk_finish.tied(FakeGitHub([page()]), Cfg, 999, "2026-11-29", [ticket()], REGISTRY)
        self.assertEqual(tickets[0]["labels"], [])
        tickets, note = desk_finish.tied(FakeGitHub([page()]), Cfg, 4321, "2026-11-30", [ticket()], REGISTRY)
        self.assertEqual(tickets[0]["labels"], [])


if __name__ == "__main__":
    unittest.main()
