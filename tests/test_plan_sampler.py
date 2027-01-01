"""Where Plan's own compute goes (agentlib/sampler.py): the
innermost frame of our own code, sampled from a thread; a sample waiting on
GitHub is counted apart and never named; its own cost stays under 1%; and the
Plan cost line says the top ten as `hot=`.

Nothing here counts what a busy machine gets done in a given time: a test waits
for what it needs (`until`) and judges cost by CPU time."""

import os
import sys
import threading
import time
import types
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import plancost, sampler  # noqa: E402

SCRIPTS = os.path.join(ROOT, "scripts")


def until(true, seconds=60):
    """Wait for another thread, however long it takes to get a core; False when it never came."""
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


class Timed(sampler.Sampler):
    """A sampler that keeps all the CPU its thread used, counted by itself or not."""
    cpu = None

    def _loop(self):
        super()._loop()
        self.cpu = time.thread_time()


def frame(path, name, back=None):
    return types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename=path, co_name=name), f_back=back)


class Look(unittest.TestCase):
    def setUp(self):
        self.s = sampler.Sampler(root=SCRIPTS)

    def test_the_innermost_frame_of_our_own_code(self):
        stack = frame("/usr/lib/python3/_strptime.py", "_strptime",
                      frame(os.path.join(SCRIPTS, "agentlib", "markers.py"), "parse_time",
                            frame(os.path.join(SCRIPTS, "agentlib", "planner.py"), "run")))
        for _ in range(3):
            self.s.look(stack)
        self.assertEqual(self.s.counts, {"agentlib/markers.py:parse_time": 3})

    def test_waiting_on_github_is_counted_apart_and_never_named(self):
        stack = frame("/usr/lib/python3/ssl.py", "read", frame(sampler.GITHUB, "_attempts", frame(os.path.join(SCRIPTS, "agentlib", "planner.py"), "run")))
        self.s.look(stack)
        self.assertEqual((self.s.github, self.s.counts), (1, {}))

    def test_outside_our_code(self):
        self.s.look(frame("/usr/lib/python3/json/decoder.py", "decode"))
        self.assertEqual((self.s.outside, self.s.counts), (1, {}))

    def test_the_top_ten_by_share_of_the_compute(self):
        for n in range(12):
            for _ in range(n + 1):
                self.s.look(frame(os.path.join(SCRIPTS, "agentlib", f"m{n}.py"), "f"))
        self.s.look(frame(sampler.GITHUB, "get"))
        top = self.s.result()["top"]
        self.assertEqual(len(top), 10)
        self.assertEqual(top[0][0], "agentlib/m11.py:f")
        self.assertAlmostEqual(top[0][1], round(100 * 12 / 78, 1))


