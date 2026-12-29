"""Another control repository's ledger lines beside the company's own
(docs/sessions.md, "The store as the ledgers' record"; migration 118): a trial of the engine in the same lab, on the same broker.

What these tests hold:

  * The broker says of each line of a run on the forge whose it is: the
    company's own (null), or another repository's; no line without that word,
    and GitHub's runs have no other (`Shape`).
  * The company's own lines are read alone, and every line from before was
    its own; another repository's are read by its name alone. One statement
    reads lines, and it says whose (`Kept`).
  * The other's machine ledgers are the store's alone from the start, wherever
    the company's are written; it opens no interval and keeps no comparison
    (`Kept`).
  * One line of the other's in each ledger, and not one reader counts it: the
    planner, the budgets, the costs, the waits and the shift doctor, through
    their own code from the broker's answer on (`Readers`). Each would have
    counted it: given the other's lines, it does.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ledger_repository.py -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for folder in (os.path.dirname(HERE), HERE, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")):
    sys.path.insert(0, folder)

import doctor as doctor_steps  # noqa: E402
import fake_github as fx  # noqa: E402
import ledgers_fetch  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import (actrequests, adminrequests, comparison, defects, experiments, ghosttrials, ghspend, github, grants, keeper, ledgerread, ledgerstore, markers, plancost,  # noqa: E402
                      planner, quicktrial, runtime, schedevents, schedroute, secaccept, stall, triage)
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_ledger_writers import KEY, NOW, WORK, batch, direct, results  # noqa: E402
from test_sessions import DSN  # noqa: E402

TRIAL = "example-org/trial-control"
FORGE = {"place": "forge", "repository": None}
SINCE = "2026-01-01T00:00:00Z"


class Shape(unittest.TestCase):
    def test_a_line_of_a_run_on_the_forge_says_whose_it_is(self):
        for said, kept in ((FORGE, {"place": "forge"}), ({"place": "forge", "repository": "Example-Org/Trial-Control"}, {"place": "forge", "repository": TRIAL})):
            self.assertEqual(S.check_ledger_lines(batch([direct()], writer={**WORK, **said}), now=NOW)["writer"], {**WORK, **kept})
        for said in ({"place": "forge"}, {"repository": None}, {"repository": TRIAL}, {"place": "github", "repository": None}, {"place": "github", "repository": TRIAL},
                     {"place": "forge", "repository": "trial-control"}, {"place": "forge", "repository": ""}, {"place": "forge", "repository": [TRIAL]},
                     {"place": "forge", "repository": TRIAL + "\n"}, {"place": "forge", "repository": "a/b/c"}):
            self.assertIsNone(S.check_ledger_lines(batch([direct()], writer={**WORK, **said}), now=NOW), said)

    def test_the_forge_s_files_write_for_a_run_there_alone_each_by_its_name(self):
        self.assertEqual(S.FORGE_STEP_WRITERS, ("work-finish.yml", "review-report.yml", "schedule-file.yml", "schedule-report.yml"))
        for name in S.FORGE_STEP_WRITERS:
            line = direct(body="<!-- agent-run kind=finish repo=app issue=7 run=5101 -->")
            self.assertEqual(results(batch([line], writer={**WORK, "workflow": name, **FORGE})), ["ok"], name)
            self.assertIsNone(results(batch([line], writer={**WORK, "workflow": name})), "never on GitHub")
        self.assertIsNone(results(batch([direct()], writer={**WORK, "workflow": "work-judge.yml", **FORGE})), "no other step of a chain")

    def test_another_repository_opens_no_interval_and_brings_no_copy_nor_comparison(self):
        other = {"place": "forge", "repository": TRIAL}
        self.assertIsNone(S.check_ledger_source({"schema": 1, "ledger": "waits", "source": "dual", "writer": {"workflow": "tick.yml", "run": 9, **other}}))
        for workflow in ("tick.yml", "sessions-tick.yml"):
            self.assertIsNone(S.check_ledger_lines({"schema": 1, "ledger": "waits", "writer": {"workflow": workflow, "run": 9, **other}, "lines": [direct()]}, now=NOW))

    def test_a_read_names_one_repository_or_none(self):
        ask = {"schema": 1, "ledger": "runs", "months": ["2026-12"]}
        self.assertNotIn("repository", S.check_ledger_read(ask))
        self.assertEqual(S.check_ledger_read({**ask, "repository": "Example-Org/Trial-Control"})["repository"], TRIAL)
        for bad in (None, "", "trial-control", [TRIAL], "a/b/c", "%/%"):
            self.assertIsNone(S.check_ledger_read({**ask, "repository": bad}), bad)


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class StoreCase(T.DatabaseCase):
    TENANT = "example-co"

    def ask(self, path: str, body: dict, tenant: str = ""):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant or self.TENANT},
                                  "192.0.2.1", json.dumps(body).encode())[:2]

    def sql(self, statement: str, *values):
        with self.pool.connection() as conn, conn.transaction():
            tenant = conn.execute("SELECT id FROM tenant WHERE slug = %s", (self.TENANT,)).fetchone()[0]
            S.as_tenant(conn, tenant)
            cursor = conn.execute(statement, (tenant, *values))
            return cursor.fetchall() if cursor.description else []

    def dual(self, ledger: str, source: str = "dual") -> str:
        since = now().replace(minute=0, second=0) - timedelta(days=3)
        self.sql("INSERT INTO ledger_source (tenant_id, ledger, source, from_at, writer_run) VALUES (%s, %s, %s, %s, 9)", ledger, source, since)
        return stamp(since)

    number = 0

    def write(self, ledger: str, body: str, run: int, since: str, source: str = "dual", workflow: str = "work.yml", tenant: str = "", key: str = "", **writer) -> dict:
        type(self).number += 1
        moment = now()
        line = {"key": key or f"st-{self.number:032x}", "month": moment.strftime("%Y-%m"), "body": body, "author": ACTIONS_BOT, "at": stamp(moment)}
        status, answer = self.ask("/v1/ledger/lines", {"schema": 1, "ledger": ledger, "writer": {"workflow": workflow, "run": run, **writer}, "lines": [line],
                                                       "interval": {"source": source, "from": since}}, tenant)
        self.assertEqual(status, 200, answer)
        return answer["results"][0]

    def read(self, ledger: str, repository: str = "", **more) -> dict:
        status, answer = self.ask("/v1/ledger/read", {"schema": 1, "ledger": ledger, "months": [now().strftime("%Y-%m")], "direct": "include",
                                                      **({"repository": repository} if repository else {}), **more})
        self.assertEqual(status, 200)
        return answer


THEIRS = {"place": "forge", "repository": TRIAL}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Kept(StoreCase):
    BODY = "<!-- agent-run kind=finish repo=app issue=7 run=41 -->\nx"

    def test_each_reads_its_own_and_an_old_line_is_the_company_s(self):
        since = self.dual("runs")
        # As a store from before this migration kept them, a run's on the forge among them.
        for n, place in enumerate(("github", "forge")):
            self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, kept_at) "
                     "VALUES (%s, 'runs', %s, %s, '{}', 'old run=9', repeat('a', 64), 'x', now(), 'work.yml', 9, %s, now())", f"st-{n:031x}f", now().strftime("%Y-%m"), place)
        self.assertEqual(self.write("runs", self.BODY, 41, since, **FORGE)["result"], "kept")
        said = self.write("runs", self.BODY, 41, SINCE, "store", **THEIRS)
        self.assertEqual(said["result"], "kept")
        theirs = {"key": S.line_key(TRIAL, said["key"])}
        for more in ({}, {"direct": "only"}, {"keys_only": True}, {"since": stamp(now() - timedelta(hours=1))}):
            own, other = self.read("runs", **more)["lines"], self.read("runs", TRIAL, **more)["lines"]
            self.assertEqual((len(own), [line["key"] for line in other]), (3, [theirs["key"]]), more)
            self.assertNotIn(theirs["key"], {line["key"] for line in own})
        self.assertEqual(self.read("runs", "example-org/a-third")["lines"], [])
        # Two runs of one number may make one key: each has its own line under it, once, whoever came first.
        again = lambda: (self.write("runs", self.BODY, 41, since, key=said["key"], **FORGE), self.write("runs", self.BODY, 41, SINCE, "store", key=said["key"], **THEIRS))
        self.assertEqual([(answer["key"], answer["result"]) for answer in again()], [(said["key"], "kept"), (said["key"], "duplicate")])
        self.assertEqual([answer["result"] for answer in again()], ["duplicate"] * 2)
        self.assertEqual((len(self.read("runs")["lines"]), len(self.read("runs", TRIAL)["lines"])), (4, 1))
        self.assertEqual(self.write("runs", self.BODY, 41, since, key=theirs["key"], **FORGE)["result"], "differs", "and never the other's own")

    def test_the_other_s_ledgers_are_here_alone_wherever_the_company_s_are(self):
        self.dual("acts")
        question = lambda ledger, **writer: self.ask("/v1/ledger/lines", {"schema": 1, "ledger": ledger, "writer": {"workflow": "work.yml", "run": 41, **writer}, "lines": [], "interval": None})[1]
        for ledger, source in (("acts", "dual"), ("waits", "github")):
            self.assertEqual(question(ledger, **FORGE)["interval"]["source"], source)
            answer = question(ledger, **THEIRS)
            self.assertEqual((answer["interval"], [span["source"] for span in answer["sources"]]), ({"source": "store", "from": SINCE}, ["github", "store"]), ledger)
        self.assertEqual(self.write("acts", "<!-- agent-act key=x run=41 -->\nx", 41, SINCE, "dual", **THEIRS)["why"], "source_moved")
        # Every ledger of it, with writers here or not yet: nobody can have written one anywhere else, so none here is none.
        self.assertEqual(S.OTHER_REPOSITORY_LEDGERS, frozenset(ledgerstore.REGISTRY))
        self.assertEqual(self.write("unstick", self.BODY, 41, SINCE, "store", **THEIRS)["result"], "kept")
        self.assertEqual((len(self.read("unstick", TRIAL)["lines"]), self.read("unstick")["lines"]), (1, []))
        for ledger in ("reviews", "stalls", "tracker"):
            part = {**self.read(ledger, TRIAL), "months": ledgerstore.months_back(now(), 2)}
            spans = ledgerread.ledgersource.intervals(part, ledger)
            self.assertEqual((part["lines"], [span["source"] for span in spans]), ([], ["github", "store"]), ledger)
            self.assertTrue(ledgerread.settled(spans, markers.parse_time(part["check"]["complete"]["at"])), "and GitHub isn't asked")
            self.assertEqual((part["check"]["complete"]["edits"], part["revokes"]), (part["check"]["complete"]["months"], []), "no comment of it, so none was edited")
            self.assertNotIn("sources", self.read(ledger), "the company's own is still GitHub's")
            self.assertEqual(question(ledger, **FORGE)["interval"]["source"], "github", ledger)
        part = {**self.read("waits", TRIAL), "months": ledgerstore.months_back(now(), 2)}
        self.assertTrue(ledgerread.settled(ledgerread.ledgersource.intervals(part, "waits"), markers.parse_time(part["check"]["complete"]["at"])), "GitHub has nothing of it")

    def test_one_statement_reads_lines_and_says_whose(self):
        """A second way to a line would be a way past the filter: it has to be written with one of its own, and named here."""
        said = []
        for name in sorted(os.listdir(os.path.dirname(HERE))):
            if name.endswith(".py"):
                with open(os.path.join(os.path.dirname(HERE), name), encoding="utf-8") as handle:
                    text = handle.read()
                said += [(name, text[found.start():found.start() + 700]) for found in re.finditer(r"\b(?:FROM|JOIN)\s+ledger_line\b", text)]
        self.assertEqual({name for name, _near in said}, {"rounds.py", "sessions.py", "verdicts.py"})
        self.assertTrue([near for _name, near in said if "writer_repo IS NOT DISTINCT FROM %s" in near.split("ORDER BY")[0]], "the read itself was found")
        for _name, near in said:
            one = re.match(r"(?:FROM|JOIN) ledger_line WHERE tenant_id = %s AND ledger = %s AND line_key = %s", near)
            self.assertTrue(one or re.search(r"writer_repo IS NOT DISTINCT FROM %(?:s|\(other\)s)[ \"]", near.split("ORDER BY")[0]), near[:300])

    def test_the_table_holds_it_too(self):
        import psycopg
        good = ("work.yml", "forge", TRIAL)
        for workflow, place, repo in (good, ("work.yml", "github", TRIAL), ("work.yml", "forge", "trial-control"), ("work-finish.yml", "github", None), ("work-judge.yml", "forge", None)):
            keep = lambda: self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, fields, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, writer_repo, kept_at) "
                                    "VALUES (%s, 'accounts', %s, '2026-12', '{}', 'x', repeat('a', 64), 'x', now(), %s, 9, %s, %s, now())", KEY, workflow, place, repo)
            if (workflow, place, repo) == good:
                keep()
                continue
            with self.assertRaises(psycopg.errors.CheckViolation, msg=(workflow, place, repo)):
                keep()


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Readers(StoreCase):
    """Each ledger with one line of the company's (account 1, GitHub's run) and one of the other repository's (account 2), written
    about the same by a run of the same number; read as the engine reads them, from the fetch step's ask to the reader's own code."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        case = cls("test_nothing_of_the_other_s_is_in_what_a_job_fetches")
        cls.at, cls.work = now(), fx.register(2_000_041, "work.yml", "work app#7 new a1", created=stamp(now() - timedelta(minutes=9)), updated=stamp(now() + timedelta(minutes=9)))
        fx.RUN_INFOS[2_000_042] = {**fx.RUN_INFOS[cls.work], "id": 2_000_042, "path": ".github/workflows/tick.yml", "display_title": "tick", "event": "schedule"}
        cls.since = {ledger: case.dual(ledger, "store") for ledger in ledgerstore.REGISTRY}
        for account, writer in ((1, {}), (2, THEIRS)):
            for ledger, body in case.bodies(account, cls.work).items():
                since = cls.since[ledger] if account == 1 else SINCE
                answer = case.write(ledger, body, cls.work, since, "store", **writer)
                case.assertEqual(answer["result"], "kept", (ledger, answer))

    def bodies(self, account: int, run: int) -> dict:
        issue, at, uid = 6 + account, now(), f"{account:08x}-0000-4000-8000-000000000000"
        cost = {"run": run, "at": stamp(at), "outcome": "ok", "seconds": 10.0, "calls": account, "rest": account, "graphql": 0, "github_seconds": 1.0,
                "groups": {name: {"seconds": 1.0, "calls": account} for name in (*plancost.GROUP_WORDS, "other")}}
        entry = {"act": "add_task", "arguments": {"title": "x"}, "why": "x"}
        event = {"keys": [f"merged/app#{issue}"], "started": True, "at": stamp(at), "nonce": "n"}
        return {
            "runs": markers.run_marker("handover", "app", issue, fx.EPOCH, "new", account, "", run=run) + "\nnote",
            "accounts": markers.account_line(account, at, "work app#7", run) + "\n" + markers.usage_line(account, {"window": "seven_day", "utilization": 0.4, "resets_at": at + timedelta(days=2)}, run),
            "github_spend": ghspend.line(run, 1, "work", "", {"finish": f"5000:{account}:0"}, at),
            "plan_cost": plancost.ledger_line(cost),
            "waits": markers.waits_comment(run, at, [{"repo": "app", "number": issue, "kind": "answer"}]),
            "acts": actrequests.comment(f"schedule/job/{run}/{account}", run, entry, "x"),
            "admin_proposals": adminrequests.comment(f"schedule/job/{run}/{account}", run, {"arguments": {"title": "x"}, "why": "x"}, "x"),
            "schedule_events": schedevents.line("job", run, event),
            "triage": triage.comment(f"plane/{uid}", "accept", "a" * 32, run, "x"),
            "lanes": triage.lane_comment(f"plane/{uid}", "queued", "", run, "x"),
            "keeper": keeper.comment(f"app#{issue}", "not_yet", "lead", "", "", "a" * 32, run, "x"),
            "grants": grants.line("app", issue, fx.EPOCH, "src/a.py", run, "x"),
            "stalls": stall.comment(("app", issue), 12, "a" * 40, stall.SHAPES[0], stall.STEP_NAMES[0], 1, run, "x"),
            "security_accepted": secaccept.comment(f"security/{account:016x}", "ACME-9", run, [f"{'a' * 40}:src/a.py:github-pat:{account}"], "x"),
            "findings": schedroute.finding_line(f"finding/{account:016x}/20261222", "plane", uid, "ACME-9", run),
            "experiments": experiments.comment(fx.CONTROL, issue, "a" * 16, "kept", run, {}),
            "quick_trial": quicktrial.line("stop", run, {"account": account}),
            "planted_defects": defects.comment(f"app#{issue}", {"kind": sorted(defects.KINDS)[0], "file": "a.py", "line": 1, "before": "a", "after": "b"}, "gate", "caught", run),
            "model_trials": comparison.briefs_comment("job", run, {}),
            "trials": ghosttrials.waits_line(f"{account:016x}", at + timedelta(days=1), "x", run),
            # The rest by their markers: what the store takes and gives is the same.
            **{ledger: f"<!-- agent-{word} account={account} run={run} -->\nwords with a run=9 in them" for ledger, word in (
                ("reviews", "ghost-tickets"), ("lead", "lead-ticket"), ("plane", "plane-ticket"), ("linear", "linear-ticket"), ("tracker", "tracker-item"), ("choices", "choice"),
                ("split", "split"), ("unstick", "unstick"), ("ghost_tickets", "ghost-ticket"), ("messages", "ghost-message"))},
        }

    def setUp(self):
        super().setUp()
        self.addCleanup(github.FORGE_RUNS.clear)
        self.addCleanup(lambda: setattr(runtime, "STORE_LEDGERS", None))
        self.at = now()

    def parts(self, repository: str = "") -> dict:
        """The fetch step's file, by its own code: the broker relays what it asks, and names the repository of a pass itself."""
        def relay(request, **_more):
            return self.ask("/v1/ledger/read", {**json.loads(request.data), **({"repository": repository} if repository else {})})
        with mock.patch.object(ledgers_fetch, "_identity", lambda _broker: "token"), mock.patch.object(ledgers_fetch.brokerclient, "answer", relay):
            found = {ledger: ledgers_fetch.fetch_ledger("http://broker.test:8080", ledger, self.at) for ledger in ledgerstore.LEDGERS}
        for ledger, part in found.items():
            if not part.get("complete"):      # the session store's run has compared it since it left GitHub
                part["complete"] = {"at": stamp(self.at), "watermark": 0, "months": part["months"], "refused": [],
                                    **({"edits": part["months"]} if ledger in ledgerstore.EDIT_SENSITIVE else {})}
        github.FORGE_RUNS.clear()
        ledgerread.learn_forge_runs(fx.CONTROL, found)
        return found

    def test_nothing_of_the_other_s_is_in_what_a_job_fetches(self):
        own, other = self.parts(), None
        for ledger, part in own.items():
            self.assertEqual(len(part["lines"]), 1, ledger)
            self.assertEqual({line["writer"].get("place", "github") for line in part["lines"]} - {"github"}, set(), ledger)
        self.assertEqual(github.FORGE_RUNS, {}, "and no run of its is taken for one of ours")
        other = self.parts(TRIAL)
        self.assertEqual({ledger for ledger, part in other.items() if part["lines"]}, set(ledgerstore.REGISTRY), "each has one there")

    def counted(self, repository: str = "") -> dict:
        """What each reader takes, as the accounts or tickets its lines are about."""
        parts = self.parts(repository)
        plan = planner._Planner(fx.cfg(), fx.FakeGitHub(), self.at, 2, ())
        plan.ledgers_store = parts
        with mock.patch.object(plan, "run_ok", return_value=True):          # whose run it is, not whether it ran
            plan.load_ledgers()
        runtime.STORE_LEDGERS = parts
        gh = mock.Mock(spec=["comments", "get"], side_effect=GitHubError(0, "GET", "x", "GitHub is out of reach"))
        seen = doctor_steps.Collector(gh, "acme", [], self.at, control_repo=fx.CONTROL)
        seen._ledger_config = fx.cfg()
        comments = lambda base: runtime.ledger_comments(gh, fx.cfg(), base, self.at)
        return {
            "the planner's runs": sorted({line["issue"] - 6 for line in plan.run_lines}),
            "the planner's limits": sorted({report["account"] for report in plan.reports}),
            "the planner's budgets": sorted(plan.usage),
            "the doctor's runs": sorted({line["issue"] - 6 for line in markers.run_entries(seen.ledger("Runs"), ACTIONS_BOT)}),
            "the doctor's budgets": sorted({week["account"] for week in seen.plan_weeks()}),
            "the doctor's accounts": sorted(int(account) for account in seen.accounts_answered()),
            "the doctor's GitHub spend": [row["counted"] for row in seen.github_spend()["budgets"].values()],
            "GitHub spend": [row["counted"] for entry in ghspend.entries(comments(ghspend.TITLE), ACTIONS_BOT) for row in entry["jobs"]["finish"].values()],
            "Plan cost": [entry["calls"] for entry in plancost.entries(comments(plancost.PLAN_COST_TITLE), ACTIONS_BOT)],
            "waits": [int(row["item"].split("#")[1]) - 6 for entry in markers.waits_entries(comments(markers.WAITS_TITLE), ACTIONS_BOT) for row in entry["rows"]],
            "acts": [int(line["key"][-1]) for line in actrequests.lines(comments(actrequests.TITLE), ACTIONS_BOT)],
            "proposals": [int(line["key"][-1]) for line in adminrequests.lines(comments(adminrequests.TITLE), ACTIONS_BOT)],
            "triage": [int(line["key"][6:14], 16) for line in triage.lines(comments(triage.TITLE), ACTIONS_BOT)],
            "lanes": [int(line["key"][6:14], 16) for line in triage.lane_lines(comments(triage.LANES_TITLE), ACTIONS_BOT)],
            "the keeper": [int(line["card"][-1]) - 6 for line in keeper.lines(comments(keeper.TITLE), ACTIONS_BOT)],
            "grants": [line["issue"] - 6 for line in grants.lines(comments(grants.TITLE), ACTIONS_BOT)],
            "stalls": [line["issue"] - 6 for line in stall.lines(comments(stall.TITLE), ACTIONS_BOT)],
            "declined findings": [int(found[-1]) for found in secaccept.accepted(secaccept.lines(comments(secaccept.TITLE), ACTIONS_BOT))],
            "findings": [int(key[8:24], 16) for key in schedroute.finding_lines(comments(schedroute.FINDINGS_TITLE), ACTIONS_BOT)],
            "experiments": [line["issue"] - 6 for line in experiments.lines(comments(experiments.TITLE), ACTIONS_BOT)],
            "the quick trial": [line["data"]["account"] for line in quicktrial.lines(comments(quicktrial.TITLE), ACTIONS_BOT)],
            "planted defects": [int(line["case"][-1]) - 6 for line in defects.lines(comments(defects.TITLE), ACTIONS_BOT)],
            "events": [int(key[-1]) - 6 for line in schedevents.lines(comments(schedevents.TITLE), ACTIONS_BOT) for key in line["keys"]],
        }

    def test_no_reader_counts_the_other_s_and_each_would_have(self):
        own, other = self.counted(), self.counted(TRIAL)
        for reader in own:
            self.assertEqual((own[reader], other[reader]), ([1], [2]), reader)


if __name__ == "__main__":
    unittest.main()
