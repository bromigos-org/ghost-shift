"""The ledgers on the lab's forge, long after GitHub's last copy of them (ticket 4555; docs/sessions.md, "The store as the
ledgers' record").

Copies of the ledgers' comments are made by the engine's runs at GitHub. Once it runs on the forge none is made any more, and
until December 24, 2026 a tick there could read no ledger a day after the last one: not even those the store alone holds.

  * A tick on the forge 25 hours, and 40 days, after the last copy reads every ledger, and starts work (`Tick`).
  * So does every reader by itself, wherever the ledger was when the engine moved; at GitHub nothing is different (`Read`).
  * A copy that ended long before GitHub's last line is still not taken for all there is (`Read`).
  * A line written there goes to the store, never into a comment (`Write`).
  * What a tick's Plan cost is one of them, and the next tick's pace waits for it (`Pace`).
  * Reviews gets to `store` there, with nothing asked of GitHub (`Reviews`).

No network: the forge, the broker and the store are fakes."""

import contextlib
import dataclasses
import io
import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_ledger_sources_step as step
import test_ledger_write as writes
import test_plan_alone as alone
import test_plan_cost as costs
import plan_cost
from agentlib import brokerclient, homes, ledgerdirect, ledgerread, ledgerstore, ledgerwrite, markers, pace, plancost, runtime
from agentlib.github import ACTIONS_BOT

FORGE = {"AGENT_RUN_PLACE": "forge"}
DAY, MONTH_ON = timedelta(hours=25), timedelta(days=40)
SOURCES = ("dual", "store")


def part(name: str, source: str, now, copied, github_wrote=None) -> dict:
    """A ledger as the store gives it: a comment copied, the last copy, a line of the forge's since. It left GitHub two days
    before that copy; `store` began an hour after it, by a tick on the forge. `github_wrote`: GitHub's last line in both."""
    months, stamp = ledgerstore.months_back(now, ledgerstore.months_of(name)), markers.iso
    left, over, wrote = copied - timedelta(days=2), copied + timedelta(hours=1), copied - timedelta(days=1)
    spans = [{"source": "github", "from": None, "to": stamp(left)}, {"source": "dual", "from": stamp(left), "to": None}]
    if source == "store":
        spans[-1]["to"] = stamp(over)
        spans.append({"source": "store", "from": stamp(over), "to": None})
    first = ledgerstore.DIRECT_ID_BASE

    def line(cid, at, key, **more):
        return {"seq": cid % 1000, "key": key, "comment_id": cid, "body": f"<!-- agent-nothing card=app#7 n={cid} -->", "author": ACTIONS_BOT, "at": stamp(at),
                "month": stamp(at)[:7], "mirror_issue": None if key.startswith("st-") else 5, "writer": {"workflow": "tick.yml", "run": 7}, **more}
    # What the store gives of the months asked for: a line of an older month is not in it.
    lines = [line(8000000001, wrote, "gh-8000000001"), line(first + 2, wrote, ledgerdirect.direct_key(8000000001), direct=True),
             line(first + 3, now - timedelta(minutes=9), "st-" + "b" * 32, direct=True, writer={"workflow": "tick.yml", "run": 9, "place": "forge"})]
    if github_wrote is not None:
        lines.append(line(first + 4, github_wrote, "st-" + "c" * 32, direct=True))
    lines = [entry for entry in lines if entry["month"] in months]
    known = ledgerstore.months_back(copied, ledgerstore.months_of(name))
    ends = name in ledgerstore.EDIT_SENSITIVE
    return {"schema": 1, "ledger": name, "months": months, "fetched_at": stamp(now), "lines": lines, "sources": spans,
            "complete": {"at": stamp(copied), "watermark": 8000000001, "months": known, "refused": [], **({"edits": known} if ends else {})},
            **({"revokes": []} if ends else {})}


def nobody(*_args, **_kwargs):
    raise AssertionError("GitHub was asked")


