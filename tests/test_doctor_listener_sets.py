"""The shift doctor's check for a runner listener crash-looping on a runner set
that does not exist (ticket 5895; agentlib/doctor.py `listener_set_findings`,
part of `check_listeners`).

`fixtures/doctor/listener-set-missing-2026-12-17.json` is the broker's answer
shape (broker/broker.py, POST /v1/observe) rebuilt from 2026-12-17's incident:
ARC 0.14.2 made two EphemeralRunnerSets for lab-infra-amd64-kata-trial in the
same second, kept -5jj92, and the listener named -z7q9z; it crash-looped on
"could not patch ephemeral runner set ... not found" and nothing said so."""

import copy
import json
import os
import re
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor

HERE = os.path.dirname(os.path.abspath(__file__))
POOL = "lab-infra-amd64-kata-trial"
LISTENER = "lab-infra-amd64-kata-trial-7d4b9c8f-listener"


def fixture(name):
    with open(os.path.join(HERE, "fixtures", "doctor", name), encoding="utf-8") as handle:
        return json.load(handle)


def github():
    return {"schema": 1, "org": "acme", "lab_repo": "lab", "repos": [], "jobs": [], "lanes": []}


def row(what, value, pool=POOL, listener=LISTENER, set_name="lab-infra-amd64-kata-trial-z7q9z", namespace="arc-runners-kata-trial"):
    return {"labels": {"pool": pool, "listener": listener, "set": set_name, "namespace": namespace, "what": what}, "value": value}


def lab(*series, **others):
    results = {"listener_crashloop": {"status": "ok", "series": list(series)}}
    for name, rows in others.items():
        results[name] = {"status": "ok", "series": rows}
    return {"schema": 1, "results": results}


def listener_findings(answer):
    return doctor.check_listeners(github(), answer)


