"""Plan's reads asked a few at a time (agentlib/readahead.py): the same
questions, answers, order and counts as one after another, and a failure
stops it and is met as before."""

import concurrent.futures
import json
import re
import threading
import time
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub

from agentlib import ledgerread, planner, readahead
from agentlib.github import GitHubError, RateLimited


class Counting:
    """A client whose `pull` takes a little time, counting each question."""

    def __init__(self, fail=None, slow=0.02):
        self.asked, self.lock, self.fail, self.slow = [], threading.Lock(), dict(fail or {}), slow
        self.exhausted = None

    def pull(self, owner, name, number):
        time.sleep(self.slow)
        with self.lock:
            self.asked.append(number)
        if number in self.fail:
            raise self.fail.pop(number)
        return {"number": number}


class Unit(unittest.TestCase):
    def test_each_question_once_and_its_own_answer(self):
        gh = Counting()
        ahead = readahead.ReadAhead(gh)
        for n in range(1, 9):
            ahead.ask("pull", "o", "app", n)
            ahead.ask("pull", "o", "app", n)                  # asked again: still once
        self.assertEqual([ahead.answer("pull", "o", "app", n)["number"] for n in range(1, 9)], list(range(1, 9)))
        ahead.close()
        self.assertEqual(sorted(gh.asked), list(range(1, 9)), "each once, none twice")
        self.assertEqual((ahead.asked, ahead.taken), (8, 8))

    def test_one_not_asked_ahead_is_asked_by_the_code_itself(self):
        gh = Counting()
        ahead = readahead.ReadAhead(gh)
        self.assertEqual(ahead.answer("pull", "o", "app", 5), {"number": 5})
        ahead.close()
        self.assertEqual(gh.asked, [5])

    def test_a_failure_is_not_kept_stops_it_and_is_met_by_the_code_as_before(self):
        refused = GitHubError(403, "GET", "repos/o/app/pulls/2", "Resource not accessible")
        gh = Counting(fail={2: refused})
        ahead = readahead.ReadAhead(gh, workers=1)
        for n in (1, 2, 3, 4):
            ahead.ask("pull", "o", "app", n)
        self.assertEqual(ahead.answer("pull", "o", "app", 1), {"number": 1})
        with self.assertRaises(GitHubError) as caught:
            ahead.answer("pull", "o", "app", 2)
        self.assertIs(caught.exception, refused, "the code meets the refusal as its own answer, asked once")
        self.assertEqual(gh.asked.count(2), 1)
        self.assertIs(ahead.stopped, refused)
        self.assertEqual(ahead.answer("pull", "o", "app", 2), {"number": 2}, "never kept: a later ask goes to GitHub again")
        ahead.ask("pull", "o", "app", 9)
        self.assertNotIn(9, gh.asked, "nothing more is asked ahead")
        ahead.close()

    def test_a_client_that_ran_out_is_asked_nothing_ahead(self):
        gh = Counting()
        gh.exhausted = RateLimited(403, "GET", "repos/o/app/pulls/1", "rate limit", time.time() + 60)
        ahead = readahead.ReadAhead(gh)
        ahead.ask("pull", "o", "app", 1)
        ahead.close()
        self.assertEqual((gh.asked, ahead.asked), ([], 0))

    def test_only_the_reads_it_is_for(self):
        with self.assertRaises(ValueError):
            readahead.ReadAhead(Counting()).ask("comment", "o", "app", 1, "x")


class SilentGitHub(unittest.TestCase):
    def test_a_github_that_does_not_answer_is_given_up_on_once(self):
        gone = GitHubError(0, "GET", "repos/o/app/pulls/1", "no answer")
        gh = Counting(fail={n: gone for n in range(1, 5)}, slow=0.05)
        ahead = readahead.ReadAhead(gh)
        for n in range(1, 5):
            ahead.ask("pull", "o", "app", n)
        with self.assertRaises(GitHubError):
            ahead.answer("pull", "o", "app", 1)
        ahead.close()
        self.assertLessEqual(len(gh.asked), 4, "each asked at most once, the code asked nothing again")


