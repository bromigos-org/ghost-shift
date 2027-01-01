"""`traces-read` and the Dossier "Model costs and quality" (ticket 638;
docs/schedules.md, "Model costs and quality"): the observe job asks the
broker for the business's model usage, the model job writes it with the
spend split as `_costs.json`, and code writes every number of the digest
and the page, the model's words only under them.

    python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from fake_github import own_business  # noqa: F401  (this repository's files, for what any business's hold)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import doctor  # noqa: E402
import schedule  # noqa: E402
from agentlib import brokerclient, config, costs, pagefile, schedules  # noqa: E402

JOB = "---\nname: Costs\nwhen: daily 06:40\ntools: [traces-read]\npage: true\n---\nThe week's model costs.\n"


def row(name, calls, tokens_in, tokens_out, usd):
    return {"name": name, "calls": calls, "input_tokens": tokens_in, "output_tokens": tokens_out, "cache_read_tokens": 0, "api_equivalent_usd": usd}


USAGE = {
    "schema": 1, "window": {"days": 7, "until": "2026-12-02T14:40:00Z"},
    "totals": row("", 30, 3_000_000, 200_000, 61.5),
    "by": {
        "plan": [row("claude-max", 10, 2_000_000, 100_000, 55.0), row("lab", 15, 900_000, 80_000, 0.0), row("chatgpt", 5, 100_000, 20_000, 6.5)],
        "model": [row("claude-opus-5-5", 10, 2_000_000, 100_000, 55.0), row("qwen3-coder", 15, 900_000, 80_000, 0.0),
                  row("gpt-5.5", 5, 100_000, 20_000, 6.5)],
        "workflow": [row("work", 12, 2_100_000, 120_000, 58.0), row("schedule", 18, 900_000, 80_000, 3.5)],
        "ghost": [row("wraith", 8, 1_500_000, 90_000, 40.0)], "project": [row("app", 12, 2_100_000, 120_000, 58.0)],
        "family": [], "schedule": [],
    },
    "per_day": [], "tickets": [{"ticket": "ticket 640", **row("", 4, 900_000, 40_000, 22.25)}],
    "coverage": {"generations": 30, "no_ticket": 2, "no_family": 1, "unpriced_models": [{"model": "qwen3-coder", "calls": 15}]},
    # The Claude pool over every company in the window: this company's 2,100,000 tokens are a quarter of it.
    "pool": {"claude-max": {"tokens": 8_400_000, "calls": 40}, "chatgpt": {"tokens": 240_000, "calls": 9}},
}


class TheTool(unittest.TestCase):
    def test_a_job_reads_it_and_the_prompt_says_code_writes_the_numbers(self):
        job = schedules.parse("model-costs", JOB)
        self.assertEqual(job.tools, ("traces-read",))
        text, _ = schedule.build_prompt(own_business(), job, [], datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertIn("_costs.json", text)
        self.assertIn("Code writes the numbers", text)

    def test_never_beside_the_web_and_never_in_public(self):
        for bad in ("tools: [traces-read, web]", "tools: [traces-read]\nvisibility: public"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("model-costs", JOB.replace("tools: [traces-read]", bad))

    @unittest.skipUnless(os.path.isfile(os.path.join(ROOT, "schedules", "model-costs.md")), "a copy of the engine without this business's schedules/")
    def test_the_company_s_own_job_and_page_load(self):
        job = schedules.load_one(os.path.join(ROOT, "schedules"), "model-costs")
        self.assertEqual((job.tools, job.page, job.visibility), (("traces-read",), True, "private"))
        page = pagefile.load(ROOT, "model-costs")
        self.assertEqual(page["title"], "Model costs and quality")
        self.assertIn("note", [w["id"] for w in page["widgets"]])

    def test_the_prices_come_from_business_yml(self):
        cfg = own_business()
        self.assertIsInstance(cfg.traces_plans, dict)
        self.assertGreaterEqual(cfg.traces_lab_usd_per_million, 0)


class TheObserveJob(unittest.TestCase):
    def ask(self, answer):
        outputs, asked = {}, []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            asked.append((path, token(), body))
            return answer
        with mock.patch.object(brokerclient, "post", post), \
             mock.patch("agentlib.runtime.set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            doctor.traces_costs("http://broker:8080", lambda broker: "id-token")
        return asked, outputs

    def test_it_asks_with_its_identity_for_a_week_and_hands_the_answer_on(self):
        asked, outputs = self.ask((200, USAGE))
        self.assertEqual(asked, [("/v1/traces/costs", "id-token", {"days": 7})])
        self.assertEqual(costs.unpack(outputs["traces"])["coverage"]["generations"], 30)

    def test_a_refusal_hands_on_nothing(self):
        for answer in ((404, {}), (502, {"error": "x"}), (200, {"schema": 2})):
            self.assertEqual(self.ask(answer)[1], {}, answer)

    def test_the_prepare_job_and_the_workflow_carry_it(self):
        workflow = open(os.path.join(ROOT, ".github", "workflows", "schedule.yml"), encoding="utf-8").read()
        for line in ("traces_read: ${{ steps.prepare.outputs.traces_read }}", "TRACES_READ: ${{ needs.prepare.outputs.traces_read }}"):
            self.assertIn(line, workflow)
        # The usage itself goes on in the observe job's sealed file (agentlib/sealed.py), never
        # as a job output in a step's env, which GitHub prints in the log.
        self.assertEqual(doctor.SEALED["traces"], "TRACES_COSTS")
        self.assertIn("TRACES_COSTS", schedule.OBSERVED)
        self.assertNotIn("TRACES_COSTS:", workflow)
        self.assertNotIn("outputs.traces }}", workflow)


class TheSplit(unittest.TestCase):
    def test_four_costs_kept_apart(self):
        spent = costs.split(USAGE, {"claude-max": 200, "chatgpt": 30}, 0.5)
        by = {r["plan"]: r for r in spent["plans"]}
        self.assertEqual(by["claude-max"]["allocated_usd"], round(200 * 7 / 30 * 0.25, 2), "the pool's price times this company's share of its use")
        self.assertEqual(by["claude-max"]["billed_usd"], 0.0)
        self.assertEqual(by["chatgpt"]["allocated_usd"], 3.5, "the ChatGPT plan is a shared pool too: half of its use here")
        self.assertEqual(by["lab"]["gpu_usd"], round(980_000 / 1_000_000 * 0.5, 2))
        self.assertEqual(spent["totals"]["api_equivalent_usd"], 61.5)
        self.assertEqual(spent["totals"]["calls"], 30)

    def test_the_claude_pool_is_split_by_use_never_the_whole_to_each(self):
        """The pool's three Max accounts are one $600 a month for every
        company: two companies that used it 1:3 are allocated 1:3 of it,
        never $600 each."""
        def mine(tokens):
            return dict(USAGE, by=dict(USAGE["by"], plan=[row("claude-max", 5, tokens, 0, 1.0)]), pool={"claude-max": {"tokens": 8_000_000, "calls": 40}})
        week = 600 * 7 / 30
        a = costs.split(mine(2_000_000), {"claude-max": 600}, 0)["totals"]["allocated_usd"]
        b = costs.split(mine(6_000_000), {"claude-max": 600}, 0)["totals"]["allocated_usd"]
        self.assertEqual((a, b), (round(week / 4, 2), round(week * 3 / 4, 2)))
        self.assertAlmostEqual(a + b, week, places=1)
        self.assertEqual(costs.split(mine(9_000_000), {"claude-max": 600}, 0)["totals"]["allocated_usd"], round(week, 2), "never more than the whole")
        self.assertEqual(costs.POOLED, ("claude-max", "chatgpt", "copilot"), "every subscription is one price for every company")
        for pool in (None, {}, {"claude-max": {"tokens": 0}}, {"claude-max": {"tokens": "lots"}}):
            usage = dict(mine(2_000_000), pool=pool)
            self.assertEqual(costs.split(usage, {"claude-max": 600}, 0)["totals"]["allocated_usd"], 0.0, f"pool {pool}: share unknown, never the whole")

    def test_paid_by_each_payer_and_used_by_each_company(self):
        """Who pays each subscription differs from who uses it: use is one
        pool per plan, and the Dossier says how much of what each payer
        paid this company used, and the other companies the rest."""
        subs = [{"name": "claude-account-1", "plan": "claude-max", "usd": 200, "payer": "owner"},
                {"name": "claude-account-2", "plan": "claude-max", "usd": 200, "payer": "acme"},
                {"name": "claude-account-3", "plan": "claude-max", "usd": 200, "payer": "beta"},
                {"name": "chatgpt-plan", "plan": "chatgpt", "usd": 300, "payer": "owner"}]
        rows = {r["payer"]: r for r in costs.paid_by(USAGE, subs, 30)}
        # A quarter of the Claude pool and half of the ChatGPT plan's use are this company's.
        self.assertEqual(rows["owner"], {"payer": "owner", "monthly_usd": 500.0, "window_usd": 500.0, "used_usd": 200.0, "others_usd": 300.0})
        self.assertEqual(rows["acme"], {"payer": "acme", "monthly_usd": 200.0, "window_usd": 200.0, "used_usd": 50.0, "others_usd": 150.0})
        self.assertEqual([r["payer"] for r in costs.paid_by(USAGE, subs, 30)], ["owner", "acme", "beta"], "the largest payer first")
        unknown = {r["payer"]: r for r in costs.paid_by(dict(USAGE, pool={}), subs, 7)}
        self.assertEqual((unknown["owner"]["window_usd"], unknown["owner"]["used_usd"]), (round(500 * 7 / 30, 2), None))
        table = costs.paid_by_table(costs.paid_by(USAGE, subs, 30), "Bromigos", 30)
        self.assertIn("| owner | $500.00 | $500.00 | $200.00 | $300.00 |", table)
        self.assertIn("the basis for settling up", table)
        self.assertIn("| owner |", costs.render(USAGE, {"claude-max": 600, "chatgpt": 300}, 0, "Bromigos", subscriptions=subs)[2])
        self.assertEqual(costs.paid_by_table([], "Bromigos", 7), "", "no subscriptions set: no table")

    def test_an_api_key_s_calls_are_billed_at_the_store_s_price(self):
        usage = dict(USAGE, by=dict(USAGE["by"], plan=[row("api", 3, 10_000, 1_000, 1.25)]))
        self.assertEqual(costs.split(usage, {}, 0)["totals"]["billed_usd"], 1.25)


class ThePage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def compose(self, usage, answer, plans=None, lab=0.0):
        written = costs.write_into(self.dir.name, usage, plans or {}, lab)
        with open(os.path.join(self.dir.name, costs.FILE), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), json.loads(json.dumps(written)))
        return costs.compose(written, answer, "Bromigos")

    def test_code_writes_the_numbers_and_the_model_only_what_stands_out(self):
        answer = self.compose(USAGE, "A quiet week.\n\n## For the page\n\n- Opus carries most tokens on work.\n", {"claude-max": 200})
        self.assertTrue(answer.startswith("Bromigos's model usage over the last 7 days: 30 model calls, 3,200,000 tokens."))
        note = pagefile.note_of(answer, schedules.markdown_section)
        self.assertIn("| claude-max | 10 | 2,100,000 | $0.00 | $11.67 | $0.00 | $55.00 |", note)
        self.assertIn("claude-max is one $200 a month for every company together; Bromigos's part is its share of the pool's tokens in these 7 days, "
                      "25% (2,100,000 of 8,400,000), so $11.67.", note)
        self.assertIn("| claude-opus-5-5 |", note)
        self.assertIn("ticket 640 $22.25", note)
        self.assertIn("Models with no price in the store: qwen3-coder (15 calls)", note)
        self.assertTrue(note.rstrip().endswith("- Opus carries most tokens on work."))
        self.assertEqual(answer.count("## For the page"), 1, "the model's section is moved under code's, not kept twice")
        self.assertIn("A quiet week.", answer.split("## For the page")[0])

    def test_quality_stands_beside_cost(self):
        quality = {"family": [{"name": "claude", "merged_7d": {"yes": 3, "no": 1}, "reverted_30d": {"yes": 0, "no": 2},
                               "reviews": {"approve": 5, "reject": 2}, "merged_hours_median": 6.5},
                              {"name": "gpt", "merged_7d": {"yes": 1, "no": 0}, "reviews": {}}]}
        note = pagefile.note_of(self.compose(dict(USAGE, quality=quality), "## For the page\n\nx"), schedules.markdown_section)
        self.assertIn("| claude | 3 of 4 | – | 0 of 2 | – | 5 of 7 | 6.5 |", note)
        self.assertIn("| gpt | 1 of 1 | – | – | – | – | – |", note)
        self.assertEqual(costs.quality_table({}), "", "no scores yet: no table")

    def test_a_pool_whose_use_could_not_be_read_says_so(self):
        answer = self.compose(dict(USAGE, pool={}), "## For the page\n\nx", {"claude-max": 600})
        self.assertIn("claude-max is one price for every company together, and the pool's use in these days could not be read, so Bromigos's part "
                      "shows $0.00.", answer)

    def test_a_plan_with_no_price_says_so(self):
        answer = self.compose(USAGE, "## For the page\n\nx")
        self.assertIn("No monthly price is set for claude-max, chatgpt, so its share shows $0.00.", answer)
        self.assertIn("No figure is set for the lab's GPUs", answer)

    def test_the_note_fits_the_page_dropping_the_narrowest_tables_first(self):
        many = [row(f"ghost-{n}", n, 10_000 * n, 1_000, 1.0) for n in range(40)]
        usage = dict(USAGE, by={k: many for k in USAGE["by"]})
        answer = self.compose(usage, "## For the page\n\n" + "word " * 400)
        note = pagefile.note_of(answer, schedules.markdown_section)
        self.assertLessEqual(len(note), pagefile.MAX_NOTE)
        self.assertIn("| Plan |", note)
        self.assertIn("Coverage:", note)

    def test_no_usage_says_why_in_one_line(self):
        answer = self.compose(None, "Nothing to read.\n\n## For the page\n\nNothing.")
        note = pagefile.note_of(answer, schedules.markdown_section)
        self.assertTrue(note.startswith("No model usage this run: the observe job handed over no model usage"))
        self.assertIsNone(costs.unpack("not base64"))
        self.assertIsNone(costs.unpack(base64.b64encode(b'{"schema": 1}').decode()))

    def test_the_run_composes_its_answer_from_code(self):
        import inspect
        source = inspect.getsource(schedule.run_model)
        self.assertIn("costs_mod.write_into(data_dir, costs_mod.unpack(runtime.env(\"TRACES_COSTS\"))", source)
        self.assertIn("answer = costs_mod.compose(", source)


class Settings(unittest.TestCase):
    def test_each_subscription_has_its_price_and_payer(self):
        import fake_github as fx
        head = fx.BUSINESS + "traces:\n  endpoint: http://traces-collector.traces.svc.cluster.local:4318\n"
        sub = "  subscriptions:\n    claude-account-1:\n      plan: claude-max\n      usd: 200\n      payer: owner\n"
        cfg = config.parse(head + sub + "    claude-account-2:\n      plan: claude-max\n      usd: 200\n      payer: acme\n"
                           "    copilot-plan:\n      plan: copilot\n      usd: 100\n      payer: owner\n")
        self.assertEqual(cfg.traces_plans, {"claude-max": 400.0, "copilot": 100.0}, "a plan's price is its subscriptions' sum")
        self.assertEqual([(s["name"], s["payer"]) for s in cfg.traces_subscriptions],
                         [("claude-account-1", "owner"), ("claude-account-2", "acme"), ("copilot-plan", "owner")])
        for bad in (sub + "  plans:\n    claude-max: 200\n", sub.replace("payer: owner", "payer: Owner Name"), sub.replace("usd: 200", "usd: lots"),
                    sub.replace("plan: claude-max", "plan: gemini"), sub.replace("      payer: owner\n", ""),
                    sub.replace("payer: owner", "payer: someone@example.com")):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(head + bad)

    def test_prices_are_read_and_checked(self):
        import fake_github as fx
        head = fx.BUSINESS + "traces:\n  endpoint: http://traces-collector.traces.svc.cluster.local:4318\n"
        cfg = config.parse(head + "  plans:\n    claude-max: 200\n    copilot: 39\n  lab_usd_per_million_tokens: 0.4\n")
        self.assertEqual((cfg.traces_plans, cfg.traces_lab_usd_per_million), ({"claude-max": 200.0, "copilot": 39.0}, 0.4))
        self.assertEqual((config.parse(head).traces_plans, config.parse(head).traces_lab_usd_per_million), ({}, 0.0))
        for bad in ("  plans:\n    claude: 200\n", "  plans:\n    claude-max: -1\n", "  plans: [claude-max]\n",
                    "  lab_usd_per_million_tokens: true\n", "  colour: red\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(head + bad)


if __name__ == "__main__":
    unittest.main()
