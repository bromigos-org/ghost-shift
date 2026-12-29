"""The tick's step that moves the ledgers the configuration names (scripts/ledger_sources.py;
docs/sessions.md, "The store as the ledgers' record").

Run: python3 -m unittest discover -s tests -p 'test_ledger_sources_step.py'
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import ledger_sources  # noqa: E402
import fake_github as fx  # noqa: E402
from agentlib import brokerclient, config, ledgerdirect, ledgersource, projects, runtime  # noqa: E402

START, DAY = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc), timedelta(days=1)


def stamp(at) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self):
        self.now, self.where, self.asked, self.down = START, {}, [], False

    def post(self, broker, route, token, body, wait_for=0):
        token()
        self.asked.append((route, body))
        if self.down:
            return 503, {}
        source, since = self.where.get(body["ledger"], ("github", None))
        if route == ledger_sources.ASK_ROUTE:
            assert body["lines"] == [] and body["interval"] is None
            return 200, {"interval": {"source": source, "from": since}, "results": []}
        if body["source"] == "store" and (source != "dual" or self.now < datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + DAY):
            return 200, {"result": "too_soon" if source == "dual" else "not_from_here"}
        self.where[body["ledger"]] = (body["source"], stamp(self.now))
        return 200, {"result": "opened"}


class Move(unittest.TestCase):
    def setUp(self):
        self.store, self.wanted = Store(), {}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = os.path.join(folder.name, "ledgers.json")
        for patch in (mock.patch.object(brokerclient, "post", self.store.post), mock.patch.object(brokerclient, "identity_token", lambda _b: "token"),
                      mock.patch.object(config, "load", lambda: mock.Mock(ledger_sources=self.wanted, accounts_source="broker")),
                      mock.patch.object(runtime, "now", lambda: self.store.now), mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.test:8080"})):
            patch.start()
            self.addCleanup(patch.stop)

    def tick(self, later: float = 0) -> str:
        self.store.now += timedelta(seconds=later)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(ledger_sources.main(["move", self.file]), 0, "never a failed tick")
        return said.getvalue()

    def source(self, ledger="github_spend"):
        return self.store.where.get(ledger, ("github",))[0]

    def test_nothing_named_moves_nothing(self):
        for down in (False, True):
            self.store.down = down
            said = self.tick()
            self.assertIn("nothing to move", said)
            self.assertNotIn("::warning::", said, "a store from before the question is no trouble while no ledger is named")
        self.assertEqual({(route, body["ledger"]) for route, body in self.store.asked}, {(ledger_sources.ASK_ROUTE, "github_spend")},
                         "only the ledger the tick's file never holds is asked after")

    def test_to_the_store_through_a_whole_day_of_both(self):
        self.wanted = {"github_spend": "store"}
        seen = []
        for later in (0, 600, 3600, DAY.total_seconds() - 4201, 1, 600):
            self.assertNotIn("::warning::", self.tick(later), "waiting for the day to pass is no trouble")
            seen.append(self.source())
        self.assertEqual(seen, ["dual"] * 4 + ["store"] * 2)

    def both(self, *lines, copied=1):
        """The tick's file: the Waits ledger in both places since START. A line: (its comment, hours ago, the store's text or None[, author])."""
        out = []
        for cid, hours, text, *author in lines:
            at = stamp(self.store.now - timedelta(hours=hours))
            out.append({"key": f"gh-{cid}", "comment_id": cid, "author": author[0] if author else fx.ACTIONS_BOT, "at": at, "body": f"line {cid}"})
            if text is not None:
                out.append({"key": ledgerdirect.direct_key(cid), "direct": True, "comment_id": 10 ** 15 + cid, "author": fx.ACTIONS_BOT, "at": at, "body": text})
        spans = [{"source": "github", "from": None, "to": stamp(START)}, {"source": "dual", "from": stamp(START), "to": None}]
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump({"ledgers": {"waits": {"ledger": "waits", "sources": spans, "lines": out,
                                             "complete": {"at": stamp(self.store.now - timedelta(hours=copied))}}}}, handle)

    def test_to_the_store_only_when_its_lines_are_there(self):
        self.wanted = {"waits": "store"}
        good = ((1, 1, "line 1 "), (2, 11, "line 2"), (3, 13, None), (4, 2, None, "a-person"), (9, 40, None))     # 9: from before `dual`
        for lines, copied, words in ((good + ((5, 3, None),), 1, "1 of the last 12 hours with no line of their own there (comment 5)"),
                                     (good + ((6, 20, "another"),), 1, "1 with another text in the store (comment 6)"),
                                     (good, 7, "no copy of it from the last hours")):
            self.store.where, self.store.now = {"waits": ("dual", stamp(START))}, START + timedelta(hours=23)
            self.both(*lines, copied=copied)
            said = self.tick()
            self.assertIn("not store yet; ", said)
            self.assertIn(words, said)
            self.assertNotIn("::warning::", said, "its day is not over")
            self.store.now = START + timedelta(hours=25)
            self.both(*lines, copied=copied)
            said = self.tick()
            self.assertIn("::warning::The waits ledger was not moved towards store (NoAnswer: it stays in both places; ", said)
            self.assertIn(words, said)
            self.assertEqual(self.source("waits"), "dual")
        self.both(*good)
        self.assertIn("dual -> store; 3 of its comments compared, 1 older with no line of their own there (comment 3).", self.tick())
        self.assertEqual(self.source("waits"), "store")

    def test_a_ledger_in_both_places_says_each_tick_how_they_compare(self):
        self.wanted, self.store.now = {"waits": "dual", "github_spend": "dual"}, START + timedelta(hours=20)
        self.store.where = {name: ("dual", stamp(START)) for name in self.wanted}
        self.both((1, 1, "line 1"), (2, 19, None))
        said = self.tick()
        self.assertIn("The waits ledger: dual; 2 of its comments compared, 1 older with no line of their own there (comment 2).", said)
        self.assertIn("The github_spend ledger: dual; its copies are not compared: ", said)
        self.both((1, 1, "line 1"))
        self.assertIn("The waits ledger: dual; 1 of its comments compared, all alike.", self.tick())

    def test_back_to_github_at_once_and_to_both_through_it(self):
        self.store.where["github_spend"] = ("store", stamp(START))
        self.wanted = {"github_spend": "dual"}
        self.tick(5)
        self.assertEqual(self.source(), "github", "`store` to `dual` would leave a run that writes to the store alone")
        self.tick(5)
        self.assertEqual(self.source(), "dual")
        self.wanted = {"github_spend": "github"}
        self.tick(5)
        self.assertEqual(self.source(), "github")
        asked = len(self.store.asked)
        self.tick(5)
        self.assertEqual(len(self.store.asked), asked + 1, "asked where it is, and nothing opened")

    def test_a_ledger_no_longer_named_goes_back_to_github(self):
        self.store.where["waits"] = ("dual", stamp(START))
        span = [{"source": "github", "from": None, "to": stamp(START)}, {"source": "dual", "from": stamp(START), "to": None}]
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump({"ledgers": {"waits": {"ledger": "waits", "sources": span}, "runs": {"ledger": "runs"}, "reviews": {"sources": span}}}, handle)
        self.assertIn("::warning::The waits ledger", self.tick(5))
        self.assertEqual(self.source("waits"), "github")
        self.assertEqual({body["ledger"] for route, body in self.store.asked if route == ledger_sources.SOURCE_ROUTE}, {"waits"})
        self.store.where["github_spend"] = ("store", stamp(START))
        self.assertIn("::warning::The github_spend ledger", self.tick(5))
        self.assertEqual(self.source(), "github", "though no file of the tick's ever holds it")

    def test_a_store_out_of_reach_or_too_old_moves_nothing(self):
        self.wanted = {"github_spend": "dual", "waits": "dual"}
        self.store.down = True
        self.assertEqual(self.tick().count("::warning::"), 2)
        self.store.down = False
        with mock.patch.object(brokerclient, "post", lambda *a, **k: (200, {"results": []})):
            self.assertIn("older than this workflow", self.tick())
        self.assertEqual(self.store.where, {})


class Configured(unittest.TestCase):
    def test_store_only_for_a_ledger_all_of_whose_writers_reach_it(self):
        def load(where: dict):
            return config.parse(fx.BUSINESS + "\nledger_sources:\n" + "".join(f"  {k}: {v}\n" for k, v in where.items()))

        self.assertEqual(config.parse(fx.BUSINESS).ledger_sources, {})
        self.assertEqual(load({"github_spend": "dual"}).ledger_sources, {"github_spend": "dual"})
        self.assertEqual(load({"github_spend": "store"}).ledger_sources, {"github_spend": "store"})
        self.assertEqual(load({"runs": "store", "accounts": "store"}).ledger_sources, {"runs": "store", "accounts": "store"})
        with mock.patch.object(ledgersource, "STORE_READY", {"github_spend"}), self.assertRaisesRegex(config.ConfigError, "STORE_READY"):
            load({"runs": "store"})
        for bad in ({"canaries": "dual"}, {"github_spend": "both"}, {"reviews": "store"}):
            with self.assertRaises(config.ConfigError):
                load(bad)
        # GitHub's work.yml `verify` and `review` write verdicts with no pass; a control repository on the forge has no such job.
        self.assertEqual(load({"reviews": "dual"}).ledger_sources, {"reviews": "dual"})
        def homes(home: str):
            return mock.patch.object(projects, "load_homes", lambda: projects.Registry((projects.Project("control", "active", "x", "private", home=home),)))

        # Its home decides, wherever the job that reads the file runs: a tick at GitHub reads the same file as one on the forge.
        at_github, on_forge = {"GITHUB_SERVER_URL": "https://github.com", "AGENT_RUN_PLACE": ""}, {"AGENT_RUN_PLACE": "forge"}
        for place in (at_github, on_forge):
            with self.subTest(place=place), homes("forge"), mock.patch.dict(os.environ, place):
                self.assertEqual(load({"reviews": "store"}).ledger_sources, {"reviews": "store"})
        with homes("github"), mock.patch.dict(os.environ, at_github), self.assertRaisesRegex(config.ConfigError, "STORE_READY"):
            load({"reviews": "store"})
        # A model's pod on the forge has no list of the repositories, and only a repository that lives there has runs there.
        with mock.patch.object(projects, "load_homes", lambda: projects.Registry(())), mock.patch.dict(os.environ, on_forge):
            self.assertEqual(load({"reviews": "store"}).ledger_sources, {"reviews": "store"})

    def test_a_file_read_by_its_path_is_held_to_the_list_beside_it(self):
        entry = "projects:\n  control:\n    status: paused\n    about: \"Runs the engine.\"\n    visibility: private\n    home: {}\n"
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            path = os.path.join(folder, "business.yml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(fx.BUSINESS + "\nledger_sources:\n  reviews: store\n")
            # The desk's folder of a call has the company's business.yml alone (deskd.py COMPANY_FILES): its transcript stays on.
            self.assertEqual(config.load(path, need_timezone=False).ledger_sources, {"reviews": "store"})
            for home, taken in (("forge", True), ("github", False)):
                with open(os.path.join(folder, "projects.yml"), "w", encoding="utf-8") as handle:
                    handle.write(entry.format(home))
                with self.subTest(home=home), contextlib.nullcontext() if taken else self.assertRaisesRegex(config.ConfigError, "STORE_READY"):
                    self.assertEqual(config.load(path).ledger_sources, {"reviews": "store"})


if __name__ == "__main__":
    unittest.main()
