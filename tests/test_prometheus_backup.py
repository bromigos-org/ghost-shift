"""The shift doctor's `prometheus_backup` check (ticket 1586 part 3):
Prometheus's nightly block copy to the NAS stale or failing."""

from __future__ import annotations

import unittest

from agentlib import doctor


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"lab_repo": "example/lab"}


class PrometheusBackup(unittest.TestCase):
    def test_a_stale_copy_is_a_ticket_in_the_lab_repo(self):
        found = doctor.check_prometheus_backup(GITHUB, answer(prometheus_tsdb_backup_stale=[({}, 140000.0)]))
        self.assertEqual([(f.key, f.check, f.severity, f.action, f.repo) for f in found],
                         [("prometheus_backup", "prometheus_backup", "slow", "ticket", "example/lab")])
        self.assertIn("prometheus-tsdb-backup", found[0].ticket_body)
        self.assertIn("## Done when", found[0].ticket_body)

    def test_the_fingerprint_does_not_move_with_the_age(self):
        a = doctor.check_prometheus_backup(GITHUB, answer(prometheus_tsdb_backup_stale=[({}, 140000.0)]))[0]
        b = doctor.check_prometheus_backup(GITHUB, answer(prometheus_tsdb_backup_stale=[({}, 150000.0)]))[0]
        self.assertEqual(a.facts, b.facts)

    def test_a_fine_copy_says_nothing(self):
        self.assertEqual(doctor.check_prometheus_backup(GITHUB, answer(prometheus_tsdb_backup_stale=[({}, 0)])), [])

    def test_an_unread_lab_says_nothing(self):
        self.assertEqual(doctor.check_prometheus_backup(GITHUB, None), [])
        self.assertEqual(doctor.check_prometheus_backup(GITHUB, answer(prometheus_tsdb_backup_stale=[])), [])
        self.assertEqual(doctor.check_prometheus_backup(GITHUB, {"results": {"prometheus_tsdb_backup_stale": {"status": "error", "reason": "URLError"}}}), [])

    def test_the_doctor_runs_it_and_asks_the_lab_for_it(self):
        # A newer lab's query: read when there, never reported missing.
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["prometheus_tsdb_backup_stale"], ())
        source = open(doctor.__file__).read()
        self.assertIn('("prometheus_backup", check_prometheus_backup)', source)
