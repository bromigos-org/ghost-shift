"""CI runner pods no node has room for, and what they are short of (the shift
doctor's `unplaced_runners`). The numbers are those of 2026-12-17, 03:02 UTC."""

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules

GIB = 1024 ** 3
SPARK = "lab_example_org_spark_memory"     # an extended resource under the lab's own domain
W1, SNAP = ("arc-runners-w1", "lab-infra-amd64-gates"), ("arc-runners", "lab-infra-arm64-any")


def row(value, **labels):
    return {"labels": labels, "value": value}


def lab(unplaced, needs, free, nodes=(("arc-runners-w1", "a worker node"), ("arc-runners", "snap")), waiting=()):
    rows = [row(n, what="pods_10m", namespace=ns, pool=pool) for (ns, pool), n in unplaced.items()]
    rows += [row(v, what="needs", namespace=ns, pool=pool, resource=r) for (ns, pool), by in needs.items() for r, v in by.items()]
    rows += [row(v, what="free", node=node, resource=r) for node, by in free.items() for r, v in by.items()]
    results = {"ci_runner_pods_unplaced": {"status": "ok", "series": rows},
               "runner_nodes_24h": {"status": "ok", "series": [row(3, namespace=ns, node=node) for ns, node in nodes]},
               "ci_jobs_waiting_now": {"status": "ok", "series": [row(n, namespace=ns, pool=pool) for (ns, pool), n in waiting]}}
    return {"results": results}


NEEDS = {W1: {"cpu": 0.3, "memory": GIB / 2}, SNAP: {"cpu": 1.1, "memory": 3.3 * GIB, SPARK: 9280}}
FREE = {"a worker node": {"cpu": 0.2, "memory": 6.6 * GIB}, "snap": {"cpu": 7.9, "memory": 26 * GIB, SPARK: 3386}}


def check(read, **github):
    return doctor.check_unplaced_runners({"lab_repo": "lab-infra", **github}, read)


class Check(unittest.TestCase):
    def test_the_gate_runner_was_short_of_cpu_not_memory(self):
        (found,) = check(lab({W1: 1}, NEEDS, FREE, waiting=[(W1, 2)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo), ("unplaced_runners", "block", "ticket", "lab-infra"))
        self.assertIn("short of CPU requests on `a worker node`", found.summary)
        self.assertIn("2 job(s) waiting", found.summary)
        self.assertIn("a pod asks for 0.30 cores and `a worker node` has 0.20 cores left to book", found.evidence[1])
        self.assertNotIn("memory requests:", "\n".join(found.evidence).lower())
        self.assertIn("Never lower a booking under what its pods use", found.ticket_body)

    def test_the_arm64_runners_were_short_of_the_spark_budget(self):
        (found,) = check(lab({SNAP: 2}, NEEDS, FREE))
        self.assertEqual(found.facts, {"pool": "lab-infra-arm64-any", "short": ["spark_memory"]})
        self.assertIn("a pod asks for 9,280 MiB and `snap` has 3,386 MiB left to book", found.evidence[1])

    def test_one_finding_a_set(self):
        self.assertEqual([f.key for f in check(lab({W1: 1, SNAP: 2}, NEEDS, FREE))],
                         ["unplaced_runners:lab-infra-arm64-any", "unplaced_runners:lab-infra-amd64-gates"])

    def test_room_by_every_booking_means_something_else_keeps_it_out(self):
        (found,) = check(lab({W1: 1}, NEEDS, {"a worker node": {"cpu": 2, "memory": 9 * GIB}}))
        self.assertIn("a taint, a selector, a spread or another pod's hold", found.evidence[-1])
        self.assertEqual(found.facts["short"], [])

    def test_a_node_over_booked_has_nothing_left_not_less(self):
        (found,) = check(lab({W1: 1}, NEEDS, {"a worker node": {"cpu": -0.4, "memory": 9 * GIB}}))
        self.assertIn("has 0.00 cores left to book", found.evidence[1])

    def test_an_unknown_node_is_said(self):
        (found,) = check(lab({W1: 1}, NEEDS, FREE, nodes=()))
        self.assertIn("could not be read", found.evidence[-1])

    def test_nobody_waiting_or_another_companys_set_is_quiet(self):
        self.assertEqual(check(lab({}, NEEDS, FREE)), [])
        self.assertEqual(check(lab({W1: 1}, NEEDS, FREE), lab_ignore=["*gates*"]), [])

    def test_a_lab_that_does_not_answer_it_is_silence_that_proves_nothing(self):
        self.assertEqual(check(None), [])
        self.assertEqual(check({"results": {}}), [])
        self.assertIn("unplaced_runners", doctor.LAB_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["ci_runner_pods_unplaced"], ("what", "namespace", "pool", "node", "resource"))

    def test_it_is_a_check_of_the_doctor(self):
        self.assertIn("unplaced_runners", schedules.DOCTOR_CHECKS)
        self.assertIn("unplaced_runners", [name for name, _ in doctor.CHECKS])
        self.assertNotIn("unplaced_runners", doctor.PUBLIC_SAFE)


if __name__ == "__main__":
    unittest.main()