class ListenerSets(unittest.TestCase):
    def test_the_recorded_case_names_the_set_and_the_fix(self):
        """2026-12-17: the listener's spec names -z7q9z, which ARC deleted."""
        (finding,) = listener_findings(fixture("listener-set-missing-2026-12-17.json"))
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action, finding.repo),
                         (f"listener_set:{POOL}", "listeners", "block", "ticket", "lab"))
        self.assertEqual(finding.facts, {"pool": POOL, "sets": ["lab-infra-amd64-kata-trial-z7q9z"]})
        self.assertIn("`lab-infra-amd64-kata-trial-z7q9z`", finding.title + finding.ticket_body)
        self.assertIn("names the runner set `lab-infra-amd64-kata-trial-z7q9z` in its spec", finding.evidence[0])
        self.assertIn("no EphemeralRunnerSet of that name exists in `arc-runners-kata-trial`", finding.evidence[0])
        # The fix: a runner-template annotation change in helm/arc-runners, the IaC way.
        self.assertIn("`helm/arc-runners/values.yaml`", finding.ticket_body)
        self.assertIn(f"`<lab domain>/listener-reset` annotation under the `{POOL}` scale set's `template.metadata.annotations`", finding.ticket_body)
        self.assertEqual(finding.paths, ["helm/arc-runners/values.yaml"])
        self.assertNotIn("kubectl -n arc-systems delete autoscalinglistener", finding.ticket_body, "the fix goes through the lab's files")
        # The upstream report of the race is linked, not filed again.
        self.assertIn("https://github.com/actions/actions-runner-controller/issues/4489", finding.ticket_body)
        self.assertEqual(doctor.ARC_DUPLICATE_SET_ISSUE, "https://github.com/actions/actions-runner-controller/issues/4489")

    def test_a_lab_that_does_not_answer_says_nothing(self):
        self.assertEqual(listener_findings({"schema": 1, "results": {}}), [])
        self.assertEqual(listener_findings(None), [])
        self.assertEqual(listener_findings({"schema": 1, "results": {"listener_crashloop": {"status": "error", "reason": "timeout"}}}), [])
        self.assertEqual(listener_findings(lab()), [], "all listeners healthy: no series")

    def test_a_restarting_listener_whose_log_says_not_found_is_reported(self):
        """The log route: no spec reading (or the set came back), but the pod
        restarts or is in Error and its log says the set was not found."""
        (finding,) = listener_findings(lab(row("restarts_10m", 143), row("log_not_found", 140)))
        self.assertEqual(finding.key, f"listener_set:{POOL}")
        self.assertIn("restarted or was made again 143 times in the last ten minutes", finding.ticket_body)
        self.assertIn("could not patch ephemeral runner set … not found` 140 times", finding.ticket_body)
        self.assertIn("lab-infra-amd64-kata-trial-z7q9z", finding.ticket_body)
        (finding,) = listener_findings(lab(row("error", 1), row("log_not_found", 3)))
        self.assertIn("is in Error", finding.ticket_body)
        self.assertIn("listener-reset", finding.ticket_body)

    def test_restarts_without_the_log_line_or_the_line_without_restarts_are_not_this_finding(self):
        self.assertEqual(listener_findings(lab(row("restarts_10m", 143))), [], "a loop for another reason is check_listeners' generic one")
        self.assertEqual(listener_findings(lab(row("error", 1))), [])
        self.assertEqual(listener_findings(lab(row("log_not_found", 2))), [], "a healthy pod that logged it once is not looping")
        self.assertEqual(listener_findings(lab(row("restarts_10m", doctor.LISTENER_REMADE_LIMIT - 1), row("log_not_found", 2))), [])
        self.assertEqual(listener_findings(lab(row("set_missing", 0))), [], "0: the set exists")
        self.assertEqual(listener_findings(lab(row("whatever", 9), row("set_missing", 1, pool=""))), [], "unknown rows are skipped")

    def test_one_finding_a_pool_and_business_lanes_point_at_their_own_file(self):
        answer = lab(row("set_missing", 1),
                     row("set_missing", 1, pool="acme-agents", listener="acme-agents-5f6d7c8b-listener", set_name="acme-agents-q2w3e",
                         namespace="business-acme"),
                     lane_listener_remade_10m=[{"labels": {"pool": POOL}, "value": 143}, {"labels": {"pool": "other"}, "value": 50}],
                     lane_listener_unready_minutes_10m=[{"labels": {"pool": "acme-agents"}, "value": 8}],
                     lane_pool_unserved=[{"labels": {"pool": POOL, "what": "queued_s"}, "value": 4000}])
        findings = listener_findings(answer)
        self.assertEqual(sorted(f.key for f in findings), ["listener:other", "listener_set:acme-agents", f"listener_set:{POOL}"])
        acme = next(f for f in findings if f.key == "listener_set:acme-agents")
        self.assertIn("`helm/business/businesses/acme.yaml`", acme.ticket_body)
        self.assertIn("`<lab domain>/runner-set-rollout` annotation", acme.ticket_body)
        self.assertIn("acme-agents-q2w3e", acme.title + acme.ticket_body)

    def test_the_query_is_optional_and_fits_the_broker(self):
        self.assertIn("listener_crashloop", doctor.OPTIONAL_LAB_QUERIES)
        self.assertNotIn("listener_crashloop", doctor.LAB_QUERIES, "a lab without it is not reported missing it")
        with open(os.path.join(HERE, "..", "broker", "broker.py"), encoding="utf-8") as handle:
            broker = handle.read()
        labels = int(re.search(r"^MAX_OBSERVE_LABELS = (\d+)", broker, re.M).group(1))
        self.assertLessEqual(len(doctor.OPTIONAL_LAB_QUERIES["listener_crashloop"]), labels)
        # The doctor keeps it when the answer is packed for the later jobs.
        import doctor as doctor_steps
        text, dropped = doctor_steps.pack_lab_kept(copy.deepcopy(fixture("listener-set-missing-2026-12-17.json")))
        self.assertEqual(dropped, [])
        self.assertIn("listener_crashloop", doctor_steps.unpack_lab(text)["results"])


if __name__ == "__main__":
    unittest.main()
