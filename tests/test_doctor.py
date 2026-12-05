"""The shift doctor's checks (agentlib/doctor.py), over recorded fixtures.

`fixtures/doctor/lane-*.json` is the shape of 2026-11-29's incident with
made-up names: a docker lane with one runner on an idle CI node, 38 jobs
waiting a median of about ten minutes in a day."""

import copy
import json
import os
import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor

HERE = os.path.dirname(os.path.abspath(__file__))
G = 1024 ** 3
TAKEN = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def fixture(name):
    with open(os.path.join(HERE, "fixtures", "doctor", name), encoding="utf-8") as handle:
        return json.load(handle)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def base(**extra):
    data = {"schema": 1, "taken_at": iso(TAKEN), "org": "acme", "window_hours": 24, "lab_repo": "lab", "repos": [], "jobs": [], "lanes": [], "failed_runs": [],
            "stacked_pulls": [], "pins": [], "tag_runs": [], "releases": []}
    data.update(extra)
    return data


def set_lab(lab, name, series):
    lab["results"][name] = {"status": "ok", "series": series}


def by_check(findings, check):
    return [f for f in findings if f.check == check]


class Lanes(unittest.TestCase):
    def setUp(self):
        self.github, self.lab = fixture("lane-github.json"), fixture("lane-lab.json")

    def test_the_incident_is_found_and_the_lane_grows_by_the_growing_rules(self):
        findings = doctor.check_lanes(self.github, self.lab)
        self.assertEqual(len(findings), 1, [f.title for f in findings])
        finding = findings[0]
        self.assertEqual((finding.key, finding.action, finding.repo), ("lanes:lab-ci-docker", "pr", "lab"))
        # 38 GiB of 7-day minimum, 9.07 GiB pods, 10 GiB floor: two more slots (the most at once).
        self.assertEqual(finding.facts["target"], 3)
        text = "\n".join(finding.evidence)
        self.assertIn("38 jobs waited median 10.7 min", text)
        self.assertIn("CPU average 11%, p95 45%", text)
        self.assertIn("maxRunners 1 -> 3", text)
        self.assertIn("raise `lab-ci-docker`'s `maxRunners` from 1 to 3", finding.ticket_body)
        self.assertIn("ResourceQuota", finding.ticket_body)

    def test_a_quiet_lane_is_not_a_finding(self):
        self.assertFalse([f for f in doctor.check_lanes(self.github, self.lab) if f.key == "lanes:lab-ci-general"])

    def test_only_jobs_after_the_last_change_count(self):
        self.github["lanes_changed_at"] = iso(TAKEN - timedelta(hours=2))
        self.assertEqual(doctor.check_lanes(self.github, self.lab), [])

    def test_unschedulable_pods_mean_memory_not_slots(self):
        set_lab(self.lab, "runner_unschedulable_minutes_24h", [{"labels": {"namespace": "runners-ci-docker"}, "value": 40}])
        finding = doctor.check_lanes(self.github, self.lab)[0]
        self.assertEqual((finding.action, finding.facts.get("why")), ("ticket", "pending"))
        self.assertIn("could not be scheduled for 40 minutes", "\n".join(finding.evidence))

    def test_a_busy_node_is_a_ticket(self):
        set_lab(self.lab, "node_cpu_busy_p95_24h", [{"labels": {"nodename": "ci-node"}, "value": 0.93}])
        self.assertEqual(doctor.check_lanes(self.github, self.lab)[0].facts.get("why"), "busy")

    def test_not_enough_memory_is_a_ticket(self):
        set_lab(self.lab, "node_mem_available_min_7d", [{"labels": {"nodename": "ci-node"}, "value": 15 * G}])
        finding = doctor.check_lanes(self.github, self.lab)[0]
        self.assertEqual((finding.action, finding.facts.get("why")), ("ticket", "memory"))

    def test_one_slot_when_memory_allows_one(self):
        set_lab(self.lab, "node_mem_available_min_7d", [{"labels": {"nodename": "ci-node"}, "value": 22 * G}])
        self.assertEqual(doctor.check_lanes(self.github, self.lab)[0].facts["target"], 2)

    def test_without_the_lab_there_is_no_hardware_evidence(self):
        finding = doctor.check_lanes(self.github, None)[0]
        self.assertEqual(finding.action, "ticket")
        self.assertIn("could not be read", "\n".join(finding.evidence))

    def test_a_failed_query_counts_as_unreadable(self):
        self.lab["results"]["node_mem_available_min_7d"] = {"status": "error", "reason": "timeout"}
        self.assertEqual(doctor.check_lanes(self.github, self.lab)[0].action, "ticket")

    def test_lane_stats(self):
        jobs = [{"labels": ["x"], "runner_name": "r", "created_at": "2026-11-29T10:00:00Z", "started_at": f"2026-11-29T10:{m:02d}:00Z"} for m in (1, 2, 3, 10)]
        jobs.append({"labels": ["x"], "runner_name": "", "created_at": "2026-11-29T10:00:00Z", "started_at": "2026-11-29T11:00:00Z"})  # never ran
        self.assertEqual(doctor.lane_stats(jobs, "x"), {"jobs": 4, "p50": 3.0, "p90": 10.0, "max": 10.0})

    def test_parse_lanes_reads_the_values_file_shape(self):
        text = (
            "# comment\nnamespaces:\n  arc-runners-ci:  # quota\n    memory: 32Gi\n"
            "x-shared:\n  ciNode: &ciNode\n    kubernetes.io/hostname: ci-node\n"
            "infrastructure-amd64-ci-docker:\n  githubConfigUrl: https://github.com/acme\n  runnerScaleSetName: infrastructure-amd64-ci-docker\n"
            "  namespaceOverride: arc-runners-ci-docker\n  minRunners: 0\n  maxRunners: 3   # was 1\n  template:\n    spec:\n      maxRunners: 9\n"
            "infrastructure-arm64:\n  runnerScaleSetName: infrastructure-arm64\n  maxRunners: 0   # temporary drain\n"
        )
        lanes = doctor.parse_lanes(text)
        self.assertEqual([(l["label"], l["namespace"], l["max_runners"], l["line"]) for l in lanes],
                         [("infrastructure-amd64-ci-docker", "arc-runners-ci-docker", 3, 13), ("infrastructure-arm64", "arc-runners", 0, 19)])


# A business's lane file as the lab writes it (helm/business/businesses/
# <name>.yaml): lists of mappings and flow mappings further in, which the
# parser does not need.
BUSINESS_FILE = """# A business lane.
business:
  name: acme
  githubApp:
    vaultPath: lab/arc
  quota:
    limitsMemory: 24Gi
    pods: 6
runners:
  githubConfigUrl: https://github.com/acme
  runnerScaleSetName: acme-agents
  maxRunners: 6   # six at once
  template:
    spec:
      containers:
        - name: runner
          resources:
            requests: { cpu: "2", memory: 4Gi }
            limits: { memory: 4Gi }
timer:
  enabled: true
  githubConfigUrl: https://github.com/acme
  runnerScaleSetName: acme-agents-timer
shell:
  enabled: true
  githubConfigUrl: https://github.com/acme
  runnerScaleSetName: acme-agents-shell
  directInternet: false
  template:
    spec:
      dnsConfig:
        nameservers: [192.0.2.53]
"""


def waits(label, minutes_each, count=12):
    """Jobs on a label that each waited `minutes_each` minutes, all in the window."""
    start = TAKEN - timedelta(hours=6)
    return [{"repo": "app", "job_id": 1000 + n, "labels": [label], "runner_name": "r", "created_at": iso(start + timedelta(minutes=10 * n)),
             "started_at": iso(start + timedelta(minutes=10 * n + minutes_each)), "status": "completed"} for n in range(count)]


