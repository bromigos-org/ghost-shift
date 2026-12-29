"""A scheduled job's model call keeps its job's name from the span the run
sends to the line on the digest (control#5399): schedule.py
`send_schedule_trace` tags it, the broker counts it (broker/tracesread.py
`aggregate`, the real code), and the digest lists it by name
(agentlib/costs.py). A call that loses its name on the way shows as a
scheduled job's call with no job name, never as nothing.

What the store does between the two is the only stand-in here
(`as_the_store_keeps_it`), and it is kept no wider than what is documented
and seen of the store:

- Documented: Langfuse's own Python SDK, version 5.3.0 (PyPI `langfuse`,
  read 2026-12-23), writes trace-level metadata as one span attribute per
  key, `langfuse.trace.metadata.<key>` (`langfuse/_client/propagation.py`,
  the key-to-attribute map near line 816), and its `propagate_attributes`
  says these apply to every observation, and that the store's aggregation
  queries only include observations whose own span carries the attribute.
  agentlib/traces.py `tags` writes the same attribute names on every span
  of a run, `schedule` among them.
- Seen: on the company's Dossier "Model costs and quality" of 2026-12-22
  (version 13, 48,227 calls over 7 days), tags sent that same way all came
  back as a generation's metadata, read by the broker's `_meta`: `family`
  ("0 without a writer family"), `plan` (the plan table), `workflow` ("2 work
  or review calls without a ticket" counts only calls whose workflow is work
  or review), `ticket` (the costliest tickets) and `project`.
- Not seen: `schedule` itself coming back from the live store. That is the
  acceptance's item 6, read on the Dossier after merge.

So it copies into metadata only the tags the engine writes (traces._KEYS),
keeps only the spans marked a generation (the broker asks for GENERATION
alone), and only those carrying the company's tag the broker filters on
(`company:<business>` in `langfuse.trace.tags`); every other attribute is
dropped.

    python3 -m unittest discover -s tests -p test_costs_schedule_names.py
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
import unittest.mock
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))

import fake_github as fx  # noqa: E402
import tracesread  # noqa: E402

from agentlib import config, costs, schedules, traces  # noqa: E402

NOW = datetime(2026, 12, 23, 6, 40, tzinfo=timezone.utc)
META = "langfuse.trace.metadata."
CFG = config.parse(fx.BUSINESS + "traces:\n  endpoint: http://c:4318\n")
# The tag the broker's query filters on (broker/tracesread.py `generations`): the business of fake_github's business.yml.
COMPANY_TAG = f"company:{traces.company_slug(CFG.business)}"


def _plain(value: dict):
    if "intValue" in value:
        return int(value["intValue"])
    if "arrayValue" in value:
        return [_plain(v) for v in value["arrayValue"].get("values", [])]
    return next(iter(value.values()))


def as_the_store_keeps_it(span: dict) -> dict | None:
    """A span as the broker reads it back from the store: a generation with
    its tags as metadata, or None for a span that is no generation."""
    attrs = {a["key"]: _plain(a["value"]) for a in span["attributes"]}
    if attrs.get("langfuse.observation.type") != "generation" or COMPANY_TAG not in (attrs.get("langfuse.trace.tags") or []):
        return None
    start = datetime.fromtimestamp(int(span["startTimeUnixNano"]) / 1e9, timezone.utc)
    return {"type": "GENERATION", "model": attrs.get("gen_ai.request.model"), "startTime": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "usageDetails": {"input": attrs.get("gen_ai.usage.input_tokens", 0), "output": attrs.get("gen_ai.usage.output_tokens", 0)},
            "costDetails": {}, "metadata": {k: attrs[META + k] for k in traces._KEYS if META + k in attrs}}


def scheduled_run(job_id: str, model: str) -> list:
    """The spans one scheduled job's run sends (schedule.py `send_schedule_trace`)."""
    import schedule as schedule_steps

    cfg = CFG
    job = schedules.parse(job_id, "---\nname: Job\nwhen: daily 09:00\ntools: [github-read]\n---\n" + "Read the week. " * 10)
    result = {"ok": True, "model": model, "tokens": {"input_tokens": 700, "output_tokens": 90}}
    sent = []
    with unittest.mock.patch.object(traces, "export", lambda endpoint, spans, service, opener=None: sent.extend(spans) or "sent"), \
            contextlib.redirect_stdout(io.StringIO()):
        schedule_steps.send_schedule_trace(cfg, job, result, False, int(NOW.timestamp() * 1e9))
    return sent


def work_run() -> list:
    """A ticket attempt's spans, tagged as scripts/work.py tags them: no schedule."""
    trace = traces.Trace("work app#7 attempt 1", traces.tags(company=CFG.business, project="app", workflow="work", ticket="app#7", attempt=1,
                                                             family="claude", plan="claude-max", model="claude-opus-5-5"),
                         now=lambda: int(NOW.timestamp() * 1e9))
    trace.child("model usage", traces.usage_attrs("claude-opus-5-5", {"input": 500, "output": 50}), trace.start, trace.start)
    return trace.finish("success")


def digest(spans: list) -> tuple[str, str]:
    observations = [o for o in map(as_the_store_keeps_it, spans) if o]
    usage = tracesread.aggregate(observations, 7, NOW)
    _head, coverage, note = costs.render(usage, {}, 0, "Bromigos")
    return coverage, note


class FromTheRunToTheDigest(unittest.TestCase):
    def test_each_scheduled_job_s_call_is_listed_by_its_name(self):
        coverage, note = digest(scheduled_run("competitor-watch", "claude-opus-5-5") + scheduled_run("tool-coverage", "claude-opus-5-5")
                                + work_run())
        self.assertIn("| competitor-watch | 1 | 790 |", note)
        self.assertIn("| tool-coverage | 1 | 790 |", note)
        self.assertIn("0 scheduled jobs' calls without a job name", coverage)
        self.assertIn("1 calls came from work, review and lead runs, not a scheduled job.", note)

    def test_a_scheduled_call_that_loses_its_job_name_is_counted_as_such(self):
        real_tags = traces.tags

        def without_schedule(**fields):
            fields.pop("schedule", None)
            return real_tags(**fields)

        with unittest.mock.patch.object(traces, "tags", without_schedule):
            lost = scheduled_run("tool-coverage", "claude-opus-5-5")
        coverage, note = digest(scheduled_run("competitor-watch", "claude-opus-5-5") + lost + work_run())
        self.assertIn("1 scheduled jobs' calls without a job name", coverage)
        self.assertIn("| competitor-watch | 1 |", note)
        self.assertNotIn("tool-coverage", note)

    def test_the_stand_in_keeps_no_more_than_the_store(self):
        root, child = scheduled_run("competitor-watch", "claude-opus-5-5")
        self.assertIsNone(as_the_store_keeps_it(root), "the run's root span is no generation, and the broker reads generations only")
        kept = as_the_store_keeps_it(child)
        self.assertEqual(kept["metadata"]["schedule"], "competitor-watch")
        self.assertNotIn("run.outcome", kept["metadata"])
        self.assertTrue(all(isinstance(v, str) for v in kept["metadata"].values()))
        self.assertLessEqual(set(kept["metadata"]), set(traces._KEYS), "only the tags the engine writes")
        other = traces.Trace("work app#7 attempt 1", traces.tags(company="Other", workflow="work"))
        other.child("model usage", traces.usage_attrs("m", {"input": 5}), 1, 1)
        self.assertIsNone(as_the_store_keeps_it(other.finish("success")[1]), "another company's span is not in the broker's read")


if __name__ == "__main__":
    unittest.main()
