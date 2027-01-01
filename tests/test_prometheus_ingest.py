"""The shift doctor's `prometheus_ingest` check: the lab's
Prometheus answering queries while storing nothing."""

from __future__ import annotations

import unittest

from agentlib import doctor


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"lab_repo": "example/lab"}
STORING = {"node_arch": [({"nodename": "n1", "machine": "x86_64"}, 1)], "argocd_apps": [({"name": "a"}, 1)]}


class PrometheusIngest(unittest.TestCase):
    def test_nothing_appended_is_a_blocking_ticket_in_the_lab_repo(self):
        found = doctor.check_prometheus_ingest(GITHUB, answer(prometheus_samples_appended_10m=[({}, 0)], prometheus_targets_up=[({}, 0)], **STORING))
        self.assertEqual([(f.key, f.check, f.severity, f.repo) for f in found], [("prometheus_ingest", "prometheus_ingest", "block", "example/lab")])
        self.assertIn("appended 0 samples", found[0].summary)
        self.assertIn("podMetadata", found[0].ticket_body)

    def test_a_storing_prometheus_says_nothing(self):
        self.assertEqual(doctor.check_prometheus_ingest(GITHUB, answer(prometheus_samples_appended_10m=[({}, 4200.5)], **STORING)), [])

    def test_before_the_lab_answers_the_query_empty_always_series_tell(self):
        found = doctor.check_prometheus_ingest(GITHUB, answer(node_arch=[], argocd_apps=[]))
        self.assertEqual(len(found), 1)
        self.assertIn("came back empty", found[0].summary)
        self.assertEqual(doctor.check_prometheus_ingest(GITHUB, answer(**STORING)), [])
        self.assertEqual(doctor.check_prometheus_ingest(GITHUB, answer(node_arch=[])), [], "one query unread: no guess")

    def test_an_unread_lab_says_nothing(self):
        self.assertEqual(doctor.check_prometheus_ingest(GITHUB, None), [])
        self.assertEqual(doctor.check_prometheus_ingest(GITHUB, {"results": {"prometheus_samples_appended_10m": {"status": "error", "reason": "URLError"}}}), [])


if __name__ == "__main__":
    unittest.main()