class BusinessLanes(unittest.TestCase):
    """The business pools (the lab's helm/business). Live numbers of
    2026-11-30 07:05Z: the lane 169 minutes unschedulable in 24 h, its node's
    memory requests at 0.945."""

    def setUp(self):
        self.lanes = doctor.parse_business_lanes(BUSINESS_FILE, "helm/business/businesses/acme.yaml")
        self.lab = {"results": {}}
        set_lab(self.lab, "runner_nodes_24h", [{"labels": {"namespace": "arc-runners-ci", "node": "ci-node"}, "value": 30}])
        for name, value in (("node_cpu_busy_avg_24h", 0.2), ("node_cpu_busy_p95_24h", 0.5), ("node_mem_available_min_24h", 30 * G), ("node_mem_available_min_7d", 28 * G)):
            set_lab(self.lab, name, [{"labels": {"nodename": "ci-node"}, "value": value}])
        set_lab(self.lab, "lane_pod_peak_working_set_7d", [{"labels": {"namespace": "business-acme", "pool": p}, "value": v}
                                                          for p, v in (("acme-agents", 1.52 * G), ("acme-agents-shell", 4.94 * G), ("acme-agents-timer", 0.63 * G))])
        set_lab(self.lab, "lane_pods_running_peak_24h", [{"labels": {"namespace": "business-acme", "pool": p}, "value": 2} for p in ("acme-agents", "acme-agents-shell", "acme-agents-timer")])
        set_lab(self.lab, "lane_unschedulable_minutes_24h", [{"labels": {"namespace": "business-acme", "pool": p}, "value": v}
                                                            for p, v in (("acme-agents", 169), ("acme-agents-shell", 9), ("acme-agents-timer", 5))])
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.5}])

    def test_the_file_gives_three_pools_in_one_namespace_with_the_charts_defaults(self):
        self.assertEqual([(l["label"], l["namespace"], l["kind"], l["max_runners"], l["line"], l["default_max"]) for l in self.lanes],
                         [("acme-agents", "business-acme", "runners", 6, 12, False), ("acme-agents-timer", "business-acme", "timer", 1, 23, True),
                          ("acme-agents-shell", "business-acme", "shell", 2, 27, True)])
        self.assertEqual({l["pool"] for l in self.lanes}, {l["label"] for l in self.lanes}, "the pool of the lab's lane_* queries is the scale set's name")
        disabled = BUSINESS_FILE.replace("timer:\n  enabled: true", "timer:\n  enabled: false").replace("shell:\n  enabled: true", "shell:\n  enabled: no")
        self.assertEqual([l["label"] for l in doctor.parse_business_lanes(disabled, "x.yaml")], ["acme-agents"])
        self.assertEqual(doctor.parse_business_lanes("runners:\n  runnerScaleSetName: x\n", "x.yaml"), [], "no business name, no namespace")

    def run_lanes(self, jobs):
        return doctor.check_lanes(base(lanes=self.lanes, jobs=jobs), self.lab)

    def test_two_pools_of_one_namespace_are_kept_apart(self):
        # Only the shell pool's jobs wait; its numbers are its own, not the lane's.
        set_lab(self.lab, "lane_unschedulable_minutes_24h", [{"labels": {"namespace": "business-acme", "pool": "acme-agents"}, "value": 169}])
        (finding,) = self.run_lanes(waits("acme-agents-shell", 12))
        self.assertEqual((finding.key, finding.action), ("lanes:acme-agents-shell", "pr"))
        text = "\n".join(finding.evidence)
        self.assertIn("peak working set 4.9 GiB (7 days, the whole sandbox VM)", text)
        self.assertIn("0 minutes with a pod unschedulable", text, "the lane pool's 169 minutes are not the shell pool's")
        self.assertIn("the chart's default", text)
        self.assertIn("the business's `quota`", finding.ticket_body)
        self.assertIn("docs/business-lanes.md", finding.ticket_body)

    def test_a_pending_business_pool_is_a_ticket_for_memory_never_a_pr(self):
        (finding,) = self.run_lanes(waits("acme-agents", 12))
        self.assertEqual((finding.action, finding.facts.get("why")), ("ticket", "pending"))
        self.assertIn("could not be scheduled for 169 minutes", "\n".join(finding.evidence))

    def test_a_full_node_says_so(self):
        set_lab(self.lab, "lane_unschedulable_minutes_24h", [])
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.945}])
        self.assertEqual(self.run_lanes(waits("acme-agents", 12))[0].action, "pr", "0.945 is not full")
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.95}])
        (finding,) = self.run_lanes(waits("acme-agents", 12))
        self.assertEqual((finding.action, finding.facts.get("why")), ("ticket", "pending"))
        self.assertIn("memory requests are at 95% of its allocatable", "\n".join(finding.evidence))

    def test_a_queue_on_a_pool_names_the_pools_own_unschedulable_pods(self):
        set_lab(self.lab, "lane_pods_unschedulable_now", [{"labels": {"namespace": "business-acme", "pool": "acme-agents"}, "value": 2}])
        jobs = [{"repo": "app", "job_id": 1, "labels": ["acme-agents"], "created_at": iso(TAKEN - timedelta(hours=2)), "status": "queued"}]
        (finding,) = doctor.check_stuck(base(lanes=self.lanes, jobs=jobs), self.lab)
        self.assertIn("2 pod(s) of pool `acme-agents` (namespace `business-acme`) cannot be scheduled now", "\n".join(finding.evidence))

    def test_a_pool_holding_failed_runners_is_a_ticket_for_a_person(self):
        self.assertEqual(doctor.check_failed_runners(base(lanes=self.lanes), self.lab), [], "an older lab does not answer it: nothing")
        set_lab(self.lab, "lane_failed_runners", [{"labels": {"namespace": "business-acme", "name": "acme-agents"}, "value": 2}])
        (finding,) = doctor.check_failed_runners(base(lanes=self.lanes), self.lab)
        self.assertEqual((finding.key, finding.severity, finding.action), ("failed-runners:acme-agents", "block", "ticket"))
        self.assertIn("helm/business/businesses/acme.yaml", finding.ticket_body)
        self.assertIn("runner-set rollout annotation", finding.ticket_body)

    def test_a_stuck_runner_listener_is_a_ticket_with_the_fix(self):
        """2026-11-30: the sandbox timer pool's listener named a runner set
        that was replaced, failed and was made again 143 times in ten
        minutes; no runner started until a person deleted it."""
        self.assertEqual(doctor.check_listeners(base(lanes=self.lanes), self.lab), [], "an older lab does not answer it: nothing")
        set_lab(self.lab, "lane_listener_remade_10m", [{"labels": {"pool": "sandbox-agents-timer"}, "value": 143},
                                                       {"labels": {"pool": "acme-agents"}, "value": 1}])
        (finding,) = doctor.check_listeners(base(lanes=self.lanes), self.lab)
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action), ("listener:sandbox-agents-timer", "listeners", "block", "ticket"))
        self.assertIn("was made 143 times in the last ten minutes (once when healthy)", finding.evidence[0])
        self.assertIn("kubectl -n arc-systems delete autoscalinglistener", finding.ticket_body)
        self.assertIn("not the runner set", finding.ticket_body)
        self.assertIn("lane_listener_remade_10m", doctor.OPTIONAL_LAB_QUERIES)

    def test_a_listener_with_no_ready_pod_is_a_ticket_too(self):
        """A listener that exists but has had no ready pod for most of ten
        minutes (a node restart, no room): no runner of its pool starts.
        One finding per pool; a looping listener is reported as looping."""
        set_lab(self.lab, "lane_listener_unready_minutes_10m", [{"labels": {"pool": "acme-agents-shell"}, "value": 7},
                                                                {"labels": {"pool": "acme-agents"}, "value": 2}])
        (finding,) = doctor.check_listeners(base(lanes=self.lanes), self.lab)
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action), ("listener:acme-agents-shell", "listeners", "block", "ticket"))
        self.assertEqual(finding.facts, {"pool": "acme-agents-shell", "unready_minutes_10m": 7})
        self.assertIn("no ready pod for 7 of the last ten minutes", finding.evidence[0])
        self.assertIn("kubectl -n arc-systems delete autoscalinglistener", finding.ticket_body)
        self.assertIn("not the runner set", finding.ticket_body)
        self.assertIn("Pending: its node is full or down", finding.ticket_body)
        # Looping and not ready (2026-12-02, the small shell pool): one finding, the loop's.
        set_lab(self.lab, "lane_listener_remade_10m", [{"labels": {"pool": "acme-agents-shell"}, "value": 16}])
        (finding,) = doctor.check_listeners(base(lanes=self.lanes), self.lab)
        self.assertEqual(finding.facts, {"pool": "acme-agents-shell", "remade_10m": 16})
        self.assertIn("was made 16 times", finding.evidence[0])
        self.assertIn("lane_listener_unready_minutes_10m", doctor.OPTIONAL_LAB_QUERIES)

    def test_a_lab_without_the_lane_queries_is_reported_not_read_as_zero(self):
        import doctor as doctor_steps
        old = {"results": {name: {"status": "ok", "series": []} for name in doctor.LAB_QUERIES if not name.startswith("lane_")}, "credentials": {}}
        _findings, problems = doctor_steps.findings_from(base(lanes=self.lanes), old)
        self.assertIn("lane_unschedulable_minutes_24h", problems[0])
        self.assertNotIn("lane_failed_runners", problems[0], "an optional query is never missing")
        self.assertIsNone(doctor._lane_numbers(old, self.lanes[0])[3], "no answer is not zero minutes")


class CIQueue(unittest.TestCase):
    """CI jobs waiting for a runner (the lab's `ci_jobs_*`, 2026-11-30:
    ci-general and ci-docker waited more than an hour, 16:17 to 17:20 UTC,
    and nobody saw it)."""

    def setUp(self):
        self.github, self.lab = fixture("lane-github.json"), fixture("lane-lab.json")
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.6}])

    def queue(self, fewest=2, now=3, day=63, pool="lab-ci-docker", namespace="runners-ci-docker"):
        labels = {"namespace": namespace, "pool": pool}
        set_lab(self.lab, "ci_jobs_queued_15m", [{"labels": labels, "value": fewest}])
        set_lab(self.lab, "ci_jobs_waiting_now", [{"labels": labels, "value": now}])
        set_lab(self.lab, "ci_jobs_waiting_minutes_24h", [{"labels": labels, "value": day}])

    def queued(self):
        return [f for f in doctor.check_lanes(self.github, self.lab) if f.key.endswith(":queued")]

    def test_an_older_lab_without_the_queue_queries_changes_nothing_and_is_not_broken(self):
        (finding,) = doctor.check_lanes(self.github, self.lab)
        self.assertNotIn("CI queue", finding.evidence[0])
        import doctor as doctor_steps
        answer = {"results": {name: {"status": "ok", "series": []} for name in doctor.LAB_QUERIES}, "credentials": {}}
        _findings, problems = doctor_steps.findings_from(base(), answer)
        self.assertFalse([p for p in problems if "ci_jobs" in p], problems)

    def test_each_ci_lane_names_its_queue_and_a_pool_left_out_had_none(self):
        self.queue()
        lane = next(f for f in doctor.check_lanes(self.github, self.lab) if f.key == "lanes:lab-ci-docker")
        self.assertIn("CI queue (the lab): 3 job(s) waiting for a runner now, 63 minutes with a job waiting in 24 h.", lane.evidence[0])
        self.assertEqual(doctor._ci_queue_line(self.lab, "runners-ci-general", "lab-ci-general"),
                         " CI queue (the lab): 0 job(s) waiting for a runner now, 0 minutes with a job waiting in 24 h.")

    def test_a_pool_queued_15_minutes_on_a_roomy_node_needs_more_slots(self):
        self.queue()
        (finding,) = self.queued()
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action, finding.repo),
                         ("lanes:lab-ci-docker:queued", "lanes", "slow", "ticket", "lab"))
        self.assertEqual(finding.title, "`lab-ci-docker`: CI jobs have waited for a runner for 15 minutes")
        text = "\n".join(finding.evidence)
        self.assertIn("at least 2 at once); 3 waiting now, 63 minutes with a job waiting in 24 h.", text)
        self.assertIn("maxRunners 1 at `helm/arc-runners/values.yaml:1061`", text)
        self.assertIn("Node `ci-node`: memory requested 60% of allocatable", text)
        self.assertIn("MemAvailable minimum 38.0 GiB (24 h", text)
        self.assertEqual(finding.facts["why"], "slots")
        self.assertIn("more slots, by the growing rules", text)

    def test_full_requests_with_free_memory_mean_requests_above_use(self):
        self.queue()
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.96}])
        (finding,) = self.queued()
        self.assertEqual(finding.facts["why"], "requests")
        self.assertIn("Requests above use", "\n".join(finding.evidence))
        self.assertIn("memory requests", finding.ticket_body)

    def test_truly_short_memory_is_the_owners_hardware(self):
        self.queue()
        set_lab(self.lab, "node_memory_requested_ratio", [{"labels": {"node": "ci-node"}, "value": 0.97}])
        set_lab(self.lab, "node_mem_available_min_24h", [{"labels": {"nodename": "ci-node"}, "value": 4 * G}])
        (finding,) = self.queued()
        self.assertEqual(finding.facts["why"], "hardware")
        self.assertIn("This is hardware, the owner's decision", "\n".join(finding.evidence))

    def test_the_fingerprint_holds_while_the_count_moves(self):
        self.queue(fewest=2, now=3, day=63)
        first = self.queued()[0].fingerprint
        self.queue(fewest=5, now=7, day=120)
        self.assertEqual(self.queued()[0].fingerprint, first, "one ticket for one queue, not one a run")

    def test_an_ignored_pool_and_an_empty_answer_give_nothing(self):
        self.queue(pool="exampleco-ci", namespace="arc-runners-exampleco")
        self.github["lab_ignore"] = ["*exampleco*"]
        self.assertEqual(self.queued(), [])
        set_lab(self.lab, "ci_jobs_queued_15m", [])
        self.assertEqual(self.queued(), [])


