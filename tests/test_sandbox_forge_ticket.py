"""The sandbox's regression run: one ticket of a repository that lives on the lab forge goes from ready to landed with GitHub
out of reach (ticket 6607, control#6954; company rule CR-203: "with GitHub unreachable, a ghost's change still starts, merges
and reaches the lab"; docs/forge-main.md).

The stages, as the forge's tick, the run and the merge lane go through them:

  1. Start: the tick's Plan reads the ticket on the forge, Act writes its start line to the session store (the Runs ledger
     lives there alone) and asks the account broker for the run.
  2. Pull request: the run opens it through the broker, from the working copy.
  3. Checks: the Plan waits while they run, and starts the review once they are green.
  4. Review: Act starts it on the forge and writes its line to the store.
  5. Merge: Act hands the approved head to the forge's merge lane, and the lane lands that very commit on the forge's main.

GitHub is out of reach the whole time, and every way to it fails the test:

  * GitHub's API: every client's request (`agentlib/github.py` `GitHub._open`) is recorded and refused, as a GitHub that
    does not answer refuses it; the test names the stage that asked.
  * GitHub's git: the merge lane's copy of GitHub is moved away, as `World.github_away` of mergequeue/tests/test_forge_main.py
    moves it, before the ticket starts and until it has landed; every git transfer to it is recorded with its stage.
  * GitHub's list of the repositories: the Plan's client is the forge tick's `alone` one, which takes the list from
    projects.yml and the forge; a Plan that asks GitHub for it is recorded like any other request.

The stand-ins are the ones the forge layer's own tests hold to the real thing: the broker's start route and the store's rule
(tests/test_forge_ticket_run.py `Broker`, `Store`), the broker's pull-request handler in front of the Forgejo stand-in of
broker/tests/test_forge_pr.py, and the merge lane with real git and the Forgejo 15.0.13 answers of
mergequeue/tests/test_forge_main.py. The ledger store below refuses what tests/test_ledger_write.py's store refuses: a key
it holds with another text, and a line written under an interval that is not the one in force.

Run: python3 -m unittest discover -s tests -p test_sandbox_forge_ticket.py -v
"""

import dataclasses
import importlib.util
import os
import re
import sys
import unittest
import urllib.parse
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_forge_ticket_run as run
from fake_github import NOW
from test_homes import as_forge, registry

from agentlib import brokerclient, forgestarts, github, homes, ledgerstore, ledgerwrite, markers, planner, projects, runtime, starts
from agentlib.github import ACTIONS_BOT, GitHubError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The merge lane's tests, with their World: mergequeue/ has modules of its own, so they come after ours on the path. A
# business's copy of the engine has no merge queue (tests/make_copy.py carries only what a take carries), so there the
# stages that need the lane are skipped, as tests/test_control_paths.py skips its own; here an import that fails fails.
LANE_TESTS = os.path.join(ROOT, "mergequeue", "tests")
NO_LANE = "a business's copy has no merge queue"
lane = None
if os.path.isdir(LANE_TESTS):
    _PATH = list(sys.path)
    sys.path.append(LANE_TESTS)
    import test_forge_main as lane  # noqa: E402
    sys.path[:] = _PATH
# The session store's own check of a ledger write (sessions/sessions.py `check_ledger_lines`), loaded by its path: a folder
# of the same name is beside this repository's root.
_SPEC = importlib.util.spec_from_file_location("store_sessions", os.path.join(ROOT, "sessions", "sessions.py"))
store = sys.modules["store_sessions"] = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(store)

DONE = "Sandbox run completed successfully"
# The ledgers' move to the store, a month before the run: since then the store alone holds them.
MOVED = NOW - timedelta(days=30)
SPANS = [{"source": "github", "from": None, "to": markers.iso(MOVED)}, {"source": "store", "from": markers.iso(MOVED), "to": None}]


