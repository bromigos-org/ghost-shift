"""A business's sales pipeline as counts (docs/admin.md, "The sales pipeline";
agentlib/pipeline.py): read from a run's admin numbers, rendered into the
digest by code, never by the model; "<3" stays "<3" and a hidden change
stays hidden.

    python3 -m unittest test_pipeline
"""

import base64
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

from fake_github import own_business  # noqa: F401  (puts scripts/ on the path)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule  # noqa: E402
from agentlib import pipeline, schedules  # noqa: E402

# The answers as EXAMPLECO's broker hands them on: held to each query's shape,
# `window`, `privacy`, `source` and `reason` dropped inside the broker.
SALES = {"open": {"stages": [{"stage": "researched", "now": 41, "weekAgo": 35, "change": 6},
                             {"stage": "contacting", "now": 12, "weekAgo": 14, "change": -2},
                             {"stage": "replied", "now": "<3", "weekAgo": 4, "change": None},
                             {"stage": "meeting", "now": 3, "weekAgo": 3, "change": 0},
                             {"stage": "qualified", "now": 0, "weekAgo": 0, "change": 0},
                             {"stage": "pilot", "now": "<3", "weekAgo": "<3", "change": None},
                             {"stage": "proposal", "now": 0, "weekAgo": "<3", "change": None}],
                  "total": {"now": 60, "weekAgo": 59, "change": 1}},
         "closed": {"won": {"last7Days": "<3", "previous7Days": 0, "change": None},
                    "lost": {"last7Days": 4, "previous7Days": 3, "change": 1}},
         "unavailable": [], "asOf": "2026-12-02T15:04:00Z", "url": "https://admin.exampleco.ai/sales/pipeline"}
REPLIES = {"window": {"days": 30, "from": "2026-11-02", "to": "2026-12-02"}, "total": 14,
           "byKind": {"positive": 5, "negative": "<3", "neutral": 6, "outOfOffice": "<3", "optOut": 0},
           "byClass": {"interested": 5, "not_interested": "<3"}, "unavailable": [], "asOf": "2026-12-02T15:04:00Z"}
SENDS = {"window": {"days": 7, "from": "2026-11-25", "to": "2026-12-02"},
         "sends": {"sent": 120, "bounced": "<3", "bounceRatePct": 1.7, "complained": 0, "complaintRatePct": 0, "replied": 5, "replyRatePct": 4.2},
         "dmarc": {"reports": 4, "messages": 300, "passed": 294, "passRatePct": 98, "byDomain": [{"domain": "exampleco.ai", "messages": 300, "passRatePct": 98}],
                   "lastReportAt": "2026-12-01"},
         "unavailable": [], "asOf": "2026-12-02T15:04:00Z"}


def admin(**results):
    return {"schema": 1, "results": {name: ({"status": "ok", "data": data} if isinstance(data, dict) and "status" not in data else data)
                                     for name, data in results.items()}}


def packed(data) -> str:
    return base64.b64encode(json.dumps(data).encode()).decode()


JOB = """---
name: Founders brief
when: daily 07:35
tools: [admin-read]
admin_reads: [funnel_health, sales_counts, reply_counts, send_health]
---
The founders' morning brief.
"""


