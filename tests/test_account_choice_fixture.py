"""The shared account-choice cases, through the planner's own
`pick_account`.

`tests/fixtures/account-choice.json` is a byte-identical copy of brodec's
`engine/crates/brodec-machine/tests/fixtures/account-choice.json`, which
brodec-machine's `tests/account_choice.rs` runs through its Rust `choose`.
Both suites pin the same sha256 (`FIXTURE_SHA256`), so the copies match:
a change to the cases lands in both repositories, with the pin, or fails
one of them. Where the two implementations choose differently today, the
case says so (`known_difference`) and each side asserts its own answer, so
a fix in either shows here as a failed case until the fixture records it.

Each case is set into a planner as `load_ledgers` would leave it (its usage
readings, its benches, the runs in flight) and `pick_account` is asked once
for a new attempt on `app#1`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import unittest
from datetime import datetime, timedelta

import fake_github as fx
from agentlib import planner, policy

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "fixtures", "account-choice.json")
# The same value is in brodec's engine/crates/brodec-machine/tests/account_choice.rs.
# Change the cases in both repositories and this pin in both, in paired pull requests.
FIXTURE_SHA256 = "1ffdeaad6d3f7754db3a979f364dc86e1048d8016e6684729f76d93a4838d88c"
# A local checkout of brodec, when there is one, is compared byte for byte too.
BRODEC_COPY = os.path.join(os.environ.get("BRODEC_ROOT") or os.path.join(HERE, "..", "..", "brodec"),
                           "engine", "crates", "brodec-machine", "tests", "fixtures", "account-choice.json")


def load() -> tuple[bytes, dict]:
    with open(FIXTURE, "rb") as handle:
        raw = handle.read()
    return raw, json.loads(raw)


def hours(value) -> timedelta:
    return timedelta(hours=float(value))


def planner_for(fixture: dict, case: dict) -> planner._Planner:
    now = datetime.fromisoformat(fixture["now"].replace("Z", "+00:00"))
    limits = fixture["config"]
    settings = dataclasses.replace(
        fx.cfg(),
        writers_account_five_hour_pct=limits["account_five_hour_pct"],
        writers_account_week_pct=limits["account_week_pct"],
        writers_account_pace_margin_pct=limits["account_pace_margin_pct"],
    )
    gh = fx.FakeGitHub()
    gh.add_repo("app")
    accounts = case["accounts"]
    p = planner._Planner(settings, gh, now, len(accounts), ())
    order = dict(policy.SCHEDULE_CLAUDE_DEFAULTS, run_cost_tenths=limits["run_cost_tenths"])
    p.claude_order = lambda: order
    p.last_account = int(case.get("last") or 0)
    # This work item's own benches: the accounts it already reached a limit on.
    p.reports = [{"kind": "work", "key": "app#1", "account": int(name)} for name in case.get("tried") or ()]
    flight = 0
    for number, account in enumerate(accounts, start=1):
        assert account["name"] == str(number), "the planner's accounts are 1..N, in order"
        until = account.get("limited_for_hours")
        if until is not None and float(until) > 0:
            p.limited[number] = now + hours(until)
        week = account.get("week")
        if week:
            p.usage[number] = {"window": "seven_day", "utilization": week["used"], "resets_at": now + hours(week["resets_in_hours"]),
                               "written": now - hours(week.get("written_hours_ago", 1))}
        five = account.get("five_hour")
        if five:
            p.usage_five[number] = {"window": "five_hour", "utilization": five["used"], "resets_at": now + hours(five["resets_in_hours"]),
                                    "written": now - hours(five.get("written_hours_ago", 1))}
        for ago in account.get("in_flight_started_hours_ago") or ():
            flight += 1
            p.in_flight.append((number, now - hours(ago), "app", 1000 + flight))
            p.running_on[number] = p.running_on.get(number, 0) + 1
    return p


class SharedAccountCases(unittest.TestCase):
    def test_the_copy_matches_brodec(self):
        raw, _ = load()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), FIXTURE_SHA256,
                         "tests/fixtures/account-choice.json changed: it is a copy of brodec's "
                         "engine/crates/brodec-machine/tests/fixtures/account-choice.json. Change both, "
                         "and FIXTURE_SHA256 here and in brodec's tests/account_choice.rs.")
        if os.path.exists(BRODEC_COPY):
            with open(BRODEC_COPY, "rb") as handle:
                self.assertEqual(handle.read(), raw, f"{BRODEC_COPY} differs from this copy")

    def test_every_difference_is_named(self):
        _, fixture = load()
        names = [case["name"] for case in fixture["cases"]]
        self.assertEqual(len(names), len(set(names)), "case names are unique")
        for case in fixture["cases"]:
            with self.subTest(case=case["name"]):
                expect = case["expect"]
                self.assertEqual(set(expect), {"python", "rust"})
                differ = expect["python"] != expect["rust"]
                self.assertEqual(differ, bool(case.get("known_difference")),
                                 "a case says known_difference exactly when the two answers differ")

    def test_the_planner_chooses_as_recorded(self):
        _, fixture = load()
        for case in fixture["cases"]:
            with self.subTest(case=case["name"]):
                p = planner_for(fixture, case)
                got = p.pick_account("app", 1)
                self.assertEqual(None if got is None else str(got), case["expect"]["python"], p.account_reasons)


if __name__ == "__main__":
    unittest.main()