class Stuck(unittest.TestCase):
    def test_jobs_queued_far_past_their_lane_normal(self):
        github = fixture("lane-github.json")
        github["jobs"].append({"repo": "app", "run_id": 9, "workflow": "CI", "job_id": 99, "name": "Tests", "labels": ["lab-ci-general"],
                               "created_at": iso(TAKEN - timedelta(minutes=70)), "started_at": None, "status": "queued", "runner_name": "",
                               "url": "https://github.com/acme/app/actions/runs/9/job/99"})
        findings = doctor.check_stuck(github, None)
        self.assertEqual([f.key for f in findings], ["stuck:lab-ci-general"])
        self.assertIn("the oldest for 70 min", findings[0].evidence[0])

    def test_a_drained_lane_says_so(self):
        github = base(lanes=[{"label": "lab-arm", "namespace": "runners", "max_runners": 0, "file": "values.yaml", "line": 5}],
                      jobs=[{"repo": "app", "job_id": 1, "labels": ["lab-arm"], "created_at": iso(TAKEN - timedelta(hours=3)), "status": "queued"}])
        finding = doctor.check_stuck(github, None)[0]
        self.assertTrue(finding.facts["drained"])
        self.assertIn("maxRunners 0 (drained)", "\n".join(finding.evidence))

    def test_a_short_wait_is_not_stuck(self):
        github = fixture("lane-github.json")
        github["jobs"].append({"repo": "app", "job_id": 98, "labels": ["lab-ci-general"], "created_at": iso(TAKEN - timedelta(minutes=12)), "status": "queued"})
        self.assertEqual(doctor.check_stuck(github, None), [])


GRADLE = ("2026-11-29T10:01:02.1234567Z > Task :app:mergeDebugJavaResource\n"
          "2026-11-29T10:01:03.0000000Z Execution failed for task ':app:test'.\n"
          "2026-11-29T10:01:03.0000000Z > Could not resolve all files for configuration ':app:testRuntimeClasspath'.\n"
          "2026-11-29T10:01:03.0000000Z    > Failed to transform android-all-instrumented-14.jar (org.robolectric:nativeruntime-dist-compat:1.0.16) to match attributes\n")
SUPPRESS = "java.lang.IllegalArgumentException: Self-suppression not permitted\n\tat java.base/java.lang.Throwable.addSuppressed\n"
APT = "Err:7 http://archive.ubuntu.com/ubuntu noble/main amd64 libfoo amd64 1.2\n  Could not connect to archive.ubuntu.com:80 (185.125.190.36), connection timed out\nE: Unable to fetch some archives, maybe run apt-get update\n"
REAL = "error[E0308]: mismatched types\n --> src/main.rs:4:5\n"


def failed_run(attempt=1, logs=(GRADLE,), superseded=False, same_repo=True, run_id=77):
    return {"repo": "app", "run_id": run_id, "attempt": attempt, "workflow": "Release", "event": "push", "head_branch": "main", "head_sha": "a" * 40,
            "url": f"https://github.com/acme/app/actions/runs/{run_id}", "superseded": superseded, "same_repo": same_repo,
            "jobs": [{"job_id": i, "name": f"job {i}", "failed_step": "Build", "log_tail": log, "url": f"https://github.com/acme/app/actions/runs/{run_id}/job/{i}"}
                     for i, log in enumerate(logs)]}


SHUTDOWN = ("2026-11-30T19:32:51.0886571Z ##[error]The runner has received a shutdown signal. This can happen when the runner service is stopped, "
            "or a manually started runner is canceled.\n2026-11-30T19:32:51.0957394Z ##[error]The operation was canceled.\n")
TEST_FAILED = "test session::tests::rolls ... FAILED\n2026-11-30T19:41:00.1Z ##[error]Process completed with exit code 101.\n"
LAB_RUNNER, GENERAL_RUNNER = "lab-ci-docker-8qh92-runner-xrgc9", "lab-ci-general-vzdzm-runner-cxglb"


def stopped_run(jobs, attempt=1, pulls=(442,), run_id=46492017777):
    """brodec run 46492017777's shape (2026-11-30 19:32 UTC): the Desktop
    job's lab runner was stopped for ghost work; "CI ok" failed only because
    of it."""
    return {"repo": "app", "run_id": run_id, "attempt": attempt, "workflow": "CI", "event": "pull_request", "head_branch": "feature",
            "url": f"https://github.com/acme/app/actions/runs/{run_id}", "superseded": False, "same_repo": True, "pulls": list(pulls),
            "jobs": [{"job_id": i + 1, "name": name, "failed_step": "Run", "log_tail": log, "runner_name": runner, "attempt": job_attempt,
                      "annotations": list(notes), "url": f"https://github.com/acme/app/actions/runs/{run_id}/job/{i + 1}"}
                     for i, (name, log, runner, job_attempt, notes) in enumerate(jobs)]}


CI_OK = ("CI ok", "##[error]Process completed with exit code 1.\n", GENERAL_RUNNER, 1, ["not green: desktop"])


class PreemptedRunners(unittest.TestCase):
    """A job whose lab runner was stopped for ghost work (DOCTOR-NOTE §6):
    re-run exactly that job, once, with a note on the pull request."""

    def setUp(self):
        self.lanes = fixture("lane-github.json")["lanes"]

    def check(self, *runs, lab=None, **extra):
        return doctor.check_flakes(base(lanes=self.lanes, failed_runs=list(runs), **extra), lab)

    def test_a_shutdown_signal_reruns_that_job_and_notes_the_pull_request(self):
        (finding,) = self.check(stopped_run([("Desktop", SHUTDOWN, LAB_RUNNER, 1, ["The operation was canceled."]), CI_OK]))
        self.assertEqual((finding.key, finding.check, finding.action), ("preempted:app:46492017777", "preempted", "rerun"))
        self.assertEqual((finding.rerun["job_id"], finding.rerun["run_id"], finding.rerun["preempted"]), (1, 46492017777, True))
        self.assertEqual(finding.rerun["comment"]["pull"], 442)
        self.assertIn("Re-ran `Desktop`: a lab runner was taken for ghost work", finding.rerun["comment"]["body"])
        self.assertNotIn(LAB_RUNNER, finding.rerun["comment"]["body"], "the note names no lab runner")
        self.assertIn("The runner has received a shutdown signal", "\n".join(finding.evidence))

    def test_lost_communication_as_an_annotation_counts_too(self):
        (finding,) = self.check(stopped_run([("Watch", "", LAB_RUNNER, 1, ["The self-hosted runner: x lost communication with the server."])], pulls=()))
        self.assertEqual((finding.action, finding.rerun["job_id"], "comment" in finding.rerun), ("rerun", 1, False))

    def test_a_real_test_failure_is_never_rerun(self):
        self.assertEqual(self.check(stopped_run([("Engine", TEST_FAILED, LAB_RUNNER, 1, ["Process completed with exit code 101."]), CI_OK])), [])
        # the words in a test's own output are not the runner's error line
        self.assertEqual(self.check(stopped_run([("Engine", "assert 'The runner has received a shutdown signal'\n" + TEST_FAILED, LAB_RUNNER, 1, [])])), [])

    def test_beside_a_real_failure_only_the_stopped_job_and_one_at_a_time(self):
        (finding,) = self.check(stopped_run([("Engine", TEST_FAILED, LAB_RUNNER, 1, []), ("Flutter", SHUTDOWN, LAB_RUNNER, 1, []),
                                             ("HQ site", SHUTDOWN, GENERAL_RUNNER, 1, []), CI_OK]))
        self.assertEqual(finding.rerun["job_id"], 2, "Flutter first; HQ site when the run ends again; never Engine")
        self.assertIn("the others when the run ends again", "\n".join(finding.evidence))

    def test_once_only(self):
        lab = {"results": {}}
        set_lab(lab, "ci_runners_preempted_24h", [{"labels": {}, "value": 4}])
        found = self.check(stopped_run([("Desktop", SHUTDOWN, LAB_RUNNER, 2, [])], attempt=2), lab=lab)
        stopped = next(f for f in found if f.key.startswith("preempted:app"))
        self.assertEqual((stopped.action, stopped.severity), ("none", "info"))
        self.assertIn("re-run once already", "\n".join(stopped.evidence))
        summary = next(f for f in found if f.key == "preempted:lab")
        self.assertEqual(summary.severity, "slow")
        self.assertIn("1 run(s) still red from a stopped runner that nothing will re-run", "\n".join(summary.evidence))

    def test_another_runner_is_the_flake_path_as_before(self):
        run = stopped_run([("Desktop", SHUTDOWN, "GitHub Actions 12", 1, [])])
        (finding,) = self.check(run)
        self.assertEqual((finding.check, finding.facts["signatures"]), ("flakes", ["runner-lost"]))

    def test_the_count_against_the_labs_preemptions(self):
        lab = {"results": {}}
        self.assertEqual([f.key for f in self.check(lab=lab)], [], "an older lab: no count")
        set_lab(lab, "ci_runners_preempted_24h", [{"labels": {}, "value": 7}])
        found = self.check(stopped_run([("Desktop", SHUTDOWN, LAB_RUNNER, 1, [])]), lab=lab, preempted_reruns_24h=2)
        summary = next(f for f in found if f.key == "preempted:lab")
        self.assertEqual(summary.severity, "info")
        self.assertIn("preempted 7 CI runner pod(s) in 24 h for ghost work; the shift doctor re-ran 3 job(s)", summary.evidence[0])
        set_lab(lab, "ci_runners_preempted_24h", [{"labels": {}, "value": 0}])
        self.assertEqual([f.key for f in self.check(lab=lab)], [], "nothing preempted, nothing re-run: no line")

    def test_the_record_of_reruns_keeps_24_hours(self):
        state = {"preempted_reruns": [{"at": iso(TAKEN - timedelta(hours=25)), "repo": "app", "job": "1"},
                                      {"at": iso(TAKEN - timedelta(hours=2)), "repo": "app", "job": "2"}, "junk"]}
        self.assertEqual([e["job"] for e in doctor.recent_preempted(state, TAKEN)], ["2"])
        new, _ = doctor.update_state(state, [], TAKEN)
        self.assertEqual([e["job"] for e in new["preempted_reruns"]], ["2"])


