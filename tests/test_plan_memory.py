"""Plan's memory (2026-12-23: Plan was killed at the tick runner's 2 GiB).

- The lab's kept answers are held as their JSON text and parsed at each use
  (agentlib/incremental.py `kept_answer`): every answer comes back as the
  same object as before, one that does not parse is asked of GitHub (never
  an empty answer), and the digest is checked before anything uses it.
- write_kept holds one copy of the file at a time, and writes the same
  bytes as before, shedding included.
- The memory at each phase's end, on the cost lines; business.yml's
  `plan.memory_trace` names files and lines, never values.

    python3 -m unittest tests/test_plan_memory.py
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import plan as plan_script
from agentlib import config, incremental, kept as kept_mod, memtrace, plancost

STAMP = "2026-12-14T02:00:00Z"
SETTLED = int(incremental.seconds(STAMP)) + incremental.SETTLE


def quiet_now(repo="app", number=7):
    for tick in range(incremental.RESYNC_TICKS):
        if not incremental.resync_due(repo, number, tick * incremental.TICK_SECONDS):
            return tick * incremental.TICK_SECONDS + 1
    raise AssertionError("every tick a resync")


ANSWER = {"number": 7, "title": "Caf\u00e9 \u2014 a title", "labels": [{"name": "b"}, {"name": "a"}], "body": None, "n": 1.5, "ok": True,
          "z": {"y": 1, "x": [2, 1]}}


def objects_with(answer=ANSWER, sha=None):
    objects = incremental.Objects()
    item = {"repo": "app", "number": 7, "key": "issue", "updated_at": STAMP, "sha256": sha or incremental.digest(answer), "answer": answer}
    objects.load_answers({"answers": [item]})
    objects.note_listed("app", [{"number": 7, "updated_at": STAMP}])
    objects.lists_old = {"app": {"listed_at": SETTLED, "open": {}}}
    objects.old = {("app", 7): {"updated_at": STAMP, "reads": {"issue": incremental.digest(answer)}, "counts": {}, "given": {"issue": 0}}}
    return objects


class KeptAsText(unittest.TestCase):
    def test_an_answer_is_held_as_its_text_and_comes_back_the_same(self):
        objects = objects_with()
        entry = objects.answers_old[("app", 7, "issue")]
        self.assertNotIn("answer", entry, "no parsed answer is held")
        self.assertIsInstance(entry["text"], str)
        got = objects.from_memory("issue", "app", 7, (), {}, quiet_now())
        today = json.loads(json.dumps(ANSWER))
        self.assertEqual(got, today)
        self.assertEqual(json.dumps(got), json.dumps(today), "the same keys in the same order")
        self.assertIsNot(got, objects.from_memory("issue", "app", 7, (), {}, quiet_now()), "a fresh object at each use")

    def test_a_text_that_does_not_parse_is_asked_of_github_never_empty(self):
        objects = objects_with()
        for broken in ('{"number": 7', "", "[]x", None):
            objects.answers_old[("app", 7, "issue")]["text"] = broken
            self.assertIsNone(objects.from_memory("issue", "app", 7, (), {}, quiet_now()), broken)
        self.assertIsNone(incremental.kept_answer({"updated_at": STAMP, "sha256": "x"}), "no text: not kept")

    def test_the_digest_is_checked_before_the_answer_is_used(self):
        objects = objects_with()
        objects.answers_old[("app", 7, "issue")]["text"] = json.dumps(dict(ANSWER, title="changed"))
        with mock.patch.object(objects, "_moved", side_effect=AssertionError("used before its digest was checked")):
            self.assertIsNone(objects.from_memory("issue", "app", 7, (), {}, quiet_now()))

    def test_one_whose_digest_is_not_its_answer_s_is_not_kept(self):
        self.assertEqual(objects_with(sha="0" * 64).answers_old, {})

    def test_an_answer_kept_as_an_object_still_reads(self):
        """Within one process (a test's tick after tick) the answers are objects: read as before."""
        objects = objects_with()
        objects.answers_old[("app", 7, "issue")] = {"updated_at": STAMP, "sha256": incremental.digest(ANSWER), "answer": ANSWER}
        self.assertEqual(objects.from_memory("issue", "app", 7, (), {}, quiet_now()), ANSWER)


class KeptFile(unittest.TestCase):
    def kept(self, sizes):
        kept = kept_mod.Kept("acme", "agents", "agent-state", plan_script.ACTIONS_BOT)
        for n, size in enumerate(sizes):
            url = f"https://api.github.com/repos/acme/agents/issues/{n + 1}/comments?per_page=100"
            body = json.dumps([{"id": n, "body": "x\u00e9" * size}]).encode("utf-8")
            kept._new[url] = {"etag": f'"{n}"', "body": body, "link": "", "read_at": 1000.0 + n, "checked_at": 1000.0 + n}
        return kept

    def test_the_same_bytes_as_one_text_at_a_time_shedding_included(self):
        def reference(kept, path):
            # write_kept until 2026-12-23, for the same input.
            document = kept.dump(0)
            text = json.dumps(document, separators=(",", ":"))
            for _ in range(plan_script.SHED_TRIES):
                over = len(text.encode("utf-8")) - kept_mod.MAX_BYTES
                if over <= 0 or not kept.shed(over + over // 4):
                    break
                document = kept.dump(0)
                text = json.dumps(document, separators=(",", ":"))
            if len(text.encode("utf-8")) > kept_mod.MAX_BYTES:
                return
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(plan_script.runtime, "run_id", return_value=0):
            def read(path):
                if not os.path.exists(path):
                    return None
                with open(path, "rb") as handle:
                    return handle.read()
            kept_counts = {}
            # Kept whole; one shedding that keeps some; shedding until none fits; nothing written.
            for most in (10 ** 7, 100_000, 30_000, 10):
                with mock.patch.object(kept_mod, "MAX_BYTES", most):
                    paths = [os.path.join(directory, f"{who}-{most}.json") for who in ("before", "now")]
                    reference(self.kept([500, 4000, 9000, 20, 7000]), paths[0])
                    plan_script.write_kept(self.kept([500, 4000, 9000, 20, 7000]), paths[1])
                    found = [read(p) for p in paths]
                    self.assertEqual(found[0], found[1], most)
                    kept_counts[most] = None if found[1] is None else len(json.loads(found[1])["entries"])
            self.assertEqual(kept_counts[10 ** 7], 5)
            self.assertTrue(0 < kept_counts[100_000] < 5, kept_counts)
            self.assertIsNone(kept_counts[10])

    def test_the_size_without_a_copy(self):
        for text in ("abc", json.dumps("\u00e9\u2014"), "\u00e9\u2014x"):
            self.assertEqual(plan_script._utf8_size(text), len(text.encode("utf-8")))


class PerPhase(unittest.TestCase):
    STATUS = "Name:\tpython3\nVmPeak:\t 900000 kB\nVmHWM:\t  819200 kB\nVmRSS:\t  614400 kB\n"

    def test_resident_reads_the_process_s_own_numbers(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write(self.STATUS)
        try:
            self.assertEqual(memtrace.resident(handle.name), (600, 800))
        finally:
            os.unlink(handle.name)
        self.assertIsNone(memtrace.resident("/nonexistent/status"))

    def test_each_phase_s_end_on_the_cost_lines(self):
        readings = iter([(100, 100), (300, 320), (250, 400), (900, 900)])
        clock = plancost.Clock(None, now=iter(range(100)).__next__, resident=lambda: next(readings))
        with clock.phase("load_ledgers"):
            pass
        with clock.phase("handle_pull"):
            pass
        cost = plancost.with_memory(clock.snapshot("ok"), clock, (900, 950))
        self.assertEqual(cost["memory"], {"start": [100, 100], "phases": {"load_ledgers": [300, 320], "handle_pull": [250, 400]}, "end": [900, 950]})
        (line,) = [line for line in plancost.summary_lines(cost) if line.startswith("Plan memory by phase")]
        self.assertIn("start 100, load_ledgers 300 (high 320), handle_pull 250 (high 400), end 900 (high 950)", line)

    def test_no_reading_no_line(self):
        clock = plancost.Clock(None, now=iter(range(100)).__next__)
        with clock.phase("load_ledgers"):
            pass
        cost = plancost.with_memory(clock.snapshot("ok"), clock, None)
        self.assertNotIn("memory", cost)
        self.assertFalse([line for line in plancost.summary_lines(cost) if line.startswith("Plan memory")])


class Trace(unittest.TestCase):
    def test_files_and_lines_never_values(self):
        lines = []
        secret = "the-launch-words-" + "x" * 64
        tracer = memtrace.Tracer(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), out=lines.append)
        try:
            held = [secret + str(n) for n in range(30_000)]      # a few MiB, at this line
            tracer.done("load_ledgers")
        finally:
            tracer.stop()
        self.assertEqual(len(held), 30_000)
        (line,) = lines
        self.assertTrue(line.startswith("Plan memory, traced, after load_ledgers: "), line)
        self.assertIn("tests/test_plan_memory.py:", line, "the file and line it grew at")
        self.assertNotIn("launch-words", line)

    def test_off_by_default_and_true_or_false(self):
        self.assertFalse(config.Config.__dataclass_fields__["plan_memory_trace"].default)
        self.assertFalse(config.load(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "business.yml")).plan_memory_trace,
                         "this repository's business.yml has it off")


if __name__ == "__main__":
    unittest.main()
