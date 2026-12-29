"""The merge line (docs/sessions.md, "The merge line"; sessions/mergeline.py): the queue's line read
at most once every few seconds, each entry with what it is doing and how long its runs waited for a
runner, the work a pull request belongs to, one company's only, and the last line kept through a
missed read. The route test needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import mergeline as M  # noqa: E402

NOW = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
EPOCH = NOW.timestamp()
SHA = "076eba3a546e01d5bb6237e182b1540c8c17bd0c"


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def line(**more):
    entries = [
        {"number": 3741, "title": "Pin the store", "author": "bromigos-agent", "position": 1, "enqueued_at": EPOCH - 3600, "front": False,
         "doing": "testing", "verdict": "pending", "failing": [], "queue_commit": SHA, "built_at": EPOCH - 600,
         "runs": [{"name": "Unit tests", "status": "in_progress", "conclusion": "", "created_at": iso(10), "started_at": iso(7), "updated_at": iso(1),
                   "url": "https://github.com/example-org/control/actions/runs/1"},
                  {"name": "Public build", "status": "queued", "conclusion": "", "created_at": iso(10), "started_at": "", "updated_at": iso(10), "url": ""}]},
        {"number": 3917, "title": "Fix\x1b[31m the tray", "author": "x", "position": 2, "enqueued_at": EPOCH - 60, "front": True,
         "doing": "waiting", "verdict": None, "failing": [], "queue_commit": None, "built_at": None, "runs": []},
    ]
    events = [{"at": EPOCH - 300, "what": "merged", "number": 3700, "title": "Older", "why": "", "shadow": False},
              {"at": EPOCH - 120, "what": "dequeued", "number": 3701, "title": "Red one", "why": "checks failed: Unit tests", "shadow": False},
              {"at": EPOCH - 60, "what": "exploded", "number": 1, "title": "", "why": "", "shadow": False}]
    repo = {"repo": "example-org/control", "base": SHA[:12], "branch": "main", "shadow": False, "build": 6, "stepped_at": EPOCH - 30,
            "entries": entries, "events": events}
    repo.update(more)
    return {"schema": 1, "at": EPOCH, "identity": True, "repos": [repo, {"repo": "bromigos-org/brodec", "shadow": True, "entries": [], "stepped_at": None, "events": []}]}


@dataclasses.dataclass
class Tenant:
    slug: str
    id: str = "t1"


def wanted(_tenant):
    return [("example-org/control", 3741, "ses_abc", NOW, 12, "fleet_task", "Pin the store to the new image", {"id": "builder"})]


class Config(unittest.TestCase):
    def test_exactly_a_queue_address_and_a_company(self):
        self.assertEqual(M.check_config({"url": "http://merge-queue.merge-queue.svc:9100/line", "company": "bromigos"})["company"], "bromigos")
        for bad in ({"url": "http://q:9100/metrics", "company": "bromigos"}, {"url": "http://q:9100/line"}, {"url": "file:///line", "company": "b"},
                    {"url": "http://q:9100/line", "company": "Bromigos!"}, {"url": "http://q:9100/line", "company": "b", "extra": 1}, "http://q/line"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                M.check_config(bad)


class Answer(unittest.TestCase):
    def reader(self, answers):
        calls = []

        def fetch():
            calls.append(1)
            value = answers[min(len(calls), len(answers)) - 1]
            if isinstance(value, Exception):
                raise value
            return value
        reader = M.Reader("http://q:9100/line", "bromigos", fetch=fetch)
        return reader, calls

    def test_each_entry_says_what_it_does_and_how_long_its_runs_waited(self):
        reader, _ = self.reader([line()])
        out = M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW)
        self.assertEqual((out["state"], out["company"]), ("ok", "bromigos"))
        agents, brodec = out["repos"]
        self.assertEqual((agents["name"], agents["stale"], agents["age_s"], agents["build"]), ("agents", False, 30, 6))
        self.assertEqual(agents["counts"], {"testing": 1, "waiting": 1, "runs_waiting": 1, "runs_running": 1})
        first, second = agents["entries"]
        self.assertEqual((first["doing"], first["verdict"], first["waited_s"], first["testing_s"]), ("testing", "pending", 3600, 600))
        self.assertEqual(first["checks_url"], f"https://github.com/example-org/control/commit/{SHA}/checks")
        unit, public = first["runs"]
        self.assertEqual((unit["running"], unit["waited_s"], unit["ran_s"]), (True, 180, 420), "waited 3 min for a runner, has run 7")
        self.assertEqual((public["running"], public["waited_s"], public["ran_s"], public["url"]), (False, 600, None, None), "still waiting for a runner")
        self.assertEqual(first["work"], {"title": "Pin the store to the new image", "open": "/c/bromigos/s/ses_abc", "ghost": {"id": "builder"}})
        self.assertEqual((second["title"], second["front"], second["verdict"], second["work"]), ("Fix[31m the tray", True, None, None),
                         "no control characters, and a waiting entry has no verdict")
        self.assertEqual([e["what"] for e in agents["events"]], ["dequeued", "merged"], "newest first; an unknown event is left out")
        self.assertEqual(agents["events"][0]["why"], "checks failed: Unit tests")
        self.assertEqual((brodec["shadow"], brodec["stale"], brodec["entries"]), (True, True, []), "never stepped yet: listed, stale")

    def test_one_read_for_every_screen_in_a_few_seconds_and_the_last_line_kept(self):
        reader, calls = self.reader([line(), OSError("refused")])
        M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW)
        M.answer(reader, [(Tenant("bromigos"), "member")], wanted, NOW + timedelta(seconds=M.CACHE_SECONDS - 1))
        self.assertEqual(len(calls), 1)
        later = M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW + timedelta(seconds=M.CACHE_SECONDS + 1))
        self.assertEqual(len(calls), 2)
        self.assertEqual((later["state"], later["age_s"]), ("ok", M.CACHE_SECONDS + 1))
        self.assertIn("could not be read", later["stale_reason"])

    def test_nothing_for_a_caller_of_other_companies_or_with_no_queue(self):
        reader, calls = self.reader([line()])
        out = M.answer(reader, [(Tenant("example-co"), "owner")], wanted, NOW)
        self.assertEqual((out["state"], out["repos"], calls), ("unavailable", [], []))
        self.assertEqual(M.answer(None, [(Tenant("bromigos"), "owner")], wanted, NOW)["state"], "unavailable")

    def test_a_queue_that_cannot_be_read_says_why(self):
        reader, _ = self.reader([TimeoutError()])
        out = M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW)
        self.assertEqual(out["state"], "unavailable")
        self.assertIn("TimeoutError", out["reason"])
        reader, _ = self.reader([{"schema": 2}])
        self.assertIn("shape", M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW)["reason"])

    def test_nothing_but_github_links_and_no_wider_than_kept(self):
        bad = line()
        bad["repos"][0]["entries"][0]["runs"][0]["url"] = "https://evil.example/x"
        bad["repos"][0]["entries"][0]["queue_commit"] = "not a sha"
        bad["repos"].append({"repo": "../etc", "entries": []})
        reader, _ = self.reader([bad])
        out = M.answer(reader, [(Tenant("bromigos"), "owner")], wanted, NOW)
        self.assertEqual(len(out["repos"]), 2)
        first = out["repos"][0]["entries"][0]
        self.assertEqual((first["runs"][0]["url"], first["queue_commit"], first["checks_url"]), (None, None, None))
        self.assertNotIn("evil", json.dumps(out))


try:
    import sessions as S  # noqa: E402
    import test_sessions as T  # noqa: E402
    from test_sessions import DSN, KEYS, OWNER, OUTSIDER  # noqa: E402
except ImportError:          # no psycopg here: the route test needs the store's own requirements
    DSN = None
    S = None


@unittest.skipUnless(S is not None, "the store does not import here")
class StoreConfig(unittest.TestCase):
    def test_the_store_reads_merge_line_and_refuses_it_off(self):
        text = lambda line: json.dumps({"tenants": {"bromigos": {"members": []}}, "writers": {}, "merge_line": line})  # noqa: E731
        reader = S.parse_config(text({"url": "http://merge-queue.merge-queue.svc.cluster.local:9100/line", "company": "bromigos"})).merge_line
        self.assertEqual((reader.url, reader.company), ("http://merge-queue.merge-queue.svc.cluster.local:9100/line", "bromigos"))
        self.assertIsNone(S.parse_config(json.dumps({"tenants": {"bromigos": {"members": []}}, "writers": {}})).merge_line)
        with self.assertRaises(S.ConfigError):
            S.parse_config(text({"url": "http://q:9100/metrics", "company": "bromigos"}))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LineRoute(T.DatabaseCase if DSN else unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reader = M.Reader("http://q:9100/line", "bromigos", fetch=lambda: line(stepped_at=datetime.now(timezone.utc).timestamp() - 30))
        config = dataclasses.replace(cls.config, merge_line=reader)
        cls.reader = S.ReaderPort(cls.store, config, cls.jwks, cls.notifier, log=lambda **f: cls.logs.append(f), sleep=lambda _s: None)
        cls.service = S.ServicePort(cls.store, config, cls.notifier, log=lambda **f: cls.logs.append(f), sleep=lambda _s: None)

    def test_the_owner_reads_it_and_an_outsider_reads_nothing(self):
        self.assertIn(["line"], S.OVERVIEW_ROUTES)
        status, read = self.get("/v1/line", token=KEYS.token(sub=OWNER))
        self.assertEqual(status, 200, read)
        self.assertEqual((read["state"], [r["name"] for r in read["repos"]]), ("ok", ["agents", "brodec"]))
        self.assertEqual(read["repos"][0]["entries"][0]["doing"], "testing")
        outsider = self.get("/v1/line", token=KEYS.token(sub=OUTSIDER))[1]
        self.assertEqual((outsider["state"], outsider["repos"]), ("unavailable", []))
        svc = self.service.handle("GET", "/v1/svc/line", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        self.assertEqual((svc[0], svc[1]["state"]), (200, "ok"))
        self.assertEqual(self.get("/v1/line?days=3", token=KEYS.token(sub=OWNER))[0], 400)


if __name__ == "__main__":
    unittest.main()
