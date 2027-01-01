"""Which runs may read public websites (agentlib/openweb.py; docs/security.md, "The open web")."""

import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import account_ticket  # noqa: E402
import work  # noqa: E402
from agentlib import openweb  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


class History:
    def __init__(self, *events, error=None):
        self.events, self.error = events, error

    def issue_history(self, owner, repo, number):
        if self.error:
            raise self.error
        return list(self.events)


def allowed(*events, on=True, issue=4, labels=(), error=None, trial=""):
    cfg = types.SimpleNamespace(open_web=on, org="acme", label=lambda name: name, is_trial=lambda name: name == trial)
    return openweb.allowed(cfg, History(*events, error=error), "app", issue, labels)


def put(name, event="labeled"):
    return {"event": event, "label": {"name": name}}


class Allowed(unittest.TestCase):
    def test_only_where_the_company_has_it_on(self):
        self.assertEqual(allowed(on=False), (False, "off"))
        self.assertEqual(allowed(put("agent-ready"), {"event": "closed"}), (True, ""))

    def test_trial_repositories_alone(self):
        self.assertEqual(allowed(put("agent-ready"), on="trial"), (False, "on for trial repositories only"))
        self.assertEqual(allowed(put("agent-ready"), on="trial", trial="app"), (True, ""))
        self.assertFalse(allowed(put("lab"), on="trial", trial="app")[0])

    def test_never_with_the_labs_login_now_or_before(self):
        self.assertFalse(allowed(labels=[{"name": "lab"}])[0])
        self.assertFalse(allowed(put("lab"), put("lab", "unlabeled"))[0])
        self.assertFalse(allowed(put("lab", "unlabeled"))[0])

    def test_a_run_on_the_labs_forge_is_promised_none(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            self.assertFalse(allowed(put("agent-ready"))[0])

    def test_what_cannot_be_read_says_no(self):
        self.assertFalse(allowed(issue=0)[0])
        self.assertFalse(allowed()[0], "an empty answer is not a history")
        for odd in ("labeled", {"event": "labeled"}, {"event": "labeled", "label": None}, {"event": "labeled", "label": {}}, {"event": "labeled", "label": "lab"}, {"label": {"name": "x"}}):
            self.assertFalse(allowed(put("agent-ready"), odd)[0], odd)
        self.assertFalse(allowed(error=GitHubError("GET", "x", 502, "away"))[0])


class Ticket(unittest.TestCase):
    def test_the_word_goes_with_a_repository_alone(self):
        sent = []

        def post(_url, _path, _token, body, **_more):
            sent.append(body)
            return 200, {"ticket": "t" * 43, "expires_at": 1}

        keep, account_ticket.brokerclient.post = account_ticket.brokerclient.post, post
        self.addCleanup(setattr, account_ticket.brokerclient, "post", keep)
        account_ticket.ask_ticket("http://b:1", "token", "author", repository="acme/app", issue=4, web=True)
        account_ticket.ask_ticket("http://b:1", "token", "author", web=True)
        account_ticket.ask_ticket("http://b:1", "token", "author", repository="acme/app", issue=4)
        self.assertEqual(["web" in body for body in sent], [True, False, False])
        account_ticket.ask_ticket("http://b:1", "token", "author", repository="acme/app", issue=4, web={"after": ["5"]})
        self.assertEqual((sent[0]["web"], sent[-1]["web"]), (True, {"after": ["5"]}))


class GoesOn(unittest.TestCase):
    def test_a_first_run_says_so_and_any_other_names_the_runs_before_it(self):
        said = lambda *a: json.loads(openweb.word(*a))  # noqa: E731
        self.assertIs(said([]), True)
        self.assertIs(said([], [7]), True, "it takes nothing up, whatever ran before")
        self.assertEqual(said([9, 5]), {"after": ["5", "9"]})
        self.assertEqual(said([5], [7]), {"after": ["5"]})
        self.assertEqual(said(None, [7, 6]), {"after": ["6", "7"]}, "which one isn't known: all on record")
        self.assertEqual(said(None), {"after": None})
        self.assertEqual(len(said(None, range(1, 300))["after"]), 100)

    def test_the_broker_takes_each_of_them(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
        import broker
        for args, want in ((([],), (True, ())), (([5],), (True, ("5",))), ((None,), (True, None)), ((None, range(1, 300)), (True, tuple(str(n) for n in range(200, 300))))):
            self.assertEqual(broker.Broker._ticket_web(json.dumps({"web": json.loads(openweb.word(*args))}).encode()), want)

    def test_the_runs_on_record(self):
        line = lambda **more: {"kind": "start", "repo": "app", "issue": 4, "run": 0, "work": 0, **more}  # noqa: E731
        entries = [line(run=11), line(kind="dispatched", run=11, work=12), line(run=13, issue=5), line(run=14, repo="site"), line(), line(run=20)]
        with mock.patch.object(work.runtime, "ledger_comments", return_value=[]), mock.patch.object(work.runtime, "run_id", return_value=20):
            with mock.patch.object(work.markers, "run_entries", return_value=entries):
                self.assertEqual(work.earlier_runs(None, None, {"repo": "app", "issue": "4"}), [11, 12])
            with mock.patch.object(work.runtime, "ledger_comments", side_effect=GitHubError("GET", "x", 502, "away")):
                self.assertEqual(work.earlier_runs(None, None, {"repo": "app", "issue": "4"}), [])

    def test_the_writer_is_told_which_cap_it_has(self):
        self.assertIn("256 KB", openweb.prompt(False, False))
        self.assertIn("60 calls an hour for the whole lab", openweb.prompt(True, False))
        self.assertIn("web-ours", openweb.prompt(True, False))
        self.assertIn("after a clone", openweb.prompt(False, True))
        for company in (False, True):
            later = openweb.prompt(True, company)
            self.assertNotIn("256 KB", later)
            self.assertIn("goes on from an earlier one's work", later)


if __name__ == "__main__":
    unittest.main()