class Unpublished(unittest.TestCase):
    """A merge whose package did not go out (brodec, 2026-11-30: desktop-package
    run 46508890921 on e9a4bcfd, cut off with its lab runner; the published
    desktop package stayed the build before #444)."""

    def item(self, **changes):
        base = {"repo": "app", "workflow": "Desktop package", "path": ".github/workflows/desktop-package.yml", "branch": "main", "run_id": 9,
                "url": "https://github.com/acme/app/actions/runs/9", "head_sha": "e9a4bcfd" + "0" * 32, "conclusion": "failure", "attempt": 1,
                "updated_at": iso(TAKEN - timedelta(minutes=45)), "published_sha": "c1d2e3f4" + "0" * 32}
        base.update(changes)
        return base

    def test_a_publish_that_did_not_go_out_is_a_ticket(self):
        (finding,) = doctor.check_unpublished(base(unpublished=[self.item()]))
        self.assertEqual((finding.key, finding.severity, finding.action, finding.repo),
                         ("unpublished:app:.github/workflows/desktop-package.yml", "block", "ticket", "app"))
        self.assertEqual(finding.title, "app: `Desktop package` did not publish `e9a4bcf`")
        self.assertIn("The last one that went out was `c1d2e3f`", finding.evidence[0])
        self.assertIn("re-run", finding.ticket_body)
        self.assertIn("unpublished", doctor.PUBLIC_SAFE, "repository facts only")

    def test_a_fresh_failure_gets_its_minutes_first(self):
        self.assertEqual(doctor.check_unpublished(base(unpublished=[self.item(updated_at=iso(TAKEN - timedelta(minutes=5)))])), [])

    def test_the_time_from_merge_to_published_is_a_number_people_see(self):
        item = {"repo": "app", "workflow": "Desktop package", "path": ".github/workflows/desktop-package.yml", "run_id": 8,
                "url": "https://github.com/acme/app/actions/runs/8", "head_sha": "17da3797" + "0" * 32,
                "merged_at": "2026-11-30T19:57:00Z", "done_at": "2026-11-30T20:44:03Z"}
        (finding,) = doctor.check_unpublished(base(published=[item]))
        self.assertEqual((finding.key, finding.severity, finding.action), ("publish-time:app:.github/workflows/desktop-package.yml", "slow", "none"))
        self.assertEqual(finding.title, "app: `Desktop package` takes 40+ minutes from merge to published")
        self.assertIn("47 minutes after it merged", finding.evidence[0])
        self.assertEqual(doctor.check_unpublished(base(published=[dict(item, done_at="2026-11-30T20:05:00Z")])), [], "8 minutes: no finding")

    def test_which_workflows_publish(self):
        for name, path in (("Desktop package", ".github/workflows/desktop-package.yml"), ("Deploy brodec.ai", ".github/workflows/deploy-web.yml"),
                           ("VECTOR bridge image", ".github/workflows/vector-bridge-image.yml"), ("Release AAB", ".github/workflows/release.yml"),
                           ("packages", ".github/workflows/packages.yml"), ("x", ".github/workflows/wake-relay-image.yml")):
            self.assertTrue(doctor.publishing(name, path), name)
        for name, path in (("CI", ".github/workflows/ci.yml"), ("media", ".github/workflows/media.yml"), ("main watch", ".github/workflows/main-watch.yml"),
                           ("Push gateway", ".github/workflows/push-gateway.yml"), ("diagrams", ".github/workflows/diagrams.yml")):
            self.assertFalse(doctor.publishing(name, path), name)


class PaidRunners(unittest.TestCase):
    """brodec, 2026-11-30 22:02 UTC: CI_RUNNER and five more on Blacksmith "for now"."""

    def job(self, label, minutes, repo="app", start="2026-11-29T11:00:00Z"):
        begin = doctor.parse_time(start)
        return {"repo": repo, "labels": [label], "started_at": start, "completed_at": iso(begin + timedelta(seconds=minutes * 60 - 30))}

    def test_paid_minutes_are_said_every_day(self):
        jobs = [self.job("blacksmith-4vcpu-ubuntu-2404", 10), self.job("blacksmith-4vcpu-ubuntu-2404", 3),
                self.job("blacksmith-8vcpu-ubuntu-2404", 40, start="2026-11-29T10:00:00Z"), self.job("infrastructure-amd64-ci-general", 30),
                self.job("blacksmith-4vcpu-ubuntu-2404", 5, repo="site")]
        (finding,) = doctor.check_paid_runners(base(jobs=jobs, control_repo="control", job_runs={"runs": 90, "read": 60}))
        self.assertEqual((finding.key, finding.severity, finding.repo), ("paid-runners", "info", "control"))
        self.assertEqual(finding.title, "paid runners on: about 58 minutes a day")
        self.assertIn("Paid runners on for: app (blacksmith-4vcpu-ubuntu-2404), app (blacksmith-8vcpu-ubuntu-2404), site (blacksmith-4vcpu-ubuntu-2404), "
                      "since at least 2026-11-29T10:00:00Z", finding.evidence[0])
        self.assertIn("`app` on `blacksmith-8vcpu-ubuntu-2404`: 1 job(s), 40 minutes", finding.evidence)
        self.assertTrue(any("a floor" in line for line in finding.evidence))
        self.assertEqual(finding.facts["day"], "2026-11-29", "a new day is a new line in the digest")
        self.assertIn("paid_runners", doctor.CONTROL_REPO_CHECKS)

    def test_no_paid_jobs_no_line(self):
        self.assertEqual(doctor.check_paid_runners(base(jobs=[self.job("infrastructure-amd64-ci-general", 30)])), [])


class Flakes(unittest.TestCase):
    def test_signatures(self):
        self.assertEqual(doctor.flake_signature(GRADLE)[0], "gradle-transform")
        self.assertIn("nativeruntime-dist-compat", doctor.flake_signature(GRADLE)[2])
        self.assertFalse(doctor.flake_signature(GRADLE)[2].startswith("2026-"), "the timestamp is dropped")
        self.assertEqual(doctor.flake_signature(SUPPRESS)[0], "self-suppression")
        self.assertEqual(doctor.flake_signature(APT)[0], "apt-mirror")
        self.assertEqual(doctor.flake_signature("##[error]The self-hosted runner lost communication with the server.")[0], "runner-lost")
        self.assertEqual(doctor.flake_signature("fatal: unable to access 'https://github.com/acme/app/': Could not resolve host: github.com")[0], "git-fetch")
        self.assertIsNone(doctor.flake_signature(REAL))
        self.assertIsNone(doctor.flake_signature(""))

    def test_a_first_attempt_on_a_known_flake_is_rerun_once(self):
        finding = doctor.check_flakes(base(failed_runs=[failed_run(logs=(GRADLE, SUPPRESS))]))[0]
        self.assertEqual((finding.action, finding.rerun), ("rerun", {"repo": "app", "run_id": 77}))
        self.assertEqual(finding.facts["signatures"], ["gradle-transform", "self-suppression"])

    def test_a_repeat_after_the_rerun_is_a_ticket(self):
        finding = doctor.check_flakes(base(failed_runs=[failed_run(attempt=2)]))[0]
        self.assertEqual(finding.action, "ticket")
        self.assertIn("Do not turn the job or the check off", finding.ticket_body)

    def test_a_real_failure_beside_a_flake_is_not_rerun(self):
        finding = doctor.check_flakes(base(failed_runs=[failed_run(logs=(GRADLE, REAL))]))[0]
        self.assertEqual(finding.action, "none")

    def test_no_signature_no_finding(self):
        self.assertEqual(doctor.check_flakes(base(failed_runs=[failed_run(logs=(REAL,))])), [])

    def test_superseded_or_outside_runs_are_left_alone(self):
        for run in (failed_run(superseded=True), failed_run(same_repo=False)):
            self.assertEqual(doctor.check_flakes(base(failed_runs=[run]))[0].action, "none")

    def test_at_most_five_reruns(self):
        runs = [failed_run(run_id=100 + i) for i in range(7)]
        actions = [f.action for f in doctor.check_flakes(base(failed_runs=runs))]
        self.assertEqual(actions.count("rerun"), doctor.MAX_RERUNS)


def stacked(merged_at="2026-11-29T12:52:23Z", base_merged="2026-11-29T12:52:11Z", checked=40, found=0, base_pull=True):
    return {"repo": "app", "number": 190, "title": "board: open requests", "base": "s2a-clients", "head": "s2a-board", "merged_at": merged_at,
            "merge_commit_sha": "b2b8b8587c25223ca7cc4c1bfadf2e1ce55c8f2e", "url": "https://github.com/acme/app/pull/190", "default_branch": "main",
            "base_pull": {"number": 189, "merged_at": base_merged, "url": "https://github.com/acme/app/pull/189"} if base_pull else None,
            "base_open_pull": False, "content": {"checked": checked, "found": found, "files": 3, "missing_files": ["board/requests.py"]}}


class Stranded(unittest.TestCase):
    def test_merged_after_its_base_landed_and_missing(self):
        finding = doctor.check_stranded(base(stacked_pulls=[stacked()]))[0]
        self.assertEqual((finding.key, finding.action), ("stranded:app#190", "pr"))
        text = "\n".join(finding.evidence)
        self.assertIn("had already landed on `main` through [#189]", text)
        self.assertIn("0 min earlier", text)
        self.assertIn("`main` has 0 of the 40 lines", text)
        self.assertIn("Re-land #190 on `main`", finding.ticket_body)

    def test_a_change_that_reached_main_anyway_is_fine(self):
        self.assertEqual(doctor.check_stranded(base(stacked_pulls=[stacked(found=39)])), [])

    def test_a_base_that_never_landed_is_a_ticket(self):
        finding = doctor.check_stranded(base(stacked_pulls=[stacked(base_pull=False)]))[0]
        self.assertEqual(finding.action, "ticket")
        self.assertIn("has no pull request into `main`", "\n".join(finding.evidence))


VALUES = """image:
  repository: ghcr.io/acme/agent-broker
  # Set 2026-11-29 from the Broker run
  tag: "sha-795c4e42df917d6e6cc8d45f0ecdc082c91fcb98"
  digest: "sha256:ee9c9c77333c69bbda89496711841e5d9dbb526747a8e4feb7ecd9aead3d67c7"
  pullPolicy: IfNotPresent
other:
  repository: ghcr.io/acme/board
  tag: latest
described:
  repository: ghcr.io/acme/site
  tag: "0.1.6.r27.g0d5555b-web.r26"
  digest: "sha256:27a9ff809715736ea70df028317e4f9a42faa410c6a92291ecc4728fe01c1079"
warden:
  image: ghcr.io/acme/warden:sha-faf32ca674c1c54926ae5a7b17dbc2bb1c172637
upstream:
  repository: ghcr.io/someone-else/tool
  tag: "sha-1111111111111111111111111111111111111111"
"""


