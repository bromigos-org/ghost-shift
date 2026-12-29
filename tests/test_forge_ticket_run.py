"""One ticket of a repository that lives on the lab forge, from ready to
landed, through the engine's forge layer (ticket 5767; docs/how-it-works.md,
"Runs on the lab's forge" and "Reading a repository on the lab forge").

Tick by tick: the Plan reads the ticket where it lives and starts it on the
forge; Act writes the start line and asks the account broker for the run; the
run opens its pull request through the broker; the Plan waits for its checks,
then starts its review there; and Act hands the approved head to the forge's
merge lane. GitHub is asked nothing about the repository and dispatches
nothing.

The broker and the store are not stand-ins that take anything: a start goes
through the broker's own route (broker/runchain.py `RunChain.start`), which
asks a store held to the real store's rule of what may be asked
(sessions/chainrows.py `check`) and answering as its `_begin` does; each
pull-request ask goes through the broker's own reader and handler
(broker/forgetokens.py `read_pr` and `ForgeTokens.pr`, as broker/broker.py's
`forge_pr` route calls them), in front of the Forgejo stand-in that
broker/tests/test_forge_pr.py holds that handler to. The forge's reads are the fake GitHub behind the forge's client
names, as in tests/test_homes.py; what each read means on a real Forgejo
15.0.13 is held by tests/test_forge_read.py, test_forge_tickets.py and
test_forge_checks.py on recorded answers.

Run: python3 -m unittest discover -s tests -p test_forge_ticket_run.py -v
"""

import dataclasses
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "broker"), os.path.join(ROOT, "sessions")]

import act  # noqa: E402
import chainrows  # noqa: E402  (the store's own rule of what may be asked)
import fake_github as fx  # noqa: E402
import forgetokens  # noqa: E402  (the broker's own reader and handler of a pull-request ask)
import runchain  # noqa: E402  (the broker's own start route)
from fake_github import BOT, NOW, SHA, FakeGitHub  # noqa: E402
from test_batched_reads import busy  # noqa: E402
from test_homes import NeverAsked, as_forge, registry  # noqa: E402

# broker/tests: the Forgejo stand-in under that handler. Its own imports put broker/tests first on the path, where some
# modules have the names of ours (test_homes): so it comes after them, and the path is as it was once it is loaded.
_PATH = list(sys.path)
sys.path.append(os.path.join(ROOT, "broker", "tests"))
import test_forge_pr  # noqa: E402
sys.path[:] = _PATH

from agentlib import brokerclient, forgepulls, forgestarts, homes, planner, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

BROKER, BUSINESS, HOME, ROOM = "http://broker.lab:8080", "acme", "acme/agents", "acme/runs"
NUMBER = 100001                 # a moved repository's first number on the forge (agentlib/pullkeys.py FIRST)
CHAINS = json.dumps({"businesses": {BUSINESS: {"homes": [HOME], "room": ROOM, "kinds": ["work", "review"]}},
                     "files_url": "http://agent-broker.lab:8093/v1/run/files", "storage": {"endpoint": "http://storage.lab:9000", "bucket": "agent-runs-acme"}})


class Store:
    """The session store behind the broker's chains: refuses what sessions/chainrows.py `check` refuses, and answers a
    `begin` as its `_begin` does: `begun` the first time, `same` for the same ask, `asked_differently` for another."""

    def __init__(self):
        self.chains, self.asked = {}, []

    def __call__(self, method, path, business, body):
        assert (method, path, business) == ("POST", "/v1/chain", BUSINESS)
        ask = chainrows.check(json.loads(json.dumps(body)))
        assert ask is not None and ask["do"] == "begin", body
        self.asked.append(ask)
        mine = {k: ask[k] for k in ("home", "kind", "name", "words", "step", "else")}
        known = self.chains.setdefault(ask["start"], mine)
        if known != mine:
            return 200, {"schema": 1, "refused": "asked_differently"}
        return 200, {"schema": 1, "result": "same" if known is not mine else "begun"}