class SamePlan(unittest.TestCase):
    """A parallel plan and a serial one, from the same answers: the same plan, the same questions."""

    def world(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        for n, (issue, sha) in enumerate([(7, fx.SHA), (8, fx.SHA2), (9, fx.SHA), (10, fx.SHA2), (11, fx.SHA), (12, fx.SHA2)], start=20):
            gh.add_issue("app", issue, labels=("agent-ready",))
            gh.add_pull("app", n, issue, sha=sha, mergeable=(n % 3 != 0))
        gh.checks[("app", fx.SHA)] = [fx.check(conclusion="success")]
        gh.checks[("app", fx.SHA2)] = [fx.check(conclusion="failure")]
        return gh

    def plan(self, workers):
        gh = self.world()
        asked, real = [], gh.pull

        def pull(owner, name, number):
            asked.append(("pull", name, number))
            return real(owner, name, number)
        gh.pull = pull
        with mock.patch.object(readahead, "WORKERS", workers):
            made = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, ())
        return json.dumps(made, sort_keys=True, default=str), sorted(asked), gh.calls

    def test_the_same_plan_and_the_same_questions(self):
        serial, serial_asked, serial_calls = self.plan(1)
        parallel, parallel_asked, parallel_calls = self.plan(readahead.WORKERS)
        self.assertEqual(parallel, serial)
        self.assertEqual(parallel_asked, serial_asked)
        self.assertEqual(len(parallel_asked), 6, "each pull request read once")
        self.assertEqual(parallel_calls, serial_calls)


if __name__ == "__main__":
    unittest.main()