def pin(latest_sha="9" * 40, completed=TAKEN - timedelta(hours=5), digest="sha256:" + "d" * 64, behind=4, platforms=("linux/amd64", "linux/arm64"),
        scheduling=None):
    return {"file": "helm/agent-broker/values.yaml", "line": 4, "image": "agent-broker", "sha": "795c4e42df917d6e6cc8d45f0ecdc082c91fcb98",
            "digest": "sha256:" + "e" * 64, "source_repo": "control", "commits_behind": behind, "platforms": list(platforms) if platforms else None,
            "scheduling": scheduling or {"archs": [], "hosts": []},
            "latest": {"sha": latest_sha, "run_id": 5, "url": "https://github.com/acme/control/actions/runs/5", "completed_at": iso(completed),
                       "workflow": "Broker", "digest": digest}}


class Pins(unittest.TestCase):
    def test_parse_pins(self):
        pins = doctor.parse_pins(VALUES, "helm/x/values.yaml", "acme")
        self.assertEqual([(p["image"], p["sha"][:7], p["line"], bool(p["digest"])) for p in pins],
                         [("agent-broker", "795c4e4", 4, True), ("site", "0d5555b", 12, True), ("warden", "faf32ca", 15, False)])

    def test_a_chart_that_is_switched_off_has_no_pins(self):
        self.assertEqual(doctor.parse_pins("# off until the owner says\nenabled: false\n" + VALUES, "helm/x/values.yaml", "acme"), [])
        self.assertEqual(len(doctor.parse_pins("enabled: true\n" + VALUES, "helm/x/values.yaml", "acme")), 3)
        # A nested `enabled: false` (a part of the chart) does not switch the chart off.
        self.assertEqual(len(doctor.parse_pins("media:\n  enabled: false\n" + VALUES, "helm/x/values.yaml", "acme")), 3)

    def test_a_newer_green_build_with_its_digest_is_a_pin_pull_request(self):
        finding = doctor.check_pins(base(pins=[pin()]))[0]
        self.assertEqual((finding.key, finding.action, finding.repo), ("pins:agent-broker", "pr", "lab"))
        self.assertIn("sha256:" + "d" * 64, finding.ticket_body)
        self.assertIn("4 commit(s) after", "\n".join(finding.evidence))

    def test_without_a_digest_it_is_a_ticket(self):
        self.assertEqual(doctor.check_pins(base(pins=[pin(digest="")]))[0].action, "ticket")

    def test_the_age_counts_from_the_first_newer_build(self):
        item = pin(completed=TAKEN - timedelta(minutes=30))
        item["newer_since"] = iso(TAKEN - timedelta(hours=26))
        finding = doctor.check_pins(base(pins=[item]))[0]
        self.assertIn("have existed for 26.0 h", "\n".join(finding.evidence))

    def test_extract_digest_takes_only_the_image_pushed(self):
        base_image = "#2 [internal] load metadata for gcr.io/distroless/python3:nonroot@sha256:" + "1" * 64 + "\n"
        buildx = base_image + "#14 pushing manifest for ghcr.io/acme/warden:sha-abc@sha256:" + "2" * 64 + " 1.3s done\n"
        self.assertEqual(doctor.extract_digest(buildx, "acme", "warden"), "sha256:" + "2" * 64)
        self.assertEqual(doctor.extract_digest(buildx, "acme", "other"), "")
        push = (base_image + "The push refers to repository [ghcr.io/acme/agent-broker]\nabc: Pushed\n"
                + "sha-" + "f" * 40 + ": digest: sha256:" + "3" * 64 + " size: 856\n")
        self.assertEqual(doctor.extract_digest(push, "acme", "agent-broker", "f" * 40), "sha256:" + "3" * 64)
        self.assertEqual(doctor.extract_digest(push, "acme", "agent-lead", "f" * 40), "")
        self.assertEqual(doctor.extract_digest(base_image, "acme", "agent-broker"), "")

    def test_pinned_young_or_same_is_fine(self):
        for item in (pin(latest_sha="795c4e42df917d6e6cc8d45f0ecdc082c91fcb98"), pin(completed=TAKEN - timedelta(minutes=30)), pin(behind=0)):
            self.assertEqual(doctor.check_pins(base(pins=[item])), [])


def argo_lab(name="board", health="Degraded", sync="Synced", bad=90, total=90):
    series = [{"labels": {"name": name, "sync_status": sync, "health_status": health}, "value": bad}]
    if total > bad:
        series.append({"labels": {"name": name, "sync_status": "Synced", "health_status": "Healthy"}, "value": total - bad})
    return {"schema": 1, "results": {"argocd_apps": {"status": "ok", "series": [{"labels": {"name": name, "sync_status": sync, "health_status": health}, "value": 1}]},
                                     "argocd_app_status_samples_45m": {"status": "ok", "series": series}}}


def nodes_lab(**extra):
    series = [{"labels": {"nodename": n, "machine": m}, "value": 1} for n, m in (("ci-node", "x86_64"), ("worker", "x86_64"), ("spark", "aarch64"))]
    lab = {"schema": 1, "results": {"node_arch": {"status": "ok", "series": series}}}
    for name, rows in extra.items():
        lab["results"][name] = {"status": "ok", "series": rows}
    return lab


WARDEN_VALUES = """# WARDEN
warden:
  enabled: true
  image: ghcr.io/acme/warden:sha-faf32ca674c1c54926ae5a7b17dbc2bb1c172637
  port: 29400
x-shared:
  ciNode: &ciNode
    kubernetes.io/hostname: ci-node
relay:
  image:
    repository: ghcr.io/acme/relay
    tag: "sha-e55b3ae11687b80e83889f9b38473f26433b1e51"
  nodeSelector: *ciNode
image:
  repository: ghcr.io/acme/broker
  tag: "sha-795c4e42df917d6e6cc8d45f0ecdc082c91fcb98"
nodeSelector:
  kubernetes.io/arch: amd64
"""


class PinSafety(unittest.TestCase):
    """2026-11-29: WARDEN's image is amd64 only; the new pod landed on an
    arm64 node, the pull failed, and Recreate had already removed the old
    pod. A pin is checked against where the chart may schedule it."""

    def test_platforms_from_the_publishing_workflow(self):
        workflow = "jobs:\n  a:\n    steps:\n      - with:\n          platforms: linux/arm64\n  b:\n    env:\n      IMAGE: ghcr.io/acme/warden\n    steps:\n      - with:\n          platforms: linux/amd64\n"
        self.assertEqual(doctor.parse_platforms(workflow, "warden"), ["linux/amd64"])
        self.assertEqual(doctor.parse_platforms("platforms: linux/amd64,linux/arm64\n", "x"), ["linux/amd64", "linux/arm64"])
        self.assertIsNone(doctor.parse_platforms("run: docker build .\n", "x"))

    def test_scheduling_hints_come_from_the_documents_that_run_the_image(self):
        warden = "{{- $w := .Values.warden }}\nkind: Deployment\nspec:\n  template:\n    spec:\n      containers:\n        - image: {{ $w.image | quote }}\n"
        fixed = warden + "      nodeSelector:\n        kubernetes.io/arch: amd64\n"
        # Another workload of the chart (the homeserver) reads warden's
        # values and pins its own node: that is not WARDEN's.
        homeserver = ("---\nkind: Deployment\nspec:\n  template:\n    spec:\n      nodeSelector: {{- toYaml .Values.nodeSelector | nindent 8 }}\n"
                      "      {{- if .Values.warden.enabled }}\n      volumes: []\n      {{- end }}\n")
        before = {"t/warden.yaml": warden, "t/deployment.yaml": homeserver}
        self.assertEqual(doctor.scheduling_hints(WARDEN_VALUES + "nodeSelector2: x\n", before, 4), {"archs": [], "hosts": []},
                         "2026-11-29: nothing kept WARDEN off the arm64 nodes")
        self.assertEqual(doctor.scheduling_hints(WARDEN_VALUES, {"t/warden.yaml": fixed, "t/deployment.yaml": homeserver}, 4), {"archs": ["amd64"], "hosts": []})
        relay = {"t/relay.yaml": "image: {{ .Values.relay.image.repository }}:{{ .Values.relay.image.tag }}\nnodeSelector: {{ toYaml .Values.relay.nodeSelector }}\n"}
        self.assertEqual(doctor.scheduling_hints(WARDEN_VALUES, relay, 12), {"archs": [], "hosts": ["ci-node"]}, "an alias to an anchor")
        helpers = {"t/_helpers.tpl": '{{- define "c.labels" -}}\napp: x\n{{- end }}\n{{- define "c.image" -}}\n{{- with .Values.image.digest -}}@{{ . }}{{- end -}}\n'
                                     '{{ .Values.image.repository }}\n{{- end }}\n',
                   "t/deployment.yaml": 'labels: {{ include "c.labels" . }}\nimage: {{ include "c.image" . }}\nnodeSelector: {{ toYaml .Values.nodeSelector }}\n',
                   "t/other.yaml": 'labels: {{ include "c.labels" . }}\nnodeSelector:\n  kubernetes.io/hostname: spark\n'}
        self.assertEqual(doctor.scheduling_hints(WARDEN_VALUES, helpers, 16), {"archs": ["amd64"], "hosts": []},
                         "through a named template; a document that only shares the labels helper does not count")
        affinity = {"t/d.yaml": "image: {{ .Values.warden.image }}\naffinity:\n  nodeAffinity:\n    requiredDuringSchedulingIgnoredDuringExecution:\n"
                                "      nodeSelectorTerms:\n        - matchExpressions:\n            - key: kubernetes.io/arch\n              operator: In\n"
                                "              values: [arm64]\n"}
        self.assertEqual(doctor.scheduling_hints(WARDEN_VALUES, affinity, 4)["archs"], ["arm64"])

    def test_a_single_arch_image_on_a_mixed_cluster_must_pin_its_arch(self):
        finding = doctor.check_pins(base(pins=[pin(platforms=("linux/amd64",))]), nodes_lab())[0]
        self.assertEqual((finding.action, finding.facts["needs_arch"]), ("pr", "amd64"))
        self.assertIn("nodeSelector: kubernetes.io/arch: amd64", finding.ticket_body)
        self.assertIn("nothing in the chart pins it, so any node: amd64, arm64", "\n".join(finding.evidence))

    def test_a_chart_that_pins_the_arch_or_its_nodes_is_safe(self):
        for scheduling in ({"archs": ["amd64"], "hosts": []}, {"archs": [], "hosts": ["ci-node", "worker"]}):
            finding = doctor.check_pins(base(pins=[pin(platforms=("linux/amd64",), scheduling=scheduling)]), nodes_lab())[0]
            self.assertEqual((finding.action, finding.facts["needs_arch"]), ("pr", ""))
            self.assertNotIn("nodeSelector", finding.ticket_body)
        finding = doctor.check_pins(base(pins=[pin(platforms=("linux/amd64",), scheduling={"archs": [], "hosts": ["spark"]})]), nodes_lab())[0]
        self.assertEqual(finding.facts["needs_arch"], "amd64", "pinned to an arm64 node")

    def test_what_cannot_be_checked_is_a_ticket(self):
        self.assertEqual(doctor.check_pins(base(pins=[pin(platforms=None)]), nodes_lab())[0].action, "ticket")
        self.assertEqual(doctor.check_pins(base(pins=[pin(platforms=("linux/amd64",))]), None)[0].action, "ticket", "no node architectures")
        self.assertEqual(doctor.check_pins(base(pins=[pin()]), None)[0].action, "pr", "an image for every architecture runs anywhere")


