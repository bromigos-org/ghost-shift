"""The Command Center's screens under a burst (sessions.py `Shared`, docs/sessions.md "Command Center"): the same
question asked again meanwhile is worked out once for all who ask, never with an answer begun before they asked, and
only so many different ones are worked out at once.

2026-12-22: one person's app asked for the same four screens 37 times each in under two minutes; each was worked out
on its own, which held every database connection and took 0.9 GiB in a minute.

No database, and no test measures time: each waits for what it needs."""

from __future__ import annotations

import os
import sys
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402

NEVER = 60.0


class Work:
    """Something to work out that ends only when it is let go; each run answers with its number."""

    def __init__(self):
        self.lock, self.begun, self.running, self.most = threading.Lock(), 0, 0, 0
        self.go = threading.Semaphore(0)

    def __call__(self):
        with self.lock:
            self.begun += 1
            mine = self.begun
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            if not self.go.acquire(timeout=NEVER):
                raise AssertionError("never let go")
            return mine
        finally:
            with self.lock:
                self.running -= 1


class SharedCase(unittest.TestCase):
    def until(self, true, why):
        end = time.monotonic() + NEVER
        while not true():
            self.assertLess(time.monotonic(), end, why)
            time.sleep(0.002)

    def ask(self, shared, key, work, wait=NEVER):
        """Ask in a thread of its own: (the thread, where its answer or failure comes)."""
        box = []

        def run():
            try:
                box.append(shared.get(key, work, wait))
            except BaseException as error:  # noqa: BLE001
                box.append(error)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, box

    def end(self, asked):
        for thread, _box in asked:
            thread.join(NEVER)
            self.assertFalse(thread.is_alive(), "every asker is answered")
        return [box[0] for _thread, box in asked]


class OneQuestion(SharedCase):
    def shared(self, size=4, most=None):
        return S.Shared(S.FairGate(size, most))

    def waiting(self, shared, key):
        """The run after the one running, once someone waits for it."""
        self.until(lambda: shared._runs.get(key) and shared._runs[key][1] is not None, "nobody waits")
        return shared._runs[key][1]

    def test_a_burst_is_worked_out_twice_and_nobody_gets_an_answer_begun_before_they_asked(self):
        shared, work = self.shared(), Work()
        first = self.ask(shared, "q", work)
        self.until(lambda: work.begun == 1, "the first begins")
        rest = [self.ask(shared, "q", work) for _ in range(36)]
        run = self.waiting(shared, "q")
        # All 36 are in: one waits for the first run to end, 35 for its answer.
        self.until(lambda: len(run.done._cond._waiters) == 35, "all 36 came while the first ran")
        work.go.release()
        self.assertEqual(self.end([first]), [1])
        work.go.release()
        self.assertEqual(self.end(rest), [2] * 36, "all by one run, begun after they asked")
        self.assertEqual((work.begun, work.most), (2, 1))
        self.assertEqual(shared._runs, {}, "nothing is kept")

    def test_asked_again_later_is_worked_out_again(self):
        shared, work = self.shared(), Work()
        work.go.release(2)
        self.assertEqual([shared.get("q", work, NEVER), shared.get("q", work, NEVER)], [1, 2])

    def test_different_questions_do_not_share_and_at_most_so_many_run_at_once(self):
        shared, work = self.shared(size=2), Work()
        asked = [self.ask(shared, n, work) for n in range(6)]
        self.until(lambda: work.running == 2 and shared.gate.waiting() == 4, "two run, four wait")
        work.go.release(6)
        self.assertEqual(sorted(self.end(asked)), [1, 2, 3, 4, 5, 6])
        self.assertEqual(work.most, 2)

    def test_a_failure_is_the_askers_own_and_busy_for_those_who_shared_it(self):
        shared, work = self.shared(), Work()
        first = self.ask(shared, "q", work)
        self.until(lambda: work.begun == 1, "the first begins")

        def broken():
            raise ValueError("odd")
        second = self.ask(shared, "q", broken)
        run = self.waiting(shared, "q")
        third = self.ask(shared, "q", broken)
        self.until(lambda: len(run.done._cond._waiters) == 1, "the third shares the second's")
        work.go.release()
        first, second, third = self.end([first, second, third])
        self.assertEqual(first, 1)
        self.assertIsInstance(second, ValueError)
        self.assertIsInstance(third, S.Busy)
        self.assertEqual(shared._runs, {})
        work.go.release()
        self.assertEqual(shared.get("q", work, NEVER), 2, "and the next one is worked out")

    def test_past_its_wait_an_asker_is_told_busy_and_the_next_is_served(self):
        shared, work = self.shared(), Work()
        first = self.ask(shared, "q", work)
        self.until(lambda: work.begun == 1, "the first begins")
        with self.assertRaises(S.Busy):
            shared.get("q", work, 0.01)
        later = self.ask(shared, "q", work)
        self.waiting(shared, "q")
        work.go.release(2)
        self.assertEqual(self.end([first, later]), [1, 2])

    def test_an_answer_is_given_again_for_a_few_seconds_and_never_after_a_change(self):
        now, work = [100.0], Work()
        work.go.release(9)
        shared = S.Shared(S.FairGate(4), keep=5.0, clock=lambda: now[0])
        self.assertEqual([shared.get("q", work, NEVER), shared.get("q", work, NEVER)], [1, 1])
        self.assertEqual(shared.get("other", work, NEVER), 2)
        now[0] += 4.9
        self.assertEqual(shared.get("q", work, NEVER), 1)
        now[0] += 0.1
        self.assertEqual(shared.get("q", work, NEVER), 3, "five seconds old")
        self.assertEqual(list(shared._kept), ["q"], "the others past their time are let go")
        shared.changed()
        self.assertEqual(shared.get("q", work, NEVER), 4, "someone changed something")

    def test_an_answer_begun_before_a_change_is_not_given_again(self):
        shared, work = S.Shared(S.FairGate(4), keep=60.0), Work()
        first = self.ask(shared, "q", work)
        self.until(lambda: work.begun == 1, "the first begins")
        shared.changed()
        work.go.release(2)
        self.assertEqual(self.end([first]), [1])
        self.assertEqual(shared.get("q", work, NEVER), 2)

    def test_a_refusal_is_not_kept(self):
        shared, answers = S.Shared(S.FairGate(4), keep=60.0, keeps=lambda a: a[0] == 200), [(400, "no"), (200, "yes"), (200, "later")]
        self.assertEqual([shared.get("q", lambda: answers.pop(0), NEVER) for _ in range(3)], [(400, "no"), (200, "yes"), (200, "yes")])

    def test_a_full_line_is_busy_at_once(self):
        shared, work = self.shared(size=1, most=0), Work()
        with self.assertRaises(S.Busy):
            shared.get("q", work, NEVER)
        self.assertEqual((work.begun, shared._runs), (0, {}))