class AskAheadUnit(unittest.TestCase):
    """The last full Plan's plain reads, asked a little ahead (readahead.AskAhead), with a stand-in client."""

    class Client:
        api = "https://api.github.com"

        def __init__(self, fail=(), missing=(), slow=0.01):
            self.calls, self.read, self.lock, self.fail, self.missing, self.slow = 0, [], threading.Lock(), set(fail), set(missing), slow
            self.exhausted, self.rate, self.took_ = None, {}, []

        def _took(self, url):
            self.took_.append(url)

        def _read_whole(self, url):
            time.sleep(self.slow)
            with self.lock:
                self.calls += 1
                self.read.append(url)
                self.ahead.worker.calls += 1
            if url in self.fail:
                raise GitHubError(500, "GET", url, "boom")
            if url in self.missing:
                raise GitHubError(404, "GET", url, "Not Found")
            return (url.encode(), "")

    def urls(self, n):
        return [f"https://api.github.com/repos/o/app/pulls/{k}" for k in range(1, n + 1)]

    def round(self, client, questions, asks):
        ahead = readahead.AskAhead(client, questions).start()
        got = []
        for url in asks:
            found = ahead.take(url)
            if found is None:
                with client.lock:
                    client.calls += 1
                found = (url.encode(), "")
            got.append(found)
        return got, ahead.close()

    def test_the_same_round_takes_every_answer_asked_ahead(self):
        client = self.Client()
        got, counts = self.round(client, self.urls(40), self.urls(40))
        self.assertEqual(got, [(u.encode(), "") for u in self.urls(40)])
        self.assertEqual((counts["unused"], client.calls), (0, 40), "no call more than the round itself")
        self.assertGreater(counts["used"], 0)

    def test_a_round_that_asks_otherwise_stays_within_the_share(self):
        client = self.Client()
        # The last Plan read 200 things; this one reads every other one, and 100 of its own.
        asks = self.urls(200)[::2] + [f"https://api.github.com/repos/o/web/issues/{k}" for k in range(100)]
        got, counts = self.round(client, self.urls(200), asks)
        self.assertEqual(got, [(u.encode(), "") for u in asks], "the same answers")
        self.assertLessEqual(counts["unused"], readahead.ASK_SHARE * client.calls + readahead.ASK_SLACK + readahead.ASK_WINDOW)

    def test_a_failure_is_met_once_and_pauses_it_then_it_goes_on(self):
        now, urls = [1000.0], self.urls(60)
        client = self.Client(fail={urls[2]})
        ahead = readahead.AskAhead(client, urls, clock=lambda: now[0]).start()
        ahead.take(urls[0]), ahead.take(urls[1])
        with self.assertRaises(GitHubError):
            ahead.take(urls[2])
        self.assertEqual(client.read.count(urls[2]), 1)
        asked = len(ahead._turns)
        for url in urls[3:20]:
            ahead.take(url)
        self.assertEqual(len(ahead._turns), asked, "nothing is asked ahead for a while")
        now[0] += readahead.ASK_PAUSE + 1
        ahead.take(urls[20])
        self.assertGreater(len(ahead._turns), asked, "and then it goes on")
        self.assertEqual(ahead._pause, 2 * readahead.ASK_PAUSE, "the next pause is longer")
        self.assertEqual(ahead.close()["stopped"], "GitHubError 500 (1)", "and the cost line says why")

    def test_waiting_for_githubs_limit_pauses_it_too(self):
        client = self.Client()
        ahead = readahead.AskAhead(client, self.urls(90)).start()
        client.limit_waited = 30.0
        ahead.take(self.urls(1)[0])
        asked = len(ahead._turns)
        ahead.take(self.urls(2)[1])
        self.assertEqual((len(ahead._turns), ahead.close()["stopped"]), (asked, "GitHub's limit (1)"))

    def test_a_question_from_much_later_in_the_list_throws_nothing_away(self):
        """2026-12-23: question 89 of a round had stood at place 1,550 of 1,649, and all between counted as passed."""
        urls = self.urls(300)
        asks = urls[:20] + [urls[280]] + urls[20:280]
        got, counts = self.round(self.Client(slow=0.001), urls, asks)
        self.assertEqual(got, [(u.encode(), "") for u in asks])
        self.assertGreater(counts["used"], 200)
        self.assertEqual(counts["moves"], 0)

    def test_a_stretch_that_stands_elsewhere_is_followed_there_and_back(self):
        urls = self.urls(400)
        asks = urls[:20] + urls[200:300] + urls[20:200] + urls[300:]
        got, counts = self.round(self.Client(slow=0.001), urls, asks)
        self.assertEqual(got, [(u.encode(), "") for u in asks])
        self.assertGreater(counts["used"], 200)
        self.assertGreaterEqual(counts["moves"], 2)

    def test_an_answer_held_too_long_is_not_used(self):
        now, urls = [1000.0], self.urls(3)
        client = self.Client()
        ahead = readahead.AskAhead(client, urls, clock=lambda: now[0]).start()
        self.assertIsNotNone(ahead.take(urls[0]))
        while client.calls < 3:
            time.sleep(0.005)
        concurrent.futures.wait(list(ahead._futures.values()))
        now[0] += readahead.ASK_KEEPS + 1
        self.assertIsNone(ahead.take(urls[1]))
        counts = ahead.close()
        self.assertEqual((counts["used"], counts["unused"]), (1, 2))

    def test_who_changed_an_issue_is_never_older_than_the_issue(self):
        """A title changed between its events, asked ahead, and the issue, read after them, would show in neither."""
        at = "https://api.github.com/repos/o/app/issues"
        lists = {f"{at}?state=open&per_page=100": True, f"{at}/7": True, f"{at}/8": False, f"{at}?state=closed&per_page=100": False,
                 "https://api.github.com/repositories/5/issues?state=open&page=2": True, "https://api.github.com/repos/o/web/issues?state=open": False}
        for text, dropped in lists.items():
            events = f"{at}/7/events?per_page=100"
            ahead = readahead.AskAhead(self.Client(), [events]).start()
            self.assertIsNone(ahead.take(text), "asked by the code itself, after the events")
            self.assertEqual(ahead.take(events) is None, dropped, text)
            ahead.close()
        # A pull request's title and labels are read as one too: alone, or in a list of the open ones, a branch's own among them.
        pulls = "https://api.github.com/repos/o/app/pulls"
        for text, dropped in {f"{pulls}/7": True, f"{pulls}/8": False, f"{pulls}/7/files?per_page=100": False, f"{pulls}?state=open&per_page=100": True,
                              f"{pulls}?state=open&head=o:agent/issue-3&per_page=100": True, f"{pulls}?state=closed&per_page=100": False,
                              f"{pulls}?state=all&head=o:agent/issue-3&per_page=100": True,
                              "https://api.github.com/repositories/5/pulls?state=open&page=2": True}.items():
            ahead = readahead.AskAhead(self.Client(), [events]).start()
            self.assertIsNone(ahead.take(text), "asked by the code itself, after the events")
            self.assertEqual(ahead.take(events) is None, dropped, text)
            ahead.close()
        # Asked in the list's order, the issue first, both are used.
        got, counts = self.round(self.Client(), [f"{at}/7", events], [f"{at}/7", events])
        self.assertEqual(counts["used"], 2)

    def test_a_write_makes_what_was_asked_before_it_old(self):
        ahead = readahead.AskAhead(self.Client(), self.urls(3)).start()
        self.assertIsNotNone(ahead.take(self.urls(1)[0]))
        ahead.wrote()
        self.assertEqual([ahead.take(url) for url in self.urls(3)[1:]], [None, None])
        self.assertEqual(ahead.close()["unused"], 2)

    def test_it_leaves_room_for_githubs_limit_a_minute(self):
        client = self.Client(slow=0.0)
        now = [1000.0]
        ahead = readahead.AskAhead(client, self.urls(100), clock=lambda: now[0]).start()
        client.calls += readahead.ASK_A_MINUTE
        asked = len(ahead._turns)
        for url in self.urls(30):
            ahead.take(url)
        self.assertEqual(len(ahead._turns), asked, "this client has asked enough this minute")
        for n in range(31, 65):
            now[0] += 2
            ahead.take(self.urls(n)[-1])
        self.assertGreater(len(ahead._turns), asked)
        ahead.close()

    def test_after_a_failure_every_later_question_is_an_answer_or_none_never_an_exception(self):
        """Question 3 fails, then 4 to 10 are taken: each is an answer or None, never an exception."""
        urls = self.urls(10)
        client = self.Client(fail={urls[2]}, slow=0.05)
        readahead_window = readahead.ASK_WINDOW
        ahead = readahead.AskAhead(client, urls, workers=2).start()
        self.assertEqual(ahead.take(urls[0]), (urls[0].encode(), ""))
        self.assertEqual(ahead.take(urls[1]), (urls[1].encode(), ""))
        with self.assertRaises(GitHubError):
            ahead.take(urls[2])
        for url in urls[3:]:
            found = ahead.take(url)
            self.assertIn(found, (None, (url.encode(), "")), url)
        counts = ahead.close()
        with client.lock:
            made = len([u for u in client.read if u in urls])
        self.assertEqual(counts["asked"], made, "only questions that ran count as asked")
        self.assertLessEqual(counts["asked"], 3 + readahead_window)

    def test_a_404_is_an_answer_and_asking_ahead_goes_on(self):
        urls = self.urls(12)
        client = self.Client(missing={urls[1]})
        ahead = readahead.AskAhead(client, urls).start()
        self.assertEqual(ahead.take(urls[0]), (urls[0].encode(), ""))
        with self.assertRaises(GitHubError) as raised:
            ahead.take(urls[1])
        self.assertEqual(raised.exception.status, 404, "met where the code asks, once")
        self.assertEqual(ahead.pauses, {}, "and asking ahead goes on")
        taken = [ahead.take(url) for url in urls[2:]]
        counts = ahead.close()
        self.assertTrue(all(t == (u.encode(), "") for t, u in zip(taken, urls[2:]) if t is not None))
        self.assertGreater(sum(1 for t in taken if t is not None), 0, "later questions were still asked ahead")
        self.assertEqual(client.read.count(urls[1]), 1)
        self.assertEqual(counts["unused"], 0)

    def test_the_unused_share_fits_what_is_left_of_the_hour(self):
        """None of the last Plan's questions comes back: the less the hour has left, the fewer are asked for nothing."""
        def wasted(left):
            client = self.Client(slow=0.0)
            client.rate = {"core": {"remaining": left, "limit": 5750, "reset": 0}}
            now = [1000.0]
            ahead = readahead.AskAhead(client, self.urls(1200), clock=lambda: now[0]).start()
            for k in range(0, 1200, 100):           # the code is a hundred further each time, and what was asked has come
                concurrent.futures.wait(list(ahead._futures.values()))
                now[0] += 30
                client.calls += 100
                ahead.take(self.urls(k + 1)[-1]), ahead.take(self.urls(k + 2)[-1]), ahead.take(self.urls(k + 3)[-1])
            concurrent.futures.wait(list(ahead._futures.values()))
            return ahead.close()["unused"]
        self.assertLessEqual(wasted(500), 0.06 * 500 + readahead.ASK_WINDOW)
        self.assertGreater(wasted(5000), 0.06 * 500 + readahead.ASK_WINDOW)

    def test_nothing_when_the_client_ran_out(self):
        client = self.Client()
        client.exhausted = RateLimited(403, "GET", "x", "rate limit", time.time() + 60)
        self.assertEqual(readahead.AskAhead(client, self.urls(10)).start().close()["asked"], 0)

    def test_only_this_apis_addresses(self):
        client = self.Client()
        self.assertEqual(readahead.AskAhead(client, ["https://evil.example/x", 7, self.urls(1)[0]]).urls, self.urls(1))