class Reader(unittest.TestCase):
    """The goal keeper's reader (EXAMPLE-737): `sales_pipeline` and `stage_count`."""

    def test_the_pipeline_as_the_admin_system_gave_it(self):
        pipe = pipeline.sales_pipeline(admin(sales_counts=SALES))
        self.assertEqual([s["stage"] for s in pipe["stages"]], list(pipeline.STAGES))
        self.assertEqual(pipe["stages"][0], {"stage": "researched", "now": 41, "week_ago": 35, "change": 6})
        self.assertEqual(pipe["stages"][2], {"stage": "replied", "now": "<3", "week_ago": 4, "change": None})
        self.assertEqual(pipe["total"], {"now": 60, "week_ago": 59, "change": 1})
        self.assertEqual(pipe["won"], {"last_7_days": "<3", "previous_7_days": 0, "change": None})
        self.assertEqual(pipe["lost"], {"last_7_days": 4, "previous_7_days": 3, "change": 1})
        self.assertEqual((pipe["as_of"], pipe["url"]), ("2026-12-02T15:04:00Z", "https://admin.exampleco.ai/sales/pipeline"))
        self.assertEqual(pipeline.stage_count(pipe, "meeting"), 3)
        self.assertEqual(pipeline.stage_count(pipe, "pilot"), "<3")
        self.assertIsNone(pipeline.stage_count(pipe, "won"))
        self.assertIsNone(pipeline.stage_count(None, "meeting"))

    def test_nothing_is_guessed(self):
        """A read that did not answer is None; a value of another shape is None, never a number."""
        for results in ({}, {"sales_counts": {"status": "failed", "why": "timeout"}}, {"sales_counts": {"status": "refused", "why": "$.open"}}):
            self.assertIsNone(pipeline.sales_pipeline({"results": results}))
        self.assertIsNone(pipeline.sales_pipeline(None))
        odd = {"open": {"stages": [{"stage": "won", "now": 3}, {"stage": "meeting", "now": "2", "weekAgo": True, "change": "1"},
                                   {"stage": "meeting", "now": 9}], "total": {"now": -1}},
               "asOf": "yesterday", "url": "javascript:alert(1)"}
        pipe = pipeline.sales_pipeline(admin(sales_counts=odd))
        self.assertEqual(pipe["stages"], [{"stage": "meeting", "now": None, "week_ago": None, "change": None}])
        self.assertEqual((pipe["total"]["now"], pipe["as_of"], pipe["url"]), (None, None, None))

    def test_replies_and_sends(self):
        got = pipeline.replies(admin(reply_counts=REPLIES))
        self.assertEqual((got["days"], got["total"], got["by_kind"]["negative"], got["by_class"]["interested"]), (30, 14, "<3", 5))
        got = pipeline.sends(admin(send_health=SENDS))
        self.assertEqual((got["days"], got["sent"], got["bounced"], got["bounce_rate_pct"]), (7, 120, "<3", 1.7))
        self.assertEqual(got["dmarc"], {"reports": 4, "messages": 300, "pass_rate_pct": 98.0, "last_report_at": "2026-12-01"})
        self.assertIsNone(pipeline.sends(admin(send_health=dict(SENDS, dmarc={})))["dmarc"])
        self.assertIsNone(pipeline.replies(admin(sales_counts=SALES)))


class Section(unittest.TestCase):
    def test_the_section_says_the_counts_as_given(self):
        text = pipeline.section(admin(sales_counts=SALES, reply_counts=REPLIES, send_health=SENDS), "EXAMPLECO")
        self.assertTrue(text.startswith("## EXAMPLECO pipeline\n\n"))
        self.assertIn("written by the script, not a model", text)
        self.assertIn("| Researched | 41 | 35 | +6 |", text)
        self.assertIn("| Contacting | 12 | 14 | -2 |", text)
        self.assertIn("| Replied | <3 | 4 | – |", text)
        self.assertIn("| Meeting | 3 | 3 | 0 |", text)
        self.assertIn("| **All open** | **60** | **59** | **+1** |", text)
        self.assertIn("| Won | <3 | 0 | – |", text)
        self.assertIn("| Lost | 4 | 3 | +1 |", text)
        self.assertIn("Replies, last 30 days: 14 (positive 5, negative <3, neutral 6, out of office <3, opt-out 0).", text)
        self.assertIn("Sending, last 7 days: 120 sent; bounces 1.7% (<3), complaints 0% (0), replies 4.2% (5).", text)
        self.assertIn("DMARC: 98% of 300 messages passed, in 4 reports (the last 2026-12-01).", text)
        self.assertIn("[Sales in the admin console](https://admin.exampleco.ai/sales/pipeline)", text)
        self.assertTrue(text.endswith("\n\n"))

    def test_what_did_not_answer_is_said(self):
        text = pipeline.section(admin(sales_counts={"status": "failed", "why": "timeout"}), "EXAMPLECO")
        self.assertEqual(text, "## EXAMPLECO pipeline\n\n*The pipeline was not read this run (sales_counts: failed): nothing here comes from the admin system.*\n\n")
        text = pipeline.section(admin(sales_counts=SALES, send_health={"status": "refused", "why": "$.x"}), "EXAMPLECO")
        self.assertIn("Replies: not read this run (reply_counts: not answered).", text)
        self.assertIn("Sending: not read this run (send_health: refused).", text)
        gone = dict(SALES, open={}, unavailable=[{"section": "open", "reasonCode": "timeout"}])
        text = pipeline.section(admin(sales_counts=gone), "EXAMPLECO", ("sales_counts",))
        self.assertNotIn("| Open, by stage", text)
        self.assertIn("Pipeline not available: open (timeout).", text)
        self.assertNotIn("Replies", text, "only the reads the job names")
        self.assertEqual(pipeline.section(admin(sales_counts=SALES), "EXAMPLECO", ("reply_counts",)), "")