class Live(unittest.TestCase):
    def test_it_finds_a_busy_function_and_costs_under_one_percent(self):
        """At the interval it runs with. A busy machine makes the 20 samples come later, so the cost is judged
        against the interval, not against the time the test took: that a busy machine stretches, and a costly
        sampler would pass. A sampler that misses its looks has not got them after ten seconds of this thread's
        own CPU, or two minutes on the clock.

        The least of several tries counts. A machine may charge a thread that wakes for more than it did: the
        lab's arm64 one, idle, 3 to 71 ms for the same 20 looks, and up to 107 ms for a thread that only waits
        (2026-12-26). That only ever adds; what the sampler itself costs is there in every try. Charged to a
        look, it makes the sampler pause, as it should, and the looks come too late: three such tries are let go."""
        def busy_spot(samples, most_cpu, most_seconds):
            cpu, end = time.thread_time() + most_cpu, time.monotonic() + most_seconds
            while s.samples < samples and time.thread_time() < cpu and time.monotonic() < end:
                pass

        tries, late = [], []
        while len(tries) < 20 and not (tries and min(tries) < 1.0):
            s = Timed(thread_id=threading.get_ident(), root=os.path.dirname(os.path.abspath(__file__))).start()
            busy_spot(20, most_cpu=10.0, most_seconds=120.0)
            result = s.stop().result()
            self.assertTrue(until(lambda: s.cpu is not None), "its thread ended")
            if result["samples"] < 20:
                late.append((result["samples"], s.skipped))
                self.assertLess(len(late), 4, f"(looks, looks skipped over its budget), each try that got too few: {late}")
                continue
            self.assertEqual(result["top"][0][0], "test_plan_sampler.py:busy_spot")
            self.assertGreaterEqual(result["top"][0][1], 80.0, "nearly every sample is of the one busy function")
            # By its own count, by its thread's whole CPU time, and as Plan's cost line says it.
            tries.append(max(100 * s.spent / (result["samples"] * sampler.INTERVAL), 100 * s.cpu / (result["samples"] * sampler.INTERVAL), result["overhead_pct"]))
        self.assertLess(min(tries), 1.0, f"percent of a core, each try: {[round(t, 2) for t in tries]}")

    def test_waiting_for_a_core_is_not_its_cost(self):
        """2026-12-22: "13 not greater than 20" in the merge line. Each look took long on the clock, on a full
        machine, and little CPU: counted as its cost, it stopped looking."""
        now = [0.0]

        def clock():
            now[0] += 0.5
            return now[0]
        s = sampler.Sampler(interval=0.0001, thread_id=threading.get_ident(), clock=clock, cost=lambda: 0.0).start()
        self.assertTrue(until(lambda: s.samples >= 20))
        s.stop()
        self.assertEqual((s.skipped, s.interval), (0, 0.0001))

    def test_it_backs_off_past_its_budget(self):
        ticks = iter(range(10 ** 6))
        s = sampler.Sampler(interval=0.001, thread_id=threading.get_ident(), clock=lambda: next(ticks) * 1.0)
        s.started = 0.0
        s.spent = 1000.0           # far past the budget
        s._stop = threading.Event()
        s._thread = threading.Thread(target=s._loop, daemon=True)
        s._thread.start()
        self.assertTrue(until(lambda: s.interval > 0.001))
        s.stop()

    def test_back_within_its_budget_it_looks_as_often_again(self):
        """Over its budget once, the interval doubled at each skip, up to 5 s, and stayed there for the rest of
        the Plan. Back within it, each look halves the interval, down to the one it was given."""
        now = [10.0]
        s = sampler.Sampler(interval=0.001, thread_id=threading.get_ident(), clock=lambda: now[0])
        s.started, s.spent = 0.0, 1.0       # 1 s spent in 10: over the budget
        s._stop = threading.Event()
        s._thread = threading.Thread(target=s._loop, daemon=True)
        s._thread.start()
        try:
            self.assertTrue(until(lambda: s.skipped > 0), "a look skipped")
            now[0] = 1000.0                 # the same 1 s is now well within the budget
            looked = s.samples
            self.assertTrue(until(lambda: s.samples > looked + 20), f"{s.samples - looked} looks since, interval {s.interval} s")
            self.assertEqual(s.interval, 0.001, "as often as it was given")
        finally:
            s.stop()