class AskAheadPlan(unittest.TestCase):
    """A whole Plan through the real client and a stand-in GitHub, twice from the same answers and the
    same last Plan's questions, without asking ahead and with it: the same plan."""

    def setUp(self):
        import test_split_tick as st
        from github_server import GitHubServer
        # What a Plan missed is kept for its process; here a test of another module may have left something in it.
        clean = mock.patch.dict(ledgerread.AWAY, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        # One stand-in GitHub at one address for every round: the last Plan's questions name it.
        self.server = GitHubServer(st.world(), fx.ORG, fx.CONTROL)
        self.addCleanup(self.server.close)

    def run_plan(self, ask_ahead: bool, kept_in: str | None):
        import contextlib, io, os, tempfile
        import plan as plan_step
        import test_split_tick as st
        from github_server import GitHubServer
        from agentlib import github, homes, moved, projects, runtime, schedules
        server = self.server
        server.world, server.asked = st.world(), []          # the same answers each round
        where = st.registry(app="github", web="github", **{fx.CONTROL: "github"})
        with tempfile.TemporaryDirectory() as folder:
            guard = moved.Moved(folder)
            path = os.path.join(folder, "plan.json")
            if kept_in:
                with open(os.path.join(folder, "plan-kept-in.json"), "w", encoding="utf-8") as handle:
                    handle.write(kept_in)
            env = {"GH_TOKEN": "read", "CONTROL_TOKEN": "own", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "AGENTS_ENABLED": "true",
                   "GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_REF_NAME": "main", "GITHUB_ACTOR": fx.ACTIONS_BOT, "AGENT_ACCOUNT_COUNT": "2", "AGENT_LANE": fx.gated_cfg().lane}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(github.GitHub, "moved", guard), \
                    mock.patch.object(github, "_test_api", server.url), mock.patch.object(homes, "by_home", lambda gh, cfg, *_a, **_k: st_by_home(gh, cfg, where)), \
                    mock.patch.object(projects, "load_homes", lambda *_a: where), mock.patch.object(projects, "load", lambda *_a: where), \
                    mock.patch("agentlib.config.load", lambda *_a, **_k: fx.gated_cfg()), mock.patch.object(schedules, "load_all", lambda *_a: []), \
                    mock.patch.object(projects, "trial_refusals", lambda *_a: []), mock.patch.object(plan_step, "datetime", st.Clock), \
                    mock.patch.object(runtime, "now", lambda: fx.NOW), mock.patch.object(readahead, "ASK_AHEAD", ask_ahead), contextlib.redirect_stdout(out):
                os.environ.pop("AGENT_RUN_PLACE", None)
                self.assertEqual(plan_step.main(["--out", path]), 0, out.getvalue()[-2000:])
                with open(path, encoding="utf-8") as handle:
                    plan = json.load(handle)
                kept = os.path.join(folder, "plan-kept.json")
                kept_text = None
                if os.path.exists(kept):
                    with open(kept, encoding="utf-8") as handle:
                        kept_text = handle.read()
        gets = [p for m, p, _q, _b in server.asked if m == "GET"]
        return plan, kept_text, gets, out.getvalue()

    def test_the_same_plan_from_the_same_answers(self):
        _plan, kept, first_gets, _out = self.run_plan(False, None)
        self.assertIsNotNone(kept, "a full Plan keeps its answers")
        self.assertTrue(json.loads(kept).get("questions"), "and its plain reads, for the next one")
        serial, _k, serial_gets, _o = self.run_plan(False, kept)
        ahead, _k, ahead_gets, out = self.run_plan(True, kept)
        # The plan is the same; only its cost differs (the calls, and the seconds), by the unused answers the cost line says.
        drop = lambda p: {k: v for k, v in p.items() if k not in ("api_calls", "cost")}  # noqa: E731
        self.assertEqual(json.dumps(drop(ahead), sort_keys=True), json.dumps(drop(serial), sort_keys=True))
        unused = int(re.search(r"Asked ahead from the last full Plan's [0-9]+ reads: [0-9]+ asked, [0-9]+ used, ([0-9]+) unused", out).group(1))
        self.assertEqual(ahead["api_calls"] - serial["api_calls"], unused)
        self.assertLessEqual(unused, readahead.ASK_SHARE * serial["api_calls"] + readahead.ASK_SLACK + readahead.ASK_WINDOW)
        self.assertIn("Asked ahead from the last full Plan's", out)
        self.assertTrue(set(serial_gets) <= set(ahead_gets), "every read the round makes is still made")


from agentlib import homes as _homes  # noqa: E402
REAL_BY_HOME = _homes.by_home


def st_by_home(gh, cfg, where):
    return REAL_BY_HOME(gh, cfg, registry=where)