class ChatLine(unittest.TestCase):
    """The lead's one line for a founder's chat (docs/lead.md, "The pipeline in a founder's chat")."""

    def test_the_same_counts_in_one_line(self):
        line = pipeline.answer(admin(sales_counts=SALES, reply_counts=REPLIES, send_health=SENDS))
        self.assertTrue(line.startswith("Pipeline, as of 2026-12-02T15:04:00Z: 60 open (+1 on a week ago): researched 41 (+6), contacting 12 (-2), replied <3,"))
        self.assertIn("Last 7 days: won <3, lost 4 (+1).", line)
        self.assertIn("Replies, last 30 days: 14 (5 positive).", line)
        self.assertIn("Sending, last 7 days: 120 sent; bounces 1.7%, complaints 0%, replies 4.2%.", line)
        self.assertTrue(line.endswith("<3 is a count of 1 or 2."))
        self.assertNotIn("\n", line)

    def test_never_longer_than_a_line_and_never_a_guess(self):
        many = dict(SALES, unavailable=[{"section": f"s{n}", "reasonCode": "timeout"} for n in range(60)])
        line = pipeline.answer(admin(sales_counts=many, reply_counts=REPLIES, send_health=SENDS))
        self.assertLessEqual(len(line), pipeline.MAX_LINE)
        self.assertIn("Sending", line, "what does not fit is left out whole, from the end")
        self.assertIn("not opened sales_counts to me", pipeline.answer(admin(sales_counts={"status": "not_for_the_lead", "why": "x"})))
        self.assertIn("(sales_counts: failed)", pipeline.answer(admin(sales_counts={"status": "failed", "why": "timeout"})))
        self.assertIn("(sales_counts: not answered)", pipeline.answer(None))


class InTheDigest(unittest.TestCase):
    def test_the_job_that_names_sales_counts_gets_the_section_by_code(self):
        job = schedules.parse("founders-brief", JOB)
        cfg = own_business()
        top = schedule.pipeline_top(job, cfg, packed(admin(sales_counts=SALES, reply_counts=REPLIES, send_health=SENDS)))
        self.assertTrue(top.startswith(f"## {cfg.business} pipeline"))
        self.assertIn("| Researched | 41 | 35 | +6 |", top)
        self.assertIn(f"## {cfg.business} pipeline", schedule.pipeline_top(job, cfg, ""), "said even when no numbers came")
        other = schedules.parse("funnel", JOB.replace("admin_reads: [funnel_health, sales_counts, reply_counts, send_health]", "admin_reads: [funnel_health]"))
        self.assertEqual(schedule.pipeline_top(other, cfg, packed(admin(sales_counts=SALES))), "")

    def test_the_prompt_tells_the_model_not_to_write_the_numbers(self):
        cfg = own_business()
        text, _ = schedule.build_prompt(cfg, schedules.parse("founders-brief", JOB), [], datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertIn(f'"{cfg.business} pipeline" section', text)
        self.assertIn("see the pipeline section", text)
        other = JOB.replace("admin_reads: [funnel_health, sales_counts, reply_counts, send_health]", "admin_reads: [funnel_health]")
        text, _ = schedule.build_prompt(cfg, schedules.parse("funnel", other), [], datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertNotIn("pipeline section", text)

    def test_plan_tickets_puts_it_below_the_model_line_above_the_answer(self):
        cfg = own_business()
        job = schedules.parse("founders-brief", JOB)
        answer = "*Written by the lab's model.*\n\nThe brief: talk about the pipeline (see the pipeline section)."
        saved = {}
        env = {"ADMIN_NUMBERS": packed(admin(funnel_health={"total": 1}, sales_counts=SALES, reply_counts=REPLIES, send_health=SENDS)), "ADMIN_WHY": ""}
        with mock.patch.object(schedule, "setup", lambda: (cfg, job, "a")), \
             mock.patch.object(schedule.runtime, "require_actor", lambda cfg: None), \
             mock.patch.object(schedule, "load_result", lambda: (answer, {"ok": True})), \
             mock.patch.object(schedule, "write_json", lambda path, data: saved.update(data)), \
             mock.patch.object(schedule.runtime, "set_output", lambda *a: None), \
             mock.patch.object(schedule.runtime, "github_from_env", lambda name: None), \
             mock.patch.dict(os.environ, env):
            schedule.plan_tickets()
        digest = saved["digest"]
        self.assertTrue(digest.startswith("*Written by the lab's model.*\n\n## "), digest[:200])
        self.assertLess(digest.index("| **All open** | **60**"), digest.index("The brief: talk about the pipeline"))


if __name__ == "__main__":
    unittest.main()