class Outages(unittest.TestCase):
    def lab(self, deploys=(), pods=()):
        return nodes_lab(deploy_unavailable_minutes_15m=[{"labels": {"namespace": n, "deployment": d}, "value": v} for n, d, v in deploys],
                         pods_waiting_bad_minutes_15m=[{"labels": {"namespace": n, "pod": p, "reason": r}, "value": v} for n, p, r, v in pods])

    def test_the_warden_outage(self):
        lab = self.lab([("brodec-matrix", "brodec-warden", 14)], [("brodec-matrix", "brodec-warden-548d858ff-wfz67", "ImagePullBackOff", 14)])
        (finding,) = doctor.check_outages(base(), lab)
        self.assertEqual((finding.key, finding.severity, finding.action, finding.repo), ("outage:brodec-matrix/brodec-warden", "block", "ticket", "lab"))
        text = "\n".join(finding.evidence)
        self.assertIn("no replica available for 14 of the last 15 minutes", text)
        self.assertIn("ImagePullBackOff for 14", text)
        self.assertIn("no match for platform in manifest", finding.ticket_body)

    def test_a_crash_loop_alone_is_an_outage_and_names_its_workload(self):
        (finding,) = doctor.check_outages(base(), self.lab(pods=[("egress", "proxy-584d7cf499-rrpm6", "CrashLoopBackOff", 15),
                                                                  ("egress", "proxy-584d7cf499-m62dt", "CrashLoopBackOff", 15)]))
        self.assertEqual(finding.key, "outage:egress/proxy")
        self.assertEqual(len(finding.evidence), 2)

    def test_a_short_rollout_excluded_products_and_ignored_workloads_are_not(self):
        lab = self.lab([("web", "site", 2), ("paused-project", "paused-project-paper", 14), ("lead-other-co", "lead", 15)],
                       [("paused-project", "paused-project-novig-c9884bbf5-79zd2", "CrashLoopBackOff", 14)])
        self.assertEqual(doctor.check_outages(base(exclude_patterns=["paused-project"], lab_ignore=["*other-co*"]), lab), [])
        self.assertEqual(doctor.check_outages(base(), None), [])

    def test_only_the_schedules_lab_ignore_leaves_a_workload_out(self):
        """No company's name is in the checks: what the lab runs for someone
        else is left out by the doctor schedule's `lab_ignore`, or not at all."""
        lab = self.lab([("lead-other-co", "lead", 15)])
        (finding,) = doctor.check_outages(base(), lab)
        self.assertEqual(finding.key, "outage:lead-other-co/lead")
        self.assertEqual(doctor.check_outages(base(lab_ignore=["LEAD-OTHER-CO"]), lab), [], "matching ignores case")
        self.assertEqual(len(doctor.check_outages(base(lab_ignore=["other-co"]), lab)), 1, "a name without a glob is the whole name")


class Egress(unittest.TestCase):
    """The lanes' egress proxies: a real run's refusal that is not by design
    is a ticket for a person, never a pull request (the lab's
    docs/egress-proxy.md); the broker's query already leaves out self-checks,
    the preview and the policy's expected refusals."""

    def lab(self, *rows):
        return nodes_lab(egress_refusals_1h=[{"labels": {"lane": lane, "decision": d, "reason": r, "host": h, "who": w}, "value": v}
                                             for lane, d, r, h, w, v in rows])

    def test_the_google_fonts_refusal_is_a_ticket(self):
        lab = self.lab(("bromigos", "would_deny", "host", "fonts.gstatic.com", "run", 77), ("bromigos", "would_deny", "host", "fonts.gstatic.com", "anonymous", 3))
        (finding,) = doctor.check_egress(base(), lab)
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.severity),
                         ("egress:bromigos:fonts.gstatic.com:host", "egress", "ticket", "lab", "slow"))
        self.assertIn("would have refused (observe mode) `fonts.gstatic.com` 80 time(s)", finding.evidence[0])
        self.assertIn("anonymous, run", finding.evidence[0])
        self.assertIn("a ghost never allows a host for itself", finding.ticket_body)

    def test_enforced_refusals_block_and_each_host_and_reason_is_its_own_finding(self):
        lab = self.lab(("bromigos", "deny", "host", "files.example", "run", 4), ("bromigos", "deny", "method", "registry.npmjs.org", "run", 2))
        findings = doctor.check_egress(base(), lab)
        self.assertEqual(sorted(f.key for f in findings), ["egress:bromigos:files.example:host", "egress:bromigos:registry.npmjs.org:method"])
        self.assertTrue(all(f.severity == "block" and f.action == "ticket" for f in findings))

    def test_never_a_pull_request_and_never_an_ignored_lane_or_a_self_check(self):
        lab = self.lab(("other-co", "deny", "host", "x.example", "run", 5), ("bromigos", "deny", "host", "example.com", "check", 9))
        self.assertEqual(doctor.check_egress(base(lab_ignore=["*other-co*"]), lab), [])
        self.assertEqual([f.key for f in doctor.check_egress(base(), lab)], ["egress:other-co:x.example:host"], "only when the schedule says so")
        self.assertEqual(doctor.check_egress(base(), None), [])
        self.assertNotIn("pr", {f.action for f in doctor.check_egress(base(), self.lab(("bromigos", "deny", "host", "a.example", "run", 1)))})


class FailedWorkloads(unittest.TestCase):
    """Failed pods older than an hour and CronJobs whose latest run failed,
    one finding per namespace; a paused product is reported, never acted on."""

    def lab(self, pods=(), reasons=(), jobs=(), failed=(), success=()):
        return nodes_lab(
            failed_pods_1h=[{"labels": {"namespace": n, "pod": p, "owner_kind": k, "owner_name": o}, "value": age} for n, p, k, o, age in pods],
            failed_pod_reasons=[{"labels": {"namespace": n, "pod": p, "reason": r}, "value": 1} for n, p, r in reasons],
            cronjob_jobs_created=[{"labels": {"namespace": n, "owner_name": c, "job_name": j}, "value": t} for n, c, j, t in jobs],
            jobs_failed=[{"labels": {"namespace": n, "job_name": j}, "value": 1} for n, j in failed],
            cronjob_last_success=[{"labels": {"namespace": n, "cronjob": c}, "value": t} for n, c, t in success])

    def test_the_comfyui_pod_nobody_saw(self):
        lab = self.lab(pods=[("comfyui", "comfyui-6fccfc747d-w9dhf", "ReplicaSet", "comfyui-6fccfc747d", 17 * 86400)],
                       reasons=[("comfyui", "comfyui-6fccfc747d-w9dhf", "UnexpectedAdmissionError")])
        (finding,) = doctor.check_failed_workloads(base(), lab)
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo), ("failed:comfyui", "failed_workloads", "ticket", "lab"))
        self.assertIn("Failed for 17 days: UnexpectedAdmissionError", finding.evidence[0])
        self.assertIn("no healthy devices", finding.ticket_body)

    def test_a_cronjob_counts_by_its_latest_run(self):
        t = TAKEN.timestamp()
        lab = self.lab(jobs=[("vault", "vault-snapshot", "vault-snapshot-1", t - 5 * 86400), ("vault", "vault-snapshot", "vault-snapshot-2", t - 3600),
                             ("litellm", "litellm-postgres-backup", "backup-1", t - 7200), ("litellm", "litellm-postgres-backup", "backup-2", t - 4 * 86400)],
                       failed=[("vault", "vault-snapshot-1"), ("litellm", "backup-1")],
                       success=[("vault", "vault-snapshot", t - 3000), ("litellm", "litellm-postgres-backup", t - 4 * 86400)],
                       pods=[("vault", "vault-snapshot-1-abc", "Job", "vault-snapshot-1", 5 * 86400), ("litellm", "backup-1-xyz", "Job", "backup-1", 7000)])
        (finding,) = doctor.check_failed_workloads(base(), lab)
        self.assertEqual(finding.key, "failed:litellm", "vault-snapshot's latest run succeeded: its old failure is history")
        self.assertIn("CronJob `litellm/litellm-postgres-backup`: its latest run, job `backup-1` (started 2 hours ago), failed; its last success was 4 days ago.",
                      finding.evidence)
        self.assertEqual(len(finding.evidence), 1, "the CronJob's own failed pod is not counted twice")

    def test_paused_project_is_reported_and_never_acted_on(self):
        t = TAKEN.timestamp()
        lab = self.lab(jobs=[("paused-project", "paused-project-db-backup", "paused-project-db-backup-29932095", t - 21 * 3600)], failed=[("paused-project", "paused-project-db-backup-29932095")],
                       pods=[("paused-project", "paused-project-x-1", "ReplicaSet", "paused-project-x", 7200)])
        (finding,) = doctor.check_failed_workloads(base(exclude_patterns=["paused-project", "*-archive"]), lab)
        self.assertEqual((finding.action, finding.repo, finding.ticket_body), ("none", "", ""))
        self.assertTrue(finding.facts["paused"])
        self.assertIn("reported only", finding.evidence[-1])
        self.assertIn("started 21 hours ago", finding.evidence[0])

    def test_an_ignored_namespace_and_nothing(self):
        lab = self.lab(pods=[("business-other-co", "x", "ReplicaSet", "y", 9000)])
        self.assertEqual(doctor.check_failed_workloads(base(lab_ignore=["*other-co*"]), lab), [])
        self.assertEqual([f.key for f in doctor.check_failed_workloads(base(), lab)], ["failed:business-other-co"], "only when the schedule says so")
        self.assertEqual(doctor.check_failed_workloads(base(), None), [])
        self.assertEqual(doctor.check_failed_workloads(base(), self.lab()), [])


