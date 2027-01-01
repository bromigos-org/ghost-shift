"""The lab's runner pools now, for the fleet row (labpools.py; docs/sessions.md,
"The fleet", `pools`): jobs running and waiting for a machine per pool, from
ARC's listener metrics. Needs only the standard library. The pools and numbers
are made up."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import labpools as P  # noqa: E402
import stats as X  # noqa: E402

NOW = datetime(2026, 12, 22, 7, 12, tzinfo=timezone.utc)
NS = "business-acme"


def lab(running: dict, assigned: dict, most: dict, known: list, fail: bool = False):
    """A fake Prometheus: each query answered from the dicts by listener name."""
    asked = []

    def fetch(query: str, at) -> list:
        asked.append((query, at))
        if fail:
            raise fail if isinstance(fail, Exception) else OSError("no route")
        assert f'namespace="{NS}"' in query, query
        if P.KNOWN in query:
            return [{"metric": {"name": n}, "value": [0, "1"]} for n in known]
        table = running if "gha_running_jobs" in query else assigned if "gha_assigned_jobs" in query else most
        return [{"metric": {"name": n}, "value": [0, str(v)]} for n, v in table.items()]
    return fetch, asked


class PoolsTest(unittest.TestCase):
    def reader(self, *args, **kwargs):
        fetch, asked = lab(*args, **kwargs)
        return P.Reader("http://prometheus.example:9090", {"acme": NS}, fetch=fetch), asked

    def test_running_and_waiting_per_pool_by_its_listener_with_or_without_the_suffix(self):
        reader, _ = self.reader(
            running={"acme-agents-k2j9x": 4, "acme-agents-shell-large": 0, "acme-agents-shell-spark-ab12c": 0},
            assigned={"acme-agents-k2j9x": 18, "acme-agents-shell-large": 2, "acme-agents-shell-spark-ab12c": 1},
            most={"acme-agents-k2j9x": 4, "acme-agents-shell-large": 2, "acme-agents-shell-spark-ab12c": 1},
            known=["acme-agents", "acme-agents-shell-large", "acme-agents-shell-spark", "acme-agents-shell"])
        got = reader.read("acme", NOW)
        self.assertEqual(got["state"], "ok")
        self.assertEqual(got["pools"], [
            {"pool": "acme-agents", "running": 4, "waiting": 14, "max": 4, "at_most": True},
            {"pool": "acme-agents-shell", "running": None, "waiting": None, "max": None, "at_most": None},
            {"pool": "acme-agents-shell-large", "running": 0, "waiting": 2, "max": 2, "at_most": False},
            {"pool": "acme-agents-shell-spark", "running": 0, "waiting": 1, "max": 1, "at_most": False},
        ])

    def test_a_name_that_only_looks_suffixed_is_its_own_pool(self):
        # "-shell" is five letters: a known pool keeps its own name, never cut to "acme-agents".
        self.assertEqual(P.pools_of({"acme-agents", "acme-agents-shell"}, {"running": {"acme-agents-shell": 3}, "assigned": {"acme-agents-shell": 3}, "max": {}})[1],
                         {"pool": "acme-agents-shell", "running": 3, "waiting": 0, "max": None, "at_most": None})

    def test_an_unknown_listener_and_an_odd_number_are_left_out(self):
        pools = P.pools_of({"acme-agents"}, {"running": {"other-pool-abcde": 9, "acme-agents": None}, "assigned": {}, "max": {}})
        self.assertEqual(pools, [{"pool": "acme-agents", "running": None, "waiting": None, "max": None, "at_most": None}])
        self.assertIsNone(P._count("1.5"))
        self.assertIsNone(P._count("NaN"))
        self.assertEqual(P._count("3"), 3)

    def test_an_old_listener_beside_the_new_one_never_mixes_their_numbers(self):
        # A restart: the old listener still reports 4 running of 4 handed over, the new one 0 running of 3.
        pools = P.pools_of({"acme-agents"}, {"running": {"acme-agents-old11": 4, "acme-agents-new22": 0},
                                             "assigned": {"acme-agents-old11": 4, "acme-agents-new22": 3}, "max": {"acme-agents-old11": 4, "acme-agents-new22": 4}})
        self.assertEqual(pools, [{"pool": "acme-agents", "running": None, "waiting": None, "max": None, "at_most": None}],
                         "two listeners at once: not read now, never a mix of the two or a guess which is live")

    def test_two_callers_at_once_ask_the_lab_once(self):
        import threading
        reader, asked = self.reader({"acme-agents": 1}, {"acme-agents": 2}, {"acme-agents": 2}, ["acme-agents"])
        answers = []
        callers = [threading.Thread(target=lambda: answers.append(reader.read("acme", NOW))) for _ in range(4)]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join()
        self.assertEqual(len(asked), 4, "one read: the known pools and three series")
        self.assertEqual({at for _query, at in asked}, {NOW}, "every query at one instant")
        self.assertTrue(all(answer is answers[0] for answer in answers))

    def test_kept_for_its_time_then_asked_again(self):
        reader, asked = self.reader({}, {}, {}, ["acme-agents"])
        reader.read("acme", NOW)
        n = len(asked)
        reader.read("acme", NOW + timedelta(seconds=10))
        self.assertEqual(len(asked), n, "within the cache: not asked again")
        reader.read("acme", NOW + timedelta(seconds=P.POOLS_CACHE_SECONDS))
        self.assertGreater(len(asked), n)

    def test_not_configured_or_not_answering_is_unavailable_never_zeros(self):
        reader, _ = self.reader({}, {}, {}, [], fail=True)
        got = reader.read("acme", NOW)
        self.assertEqual((got["state"], got["pools"]), ("unavailable", []))
        self.assertIn("did not answer", got["reason"])
        import http.client
        cut, _ = self.reader({}, {}, {}, [], fail=http.client.IncompleteRead(b"{"))
        self.assertEqual(cut.read("acme", NOW)["state"], "unavailable", "a cut answer is not read, never a failed request")
        for odd in (RecursionError("deep"), OverflowError("big")):
            odd_reader, _ = self.reader({}, {}, {}, [], fail=odd)
            self.assertEqual(odd_reader.read("acme", NOW)["state"], "unavailable")
        self.assertIsNone(P._count("1" + "0" * 400))
        other = reader.read("other-co", NOW)
        self.assertEqual((other["state"], other["pools"]), ("unavailable", []))

    def test_the_real_fetch_asks_at_the_given_instant_and_refuses_an_odd_answer(self):
        import io
        from unittest import mock
        asked = []

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout):  # noqa: ARG001
            asked.append(request.full_url)
            return Answer(b'{"status": "success", "data": [1]}' if "odd" in request.full_url else b'{"status": "success", "data": {"result": []}}')

        reader = P.Reader("http://prometheus.example:9090", {"acme": NS})
        with mock.patch.object(P.urllib.request, "urlopen", urlopen):
            self.assertEqual(reader.read("acme", NOW)["state"], "ok")
            self.assertTrue(all(f"time={NOW.timestamp():.3f}" in url for url in asked), asked)
            with self.assertRaises(ValueError):
                reader._fetch("odd", NOW)

    def test_a_lab_that_answers_slowly_is_waited_for_at_most_the_reads_time_and_not_asked_twice_meanwhile(self):
        import threading
        release = threading.Event()
        calls = []

        def slow(query, at):
            calls.append(query)
            release.wait(10)
            return []

        reader = P.Reader("http://prometheus.example:9090", {"acme": NS}, fetch=slow)
        original = P.READ_SECONDS
        P.READ_SECONDS = 0.2
        try:
            first = reader.read("acme", NOW)
            self.assertEqual((first["state"], first["pools"]), ("unavailable", []))
            self.assertIn("in time", first["reason"])
            reader.read("acme", NOW + timedelta(seconds=P.POOLS_CACHE_SECONDS))
            self.assertEqual(len(calls), 1, "the worker still out is waited for, not doubled")
        finally:
            release.set()
            P.READ_SECONDS = original

    def test_an_instance_with_an_odd_reading_still_counts_as_one(self):
        a, b = '{"name": "acme-agents", "pod": "a"}', '{"name": "acme-agents", "pod": "b"}'
        pools = P.pools_of({"acme-agents"}, {"running": {a: None, b: 2}, "assigned": {a: None, b: 3}, "max": {a: None, b: 4}}, {a: "acme-agents", b: "acme-agents"})
        self.assertEqual(pools[0]["running"], None, "two instances, one of them odd: still not read")

    def test_several_companies_are_waited_for_together_not_one_after_another(self):
        import threading
        release = threading.Event()

        def slow(query, at):
            release.wait(10)
            return []

        reader = P.Reader("http://prometheus.example:9090", {"acme": NS, "other-co": "business-other", "third-co": "business-third"}, fetch=slow)
        original = P.READ_SECONDS
        P.READ_SECONDS = 0.3
        try:
            import time as clock
            began = clock.monotonic()
            got = reader.read_all(["acme", "other-co", "third-co"], NOW)
            # One after another would take three waits (0.9 s); together, one (0.3 s) and a little.
            self.assertLess(clock.monotonic() - began, 0.55, "one wait for all three, not three")
            self.assertEqual({k: v["state"] for k, v in got.items()}, {"acme": "unavailable", "other-co": "unavailable", "third-co": "unavailable"})
        finally:
            release.set()
            P.READ_SECONDS = original

    def test_two_instances_of_one_listener_name_are_not_mixed(self):
        a, b = '{"name": "acme-agents-k2j9x", "pod": "a"}', '{"name": "acme-agents-k2j9x", "pod": "b"}'
        names = {a: "acme-agents-k2j9x", b: "acme-agents-k2j9x"}
        pools = P.pools_of({"acme-agents"}, {"running": {a: 4, b: 0}, "assigned": {a: 4, b: 3}, "max": {a: 4, b: 4}}, names)
        self.assertEqual(pools, [{"pool": "acme-agents", "running": None, "waiting": None, "max": None, "at_most": None}])

    def test_the_configuration(self):
        self.assertEqual(P.check_config({"url": "http://p.example:9090", "namespaces": {"acme": NS}}), {"url": "http://p.example:9090", "namespaces": {"acme": NS}})
        for bad in ({"url": "http://p.example:9090"}, {"url": "ftp://x", "namespaces": {"acme": NS}}, {"url": "http://p.example:9090", "namespaces": {}},
                    {"url": "http://p.example:9090", "namespaces": {"Acme": NS}}, {"url": "http://p.example:9090", "namespaces": {"acme": NS}, "extra": 1}):
            with self.assertRaises(ValueError):
                P.check_config(bad)

    def test_the_fleet_block_gains_each_companys_pools(self):
        reader, _ = self.reader({"acme-agents": 1}, {"acme-agents": 1}, {"acme-agents": 2}, ["acme-agents"])
        block = X.with_pools({"by_company": [{"company": "acme"}, {"company": "other-co"}]}, reader, NOW)
        self.assertEqual(block["by_company"][0]["pools"]["pools"][0]["running"], 1)
        self.assertEqual(block["by_company"][1]["pools"]["state"], "unavailable")
        unread = X.with_pools({"by_company": [{"company": "acme"}]}, None, NOW)
        self.assertEqual((unread["by_company"][0]["pools"]["state"], unread["by_company"][0]["pools"]["pools"]), ("unavailable", []))


if __name__ == "__main__":
    unittest.main()
