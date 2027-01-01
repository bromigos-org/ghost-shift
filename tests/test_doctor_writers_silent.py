"""The shift doctor's alarm for a writer model or plan that worked every day
and went almost silent while work waited for it (ticket 4701;
agentlib/writersilence.py, agentlib/doctor.py `check_writers_silent`).

The replay is shaped on 2026-12-17 to 20: the lab's model (qwen3.8-flash-next)
did 77-91M tokens a day, then 30 starts, 28 of them control#4190 and #4370
started again and again and stopped before the model because their carried
work changed a file they no longer opened, and about 2M tokens. Every line is
written by the engine's own writers (markers.run_marker, markers.spent_line,
handoffnote.comment) and read back by its own readers, as the collector does."""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import doctor, handoffnote, markers, schedules, writersilence  # noqa: E402

import work  # noqa: E402  scripts/work.py

BOT = "github-actions[bot]"
NOW = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)      # the doctor's run just after 2026-12-20
TASK = "0" * 32
LAB_MODEL = "qwen3.8-flash-next"


def comment(body, at):
    return {"user": {"login": BOT}, "body": body, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}


class Ledgers:
    def __init__(self):
        self.runs, self.accounts, self.reviews, self.run_id = [], [], [], 1000

    def start(self, at, issue, family="lab", account=0, model=LAB_MODEL, repo="agents"):
        epoch = at.strftime("%Y%m%dT%H%M%SZ")
        plan = markers.plan_name(family, account)
        self.runs.append(comment(markers.run_marker("start", repo, issue, epoch, mode="new", account=account, task=TASK, run=1,
                                                    family=family, plan=plan, model=model), at))

    def spent(self, at, issue, tokens, family="lab", account=0, repo="agents"):
        self.run_id += 1
        self.accounts.append(comment(markers.spent_line(account, self.run_id, repo, issue, {"input": tokens - tokens // 10, "output": tokens // 10},
                                                        None, family=family), at))

    def ended(self, at, issue, ended, repo="agents"):
        self.run_id += 1
        note = handoffnote.note(f"{repo}#{issue}: a ticket", ended, "none", self.run_id, at, None, "none")
        self.reviews.append(comment(handoffnote.comment(repo, issue, TASK, note), at))

    def worked(self, day, tokens, runs, family="lab", account=0, model=LAB_MODEL, first_issue=5000):
        for n in range(runs):
            at = day + timedelta(minutes=40 * n + 5)
            self.start(at, first_issue + n, family, account, model)
            self.spent(at + timedelta(minutes=20), first_issue + n, tokens // runs, family, account)

    def measured(self, waiting=()):
        return writersilence.measure(markers.run_entries(self.runs, BOT), markers.spent_entries(self.accounts, BOT),
                                     handoffnote.entries(self.reviews, BOT), list(waiting), NOW)


def day(n):
    """The start of 2026-12-(17 + n)."""
    return datetime(2026, 12, 17 + n, 0, 0, tzinfo=timezone.utc)


def december_20(ledgers: Ledgers):
    for n, tokens in enumerate((85_000_000, 91_000_000, 77_000_000)):
        ledgers.worked(day(n), tokens, 20)
    not_open = f"{work.FILE_NOT_OPEN_WHY}; the agent's commits were not published: it changes scripts/work.py, which this ticket does not open"
    for n in range(28):
        at = day(3) + timedelta(minutes=45 * n + 1)
        issue = (4190, 4370)[n % 2]
        ledgers.start(at, issue)
        ledgers.ended(at + timedelta(seconds=30), issue, not_open)
    for n, issue in enumerate((4501, 4502)):
        at = day(3) + timedelta(hours=22, minutes=10 * n)
        ledgers.start(at, issue)
        ledgers.spent(at + timedelta(minutes=5), issue, 1_000_000)
        ledgers.ended(at + timedelta(minutes=6), issue, "the agent stopped without committing anything")


def found(ledgers, waiting=()):
    return doctor.check_writers_silent({"taken_at": "2026-12-21T00:00:00Z", "control_repo": "agents", "writers_silent": ledgers.measured(waiting)})


class Replay(unittest.TestCase):
    def test_december_20_files_one_ticket_for_the_lab_model(self):
        ledgers = Ledgers()
        december_20(ledgers)
        for n in range(4):                                 # a Claude account that kept working: no ticket for it
            ledgers.worked(day(n), 40_000_000, 10, family="claude", account=1, model="claude-opus-5-5", first_issue=6000 + 100 * n)
        tickets = [f for f in found(ledgers) if f.action == "ticket"]
        self.assertEqual([f.facts for f in tickets], [{"plan": "lab-model", "day": "2026-12-21"}])
        ticket = tickets[0]
        self.assertEqual((ticket.check, ticket.repo, ticket.lane), ("writers_silent", "agents", "coordinator"))
        self.assertIn(f"the lab's model ({LAB_MODEL})", ticket.summary)
        self.assertIn("2.0M tokens in the last 24 hours, after 85.0M, 91.0M, 77.0M a day", ticket.summary)
        text = "\n".join(ticket.evidence)
        self.assertIn("30 starts, 2 reached the model", text)
        self.assertIn("How its runs ended: its carried work changed a file the ticket does not open, so no model started 28", text)
        self.assertIn("control#4190 14 times, control#4370 14 times", text)
        self.assertIn("work.py `not_open`", ticket.ticket_body)

    def test_the_numbers_line_lists_every_writer_of_the_table(self):
        ledgers = Ledgers()
        december_20(ledgers)
        numbers = [f for f in found(ledgers) if f.key == "writers_silent:numbers"][0]
        self.assertEqual(numbers.action, "none")
        self.assertTrue(any(line.startswith("the lab's model") for line in numbers.evidence))
        self.assertTrue(any(line.startswith("Gemini: reviews only") for line in numbers.evidence))


class Quiet(unittest.TestCase):
    def test_quiet_when_idle_because_no_ticket_waits(self):
        ledgers = Ledgers()
        for n in range(3):
            ledgers.worked(day(n), 30_000_000, 8, family="gpt", model="gpt-6.2-sol")
        self.assertEqual([f for f in found(ledgers) if f.action == "ticket"], [])

    def test_quiet_when_a_card_waits_for_another_writer(self):
        ledgers = Ledgers()
        for n in range(3):
            ledgers.worked(day(n), 30_000_000, 8, family="gpt", model="gpt-6.2-sol")
        ledgers.start(day(0) + timedelta(hours=1), 7000, family="claude", account=2, model="claude-opus-5-5")
        self.assertEqual([f for f in found(ledgers, waiting=[("agents", 7000)]) if f.action == "ticket"], [])

    def test_a_card_waiting_for_it_is_work_waiting(self):
        ledgers = Ledgers()
        for n in range(3):
            ledgers.worked(day(n), 30_000_000, 8, family="gpt", model="gpt-6.2-sol")
        # control#5000 started on the ChatGPT plan on the first day and waits again now.
        tickets = [f for f in found(ledgers, waiting=[("agents", 5000)]) if f.action == "ticket"]
        self.assertEqual([f.facts["plan"] for f in tickets], ["chatgpt-plan"])
        self.assertIn("1 card of the status feed wait", "\n".join(tickets[0].evidence))

    def test_quiet_while_its_plan_rests_until_a_known_reset(self):
        """Replayed on 23 and 24 December: the ChatGPT plan reached its limit and the alarm rang on its first day, every run,
        though the tick knew when it lifts (`gpt_until`). Quiet while that reset is ahead; a reset gone by is news again."""
        ledgers = Ledgers()
        for n in range(3):
            ledgers.worked(day(n), 30_000_000, 8, family="gpt", model="gpt-6.2-sol")
        for until, rings in (("2026-12-21T22:00:00Z", False), ("2026-12-20T22:00:00Z", True)):
            with self.subTest(until=until):
                measured = dict(ledgers.measured(waiting=[("agents", 5000)]), resting={"chatgpt-plan": until})
                found_ = doctor.check_writers_silent({"taken_at": "2026-12-21T00:00:00Z", "control_repo": "agents", "writers_silent": measured})
                self.assertEqual([f.facts["plan"] for f in found_ if f.action == "ticket"], ["chatgpt-plan"] if rings else [])
                if not rings:
                    numbers = next(f for f in found_ if f.key == "writers_silent:numbers")
                    self.assertTrue(any(line.endswith(f"(resting at its plan's limit until {until})") for line in numbers.evidence))

    def test_quiet_without_n_working_days(self):
        ledgers = Ledgers()
        december_20(ledgers)
        ledgers.accounts = [c for c in ledgers.accounts if not c["created_at"].startswith("2026-12-18")]
        self.assertEqual([f for f in found(ledgers) if f.action == "ticket"], [])

    def test_quiet_while_it_still_works(self):
        ledgers = Ledgers()
        for n in range(4):
            ledgers.worked(day(n), 80_000_000 if n < 3 else 20_000_000, 20)
        self.assertEqual([f for f in found(ledgers) if f.action == "ticket"], [])

    def test_quiet_without_a_measurement(self):
        self.assertEqual(doctor.check_writers_silent({"taken_at": "2026-12-21T00:00:00Z"}), [])
        self.assertEqual(doctor.check_writers_silent({"taken_at": "2026-12-21T00:00:00Z", "writers_silent": {"writers": "x"}}), [])


class OneTable(unittest.TestCase):
    def test_table_covers_every_writer_model_and_plan(self):
        plans = [r["plan"] for r in writersilence.rows({"claude-account-2", "claude-account-1", "claude-account-x"})]
        self.assertEqual(plans, ["lab-model", "claude-account-1", "claude-account-2", "chatgpt-plan", "gemini"])
        self.assertEqual([r["words"] for r in writersilence.rows(set())], ["the lab's model", "the ChatGPT plan", "Gemini"])
        self.assertEqual({r["family"] for r in writersilence.WRITERS if r["writes"]}, set(markers.FAMILIES))

    def test_table_check_is_registered_like_every_other(self):
        self.assertIn(("writers_silent", doctor.check_writers_silent), doctor.CHECKS)
        self.assertIn("writers_silent", schedules.DOCTOR_CHECKS)
        self.assertIn("writers_silent", doctor.CONTROL_REPO_CHECKS)
        with open(os.path.join(ROOT, "docs", "shift-doctor.md"), encoding="utf-8") as handle:
            self.assertIn("| `writers_silent` |", handle.read())


class Collected(unittest.TestCase):
    """The collector reads the Reviews ledger's handoff notes once, in `yield_day`, and `writers_silent` counts its
    endings from them (tests/test_ledger_classes.py classifies `yield_day` as that ledger's reader)."""

    def collector(self, ledgers):
        from unittest.mock import patch
        from doctor import Collector
        from agentlib import runtime
        one = Collector(None, "bromigos-org", [{"name": "agents"}], NOW, control_repo="agents")
        one._ledger_issues = [{"number": 1, "title": "Runs 2026-12"}, {"number": 2, "title": "Accounts 2026-12"},
                              {"number": 3, "title": "Reviews 2026-12"}]
        stamp = lambda rows: [dict(c, updated_at=c["created_at"]) for c in rows]  # noqa: E731
        one._ledger_reads = {1: (None, stamp(ledgers.runs)), 2: (None, stamp(ledgers.accounts)), 3: (None, stamp(ledgers.reviews))}
        one.status_feed = lambda: ({"waiting": []}, "")
        store = patch.object(runtime, "STORE_LEDGERS", None)
        store.start()
        self.addCleanup(store.stop)
        return one

    def test_writers_silent_counts_the_endings_yield_day_read(self):
        ledgers = Ledgers()
        december_20(ledgers)
        one = self.collector(ledgers)
        one.yield_day()
        self.assertEqual(len(one.handoff_notes), 30)
        read, ledger = [], one.ledger
        one.ledger = lambda base, *a, **k: read.append(base) or ledger(base, *a, **k)
        lab = next(w for w in one.writers_silent()["writers"] if w["plan"] == "lab-model")
        # 28 runs stopped before their model on a file the ticket does not open, 2 stopped without a commit (december_20).
        self.assertEqual(lab["endings"], {"file_not_open": 28, "no_commit": 2})
        self.assertEqual(lab["windows"][0]["starts"], 30)
        self.assertNotIn("Reviews", read, "writers_silent reads the notes yield_day read, not the Reviews ledger again")

    def test_the_resting_plans_come_from_the_ticks_kept_plan(self):
        ledgers = Ledgers()
        december_20(ledgers)
        one = self.collector(ledgers)
        one._kept_plan = {"accounts": {"gpt_until": "2026-12-26T22:00:00Z", "held": {"3": "2026-12-21T05:00:00Z", "x": "bad"}}}
        self.assertEqual(one.writers_silent()["resting"], {"chatgpt-plan": "2026-12-26T22:00:00Z", "claude-account-3": "2026-12-21T05:00:00Z"})
        one._kept_plan = {"accounts": {}}
        self.assertNotIn("resting", one.writers_silent())

    def test_without_the_notes_it_still_measures_and_counts_no_ending(self):
        ledgers = Ledgers()
        december_20(ledgers)
        lab = next(w for w in self.collector(ledgers).writers_silent()["writers"] if w["plan"] == "lab-model")
        self.assertEqual(lab["endings"], {})
        self.assertEqual(lab["windows"][0]["starts"], 30)


if __name__ == "__main__":
    unittest.main()