class Workflows(unittest.TestCase):
    def test_a_refused_workflow_file_is_a_ticket_in_its_repository(self):
        item = {"repo": "infrastructure", "path": ".github/workflows/lane-check.yml", "branch": "master", "run_id": 46344358097, "url": "u",
                "head_sha": "2d3e1fe" + "0" * 33, "created_at": "2026-11-30T03:00:48Z", "first_at": "2026-11-30T02:07:01Z", "count": 4}
        (finding,) = doctor.check_workflows(base(refused_workflows=[item]))
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action, finding.repo),
                         ("workflows:infrastructure:.github/workflows/lane-check.yml", "workflows", "block", "ticket", "infrastructure"))
        self.assertIn("4 such run(s) since 2026-11-30T02:07:01Z", finding.evidence[0])
        self.assertIn("actionlint .github/workflows/lane-check.yml", finding.ticket_body)
        self.assertIn("workflows", doctor.PUBLIC_SAFE, "only the repository's own facts")
        self.assertEqual(doctor.check_workflows(base()), [])


class Argo(unittest.TestCase):
    def test_degraded_for_45_minutes(self):
        finding = doctor.check_argo(base(), argo_lab())[0]
        self.assertEqual((finding.key, finding.severity, finding.action), ("argo:board", "block", "ticket"))
        self.assertIn("Do not sync by hand", finding.ticket_body)

    def test_out_of_sync(self):
        self.assertEqual(doctor.check_argo(base(), argo_lab(health="Healthy", sync="OutOfSync"))[0].facts["sync"], "OutOfSync")

    def test_a_blip_is_not_a_finding(self):
        self.assertEqual(doctor.check_argo(base(), argo_lab(bad=20, total=90)), [])

    def test_ignored_and_excluded_products_are_never_reported(self):
        self.assertEqual(doctor.check_argo(base(lab_ignore=["*other-co*"]), argo_lab(name="lead-other-co")), [])
        self.assertEqual(doctor.check_argo(base(), argo_lab(name="lead-other-co"))[0].key, "argo:lead-other-co", "only when the schedule says so")
        self.assertEqual(doctor.check_argo(base(exclude_patterns=["paused-project", "*-archive"]), argo_lab(name="paused-project")), [])

    def test_no_lab_no_argo(self):
        self.assertEqual(doctor.check_argo(base(), None), [])


class Releases(unittest.TestCase):
    def test_a_failed_tag_run(self):
        run = {"repo": "app", "tag": "v1.0.63", "workflow": "Release AAB", "run_id": 8, "attempt": 1, "conclusion": "failure",
               "url": "https://github.com/acme/app/actions/runs/8", "later_success": False}
        self.assertEqual(doctor.check_tags(base(tag_runs=[run]))[0].action, "ticket")
        self.assertEqual(doctor.check_tags(base(tag_runs=[{**run, "later_success": True}])), [])

    def test_stable_behind_a_tested_rc(self):
        old = iso(TAKEN - timedelta(days=5))
        item = {"repo": "app", "list": [{"tag": "v0.1.5", "prerelease": False, "published_at": old, "green": True},
                                        {"tag": "v0.1.6-rc1", "prerelease": True, "published_at": old, "green": True}]}
        finding = doctor.check_channel(base(releases=[item]))[0]
        self.assertEqual(finding.key, "channel:app:v0.1.6-rc1")

    def test_promoted_young_or_red_rcs_are_fine(self):
        old = iso(TAKEN - timedelta(days=5))
        promoted = {"repo": "app", "list": [{"tag": "v0.1.6", "prerelease": False, "published_at": old, "green": True},
                                            {"tag": "v0.1.6-rc1", "prerelease": True, "published_at": old, "green": True}]}
        young = {"repo": "app", "list": [{"tag": "v0.1.6-rc1", "prerelease": True, "published_at": iso(TAKEN - timedelta(days=1)), "green": True}]}
        red = {"repo": "app", "list": [{"tag": "v0.1.6-rc1", "prerelease": True, "published_at": old, "green": False}]}
        for item in (promoted, young, red):
            self.assertEqual(doctor.check_channel(base(releases=[item])), [])


def credential(**changes):
    item = {"name": "claude_1", "service": "claude", "kind": "setup_token", "present": True, "last_ok": iso(TAKEN - timedelta(hours=1)),
            "last_refused": None, "refused_reason": None, "refusals_24h": 0, "issued_at": None, "expires_at": None, "expiry": "unknown",
            "renews": "no", "renews_at": None}
    item.update(changes)
    return item


def credentials_lab(*items, taken=TAKEN):
    return {"schema": 1, "taken_at": iso(taken), "results": {}, "credentials": {"schema": 1, "items": list(items)}}


class Credentials(unittest.TestCase):
    def check(self, *items, taken=TAKEN):
        return doctor.check_credentials(base(), credentials_lab(*items, taken=taken))

    def test_eight_days_is_nothing_and_seven_is_a_finding(self):
        self.assertEqual(self.check(credential(expires_at=iso(TAKEN + timedelta(days=8)), expiry="metadata")), [])
        [finding] = self.check(credential(expires_at=iso(TAKEN + timedelta(days=7)), expiry="metadata"))
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.severity),
                         ("credentials:claude_1:expiry", "credentials", "ticket", "lab", "slow"))
        self.assertIn("expires on 2026-12-06, in 7.0 days", finding.summary)
        self.assertIn("add_account.py", finding.ticket_body)
        self.assertIn("Never paste a token", finding.ticket_body)

    def test_expired_blocks(self):
        [finding] = self.check(credential(name="plane", service="plane", expires_at=iso(TAKEN - timedelta(hours=2)), expiry="metadata"))
        self.assertEqual((finding.severity, finding.title), ("block", "Credential `plane` expired on 2026-11-29"))

    def test_a_credential_that_renews_itself_never_warns_for_its_expiry(self):
        self.assertEqual(self.check(credential(name="linear", service="linear", kind="oauth_app", expires_at=iso(TAKEN + timedelta(days=2)),
                                               expiry="oauth", renews="auto")), [])

    def test_a_refusal_in_the_last_day_is_a_finding(self):
        refused = credential(name="linear", service="linear", last_ok=None, last_refused=iso(TAKEN - timedelta(hours=3)),
                             refused_reason="oauth_token_401", refusals_24h=4)
        [finding] = self.check(refused)
        self.assertEqual((finding.key, finding.severity, finding.action), ("credentials:linear:refused", "block", "ticket"))
        self.assertIn("refused (oauth_token_401) 4 time(s)", finding.summary)
        # It worked again since: still reported, as slow.
        [again] = self.check(dict(refused, last_ok=iso(TAKEN - timedelta(hours=1))))
        self.assertEqual(again.severity, "slow")
        # A day and more ago: nothing.
        self.assertEqual(self.check(dict(refused, last_refused=iso(TAKEN - timedelta(hours=25)), refusals_24h=0)), [])

    def test_reported_once_not_every_hour(self):
        refused = credential(last_refused=iso(TAKEN - timedelta(minutes=5)), refused_reason="no_such_account", refusals_24h=1, present=False)
        expiring = credential(name="claude_2", expires_at=iso(TAKEN + timedelta(days=5)), expiry="metadata")
        state, changes = doctor.update_state({}, self.check(refused, expiring), TAKEN)
        self.assertEqual(sorted(f.key for f in changes["new"]), ["credentials:claude_1:refused", "credentials:claude_2:expiry"])
        # An hour later: more refusals, a day closer. Nothing new, nothing changed.
        later = TAKEN + timedelta(hours=1)
        _state, changes = doctor.update_state(state, self.check(dict(refused, last_refused=iso(later - timedelta(minutes=1)), refusals_24h=3), expiring,
                                                                taken=later), later)
        self.assertEqual((changes["new"], changes["changed"], changes["cleared"]), ([], [], []))
        # Rotated: cleared.
        _state, changes = doctor.update_state(state, self.check(credential(), credential(name="claude_2"), taken=later), later)
        self.assertEqual(changes["cleared"], ["credentials:claude_1:refused", "credentials:claude_2:expiry"])

    def test_odd_blocks_are_nothing_and_names_are_shaped(self):
        for lab in (None, {"schema": 1, "results": {}}, {"schema": 1, "results": {}, "credentials": {"schema": 2, "items": []}},
                    {"schema": 1, "results": {}, "credentials": {"schema": 1, "items": "x"}}):
            self.assertEqual(doctor.check_credentials(base(), lab), [])
        bad = credential(name="Bearer abc", expires_at=iso(TAKEN), expiry="metadata")
        self.assertEqual(self.check(bad, "not an item"), [])
        [finding] = self.check(credential(last_refused=iso(TAKEN), refused_reason="sk-ant-oat01-" + "x" * 50))
        self.assertNotIn("sk-ant", json.dumps(finding.as_dict()))

    def test_a_broker_without_the_block_is_a_problem_line(self):
        import doctor as steps
        _findings, problems = steps.findings_from(base(), {"schema": 1, "results": {name: {"status": "ok", "series": []} for name in doctor.LAB_QUERIES}})
        self.assertEqual(len([p for p in problems if "credential state" in p]), 1)
        _findings, problems = steps.findings_from(base(), dict(credentials_lab(), results={n: {"status": "ok", "series": []} for n in doctor.LAB_QUERIES}))
        self.assertEqual([p for p in problems if "credential state" in p], [])

    def test_it_runs_with_the_other_checks(self):
        lab = credentials_lab(credential(expires_at=iso(TAKEN + timedelta(days=1)), expiry="metadata"))
        findings, problems = doctor.run_checks(base(), lab)
        self.assertEqual([f.key for f in findings], ["credentials:claude_1:expiry"])
        self.assertEqual(problems, [])