class Tick(alone.WithoutAToken):
    for _name in [n for n in vars(alone.WithoutAToken) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def planned(self, source: str, since: timedelta):
        sources = {name: source for name in ledgerstore.REGISTRY}
        parts = {name: part(name, source, fx.NOW, fx.NOW - since) for name in ledgerstore.REGISTRY}
        return self.tick(alone.BOTH, ledgers={"schema": 2, "run": 77, "job": "tick", "ledgers": parts}, sources=sources)

    def test_a_tick_long_after_the_last_copy_reads_every_ledger_and_starts_work(self):
        for source in SOURCES:
            for since in (DAY, MONTH_ON):
                with self.subTest(source=source, since=since), mock.patch.dict(ledgerread.AWAY, clear=True):
                    code, plan, said = self.planned(source, since)
                    self.assertEqual(code, 0, said[-2000:])
                    self.assertEqual(ledgerread.AWAY, {})
                    self.assertIn(("work", "sandbox-work", 1), {(a["type"], a.get("repo"), a.get("issue")) for a in plan["actions"]}, plan["waiting"])
                    self.assertRegex(said, r"Other ledgers: [1-9][0-9]* from the session store, 0 from GitHub")
                    self.assertEqual([w for w in plan["warnings"] if "ledger" in w], [])
                    self.assertLessEqual(set(self.refused), {"/search/issues", "/rate_limit"})


class Read(unittest.TestCase):
    def read(self, name, document, place=FORGE):
        with mock.patch.dict(os.environ, place):
            return ledgerread.read(document, [{"number": 5, "title": "x"}], nobody, fx.NOW, 10, ledger=name, months=ledgerstore.months_of(name))

    def test_every_ledger_long_after_the_last_copy(self):
        for name in sorted(ledgerstore.REGISTRY):
            for source in SOURCES:
                for since in (DAY, MONTH_ON):
                    with self.subTest(ledger=name, source=source, since=since):
                        document = part(name, source, fx.NOW, fx.NOW - since)
                        found, info = self.read(name, document)
                        self.assertIsNotNone(found, info)
                        old = markers.iso(fx.NOW - since - timedelta(days=1))[:7] in document["months"]
                        self.assertEqual(len(found), 1 + old, "each line once: the comment and its own direct line are one")
                        self.assertNotIn("behind_minutes", info)
                        with mock.patch.dict(os.environ, FORGE):
                            self.assertEqual(ledgerread.stale({name: document}, fx.NOW, 10), [], "no work run waits for a newer copy")

    def test_the_strict_readers_ask_nobody(self):
        gh = mock.Mock(**{f"{name}.side_effect": nobody for name in ("get", "issues", "comments", "state_list", "labelled_issues_graphql")})
        for name in ("unstick", "reviews"):
            for source in SOURCES:
                with self.subTest(ledger=name, source=source), mock.patch.dict(os.environ, FORGE), mock.patch.object(runtime, "now", lambda: fx.NOW), \
                        mock.patch.object(runtime, "STORE_LEDGERS", {name: part(name, source, fx.NOW, fx.NOW - DAY)}):
                    cfg = dataclasses.replace(fx.cfg(), ledger_sources={name: source})
                    self.assertEqual(len(ledgerread.matching(gh, cfg, ledgerstore.LEDGERS[name], "card=app#7 ")), 2)

    def test_at_github_a_copy_that_old_is_none(self):
        for source in SOURCES:
            with self.subTest(source=source):
                self.assertEqual(self.read("grants", part("grants", source, fx.NOW, fx.NOW - DAY), {"AGENT_RUN_PLACE": ""})[1]["why_code"], "stale_copy")

    def test_a_line_the_store_refuses_is_read_from_what_stands_for_it(self):
        def noted(**more):
            document = part("reviews", "dual", fx.NOW, fx.NOW - DAY)
            at = markers.iso(fx.NOW - DAY - timedelta(hours=2))
            document["complete"]["refused"] = [{"id": 7999999999, "issue": 5, "month": at[:7], "at": at, "why": "screened", **more}]
            return document

        for more, lines in (({"cut": {"body": "<!-- agent-nothing card=app#7 n=1 -->\npassword=[REDACTED]", "author": ACTIONS_BOT}}, 3), ({"cut": {}}, 2), ({}, None)):
            with self.subTest(more=more), mock.patch.dict(os.environ, FORGE):
                document = noted(**more)
                ledgerread.resolve_refused(document, nobody)
                found, info = self.read("reviews", document)
                self.assertEqual(None if found is None else len(found), lines, info)
        document = noted(cut={"body": "x", "author": ACTIONS_BOT})
        ledgerread.resolve_refused(document, lambda _id: None)
        self.assertEqual(document["complete"]["refused"][0]["read"], "absent", "at GitHub it is read from GitHub")

    def test_there_no_ledger_is_read_from_the_forges_own_tickets(self):
        """Until 2026-12-24 one that was GitHub's alone came back empty there once its copy was 40 minutes old, with a warning, and Plan went on."""
        document = part("trials", "dual", fx.NOW, fx.NOW - DAY)
        del document["sources"]
        named = dataclasses.replace(fx.cfg(), ledger_sources={"trials": "dual"})
        for cfg, given in ((fx.cfg(), document), (named, document), (named, None)):
            with self.subTest(given=given is not None), mock.patch.dict(os.environ, FORGE), mock.patch.dict(ledgerread.AWAY, clear=True), self.assertRaises(ledgerread.NoCopy):
                ledgerread.only_github(cfg, "trials", given, fx.NOW, 2)
        with mock.patch.dict(os.environ, FORGE):
            ledgerread.only_github(fx.cfg(), "trials", None, fx.NOW, 2)      # never in the store: its lines are the forge's comments
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            ledgerread.only_github(fx.cfg(), "trials", document, fx.NOW, 2)

    def test_a_ledger_that_never_left_github_is_not_read_so(self):
        document = part("grants", "dual", fx.NOW, fx.NOW - DAY)
        del document["sources"]
        self.assertEqual(self.read("grants", document)[1]["why_code"], "stale_copy")

    def test_copies_that_ended_long_before_github_did(self):
        """The copying broke days before the engine moved: comments of that time may be missing, so the ledger isn't read."""
        copied = fx.NOW - timedelta(days=5)
        for wrote, why in ((copied + timedelta(hours=23), None), (copied + timedelta(hours=25), "stale_copy")):
            with self.subTest(wrote=wrote):
                self.assertEqual(self.read("grants", part("grants", "dual", fx.NOW, copied, github_wrote=wrote))[1].get("why_code"), why)


class Write(writes.Case):
    def setUp(self):
        super().setUp()
        self.world.move("dual")
        place = mock.patch.dict(os.environ, FORGE)
        place.start()
        self.addCleanup(place.stop)

    def test_a_line_in_both_places_is_the_stores_alone_there(self):
        self.write()
        self.assertEqual(self.world.comments, [])
        self.assertEqual([line["body"] for line in self.world.read()], [writes.LINE])

    def test_a_store_out_of_reach_is_said_and_never_a_comment(self):
        self.world.store_down = True
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ledgerwrite.NotWritten):
            self.write()
        self.assertEqual(self.world.comments, [])

    def test_a_job_that_cannot_prove_itself_writes_no_comment_either(self):
        with mock.patch.object(ledgerwrite, "bearer", lambda _broker: None), self.assertRaises(ledgerwrite.NotWritten):
            self.write()
        self.assertEqual(self.world.comments, [])

    def test_whether_one_could_be_written_is_asked_of_the_store(self):
        with mock.patch.object(ledgerwrite, "issue", nobody):
            ledgerwrite.ready(None, self.cfg, writes.TITLE)
        self.assertEqual(self.world.log, ["write ask"])