class TheScreens(SharedCase):
    def port(self, answer):
        port = S.ReaderPort.__new__(S.ReaderPort)
        port.store = types.SimpleNamespace(screens=S.Shared(S.FairGate(S.OVERVIEW_AT_ONCE, S.OVERVIEW_QUEUE_MOST)))
        port.audits = []
        port._audit = lambda *a, **k: port.audits.append((a, k))
        port._overview_answer = answer
        return port

    def test_the_question_is_the_screen_its_query_the_reader_and_their_roles(self):
        seen = []
        port = self.port(lambda *a: seen.append(a) or (200, {}))
        keys = []
        port.store.screens = types.SimpleNamespace(get=lambda key, work, wait: keys.append(key) or work())
        a, b = types.SimpleNamespace(slug="a"), types.SimpleNamespace(slug="b")
        base = ("command", "days=7", [(a, "owner"), (b, "member")], "me", "192.0.2.1", "/v1/command", "me")
        for change in ({}, {0: "stats"}, {1: "days=6"}, {2: [(a, "owner")]}, {2: [(a, "member"), (b, "member")]}, {3: None}, {6: "you"}):
            ask = list(base)
            for n, value in change.items():
                ask[n] = value
            self.assertEqual(port._overview(*ask), (200, {}))
        self.assertEqual(len(set(keys)), 7, "nobody is given another's answer")
        port._overview(*base)
        self.assertEqual(keys[-1], keys[0], "the same question again")

    def test_the_heavy_ones_share_and_the_light_ones_do_not_wait_behind_them(self):
        self.assertTrue(S.OVERVIEW_HEAVY <= {"/".join(r) for r in S.OVERVIEW_ROUTES}, "each is a screen's route")
        self.assertLess(S.OVERVIEW_AT_ONCE * 2, S.POOL_SIZE, "most connections stay free for the engine and the rest")
        port = self.port(lambda *a: (200, {}))
        port.store.screens = None       # a light screen never asks it
        self.assertEqual(port._overview("wakes", "", [], "me", "192.0.2.1", "/v1/wakes", "me"), (200, {}))

    def test_an_event_clears_what_is_kept_before_it_wakes_a_screen(self):
        told = []
        notifier = S.Notifier(None, log=lambda **_f: None, changed=lambda: told.append(flag.is_set()))
        flag = notifier.subscribe("t1", "s1")
        notifier.wake("t1:s1:7")
        self.assertEqual((told, flag.is_set()), ([False], True), "a screen it wakes asks again and gets the new answer")
        notifier.wake("t1:s1:1", S.transcripts.NOTIFY_CHANNEL)
        self.assertEqual(len(told), 1, "a transcript's line changes no screen")
        notifier.wake("t1:*", "ses_notices")
        self.assertEqual(len(told), 2)

    def test_what_a_person_does_clears_what_is_kept_and_a_read_does_not(self):
        port = self.port(None)
        port._handle = lambda *a: (200, {})
        port.store.screens.changed = lambda: port.audits.append("changed")
        port.handle("GET", "/v1/command", {})
        self.assertEqual(port.audits, [])
        for method in ("POST", "PUT", "DELETE"):
            port.handle(method, "/v1/t/a/requests/x/answer", {})
        self.assertEqual(port.audits, ["changed"] * 3)

        stream = object()                       # an open stream's answer is no pair
        port._handle = lambda *a: stream
        self.assertIs(port.handle("GET", "/v1/t/a/stream", {}), stream)
        self.assertEqual(len(port.audits), 3)
        for refused in (400, 401, 403, 404, 429):
            port._handle = lambda *a, status=refused: (status, {})
            port.handle("POST", "/v1/t/a/requests/x/answer", {})
        self.assertEqual(len(port.audits), 3, "nobody without a sign-in empties what is kept")

    def test_the_log_says_each_request_and_how_many_companies(self):
        port = self.port(lambda *a: (200, {}))
        a, b = types.SimpleNamespace(slug="a"), types.SimpleNamespace(slug="b")
        port._overview("command", "companies=b", [(a, "owner"), (b, "owner")], "me", "192.0.2.1", "/v1/command", "me")
        self.assertEqual([k["companies"] for _a, k in port.audits], [1])
        port._overview_answer = lambda *a: S.BAD_REQUEST
        self.assertEqual(port._overview("command", "days=x", [], "me", "192.0.2.1", "/v1/command", "me"), S.BAD_REQUEST)
        self.assertEqual(len(port.audits), 1, "a refused one is not said to be served")


if __name__ == "__main__":
    unittest.main()