class Lifecycle(unittest.TestCase):
    def test_a_sampler_that_cannot_start_says_nothing_and_never_raises(self):
        with unittest.mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            s = sampler.Sampler().start()
        self.assertEqual(s.stop().result()["samples"], 0)

    def test_stop_never_raises(self):
        s = sampler.Sampler()
        s._thread = unittest.mock.Mock(is_alive=unittest.mock.Mock(side_effect=RuntimeError("odd")))
        self.assertIs(s.stop(), s)

    def test_the_result_is_a_copy_taken_under_the_lock(self):
        s = sampler.Sampler(root=SCRIPTS)
        s.look(frame(os.path.join(SCRIPTS, "agentlib", "a.py"), "f"))
        got = s.result()
        s.look(frame(os.path.join(SCRIPTS, "agentlib", "a.py"), "f"))
        self.assertEqual(got["samples"], 1, "what was said does not change after")

    def test_a_look_that_never_ends_says_nothing(self):
        s = sampler.Sampler(root=SCRIPTS)
        s.look(frame(os.path.join(SCRIPTS, "agentlib", "a.py"), "f"))
        said = []
        s._lock.acquire()           # a look stuck holding the lock
        try:
            threading.Thread(target=lambda: said.append(s.result()), daemon=True).start()
            self.assertTrue(until(lambda: said), "it answers while the look is still stuck")
        finally:
            s._lock.release()
        self.assertEqual((said[0]["samples"], said[0]["top"]), (0, []))

    def test_a_running_sampler_gives_a_consistent_snapshot(self):
        s = sampler.Sampler(interval=0.001, thread_id=threading.get_ident(), root=SCRIPTS).start()
        for _ in range(50):
            got = s.result()
            self.assertGreaterEqual(got["samples"], got["github"] + got["outside"], "one look's counts, never half of one")
            self.assertLessEqual(sum(pct for _, pct in got["top"]), 100.0 + 0.1 * len(got["top"]))
            time.sleep(0.002)
        s.stop()

    def test_a_look_that_fails_still_counts_against_the_budget(self):
        s = sampler.Sampler(interval=0.001, thread_id=threading.get_ident())
        with unittest.mock.patch.object(sampler.Sampler, "look", side_effect=RuntimeError("odd frame")):
            s.start()
            self.assertTrue(until(lambda: s.spent > 0.0))
            s.stop()

    def test_what_it_spends_is_bounded(self):
        # Each look costs 0.5 s, the clock's step between its two readings: far over budget, so it skips.
        now = [0.0]

        def clock():
            now[0] += 0.5
            return now[0]

        s = sampler.Sampler(interval=0.0001, thread_id=threading.get_ident(), clock=clock, cost=clock)
        s.start()
        self.assertTrue(until(lambda: s.skipped > 0))
        s.stop()
        elapsed = s.ended - s.started
        self.assertGreater(s.skipped, 0)
        self.assertLessEqual(s.spent, sampler.BUDGET * elapsed + 0.5 + 1e-9, "the budget and one look")


class Line(unittest.TestCase):
    def cost(self, hot=None):
        base = plancost.snapshot("ok", 500.0, 10, 2, 300.0, {"handle_issue": {"seconds": 100.0, "calls": 5}}, run=1)
        return plancost.with_hot(base, hot)

    def test_hot_on_the_ledger_line_and_in_the_summary(self):
        hot = {"samples": 9000, "github": 5000, "outside": 100, "interval": 0.05, "overhead_pct": 0.08,
               "top": [("agentlib/unstickplan.py:unstick_ok", 31.2), ("agentlib/markers.py:parse_time", 12.0)]}
        line = plancost.ledger_line(self.cost(hot))
        self.assertIn(" hot=agentlib/unstickplan.py:unstick_ok:31.2,agentlib/markers.py:parse_time:12.0 ", line)
        self.assertIn(" hot_samples=9000 hot_github=5000 hot_overhead=0.1", line)
        self.assertTrue(any(l.startswith("Plan's own compute, where it ran (9000 samples") for l in plancost.summary_lines(self.cost(hot))))

    def test_without_samples_nothing_is_said(self):
        self.assertNotIn("hot=", plancost.ledger_line(self.cost({"samples": 0})))
        self.assertNotIn("hot=", plancost.ledger_line(self.cost(None)))

    def test_a_generator_or_lambda_frame_keeps_the_line_readable(self):
        hot = {"samples": 10, "github": 0, "outside": 0, "overhead_pct": 0.1,
               "top": [("agentlib/planner.py:<genexpr>", 40.0), ("agentlib/planner.py:<lambda>", 20.0)]}
        line = plancost.ledger_line(self.cost(hot))
        self.assertIn("hot=agentlib/planner.py:genexpr:40.0,agentlib/planner.py:lambda:20.0", line)
        (entry,) = plancost.entries([{"body": line, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-19T20:00:00Z"}],
                                    "github-actions[bot]")
        self.assertEqual(entry["outcome"], "ok", "the whole line is still read")

    def test_a_frame_out_of_shape_is_refused(self):
        with self.assertRaises(ValueError):
            plancost.ledger_line(self.cost({"samples": 5, "github": 0, "top": [("x y.py:f -->", 50.0)]}))


if __name__ == "__main__":
    unittest.main()