class Pace(writes.Case):
    """The sandbox's first ticks on the forge, 25 December 2026: tick.yml there had no step that wrote the line down, so two full
    Plans ran a minute apart."""

    def write(self, source: str) -> str:
        self.cfg = dataclasses.replace(fx.cfg(), ledger_sources={"plan_cost": source} if source else {})
        said = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(said), mock.patch.object(plan_cost.config, "load", lambda: self.cfg), \
                mock.patch.object(brokerclient, "identity_token", lambda _broker: next(self.tokens)), \
                mock.patch.dict(os.environ, {**FORGE, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "CONTROL_TOKEN": "",
                                             "GITHUB_WORKFLOW_REF": f"{fx.ORG}/{fx.CONTROL}/.forgejo/workflows/tick.yml@refs/heads/main"}):
            path = os.path.join(folder, "plan-cost.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({**costs.SAMPLE, "outcome": "ok"}, handle)
            self.assertEqual(plan_cost.main(["write", path]), 0)
        return said.getvalue()

    def test_the_next_tick_sees_the_plan_before_it(self):
        for source in SOURCES:
            with self.subTest(source=source):
                self.setUp()
                self.world.move("dual")
                if source == "store":
                    self.world.move("store")
                self.assertIn("Written down in Plan cost", self.write(source))
                self.assertEqual((self.world.comments, [entry for entry in self.world.log if entry.startswith("write")]), ([], []), "the tick's own route")
                lines = plancost.entries([{"body": line["body"], "user": {"login": ACTIONS_BOT}} for line in self.world.read()], ACTIONS_BOT)
                self.assertEqual(len(lines), 1)
                for seconds, why in ((60, "too_soon"), (pace.MIN_GAP_SECONDS + 1, "")):
                    self.assertEqual(pace.decide(lines, "", lines[0]["at"] + timedelta(seconds=seconds), 10, 1000).why, why)

    def test_a_ledger_that_never_left_goes_to_the_control_repositorys_home(self):
        """The writer is asked by home: a client for GitHub alone has no token there."""
        there = object()
        with mock.patch.object(homes, "by_home", return_value=there) as by_home, mock.patch.object(ledgerwrite, "_comment") as comment:
            self.assertIn("Written down in Plan cost", self.write(""))
        self.assertIs(comment.call_args.args[0], there)
        self.assertIsNotNone(by_home.call_args.kwargs["writer"])

    def test_a_store_out_of_reach_is_a_warning(self):
        self.world.move("dual")
        self.world.store_down = True
        self.assertIn("::warning::what Plan cost was not written down", self.write("dual"))
        self.assertEqual(self.world.comments, [])


class Reviews(step.Move):
    for _name in [n for n in vars(step.Move) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def test_to_the_store_with_no_copy_since(self):
        self.wanted["reviews"] = "store"
        begun = step.START - timedelta(days=2)
        self.store.where["reviews"] = ("dual", step.stamp(begun))
        document = part("reviews", "dual", step.START, step.START - DAY)
        document["sources"][0]["to"] = document["sources"][1]["from"] = step.stamp(begun - DAY)
        # A comment whose writer at GitHub could not reach the store: it is read from the copy, and holds nothing there.
        document["lines"] = [line for line in document["lines"] if line["key"] != ledgerdirect.direct_key(8000000001)]
        for place, there in (("", "dual"), ("forge", "store")):
            with self.subTest(place=place), mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}):
                with open(self.file, "w", encoding="utf-8") as handle:
                    json.dump({"schema": 2, "ledgers": {"reviews": document}}, handle)
                self.tick()
                self.assertEqual(self.source("reviews"), there)

    def test_a_line_of_another_text_still_holds_it(self):
        self.wanted["reviews"] = "store"
        self.store.where["reviews"] = ("dual", step.stamp(step.START - timedelta(days=2)))
        document = part("reviews", "dual", step.START, step.START - DAY)
        next(line for line in document["lines"] if line["key"] == ledgerdirect.direct_key(8000000001))["body"] = "other words"
        with open(self.file, "w", encoding="utf-8") as handle:
            json.dump({"schema": 2, "ledgers": {"reviews": document}}, handle)
        with mock.patch.dict(os.environ, FORGE):
            self.assertIn("with another text in the store", self.tick())
        self.assertEqual(self.source("reviews"), "dual")


if __name__ == "__main__":
    unittest.main()