# What broker/broker.py's `forge_pr` route answers when `ForgeTokens.pr` gives no answer: these are refusals, anything else is unavailable.
REFUSED = ("off", "not_home", "not_engines", "not_default_branch", "draft", "not_onto_main", "not_from_working_copy", "key_names_another_branch",
           "open_pull", "absent", "not_official", "merged", "asked_of_lane", "closed_by_another", "timeline_full", "not_control", "changed")


class Broker:
    """The account broker: its own chain route for a start, and for a pull request's ask its own reader and handler, which ask
    the Forgejo stand-in of broker/tests/test_forge_pr.py (home `example-org/app`, its working copy `example-org-work/app`)."""

    def __init__(self, folder):
        self.store = Store()
        self.chain = runchain.RunChain(runchain.parse_chain_config(CHAINS, {BUSINESS}), self.store, lambda **_f: None)
        self.starts, self.pulls = [], []
        self.forge = test_forge_pr.Forge()
        self.forge.branches[test_forge_pr.WORK]["agent/issue-1"] = SHA          # the run pushed its branch to the working copy
        os.makedirs(os.path.join(folder, "example"))
        for name, value in (("username", test_forge_pr.ENGINE), ("password", "x" * 24)):      # the engine's forge account, as the broker reads it
            with open(os.path.join(folder, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.tokens = forgetokens.ForgeTokens({"example": test_forge_pr.test_forge_tokens.FORGE}, folder, http=self.forge)

    def post(self, broker, path, bearer, body=None, **_more):
        assert (broker, path) == (BROKER, forgestarts.START_ROUTE), path
        bearer()
        status, found = self.chain.start(BUSINESS, HOME, json.loads(json.dumps(body)))
        self.starts.append((body, status, found))
        return status, found

    def answer(self, request, max_bytes, timeout):
        assert request.full_url == BROKER + forgetokens.PR_ROUTE
        ask = forgetokens.read_pr(request.data)
        if ask is None:
            return 400, {"error": "bad_request"}
        self.pulls.append(ask)
        found, why = self.tokens.pr("example", f"{test_forge_pr.OWNER}/{ask['repo']}", ask)
        if found is None:
            return ((403 if why in ("off", "not_engines", "not_control") else 409), {"error": "refused", "reason": why}) if why in REFUSED else (503, {"error": "unavailable"})
        return 200, found


class Control(FakeGitHub):
    """The control repository, where a comment's id is its own, as on GitHub: a start line's key is made of it
    (agentlib/forgestarts.py `key_of`), so two lines with one id would be one start asked for twice."""

    def comment(self, owner, name, number, body):
        super().comment(owner, name, number, body)
        return {"id": 99 + len([entry for entry in self.log if entry[0] == "comment"]) - 1}


class OneTicketOnTheForge(unittest.TestCase):
    def setUp(self):
        self.forge = FakeGitHub()
        self.forge.add_repo("app")
        self.forge.add_issue("app", 1, labels=("agent-ready",), labeled_at=fx.ago(hours=3))
        self.cfg = dataclasses.replace(fx.cfg(), forge_runs={"app": ("work", "review")})
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.broker, self.dispatched = Broker(folder.name), Control()
        self.pulls = forgepulls.ForgePulls(BROKER, lambda _audience: "a.b.c", fx.ORG, answer=self.broker.answer, sleep=lambda _s: None)
        tokens = iter(f"token-{n}" for n in range(100))
        for patch in (mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER, "GITHUB_RUN_ID": "77"}),
                      mock.patch.object(brokerclient, "identity_token", side_effect=lambda _broker: next(tokens)),
                      mock.patch.object(brokerclient, "post", self.broker.post)):
            patch.start()
            self.addCleanup(patch.stop)

    def plan(self):
        """A tick's Plan: the repository read where projects.yml says it lives, GitHub failing the test if asked about it."""
        client = homes.ByHome(NeverAsked(busy(), "app"), as_forge(self.forge), registry(app="forge", web="github", **{fx.CONTROL: "github"}), fx.ORG)
        client._gh.org_repos = lambda org: list(self.forge.org_repos(org))
        place = forgestarts.Place(self.cfg, {"chains": [], "files": {"work": True, "review": True}})
        plan = planner.build_plan(self.cfg, client, NOW, 2, (), forge=place)
        mine = [a for a in plan["actions"] if a.get("repo") == "app"]
        return mine, {w["number"]: w for w in plan["waiting"] if w.get("repo") == "app"}

    def act(self, *actions):
        """Act's start of each action: the line on the control repository first, then the broker."""
        actor = act.Actor(self.cfg, self.forge, self.dispatched, "main")
        actor.run({"actions": list(actions), "active_runs": {"work": []}})
        self.assertEqual((actor.failed, self.dispatched.did("dispatch")), (0, []), "nothing failed, and GitHub started nothing")
        return actor

    def lines(self):
        """The Runs ledger's lines as the control repository holds them."""
        said = [entry[3] for entry in self.dispatched.log if entry[0] == "comment"]
        return [fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=1), id=99 + n) for n, body in enumerate(said)]

    maxDiff = None

    def test_a_ticket_goes_from_ready_to_the_forges_merge_lane(self):
        # Tick 1: the ticket is read on the forge and starts there.
        (work,), _ = self.plan()
        self.assertEqual((work["type"], work["issue"], work["mode"]), ("work", 1, "new"))
        self.act(work)
        (body, status, found), = self.broker.starts
        self.assertEqual((status, found), (200, {"schema": 1, "result": "begun"}))
        self.assertEqual((body["kind"], body["words"]["repo"], body["words"]["issue"]), ("work", "app", "1"))
        (line,) = forgestarts.lines(self.lines())
        self.assertEqual((line["start"], line["kind"], line["words"]), (body["start"], "work", body["words"]), "the line holds the whole request")
        (record,) = starts.records(self.lines())
        self.assertEqual(record["inputs"], starts.inputs_digest(body["words"]))
        # A later tick that asks again for the same line is the same run, not a second one.
        self.assertEqual(forgestarts.ask(BROKER, lambda: "again", line["start"], "work", line["words"]), "same")
        self.assertEqual(len(self.broker.store.chains), 1)

        # The run's own pull request, opened through the broker from the engine's branch.
        opened = self.pulls.open_pull(fx.ORG, "app", "agent/issue-1", "main", "Fix the parser", "Closes nothing by itself.\n", "run-77")
        self.assertEqual((opened["number"], opened["created"], self.broker.pulls[-1]["action"]), (NUMBER, True, "open"))
        (there,) = self.broker.forge.pulls
        self.assertEqual((there["user"]["login"], there["head"]["repo"]["full_name"], there["head"]["ref"]), (test_forge_pr.ENGINE, test_forge_pr.WORK, "agent/issue-1"),
                         "the engine's account opened it from the working copy")
        self.assertEqual(self.pulls.open_pull(fx.ORG, "app", "agent/issue-1", "main", "Fix the parser", "Again.\n", "run-77")["created"], False, "one key, one pull request")
        self.forge.items["app"].append(fx.pr_item(NUMBER, ("agent",), BOT))
        self.forge.pulls[("app", NUMBER)] = {**fx.pull(NUMBER, 1, created=fx.ago(hours=2))}
        self.forge.branch_pulls[("app", "agent/issue-1")] = [self.forge.pulls[("app", NUMBER)]]
        self.forge.checks[("app", "main")] = [fx.check("lab-pull / test (push)")]

        # Tick 2: its checks are running; nothing starts and it waits for them.
        self.forge.checks[("app", SHA)] = [fx.check("lab-pull / test (pull_request)", status="in_progress", conclusion=None)]
        did, held = self.plan()
        self.assertEqual((did, held[NUMBER]["kind"]), ([], "checks"))

        # Tick 3: green, so its review starts on the forge too.
        self.forge.checks[("app", SHA)] = [fx.check("lab-pull / test (pull_request)")]
        (review,), _ = self.plan()
        self.assertEqual((review["type"], review["pr"], review["sha"]), ("review", NUMBER, SHA))
        self.act(review)
        self.assertEqual([(s[0]["kind"], s[2]["result"]) for s in self.broker.starts], [("work", "begun"), ("work", "same"), ("review", "begun")])

        # Approved: Act hands exactly that head to the forge's merge lane, and writes down what is landing once.
        actor = act.Actor(self.cfg, self.forge, self.dispatched, "main")
        writer = as_forge(self.forge, land=lambda _self, *args: self.pulls.land(*args))
        actor.land(writer, {**review, "why": "approved"}, "Issue #1: approved with low risk.", "landing record")
        self.assertEqual(self.broker.pulls[-1], {"schema": 1, "action": "land", "repo": "app", "number": NUMBER, "head": SHA, "approval": "Issue #1: approved with low risk."})
        self.assertIn("landing record", [entry[3] for entry in self.forge.log if entry[0] == "comment"])
        (approval,) = there["reviews"]
        self.assertEqual((approval["user"]["login"], approval["state"], approval["commit_id"]), ("ghost-reviewer", "APPROVED", SHA), "the lane is asked by the reviewer's approval at that head")
        self.assertEqual(self.pulls.land(fx.ORG, "app", NUMBER, SHA, "again"), "asked_already")

    def test_a_stand_in_refuses_what_the_broker_refuses(self):
        good = {"schema": 1, "start": "st-" + "a" * 32, "kind": "work", "name": "work app#1", "words": {"repo": "app"}}
        self.assertEqual(self.broker.chain.start(BUSINESS, HOME, good)[0], 200)
        self.assertEqual(self.broker.chain.start(BUSINESS, HOME, {**good, "words": {"repo": "other"}}), (409, {"error": "asked_differently"}))
        self.assertEqual(self.broker.chain.start(BUSINESS, HOME, {**good, "kind": "schedule"}), (409, {"error": "not_there"}), "a kind this lab doesn't start")
        self.assertEqual(self.broker.chain.start(BUSINESS, "acme/other", good), (409, {"error": "not_there"}), "another control repository")
        self.assertEqual(self.broker.chain.start(BUSINESS, HOME, {**good, "start": "1"}), runchain.BAD)
        with self.assertRaises(forgepulls.GitHubError):
            self.pulls.land(fx.ORG, "app", NUMBER, "not a commit", "x")
        # The handler refuses, on what the forge holds: no such pull request, another base, a branch never pushed, another head,
        # and an approval the forge does not count.
        with self.assertRaisesRegex(forgepulls.GitHubError, "absent"):
            self.pulls.land(fx.ORG, "app", NUMBER, SHA, "x")
        with self.assertRaisesRegex(forgepulls.GitHubError, "not_default_branch"):
            self.pulls.open_pull(fx.ORG, "app", "agent/issue-1", "other", "t", "x\n", "run-1")
        self.assertEqual(self.pulls.open_pull(fx.ORG, "app", "agent/issue-9", "main", "t", "x\n", "run-2"), {"number": 0, "created": False, "state": "absent"})
        self.assertEqual(self.pulls.open_pull(fx.ORG, "app", "agent/issue-1", "main", "t", "x\n", "run-3")["number"], NUMBER)
        self.assertEqual(self.pulls.land(fx.ORG, "app", NUMBER, "b" * 40, "x"), "moved")
        self.broker.forge.approvers = set()
        with self.assertRaisesRegex(forgepulls.GitHubError, "not_official"):
            self.pulls.land(fx.ORG, "app", NUMBER, SHA, "x")
        with self.assertRaises(forgepulls.GitHubError):
            self.pulls.land("someone-else", "app", NUMBER, SHA, "x")


if __name__ == "__main__":
    unittest.main()