def refused_by_github(stage_of):
    """GitHub's API out of reach: every request any client sends is recorded with the stage that sent it, and refused as a
    GitHub that gives no answer refuses it (status 0, as agentlib/github.py's own client says of one)."""
    asked = []

    def opened(client, method, url, *_args, **_kwargs):
        path = urllib.parse.urlsplit(url).path
        asked.append((stage_of(), method, path))
        raise GitHubError(0, method, path, "github unreachable")
    return asked, opened


class Ledgers:
    """The session store's ledgers behind the broker's two write routes, and what the tick's fetch step hands a Plan
    (agentlib/ledgerwrite.py `_send`; tests/test_ledgers_on_the_forge.py `part` for the fetched shape). Every ledger has
    been the store's alone since MOVED. It refuses what the real ones refuse:

      * the broker's own check of the body, as broker/broker.py does it: `sessions_ledger_write` for WRITE_ROUTE
        (exactly schema, ledger, lines and interval; a ledger name LEDGER_NAME_RE takes; lines, or none with no interval;
        an interval of `dual` or `store` from a whole-second UTC time), `sessions_ledger` for TICK_ROUTE (schema 1, a
        ledger name, a list of lines, no writer or repository of the body's own). Either refused: 400 bad request.
      * the store's own check of every field, sessions/sessions.py `check_ledger_lines` itself, run on the body with the
        writer the broker stamps from the forge tick's identity token. A batch it refuses whole is the store's 400; a line
        it refuses is `refused` with its reason.
      * what the store's `keep_ledger_lines` says of a line it keeps: one key once (`duplicate`, `differs`), and a line
        written under an interval that is not the one in force is `source_moved`."""

    WRITER = {"workflow": "tick.yml", "run": 77, "place": "forge", "repository": None}     # the broker's stamp (`_ledger_writer`)
    BAD = (400, {"error": "bad request"})                                                      # broker/broker.py BAD_FEED

    def __init__(self):
        self.kept = {}          # ledger -> {key: line}

    @staticmethod
    def broker_refuses(path, body):
        """broker/broker.py's check of a write body, before it relays anything to the store."""
        if not isinstance(body, dict) or body.get("schema") != 1 or not (isinstance(body.get("ledger"), str) and store.LEDGER_NAME_RE.fullmatch(body["ledger"])):
            return True
        if path == ledgerwrite.TICK_ROUTE:
            return "writer" in body or "repository" in body or not isinstance(body.get("lines"), list)
        interval = body.get("interval")
        asks = body.get("lines") == [] and interval is None
        return set(body) != {"schema", "ledger", "lines", "interval"} or not (
            asks or (isinstance(body["lines"], list) and body["lines"] and isinstance(interval, dict) and set(interval) == {"source", "from"}
                     and interval.get("source") in ("dual", "store") and isinstance(interval.get("from"), str)
                     and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", interval["from"])))

    def post(self, path, body):
        if path not in (ledgerwrite.WRITE_ROUTE, ledgerwrite.TICK_ROUTE):
            return 404, {"error": "not found"}
        if self.broker_refuses(path, body):
            return self.BAD
        batch = store.check_ledger_lines({**body, "writer": dict(self.WRITER)}, now=NOW)
        if batch is None:
            return self.BAD
        name, interval = batch["ledger"], body.get("interval")
        held, results = self.kept.setdefault(name, {}), []
        sent = {line["key"]: line for line in body["lines"]}
        for line in batch["lines"]:
            old = held.get(line["key"])
            if line.get("error"):
                results.append({"key": line["key"], "result": "refused", "why": line["error"]})
            elif old is not None:
                results.append({"key": line["key"], "result": "duplicate" if old["body"] == line["body"] else "differs", "seq": old["seq"]})
            elif interval != {"source": SPANS[-1]["source"], "from": SPANS[-1]["from"]}:
                results.append({"key": line["key"], "result": "refused", "why": "source_moved"})
            else:
                seq = sum(len(lines) for lines in self.kept.values()) + 1
                held[line["key"]] = {**sent[line["key"]], "seq": seq, "direct": True, "comment_id": ledgerstore.DIRECT_ID_BASE + seq, "mirror_issue": None,
                                     "writer": {"workflow": "tick.yml", "run": 77, "place": "forge"}}
                results.append({"key": line["key"], "result": "kept", "seq": seq})
        return 200, {"schema": 1, "ledger": name, "results": results, "interval": {"source": SPANS[-1]["source"], "from": SPANS[-1]["from"]},
                     "sources": [dict(span) for span in SPANS]}

    def fetched(self, now):
        """What the tick's ledgers step fetched from the store for its Plan: every ledger, whole."""
        out = {}
        for name in ledgerstore.REGISTRY:
            months = ledgerstore.months_back(now, ledgerstore.months_of(name))
            lines = [line for line in self.kept.get(name, {}).values() if line["month"] in months]
            ends = name in ledgerstore.EDIT_SENSITIVE
            out[name] = {"schema": 1, "ledger": name, "months": months, "fetched_at": markers.iso(now), "lines": lines, "sources": [dict(span) for span in SPANS],
                         "complete": {"at": markers.iso(now), "watermark": 0, "months": months, "refused": [], **({"edits": months} if ends else {})},
                         **({"revokes": []} if ends else {})}
        return out

    def comments(self, name):
        """A ledger's lines as its readers take them: a store's line in a comment's shape, with its key (forgestarts.py `key_of`)."""
        return [{**fx.comment(line["body"], user=ACTIONS_BOT, at=fx.ago(minutes=1), id=line["comment_id"]), "key": line["key"]}
                for line in self.kept.get(name, {}).values()]


class TheSandboxRun(run.OneTicketOnTheForge):
    """One ticket, start to landing, on the forge alone."""

    # The forge-layer test this run builds on is run by itself in its own file.
    test_a_ticket_goes_from_ready_to_the_forges_merge_lane = None
    test_a_stand_in_refuses_what_the_broker_refuses = None

    def setUp(self):
        super().setUp()
        self.stage = "setup"
        self.asked, opened = refused_by_github(lambda: self.stage)
        self.ledgers = Ledgers()
        broker_post = self.broker.post

        def post(broker, path, bearer, body=None, **more):
            if path in (ledgerwrite.WRITE_ROUTE, ledgerwrite.TICK_ROUTE):
                bearer()
                return self.ledgers.post(path, body)
            return broker_post(broker, path, bearer, body, **more)

        for patch in (mock.patch.object(github.GitHub, "_open", opened), mock.patch.object(github.NoGitHub, "_open", opened), mock.patch.object(brokerclient, "post", post),
                      mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.lab",
                                                   "GITHUB_WORKFLOW_REF": f"{fx.ORG}/{fx.CONTROL}/.forgejo/workflows/tick.yml@refs/heads/main"}),
                      mock.patch.object(ledgerwrite, "_IDENTITY", [lambda _broker: "a.b.c"]), mock.patch.object(ledgerwrite.time, "sleep"),
                      mock.patch.object(runtime, "now", lambda: NOW)):
            patch.start()
            self.addCleanup(patch.stop)
        for known in (ledgerwrite._KNOWN, ledgerwrite._TOLD):
            known.clear()
            self.addCleanup(known.clear)
        ledgerwrite._DOWN[0] = None
        # Every ledger is the store's; the control repository and the ticket's repository both live on the forge.
        self.cfg = dataclasses.replace(self.cfg, ledger_sources={name: "store" for name in ledgerstore.REGISTRY})
        self.dispatched = github.NoGitHub("github unreachable")
        self.alone = True
        self.where = registry(app="forge", **{fx.CONTROL: "forge"})
        self.forge = as_forge(self.forge, state_list=lambda gh, owner, repo, label: gh.issues(owner, repo, labels=label, state="all"),
                              lives_on_forge=lambda gh, repo: projects.home(self.where, repo) == "forge")

    def github(self):
        """The GitHub client a tick on the forge holds: one that is out of reach."""
        return github.NoGitHub("github unreachable")

    def plan(self):
        """The forge tick's Plan, with the ledgers the store holds and GitHub out of reach."""
        client = homes.ByHome(self.github(), self.forge, self.where, fx.ORG)
        # As the forge's tick makes it (scripts/plan.py, agentlib/homes.py `by_home(..., alone=True)`): nothing worked on lives at
        # GitHub, so the repositories are projects.yml's, each as the forge describes it (`ByHome._all_here`), and GitHub is
        # not asked for its list. `self.alone` is False only where a test has the Plan ask GitHub for the list on purpose.
        client.alone = self.alone
        place = forgestarts.Place(self.cfg, {"chains": [], "files": {"work": True, "review": True}})
        plan = planner.build_plan(self.cfg, client, NOW, 2, (), forge=place, ledgers_store=self.ledgers.fetched(NOW))
        self.assertEqual([w for w in plan["warnings"] if "LEDGER" in w.upper() or "GitHub" in w], [], "every ledger was read from the store")
        mine = [a for a in plan["actions"] if a.get("repo") == "app"]
        return mine, {w["number"]: w for w in plan["waiting"] if w.get("repo") == "app"}

    def actor(self):
        """Act as scripts/act.py `main` makes it on the forge: a writer that says which repositories it writes on the forge
        (agentlib/homes.py `on_forge`), the registry beside it, and a control client with no way to GitHub."""
        actor = run.act.Actor(self.cfg, self.forge, self.dispatched, "main")
        actor.homes = self.where
        return actor

    def act(self, *actions):
        actor = self.actor()
        said = []
        actor.say = said.append
        actor.run({"actions": list(actions), "active_runs": {"work": []}})
        self.assertEqual(actor.failed, 0, f"nothing failed: {said}")
        return actor

    def lines(self):
        return self.ledgers.comments("runs")

    def no_github(self):
        self.assertEqual(self.asked, [], "a stage asked GitHub")

    def a_ticket(self, world):
        """Stages 1 to 4, and Act's half of stage 5. The run's branch is the change the merge lane's forge holds (`world`)."""
        head = world.change(run.NUMBER, {"notes.py": "print('fixed')\n"}, approve=False, base=world.moved)
        self.broker.forge.branches[run.test_forge_pr.WORK]["agent/issue-1"] = head

        self.stage = "start"
        (work,), _ = self.plan()
        self.assertEqual((work["type"], work["issue"], work["mode"]), ("work", 1, "new"))
        self.act(work)
        (body, status, found), = self.broker.starts
        self.assertEqual((status, found["result"], body["kind"], body["words"]["repo"]), (200, "begun", "work", "app"))
        (line,) = forgestarts.lines(self.lines())
        self.assertEqual(line["start"], body["start"], "the start line is in the store")
        self.assertEqual(len(starts.records(self.lines())), 1)
        self.no_github()

        self.stage = "pull request"
        opened = self.pulls.open_pull(fx.ORG, "app", "agent/issue-1", "main", "Fix the notes", "Fixes the notes.\n", "run-77")
        self.assertEqual((opened["number"], opened["created"]), (run.NUMBER, True))
        (there,) = self.broker.forge.pulls
        self.assertEqual((there["user"]["login"], there["head"]["ref"]), (run.test_forge_pr.ENGINE, "agent/issue-1"))
        self.forge.items["app"].append(fx.pr_item(run.NUMBER, ("agent",), fx.BOT))
        self.forge.pulls[("app", run.NUMBER)] = fx.pull(run.NUMBER, 1, sha=head, created=fx.ago(hours=2))
        self.forge.branch_pulls[("app", "agent/issue-1")] = [self.forge.pulls[("app", run.NUMBER)]]
        # The head commit as the forge's API gives it (a real Forgejo has every pushed commit; the stand-in 404s one it lacks).
        self.forge.commits[("app", head)] = {"sha": head, "commit": {"committer": {"date": fx.ago(hours=2)}, "author": {"date": fx.ago(hours=2)}, "message": "work"}}
        self.forge.checks[("app", "main")] = [fx.check("lab-pull / test (push)")]
        self.no_github()

        self.stage = "checks"
        self.forge.checks[("app", head)] = [fx.check("lab-pull / test (pull_request)", status="in_progress", conclusion=None)]
        did, held = self.plan()
        self.assertEqual((did, held[run.NUMBER]["kind"]), ([], "checks"))
        self.forge.checks[("app", head)] = [fx.check("lab-pull / test (pull_request)")]
        self.no_github()

        self.stage = "review"
        (review,), _ = self.plan()
        self.assertEqual((review["type"], review["pr"], review["sha"]), ("review", run.NUMBER, head))
        self.act(review)
        self.assertEqual([(s[0]["kind"], s[2]["result"]) for s in self.broker.starts], [("work", "begun"), ("review", "begun")])
        self.assertEqual(len(forgestarts.lines(self.lines())), 2, "both start lines are in the store")
        self.no_github()

        self.stage = "merge"
        actor = self.actor()
        writer = as_forge(self.forge, land=lambda _gh, *args: self.pulls.land(*args))
        actor.land(writer, {**review, "why": "approved"}, "Issue #1: approved with low risk.", "landing record")
        self.assertEqual(self.broker.pulls[-1], {"schema": 1, "action": "land", "repo": "app", "number": run.NUMBER, "head": head, "approval": "Issue #1: approved with low risk."})
        (approval,) = there["reviews"]
        self.assertEqual((approval["user"]["login"], approval["state"], approval["commit_id"]), ("ghost-reviewer", "APPROVED", head))
        return head, approval

    def lands(self, world, head, approval):
        """The merge lane's half of stage 5: the approval the broker made on the forge, of that head, is what it lands on."""
        world.pulls[run.NUMBER]["reviews"].append({**approval, "official": True, "stale": False, "dismissed": False, "id": 1,
                                                   "submitted_at": "2026-12-22T10:00:00"})
        said = world.run(3)
        self.assertIn("landed", said, world.log())
        landed = world.main()
        self.assertEqual(lane.sh(world.home, "rev-parse", f"{landed}^"), world.moved)
        self.assertEqual(lane.sh(world.home, "show", f"{landed}:notes.py"), "print('fixed')")
        self.assertIn(f"Lab-PR: forge:app!{run.NUMBER}", lane.sh(world.home, "log", "-1", "--format=%B", landed))
        self.assertIn(head, lane.sh(world.home, "log", "-1", "--format=%B", landed), "the landed commit names the reviewed one")
        return landed

    def world(self):
        """The merge lane's forge, for a repository that has moved: its landings have begun. The very first landing after a
        move reads GitHub's main once, by design, so that no commit GitHub alone has is left behind (mergequeue/forge_main.py
        `first_one`); after it GitHub is never asked again. The sandbox's repositories moved before this run, so that first
        landing is behind it here too, made while GitHub could still be read."""
        holder = unittest.TestCase()
        world = lane.World(holder)
        self.addCleanup(holder.doCleanups)
        world.change(7, {"moved.txt": "the move\n"})
        self.assertEqual(world.run(3)[-2:], ["landed", "nothing to land"], world.log())
        world.moved = world.main()
        lane.sh(world.work, "fetch", "-q", world.home, "main")         # the writer's clone has main as it is now
        self.github_away(world)
        return world

    def github_away(self, world):
        """GitHub's git out of reach from here to the end of the test, for every stage: its copy is moved away
        (`World.github_away`), and every git transfer to it is recorded with the stage that made it. Each one the lane makes
        takes GitHub's login first (mergequeue/forge_main.py `GITHUB_ENV`: `first_one`'s fetch, the default branch's
        `ls-remote`), so that is where it is caught."""
        given = lane.fm.GITHUB_ENV

        def to_github(*args, **kwargs):
            self.asked.append((self.stage, "git", world.to_github))
            return given(*args, **kwargs)
        patch = mock.patch.object(lane.fm, "GITHUB_ENV", to_github)
        patch.start()
        self.addCleanup(patch.stop)
        here, away = os.path.join(world.root, "github"), os.path.join(world.root, "github-away")      # as World.github_away moves it
        os.rename(here, away)

        def back():
            if os.path.exists(away):
                os.rename(away, here)
        world.back = back
        self.addCleanup(back)
        world.to_github = f"{lane.fm.GITHUB}/{world.lane.repo}.git"
        self.assertFalse(os.path.exists(world.github))

    @unittest.skipUnless(lane, NO_LANE)
    def test_a_ticket_goes_from_ready_to_landed_on_the_forge_with_github_unavailable(self):
        world = self.world()
        self.assertFalse(os.path.exists(world.github), "GitHub's git is away before the ticket starts")
        head, approval = self.a_ticket(world)
        self.assertFalse(os.path.exists(world.github), "and stays away through every stage")
        self.no_github()
        self.lands(world, head, approval)
        self.no_github()
        world.back()
        self.assertEqual(world.main(world.github), world.start, "GitHub was given nothing: its copy is the copier's, not the lane's")
        print(DONE)

    @unittest.skipUnless(lane, NO_LANE)
    def test_a_stage_that_depends_on_github_fails_the_run(self):
        """The run's guard itself: a stage that needs GitHub makes the run fail, and names the stage."""
        # Any client's request to GitHub is recorded with its stage, and refused.
        self.stage = "review"
        with self.assertRaises(GitHubError):
            github.GitHub("t").pull(fx.ORG, "app", run.NUMBER)
        self.assertEqual(self.asked, [("review", "GET", f"/repos/{fx.ORG}/app/pulls/{run.NUMBER}")])
        with self.assertRaisesRegex(AssertionError, "a stage asked GitHub"):
            self.no_github()
        self.asked.clear()

        # A start whose Runs line is GitHub's comment, as before the ledgers moved: the run fails at its start, naming it.
        self.cfg = dataclasses.replace(self.cfg, ledger_sources={name: "store" for name in ledgerstore.REGISTRY if name != "runs"})
        with self.assertRaises(AssertionError):
            self.a_ticket(self.world())
        self.assertIn("start", {stage for stage, _method, _path in self.asked}, self.asked)

    @unittest.skipUnless(lane, NO_LANE)
    def test_a_landing_that_needs_github_fails_the_run(self):
        """A merge lane that must read GitHub to land (here: its first landing after a move, mergequeue/forge_main.py
        `first_one`) lands nothing with GitHub away, and the run fails at its merge."""
        holder = unittest.TestCase()
        world = lane.World(holder)
        self.addCleanup(holder.doCleanups)
        head = world.change(run.NUMBER, {"notes.py": "print('fixed')\n"}, approve=False)
        world.moved = world.start
        self.github_away(world)
        approval = {"user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": head}
        self.stage = "merge"
        with self.assertRaisesRegex(AssertionError, "'landed' not found"):
            self.lands(world, head, approval)
        self.assertIn("needs GitHub's main read once", world.log())
        self.assertEqual(world.main(), world.start, "nothing landed")
        self.assertIn(("merge", "git", world.to_github), self.asked, "the git transfer is named with its stage")
        with self.assertRaisesRegex(AssertionError, "a stage asked GitHub"):
            self.no_github()

    @unittest.skipUnless(lane, NO_LANE)
    def test_a_git_transfer_to_github_before_the_merge_fails_the_run(self):
        """GitHub's git is away from the start, not only for the merge: a stage before it that reaches GitHub's copy
        (here the lane's own read of GitHub's main, as the pull-request stage would make it) is caught and named."""
        world = self.world()
        self.stage = "pull request"
        with self.assertRaises(lane.fm.GitError):
            world.lane.github_main()
        self.assertEqual(self.asked, [("pull request", "git", world.to_github)])
        with self.assertRaisesRegex(AssertionError, "a stage asked GitHub"):
            self.no_github()

    def test_a_repository_list_from_github_fails_the_run(self):
        """A Plan that asks GitHub for the organisation's repositories (a client that is not the forge tick's `alone` one)
        is caught at its stage: GitHub's answer is refused, and the request is named."""
        self.alone = False
        self.stage = "start"
        try:
            self.plan()
        except (AssertionError, GitHubError, ValueError):
            pass            # whatever the Plan makes of a refused list, the request itself is what fails the run
        self.assertIn(("start", "GET", f"/orgs/{fx.ORG}/repos"), self.asked, self.asked)
        with self.assertRaisesRegex(AssertionError, "a stage asked GitHub"):
            self.no_github()

    def test_the_ledger_store_refuses_what_the_real_one_refuses(self):
        """The broker's check of the body (broker/broker.py `sessions_ledger_write`, `sessions_ledger`), the store's own of
        every field (sessions/sessions.py `check_ledger_lines`, run here), and its keeping (`keep_ledger_lines`)."""
        line = {"key": "st-" + "a" * 32, "month": NOW.strftime("%Y-%m"), "author": ACTIONS_BOT, "at": markers.iso(NOW),
                "body": "<!-- agent-nothing card=app#7 run=77 -->\nnothing to do"}
        now = {"source": "store", "from": markers.iso(MOVED)}

        def write(lines, interval=now, route=ledgerwrite.WRITE_ROUTE, **more):
            return self.ledgers.post(route, {"schema": 1, "ledger": "runs", "lines": lines, "interval": interval, **more})

        def result(*args, **more):
            status, answer = write(*args, **more)
            self.assertEqual(status, 200, answer)
            return answer["results"][0]

        self.assertEqual(result([line])["result"], "kept")
        self.assertEqual(result([line])["result"], "duplicate")
        self.assertEqual(result([{**line, "body": line["body"] + " again"}])["result"], "differs")
        other = {**line, "key": "st-" + "b" * 32}
        self.assertEqual(result([other], {"source": "dual", "from": markers.iso(MOVED)}), {"key": other["key"], "result": "refused", "why": "source_moved"})
        self.assertEqual(result([other], route=ledgerwrite.TICK_ROUTE), {"key": other["key"], "result": "kept", "seq": 2}, "the tick's route takes the same body")

        # Lines the store refuses one by one, with its own reason.
        for changed, why in (({"author": "someone else"}, "not_direct"), ({"month": "2026-13"}, "bad_month"), ({"at": "yesterday"}, "bad_time"),
                             ({"body": ""}, "bad_body"), ({"body": "<!-- agent-nothing card=app#7 run=78 -->"}, "wrong_writer")):
            with self.subTest(why=why):
                self.assertEqual(result([{**line, "key": "st-" + "c" * 32, **changed}]), {"key": "st-" + "c" * 32, "result": "refused", "why": why})
        # Bodies refused whole: by the broker or by the store's check. Nothing of them is kept.
        kept = {name: dict(lines) for name, lines in self.ledgers.kept.items()}
        bad = [("no lines", write([], interval=now)),
               ("not an object", self.ledgers.post(ledgerwrite.WRITE_ROUTE, ["runs"])),
               ("no schema", self.ledgers.post(ledgerwrite.WRITE_ROUTE, {"ledger": "runs", "lines": [line], "interval": now})),
               ("a field of its own", write([line], writer={"workflow": "tick.yml", "run": 1})),
               ("a ledger's name the broker takes no line of", self.ledgers.post(ledgerwrite.WRITE_ROUTE, {"schema": 1, "ledger": "No-such", "lines": [line], "interval": now})),
               ("an interval with no time", write([line], {"source": "store", "from": None})),
               ("an interval of GitHub", write([line], {"source": "github", "from": markers.iso(MOVED)})),
               ("lines that are not a list", write("x")),
               ("a line with a field the store doesn't know", write([{**line, "extra": 1}])),
               ("a line with a key the store doesn't take", write([{**line, "key": "x"}])),
               ("a line that is not an object", write(["x"])),
               ("the tick's route with a writer", self.ledgers.post(ledgerwrite.TICK_ROUTE, {"schema": 1, "ledger": "runs", "lines": [line], "writer": {}}))]
        for what, answer in bad:
            with self.subTest(what=what):
                self.assertEqual(answer, (400, {"error": "bad request"}))
        self.assertEqual(self.ledgers.kept, kept)
        self.assertEqual(self.ledgers.post("/v1/sessions/other", {"schema": 1, "ledger": "runs", "lines": [line], "interval": now})[0], 404, "a route the broker doesn't serve")


if __name__ == "__main__":
    unittest.main()
