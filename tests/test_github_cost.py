"""What GitHub costs us each week (ticket 756; docs/shift-doctor.md, "What
GitHub costs us"): four figures, each with its source, counted by the shift
doctor, in the retro and on the fleet plan's page, and a ticket for the
coordinator past 4 hours. The fixture is githubstatus.com's incident history
as it stood on 2026-12-02, with that day's "Incident with Webhooks and
Actions" (16:26 to 20:51 UTC), which must appear in the week's report."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW, own_business  # noqa: F401  (sets up the import path)

from agentlib import doctor, ghcost, ghstatus, markers, pagefile, plancost, retro
import doctor as doctor_steps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _labels() -> tuple:
    """The business's own state and digest labels, as the collection asks for
    them (a copy of the tests for another business names its own)."""
    try:
        cfg = own_business()
        return cfg.label("state"), cfg.label("digest")
    except Exception:  # noqa: BLE001 - no business.yml: the collection's own fallback
        return "agent-state", "digest"


STATE_LABEL, DIGEST_LABEL = _labels()


def _schedules() -> str:
    """Our schedules/, where a once-a-day `retro` lives; a copy of the tests
    for another business has its own, so one with a daily `retro` is made."""
    ours = os.path.join(ROOT, "schedules")
    if os.path.isfile(os.path.join(ours, "retro.md")):
        return ours
    made = tempfile.mkdtemp(prefix="ghcost-schedules-")
    atexit.register(shutil.rmtree, made, True)      # made once, at import
    with open(os.path.join(made, "retro.md"), "w", encoding="utf-8") as handle:
        handle.write("---\nname: Retro\nwhen: daily 08:00\ntools: [github-read]\n---\nA prompt long enough to count as a prompt for the loader.\n")
    return made


SCHEDULES = _schedules()


# The fleet plan's page, as pages/fleet-plan.json carries it, built here: a
# copy of the tests for another business has no pages/ of ours.
FLEET_PLAN = {"schema": 1, "title": "Fleet architecture and improvement plan", "widgets": [
    {"id": "note", "kind": "note", "title": "Note"},
    {"id": "github-cost", "kind": "note", "title": "What GitHub costs us", "size": "wide",
     "hint": "The shift doctor's weekly figures, each from its source", "options": {"fill": "github_cost"}}]}


def fleet_plan_page() -> dict:
    """pagefile.load on the page above, from a folder of its own."""
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, pagefile.PAGES_DIR))
        with open(os.path.join(root, pagefile.PAGES_DIR, "fleet-plan.json"), "w", encoding="utf-8") as handle:
            json.dump(FLEET_PLAN, handle)
        return pagefile.load(root, "fleet-plan")
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "doctor", "githubstatus-incidents-2026-12-02.json")
BOT = "github-actions[bot]"
TAKEN = datetime(2026, 12, 2, 23, 20, tzinfo=timezone.utc)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def comment(body: str, when: datetime) -> dict:
    return {"user": {"login": BOT}, "body": body, "created_at": iso(when)}


def plan_line(when: datetime, outcome: str = "ok", yielded: str = "", lagged: int = 0) -> dict:
    cost = plancost.snapshot(outcome, 12.0, 40, 2, 3.0, {}, run=1000, at=when)
    if yielded:
        cost = plancost.with_yield(cost, yielded)
    if lagged:
        cost["lagged"] = lagged
    return comment(plancost.ledger_line(cost), when + timedelta(seconds=40))


class FakeGitHub:
    """Only what `Collector.github_cost` reads, from the control repository."""

    def __init__(self):
        self.calls = 0
        self.issues = [
            {"number": 10, "title": "Runs 2026-12", "user": {"login": BOT}, "created_at": "2026-12-01T00:00:05Z"},
            # Made again at 17:10 while GitHub's list hid #10 (runtime.titled_issue closes it).
            {"number": 30, "title": "Runs 2026-12", "user": {"login": BOT}, "created_at": "2026-12-02T17:10:00Z"},
            {"number": 11, "title": "Plan cost 2026-12", "user": {"login": BOT}, "created_at": "2026-12-01T00:00:06Z"},
            {"number": 12, "title": "Plan cost 2026-11", "user": {"login": BOT}, "created_at": "2026-11-01T00:00:06Z"},
            {"number": 13, "title": "Waits 2026-12", "user": {"login": BOT}, "created_at": "2026-12-01T00:00:07Z"},
            # Someone's own issue with a ledger's title counts for nothing.
            {"number": 14, "title": "Runs 2026-12", "user": {"login": "someone"}, "created_at": "2026-12-02T09:00:00Z"},
        ]
        plans = [plan_line(at("2026-11-30T08:00:00Z") + timedelta(minutes=10 * n)) for n in range(6)]
        plans += [plan_line(at("2026-12-01T10:01:00Z")), plan_line(at("2026-12-02T15:10:00Z"), lagged=2),
                  plan_line(at("2026-12-02T17:00:00Z"), "yielded", "too_soon"), plan_line(at("2026-12-02T17:03:00Z"), "yielded", "too_soon"),
                  plan_line(at("2026-12-02T17:20:00Z"), "yielded", "behind_pace"), plan_line(at("2026-12-02T18:00:00Z"), "yielded", "too_soon"),
                  plan_line(at("2026-12-02T18:30:00Z"), "yielded", "behind_pace"), plan_line(at("2026-12-02T19:00:00Z"), "no_allowance", "no_allowance")]
        self.ledger = {
            11: plans,
            # A line of last month, before the week: not counted.
            12: [plan_line(at("2026-11-29T12:00:00Z"), "yielded", "too_soon")],
            10: [
                # Labelled at 15:00, the next full Plan at 15:10: ten minutes waiting for a tick.
                comment(markers.run_marker("start", "app", 7, markers.epoch_of(at("2026-12-02T15:00:00Z")), mode="new", run=501),
                        at("2026-12-02T15:12:00Z")),
                # Its second start of the same count is not its first.
                comment(markers.run_marker("start", "app", 7, markers.epoch_of(at("2026-12-02T15:00:00Z")), mode="new", run=502),
                        at("2026-12-02T21:00:00Z")),
                # Labelled at 10:00, the Plan at 10:01: a minute, not delayed.
                comment(markers.run_marker("start", "app", 8, markers.epoch_of(at("2026-12-01T10:00:00Z")), mode="new", run=503),
                        at("2026-12-01T10:02:00Z")),
                # Labelled before the week: not this week's polling.
                comment(markers.run_marker("start", "app", 9, markers.epoch_of(at("2026-11-28T10:00:00Z")), mode="new", run=504),
                        at("2026-11-30T08:20:00Z")),
            ],
            30: [],
            13: [comment(markers.waits_comment(600, at("2026-12-02T17:40:00Z"), [{"repo": "app", "number": 7, "kind": "checks"},
                                                                                 {"repo": "app", "number": 8, "kind": "checks"},
                                                                                 {"repo": "web", "number": 3, "kind": "queued"}]),
                         at("2026-12-02T17:40:30Z")),
                 comment(markers.waits_comment(601, at("2026-12-02T12:00:00Z"), [{"repo": "app", "number": 7, "kind": "checks"}]),
                         at("2026-12-02T12:00:30Z"))],
        }
        self.digests = [
            {"number": 40, "title": "Retro: 2026-11-18 to 2026-12-02", "user": {"login": BOT}, "created_at": "2026-12-02T15:20:00Z",
             "labels": [{"name": "digest"}, {"name": "schedule:retro"}]},
            # The same day's digest again: the job ran again because the list hid the first.
            {"number": 41, "title": "Retro: 2026-11-18 to 2026-12-02", "user": {"login": BOT}, "created_at": "2026-12-02T17:50:00Z",
             "labels": [{"name": "digest"}, {"name": "schedule:retro"}]},
            # A job that runs hourly files many digests a day by design.
            {"number": 42, "title": "Shift doctor: 2026-12-02 17:20", "user": {"login": BOT}, "created_at": "2026-12-02T17:21:00Z",
             "labels": [{"name": "digest"}, {"name": "schedule:shift-doctor"}]},
            {"number": 43, "title": "Shift doctor: 2026-12-02 17:20", "user": {"login": BOT}, "created_at": "2026-12-02T17:22:00Z",
             "labels": [{"name": "digest"}, {"name": "schedule:shift-doctor"}]},
        ]
        self.runs = [
            {"id": 1, "created_at": "2026-12-02T17:02:00Z", "run_started_at": "2026-12-02T18:41:00Z", "status": "completed", "conclusion": "success"},
            {"id": 2, "created_at": "2026-12-02T17:30:00Z", "run_started_at": None, "status": "completed", "conclusion": "startup_failure"},
            {"id": 3, "created_at": "2026-12-02T19:00:00Z", "run_started_at": "2026-12-02T19:00:30Z", "status": "completed", "conclusion": "success"},
        ]
        self.windows = []

    def paginate(self, path, params=None, key=None, max_pages=50):
        self.calls += 1
        params = params or {}
        if path == "repos/acme/control/issues" and params.get("labels") == STATE_LABEL:
            return list(self.issues)
        if path == "repos/acme/control/issues" and params.get("labels") == DIGEST_LABEL:
            return list(self.digests)
        if path == "repos/acme/control/actions/runs":
            self.windows.append(params["created"])
            start, end = (at(part) for part in params["created"].split(".."))
            return [r for r in self.runs if start <= at(r["created_at"]) <= end]
        raise AssertionError(f"unexpected read {path} {params}")

    def comments(self, owner, repo, number, since=None):
        self.calls += 1
        return [c for c in self.ledger.get(number, []) if since is None or c["created_at"] >= since]


REAL_INCIDENTS = ghstatus.incidents


def collected(gh=None, fixture=FIXTURE):
    gh = gh or FakeGitHub()
    with open(fixture, "rb") as handle:
        raw = handle.read()
    with mock.patch.dict(os.environ, {"AGENTS_STATUS_PAGE": "on"}), \
            mock.patch.object(ghstatus, "incidents", lambda fetch=None: REAL_INCIDENTS(lambda url: raw)):
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", schedules_dir=SCHEDULES)
        return collector.github_cost(), gh


def week_report():
    cost, _gh = collected()
    return doctor.run_checks({"github_cost": cost, "taken_at": iso(TAKEN), "control_repo": "control", "checks": ["github_cost"]}, None)


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class ALedgerTheConfigurationMoves(unittest.TestCase):
    def cost(self, source, held):
        """github_cost with Plan cost's source named, and the job's store file holding `held` (None: the job has none)."""
        import dataclasses
        from agentlib import config as config_mod
        cfg = dataclasses.replace(config_mod.load(need_timezone=False), ledger_sources={"plan_cost": source})
        asked = []

        def kept(_gh, _cfg, base, *_args, **_kw):
            asked.append(base)
            return held
        with mock.patch.object(config_mod, "load", return_value=cfg), \
                mock.patch.object(doctor_steps.runtime, "STORE_LEDGERS", None if held is None else {}), \
                mock.patch.object(doctor_steps.runtime, "ledger_comments", kept):
            return collected()[0], asked

    def test_it_is_read_through_the_reader_that_knows_the_store(self):
        cost, asked = self.cost("store", [plan_line(at("2026-12-02T15:10:00Z"))])
        self.assertEqual(asked, ["Plan cost"])
        self.assertNotIn("the Plan cost ledger", cost["unread"])

    def test_with_no_copy_it_is_unread_and_never_githubs_part(self):
        self.assertIn("the Plan cost ledger", self.cost("store", None)[0]["unread"])
        self.assertNotIn("the Plan cost ledger", self.cost("dual", None)[0]["unread"])


class TheStatusPagesHistory(unittest.TestCase):
    def test_todays_incident_is_read_and_trimmed(self):
        with open(FIXTURE, "rb") as handle:
            found, why = ghstatus.incidents(lambda url: handle.read())
        self.assertEqual(why, "")
        today = next(i for i in found if i["id"] == "121bhnw0ptrb")
        self.assertEqual(today, {"id": "121bhnw0ptrb", "name": "Incident with Webhooks and Actions", "impact": "critical",
                                 "started_at": "2026-12-02T16:26:01.671Z", "resolved_at": "2026-12-02T20:51:24.527Z",
                                 "components": ["Actions", "Issues", "Pull Requests", "Webhooks"], "link": "https://stspg.io/1vhl5mtky7g3"})
        self.assertEqual(ghcost.watched_parts(today), ["Actions", "Issues"])

    def test_an_unreadable_history_is_a_reason_not_a_crash(self):
        def fails(url):
            raise OSError("no route")
        self.assertEqual(ghstatus.incidents(fails)[0], None)
        self.assertIn("could not be read", ghstatus.incidents(fails)[1])
        self.assertEqual(ghstatus.incidents(lambda url: b'{"page": {}}'), (None, "githubstatus.com's incident history was not the expected shape"))

    def test_an_incident_that_names_no_part_counts_by_its_title(self):
        self.assertEqual(ghcost.watched_parts({"name": "Incident with Actions", "components": []}), ["Actions"])
        self.assertEqual(ghcost.watched_parts({"name": "Disruption with some GitHub services", "components": []}), [])
        self.assertEqual(ghcost.watched_parts({"name": "Incident with Actions", "components": ["Copilot"]}), [])


class TheWeeksReport(unittest.TestCase):
    def test_todays_outage_is_in_the_weeks_report_with_each_figure_and_its_source(self):
        findings, problems = week_report()
        self.assertEqual(problems, [])
        report = next(f for f in findings if f.key == "github_cost:2026w49")
        self.assertEqual((report.check, report.severity, report.action), ("github_cost", "info", "none"))
        self.assertEqual(report.summary,
                         "GitHub cost us 4.6 h in the week of 2026-11-30 (to 12-02 23:20 UTC): 4.4 h GitHub was down or degraded while work "
                         "waited (Actions, Issues; 4.4 h on githubstatus.com); 4 runs repeated or lost to list lag; 6 of 14 Plans yielded for "
                         "the API allowance; 1 of 2 starts delayed by polling (0.2 h).")
        outage, lag, allowance, polling, span = report.evidence[:5]
        self.assertTrue(outage.startswith("Outage: 4.4 h while our work waited, of 4.4 h GitHub reported down or degraded. Source: "
                                          "githubstatus.com's incident history"), outage)
        self.assertTrue(lag.startswith("List lag: 4 (1 digests filed twice, 1 ledger issues made twice, 2 items found only by the GraphQL "
                                       "fallbacks)"), lag)
        self.assertTrue(allowance.startswith("API allowance: 6 of 14 Plans yielded (3 too soon, 2 behind pace, 1 no allowance). Source: "
                                             "the Plan cost ledger's `yielded` lines"), allowance)
        self.assertTrue(polling.startswith("Polling: 1 of 2 starts waited for a tick, 0.2 h in all (median 10 min, longest 10 min). Source: "
                                           "the Runs ledger"), polling)
        self.assertTrue(all("Source: " in line for line in (outage, lag, allowance, polling)))
        self.assertEqual(span, "12-02 16:26 to 12-02 20:51 UTC, 4.42 h, critical: Incident with Webhooks and Actions (Actions, Issues); "
                               "2 of our runs waited, 1 ticks waited on checks. https://stspg.io/1vhl5mtky7g3")

    def test_past_four_hours_the_coordinator_gets_one_ticket_a_week(self):
        findings, _ = week_report()
        ticket = next(f for f in findings if f.key == "github_cost:2026w49:over")
        self.assertEqual((ticket.action, ticket.repo, ticket.lane, ticket.kind), ("ticket", "control", "coordinator", "ops"))
        self.assertEqual(ticket.ticket_title, "GitHub cost us 4.6 hours in the week of 2026-11-30")
        self.assertIn("Incident with Webhooks and Actions", ticket.ticket_body)
        self.assertIn("## Done when", ticket.ticket_body)
        # The same week again: the same fingerprint, so it is filed once.
        again, _ = week_report()
        self.assertEqual(next(f for f in again if f.key == ticket.key).fingerprint, ticket.fingerprint)
        self.assertIn("github_cost", doctor.CONTROL_REPO_CHECKS)

    def test_a_quiet_week_is_reported_and_files_nothing(self):
        cost = {"week": "2026w49", "incidents": [], "plans": [], "starts": []}
        findings, _ = doctor.run_checks({"github_cost": cost, "taken_at": iso(TAKEN), "control_repo": "control", "checks": ["github_cost"]}, None)
        self.assertEqual([f.key for f in findings], ["github_cost:2026w49"])
        self.assertIn("GitHub cost us 0 h", findings[0].summary)

    def test_the_collection_reads_the_runs_of_the_outage_only(self):
        cost, gh = collected()
        self.assertEqual(gh.windows, ["2026-12-02T16:26:01Z..2026-12-02T20:51:24Z"])
        self.assertEqual(sorted(r["id"] for r in cost["our_runs"]), [1, 2, 3])
        self.assertEqual(cost["check_waits"], [{"at": "2026-12-02T17:40:00Z", "count": 2}])
        self.assertEqual([d["number"] for d in cost["duplicate_ledgers"]], [30])
        self.assertEqual([d["number"] for d in cost["duplicate_digests"]], [41])
        self.assertEqual(cost["unread"], [])

    def test_without_the_status_page_the_rest_is_still_counted(self):
        cost, _gh = collected()
        cost = dict(cost, incidents=None, unread=["githubstatus.com's incident history could not be read (OSError)"])
        fig = ghcost.figures(cost, TAKEN)
        self.assertEqual((fig["outage"]["read"], fig["outage"]["hours"], fig["lag"]["count"]), (False, 0, 4))
        self.assertIn("the status page could not be read", ghcost.line(fig))
        self.assertIn("Could not read: githubstatus.com's incident history could not be read (OSError)", ghcost.evidence(fig))

    def test_an_outage_nobody_waited_in_costs_nothing(self):
        cost, _gh = collected()
        fig = ghcost.figures(dict(cost, our_runs=[r for r in cost["our_runs"] if r["id"] == 3], check_waits=[]), TAKEN)
        self.assertEqual((fig["outage"]["status_hours"], fig["outage"]["hours"]), (4.4, 0))
        self.assertFalse(fig["over"])


class WhereTheLineGoes(unittest.TestCase):
    def state(self):
        cost, _gh = collected()
        return doctor.github_cost_state({}, {"github_cost": cost, "taken_at": iso(TAKEN)})

    def test_the_doctors_state_keeps_this_week_and_last(self):
        state = self.state()
        self.assertEqual((state["current"]["week"], state["previous"]), ("2026w49", None))
        monday = {"github_cost": {"week": "2026w50", "incidents": []}, "taken_at": "2026-12-07T00:20:00Z"}
        rolled = doctor.github_cost_state({"github_cost": state}, monday)
        self.assertEqual((rolled["current"]["week"], rolled["previous"]["week"], rolled["previous"]["total_hours"]), ("2026w50", "2026w49", 4.6))
        later = doctor.github_cost_state({"github_cost": rolled}, dict(monday, taken_at="2026-12-07T01:20:00Z"))
        self.assertEqual(later["previous"]["week"], "2026w49")
        kept, _ = doctor.update_state({"github_cost": state}, [], TAKEN)
        self.assertEqual(kept["github_cost"], state)

    def test_the_retro_says_both_weeks(self):
        numbers = retro.compute([], [], {}, "bot[bot]", TAKEN, github_cost=self.state())
        top = retro.render(numbers)
        self.assertIn("| What GitHub cost us, this week so far (the shift doctor) | GitHub cost us 4.6 h in the week of 2026-11-30", top)
        self.assertNotIn("last week", top)
        self.assertNotIn("What GitHub cost us", retro.render(retro.compute([], [], {}, "bot[bot]", TAKEN)))

    def test_the_fleet_plans_page_carries_it_filled_by_code(self):
        page = fleet_plan_page()
        self.assertEqual(pagefile.fills(page), ["github_cost"])
        body = pagefile.save_body(page, "fleet-plan", "The run's note.", "fleet-plan-1-1", "this run", {"github_cost": ghcost.page_text(self.state())})
        filled = next(w for w in body["widgets"] if w["id"] == "github-cost")
        self.assertTrue(filled["options"]["text"].startswith("**This week so far:** GitHub cost us 4.6 h in the week of 2026-11-30"))
        self.assertIn("Polling: the Runs ledger's first start", filled["options"]["text"])
        self.assertEqual(pagefile.id_shaped(filled["options"]["text"]), [])
        empty = pagefile.save_body(page, "fleet-plan", "The run's note.", "fleet-plan-1-1", "this run")
        self.assertEqual(next(w for w in empty["widgets"] if w["id"] == "github-cost")["options"], {"text": "Nothing to show this run."})
        self.assertIn("Not counted yet", ghcost.page_text(None))

    def test_a_fill_the_engine_does_not_know_refuses_the_file(self):
        page = fleet_plan_page()
        data = {"schema": 1, "title": page["title"], "widgets": [{"id": "note", "kind": "note", "title": "Note"},
                                                                 {"id": "x", "kind": "note", "title": "X", "options": {"fill": "weather"}}]}
        with self.assertRaises(pagefile.PageFileError):
            pagefile.check(data, "fleet-plan")
        with self.assertRaises(pagefile.PageFileError):
            pagefile.check(dict(data, widgets=[data["widgets"][0], {"id": "x", "kind": "note", "title": "X",
                                                                    "options": {"fill": "github_cost", "text": "words"}}]), "fleet-plan")


class TheHiddenItemsAreCounted(unittest.TestCase):
    def test_the_plan_cost_line_says_what_the_fallbacks_found(self):
        class Client:
            lagged_found = {("control", 30), ("app", 7)}
        cost = plancost.with_allowance(plancost.snapshot("ok", 1.0, 2, 0, 0.1, {}, run=7, at=TAKEN), Client())
        line = plancost.ledger_line(cost)
        self.assertIn(" lagged=2", line)
        (entry,) = plancost.entries([comment(line, TAKEN)], BOT)
        self.assertEqual(entry["lagged"], 2)
        self.assertNotIn("lagged=", plancost.ledger_line(plancost.with_allowance(plancost.snapshot("ok", 1.0, 2, 0, 0.1, {}, run=7, at=TAKEN), object())))

    def test_the_rest_lists_lag_is_remembered_on_the_client(self):
        from agentlib import runtime

        class Client:
            def issues(self, owner, repo, labels=None, state="open", since=None):
                return [{"number": 1}]

            def labelled_issue_numbers_graphql(self, owner, repo, labels, state):
                return [(1, "2026-12-02T10:00:00Z"), (5, "2026-12-02T17:00:00Z")]

            def issue(self, owner, repo, number):
                return {"number": number, "title": "A digest"}
        client = Client()
        found = runtime.labelled_issues(client, "acme", "control", "digest")
        self.assertEqual([i["number"] for i in found], [5, 1])
        self.assertEqual(client.lagged_found, {("control", 5)})


if __name__ == "__main__":
    unittest.main()