class StateAndWriting(unittest.TestCase):
    def test_new_changed_and_cleared(self):
        github, lab = fixture("lane-github.json"), fixture("lane-lab.json")
        first, _ = doctor.run_checks(github, lab)
        state, changes = doctor.update_state({}, first, TAKEN)
        self.assertEqual(([f.key for f in changes["new"]], changes["changed"], changes["cleared"]), (["lanes:lab-ci-docker"], [], []))
        # The same an hour later: nothing new, the first sighting is kept.
        again, _ = doctor.run_checks(github, lab)
        state2, changes2 = doctor.update_state(state, again, TAKEN + timedelta(hours=1))
        self.assertEqual((changes2["new"], changes2["changed"], changes2["cleared"]), ([], [], []))
        self.assertEqual(state2["findings"]["lanes:lab-ci-docker"]["first_seen"], iso(TAKEN))
        # The numbers move but the proposal does not: still nothing new.
        moved = copy.deepcopy(github)
        moved["jobs"][0]["started_at"] = moved["jobs"][0]["created_at"]
        self.assertEqual(doctor.update_state(state2, doctor.run_checks(moved, lab)[0], TAKEN)[1]["changed"], [])
        # The proposal changes: re-reported.
        set_lab(lab, "node_mem_available_min_7d", [{"labels": {"nodename": "ci-node"}, "value": 22 * G}])
        self.assertEqual([f.key for f in doctor.update_state(state2, doctor.run_checks(github, lab)[0], TAKEN)[1]["changed"]], ["lanes:lab-ci-docker"])
        # Fixed: cleared.
        self.assertEqual(doctor.update_state(state2, [], TAKEN)[1]["cleared"], ["lanes:lab-ci-docker"])

    def test_the_issue_carries_its_state(self):
        findings, _ = doctor.run_checks(fixture("lane-github.json"), fixture("lane-lab.json"))
        state, _ = doctor.update_state({}, findings, TAKEN, ticketed={"lanes:lab-ci-docker": "acme/lab#7"})
        body = doctor.render_issue(state, findings, "observe", "https://example.invalid/run", [])
        self.assertEqual(doctor.read_state(body), state)
        self.assertIn("ticket acme/lab#7", body)
        self.assertEqual(doctor.read_state("no block here"), {})
        self.assertEqual(doctor.read_state(f"{doctor.STATE_START}\nnot json\n{doctor.STATE_END}"), {})

    def test_receipt_and_report(self):
        github = base(failed_runs=[failed_run(run_id=100 + i) for i in range(12)], stacked_pulls=[stacked()])
        findings, problems = doctor.run_checks(github, None)
        receipt = doctor.render_receipt(findings, "observe", {"flakes:app:100": "would: rerun"}, ["the lab's numbers"])
        self.assertIn("mode `observe`", receipt)
        self.assertIn("would: rerun", receipt)
        self.assertIn("**Could not read:**", receipt)
        _state, changes = doctor.update_state({}, findings, TAKEN)
        text, refs = doctor.render_report(changes, findings, "observe")
        self.assertLessEqual(len(text), 1000)
        self.assertLessEqual(len(refs), 10)
        self.assertTrue(all(r["ref"].startswith("https://github.com/") for r in refs))
        self.assertIn(", would]", text)

    def test_a_broken_record_is_a_problem_not_a_crash(self):
        github = base(stacked_pulls=[{"repo": "app"}], failed_runs=[{"jobs": "not a list"}], pins=[{"latest": {"sha": "x"}}])
        findings, problems = doctor.run_checks(github, {"schema": 1, "results": {"argocd_apps": "nonsense"}})
        self.assertIsInstance(findings, list)
        self.assertTrue(problems)

    def test_fingerprints_ignore_the_wording(self):
        a = doctor.Finding("k", "lanes", "slow", "one title", "s", ["e"], "pr", "lab", {"x": 1})
        b = doctor.Finding("k", "lanes", "slow", "another title", "t", ["f"], "pr", "lab", {"x": 1})
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertNotEqual(a.fingerprint, doctor.Finding("k", "lanes", "slow", "x", "s", [], "ticket", "lab", {"x": 1}).fingerprint)



class ThisRepositorysDoctor(unittest.TestCase):
    """This business's shift doctor, if it has one: everything its
    `lab_ignore` names stays out of the lab checks (for example another
    company's workloads that run in the same lab)."""

    def test_what_the_schedule_ignores_is_never_reported(self):
        from agentlib import config, schedules
        directory = os.path.join(config.repo_root(), "schedules")
        if not os.path.isfile(os.path.join(directory, "shift-doctor.md")):
            self.skipTest("this business has no shift doctor")
        ignored = list(schedules.load_one(directory, "shift-doctor").lab_ignore)
        if not ignored:
            self.skipTest("this business's shift doctor ignores nothing in its lab")
        for pattern in ignored:
            name = pattern.replace("*", "x").replace("?", "x").lower()
            with self.subTest(pattern=pattern):
                lab = nodes_lab(deploy_unavailable_minutes_15m=[{"labels": {"namespace": name, "deployment": "app"}, "value": 15}])
                self.assertEqual(len(doctor.check_outages(base(), lab)), 1, "reported without the schedule")
                self.assertEqual(doctor.check_outages(base(lab_ignore=ignored), lab), [])
                self.assertEqual(doctor.check_argo(base(lab_ignore=ignored), argo_lab(name=name)), [])
                refusals = nodes_lab(egress_refusals_1h=[{"labels": {"lane": name, "decision": "deny", "reason": "host", "host": "x.example", "who": "run"},
                                                          "value": 3}])
                self.assertEqual(len(doctor.check_egress(base(), refusals)), 1)
                self.assertEqual(doctor.check_egress(base(lab_ignore=ignored), refusals), [])
                failed = nodes_lab(failed_pods_1h=[{"labels": {"namespace": name, "pod": "p", "owner_kind": "ReplicaSet", "owner_name": "r"}, "value": 9000}])
                self.assertEqual(len(doctor.check_failed_workloads(base(), failed)), 1)
                self.assertEqual(doctor.check_failed_workloads(base(lab_ignore=ignored), failed), [])


if __name__ == "__main__":
    unittest.main()


class Gcp(unittest.TestCase):
    """The company's cloud identity (docs/gcp.md): a key rotation the
    provider does not know, and certificates near their end."""

    def lab(self, **changes):
        block = {"schema": 1, "business": "example", "held": False, "managed": "lab", "project": "example-prod", "provider_kids": ["k1"],
                 "signing_kid": "k1", "acts_today": 0, "certificates_expiring": None,
                 "setup_command": "bromigos connect gcloud --company example --project example-prod"}
        block.update(changes)
        return {"schema": 1, "taken_at": iso(TAKEN), "results": {}, "gcp": block}

    def test_the_same_key_is_nothing(self):
        self.assertEqual(doctor.check_gcp(base(), self.lab()), [])
        self.assertEqual(doctor.check_gcp(base(), self.lab(held=True, signing_kid="k2")), [], "held: nothing to check yet")
        self.assertEqual(doctor.check_gcp(base(), None), [])
        self.assertEqual(doctor.check_gcp(base(), self.lab(signing_kid="")), [], "no token to read: nothing claimed")

    def test_a_rotation_files_one_ticket_with_the_right_path(self):
        [finding] = doctor.check_gcp(base(), self.lab(signing_kid="k2"))
        self.assertEqual((finding.check, finding.action, finding.repo, finding.severity), ("gcp", "ticket", "lab", "block"))
        self.assertIn("bromigos connect gcloud --company example --project example-prod", finding.ticket_body)
        [external] = doctor.check_gcp(base(), self.lab(signing_kid="k2", managed="external", setup_command=None))
        self.assertIn("kubectl get --raw /openid/v1/jwks", external.ticket_body)
        self.assertIn("pull request in its own infrastructure repository", external.ticket_body)
        self.assertNotIn("bromigos connect gcloud", external.ticket_body)

    def test_a_certificate_within_21_days(self):
        soon = {"name": "web-cert", "expires_at": iso(TAKEN + timedelta(days=5)), "days_left": 5}
        [finding] = doctor.check_gcp(base(), self.lab(certificates_expiring=[soon, {"name": "bad name!", "expires_at": iso(TAKEN)}]))
        self.assertEqual((finding.severity, finding.key), ("block", "gcp:example:cert:web-cert:" + iso(TAKEN + timedelta(days=5))[:10]))
        [later] = doctor.check_gcp(base(), self.lab(certificates_expiring=[dict(soon, days_left=15)]))
        self.assertEqual(later.severity, "slow")


class GcpSecrets(unittest.TestCase):
    def test_a_stale_secret_is_a_founders_rotate_step(self):
        lab = {"schema": 1, "taken_at": iso(TAKEN), "results": {}, "gcp": {"schema": 1, "business": "example", "held": False, "managed": "lab",
               "project": "example-prod", "provider_kids": ["k1"], "signing_kid": "k1", "secrets_stale": [{"name": "old-key", "age_days": 700},
                                                                                                       {"name": "bad name", "age_days": 9}],
               "secret_stale_days": 365}}
        [finding] = doctor.check_gcp(base(), lab)
        self.assertEqual((finding.lane, finding.action, finding.key), ("owner", "ticket", "gcp:example:secret:old-key"))
        self.assertIn("a founders' step", finding.ticket_body)
        self.assertIn("700 days", finding.summary)


class BrokerRestarts(unittest.TestCase):
    """EXAMPLE-650: restarts that voided starts, per day with their cause."""

    def data(self, starts, refunds):
        return {"broker_restarts": {"starts": starts, "refunds": refunds}, "control_repo": "control", "taken_at": iso(NOW)}

    def test_a_week_over_three_percent_is_a_ticket_with_the_days(self):
        refunds = ([{"restart": "20261201T101500Z", "cause": "shutdown", "day": "2026-12-01"}] * 3
                   + [{"restart": "20261202T080000Z", "cause": "unknown", "day": "2026-12-02"}] * 2)
        (finding,) = doctor.check_broker_restarts(self.data(100, refunds))
        self.assertEqual((finding.check, finding.action, finding.repo), ("broker_restarts", "ticket", "control"))
        self.assertIn("5 of 100 start(s) in the last 7 days (5.0%) were voided by 2 broker restart(s)", finding.summary)
        self.assertIn("2026-12-01: 1 restart(s) (stopped (a new image or a lab update): 3 start(s))", finding.evidence)
        self.assertIn("2026-12-02: 1 restart(s) (cause unknown: 2 start(s))", finding.evidence)
        self.assertIn("broker_restarts", doctor.CONTROL_REPO_CHECKS)

    def test_under_the_aim_or_too_few_starts_is_quiet_but_a_crash_is_not(self):
        one = [{"restart": "20261201T101500Z", "cause": "shutdown", "day": "2026-12-01"}]
        self.assertEqual(doctor.check_broker_restarts(self.data(100, one * 3)), [], "3% is the aim, not over it")
        self.assertEqual(doctor.check_broker_restarts(self.data(10, one * 5)), [], "too few starts to judge a share on")
        self.assertEqual(doctor.check_broker_restarts(self.data(0, [])), [])
        self.assertEqual(doctor.check_broker_restarts({"taken_at": iso(NOW)}), [])
        crash = [{"restart": "20261202T080000Z", "cause": "crash", "day": "2026-12-02"}]
        (finding,) = doctor.check_broker_restarts(self.data(100, crash))
        self.assertIn("1 of them crashed", finding.summary)
