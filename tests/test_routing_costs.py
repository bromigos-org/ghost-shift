"""What each routing choice costs, stated (data/routing-costs.json) and real
(agentlib/routingcost.py; the doctor's weekly `routing_evidence`).

This business's own rows are held to its business.yml in
tests/test_this_business.py (`RoutingCosts`)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import fake_github as fx  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, routingcost, routingwatch

DATA = {"schema": 1, "chatgpt_credits_per_million": {"gpt-6.2-sol": [50, 2.5, 250]}, "rows": [
    {"plan": "copilot", "unit": "usd", "what": "A second look", "models": ["copilot-claude-sonnet-5.5"], "keys": ".*", "average": 4, "peak": 12},
    {"plan": "chatgpt", "unit": "credits", "what": "The gate", "models": ["gpt-6.2-sol"], "keys": "(^|-)review-gate$", "average": 9600, "peak": 26000}]}


def lab(copilot=(), chatgpt=()):
    def result(rows):
        return {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
    return {"results": {"plan_use_7d": result([*(({"model": m, "api_key_alias": k, "kind": "credits"}, v) for m, k, v in copilot),
                                               *(({"model": m, "api_key_alias": k, "kind": kind}, v) for m, k, kind, v in chatgpt)])}}


def reader(found):
    return lambda name: doctor.lab_series(found, name)


class Stated(unittest.TestCase):
    def test_a_row_without_both_numbers_is_refused(self):
        good = DATA["rows"][0]
        for broken in ({**good, "peak": None}, {**good, "peak": good["average"] - 1}, {**good, "models": []}, {k: v for k, v in good.items() if k != "what"}):
            with tempfile.TemporaryDirectory() as folder:
                os.makedirs(os.path.join(folder, "data"))
                with open(os.path.join(folder, "data", "routing-costs.json"), "w", encoding="utf-8") as handle:
                    json.dump({"schema": 1, "rows": [broken]}, handle)
                with self.assertRaises(routingcost.CostsError):
                    routingcost.load(folder)


class Real(unittest.TestCase):
    def test_the_week_carried_to_a_month_in_the_plans_own_unit(self):
        found = lab(copilot=[("copilot-claude-sonnet-5.5", "acme-review-gate", 700)],
                    chatgpt=[("gpt-6.2-sol", "acme-review-gate", "input", 10_000_000), ("gpt-6.2-sol", "acme-review-gate", "cached", 4_000_000),
                             ("gpt-6.2-sol", "acme-review-gate", "output", 1_000_000)])
        usd, credits = routingcost.spent(DATA, reader(found))
        self.assertAlmostEqual(usd["month"], 7 * 365 / 12 / 7, 3)
        self.assertAlmostEqual(credits["month"], (6 * 50 + 4 * 2.5 + 250) * 365 / 12 / 7, 3)

    def test_more_than_the_stated_peak_is_named_and_less_is_only_evidence(self):
        peak = next(r for r in DATA["rows"] if r["models"] == ["copilot-claude-sonnet-5.5"])["peak"]
        wrong, lines = routingcost.compare(DATA, reader(lab(copilot=[("copilot-claude-sonnet-5.5", "acme-review-gate", peak * 100 / 4.34)])))
        self.assertEqual((wrong, len(lines)), ([], 1))
        (over,), _ = routingcost.compare(DATA, reader(lab(copilot=[("copilot-claude-sonnet-5.5", "acme-review-gate", peak * 200)])))
        self.assertEqual(over["kind"], "over")
        self.assertIn("at the peak", over["said"])

    def test_a_paid_model_no_row_states_is_named_but_tests_and_people_are_not_routing(self):
        rows = [("copilot-claude-opus-5.5", key, 2000) for key in ("acme-review-gate", "bromigo", "ghost-owner-workstation")]
        (found,), _ = routingcost.compare(DATA, reader(lab(copilot=rows)))
        self.assertEqual(found["kind"], "unstated")
        self.assertIn("acme-review-gate", found["said"])
        self.assertNotIn("ghost-owner", found["said"])

    def test_no_lab_says_nothing(self):
        self.assertEqual(routingcost.compare(DATA, reader(None)), ([], []))

    def test_the_weekly_check_files_it(self):
        measured = routingwatch.measure([], [], [], {}, fx.NOW)
        github = {"taken_at": doctor.iso(fx.NOW), "control_repo": "control", "routing_evidence": measured, "routing_costs": DATA}
        (calm,) = doctor.check_routing_evidence(github, lab(copilot=[("copilot-claude-sonnet-5.5", "acme-review-gate", 10)]))
        self.assertEqual(calm.action, "none")
        (found,) = doctor.check_routing_evidence(github, lab(copilot=[("copilot-claude-sonnet-5.5", "acme-review-gate", 20000)]))
        self.assertEqual(found.action, "ticket")
        self.assertIn("a month at the last seven days' pace", found.ticket_body)


if __name__ == "__main__":
    unittest.main()
