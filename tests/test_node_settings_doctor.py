"""The shift doctor's `node_settings` check (control#7168): what the lab repository gives each machine of the cluster
against what it runs with now. On 2026-12-27 a look by hand found kubelet settings merged on 11-09 that one of them
never got; nothing had said so. No network.

RAN is what the machines ran with that day (each node's `k3s.io/node-args` and `status.runtimeHandlers`, read 12:13
Pacific), in the shape of the broker's POST /v1/observe (broker/broker.py `shape_series`); maple's grace is the one it
had until its play that morning. The two files have the shape of lab-infra ansible/inventory/hosts.yml and
helm/arc-runners/values.yaml, shortened, with made-up addresses and machines' names. The stand-in GitHub serves the two reads the collector
makes as its REST API answers them (contents, and commits with `path`), and refuses every other route."""
from __future__ import annotations

import base64
import os
import re
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules
from agentlib.github import GitHubError
import doctor as doctor_steps
import schedule

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAKEN = "2026-12-27T20:13:00Z"
NOW = datetime(2026, 12, 27, 20, 13, tzinfo=timezone.utc)

INVENTORY = """---
all:
  vars:
    ansible_python_interpreter: /usr/bin/python3
    # What waits on purpose.
    node_settings_waiting:
      - "maple runtime kata-qemu-reclaim until 2027-01-10: needs a quiet hour of its own"
      - "fir runtime kata-qemu until 2026-12-29: its play is on the evening of the 28th"

  children:
    gateway:
      hosts:
        router:
          ansible_host: 192.0.2.1
    site_control_plane:
      hosts:
        root_server:
          k3s_node_labels: []                # no GPU
    site_workers:
      hosts:
        red_oak:
          ansible_host: 192.0.2.2
          k3s_node_labels:
            - "gpu-type=rtx5090"
          # eviction-hard replaces k3s's defaults.
          k3s_kubelet_memory_args:
            - "eviction-hard=memory.available<1Gi,nodefs.available<5%,imagefs.available<5%"
            - "system-reserved=memory=1Gi"

        big_elm:
          k3s_kubelet_memory_args:
            - "eviction-hard=memory.available<100Mi,nodefs.available<10%,imagefs.available<10%,nodefs.inodesFree<5%"
            - "image-gc-high-threshold=75"
            - "image-gc-low-threshold=65"
      children:
        arm_nodes:
        ci_nodes:

    ci_nodes:
      vars:
        ansible_user: lab
        k3s_kubelet_memory_args:
          - "eviction-hard=memory.available<1Gi,nodefs.available<10%,imagefs.available<10%,nodefs.inodesFree<5%"
          - "eviction-soft=memory.available<7Gi"
          # Never 0s.
          - "eviction-soft-grace-period=memory.available=1s"
          - "eviction-pressure-transition-period=1m"
          - "system-reserved=memory=2Gi"
          - "image-gc-high-threshold=75"
          - "image-gc-low-threshold=60"
      hosts:
        maple:
          kata_reclaim_trial: true
        # Not there yet.
        cedar:
          ci_node_min_mem_gib: 84

    arm_nodes:
      vars:
        k3s_node_taints: "{{ ['nvidia.com/gpu=qwen:NoSchedule'] if spark_role == 'qwen' else [] }}"
      hosts:
        birch:
          spark_role: services
        ash:
          spark_role: qwen
        fir:
          spark_role: qwen

    kubernetes:
      children:
        site_control_plane:
        site_workers:
"""
RUNTIMES = """bigPriority: -950
sandboxRuntime:
  name: kata-qemu
  nodeSelector:
    katacontainers.io/kata-runtime: "true"
  # fir since 2026-12-27.
  nodes: [maple, cedar, birch, red-oak, fir]
sandboxRuntimeTrial:
  name: kata-qemu-reclaim
"""
WAITING = ["maple runtime kata-qemu-reclaim until 2027-01-10: needs a quiet hour of its own",
           "fir runtime kata-qemu until 2026-12-29: its play is on the evening of the 28th"]
RESOLV = ("resolv-conf", "/etc/k3s-resolv.conf")
NVIDIA = [("runtime", "nvidia"), ("runtime", "nvidia-cdi")]
KATA = [("runtime", "kata-qemu"), ("runtime-needed", "kata-qemu")]
RAN = {
    "maple": [RESOLV, ("eviction-hard", "memory.available<1Gi,nodefs.available<10%,imagefs.available<10%,nodefs.inodesFree<5%"),
                  ("eviction-soft", "memory.available<7Gi"), ("eviction-soft-grace-period", "memory.available=30s"),
                  ("eviction-pressure-transition-period", "1m"), ("system-reserved", "memory=2Gi"), ("image-gc-high-threshold", "75"),
                  ("image-gc-low-threshold", "60"), ("runtime", "crun"), ("runtime-needed", "kata-qemu-reclaim"), *KATA],
    "ash": [RESOLV, *NVIDIA],
    "root-server": [],
    "red-oak": [("eviction-hard", "memory.available<1Gi"), ("system-reserved", "memory=1Gi"), *KATA, *NVIDIA],
    "big-elm": [RESOLV, ("eviction-hard", "memory.available<100Mi,nodefs.available<10%,imagefs.available<10%,nodefs.inodesFree<5%"),
                     ("image-gc-high-threshold", "75"), ("image-gc-low-threshold", "65")],
    "fir": [RESOLV, *NVIDIA],
    "birch": [RESOLV, *KATA, *NVIDIA],
}


def answer(ran=None):
    series = [{"labels": {"node": node, "setting": setting, "value": value}, "value": 1.0}
              for node, all_ in (RAN if ran is None else ran).items() for setting, value in [("runtime", "runc"), *all_]]
    return {"results": {"node_settings": {"status": "ok", "series": series}}}


def data(taken=TAKEN, changed="2026-12-27T18:00:00Z", inventory=INVENTORY, **more):
    rows, waiting = doctor.parse_node_settings(inventory, RUNTIMES)
    return {"lab_repo": "lab-infra", "control_repo": "agents", "taken_at": taken, "node_settings": rows, "node_settings_waiting": waiting,
            "node_settings_changed_at": changed, **more}


def by_node(github, lab):
    return {f.facts["node"]: f for f in doctor.check_node_settings(github, lab)}


def still_open(github, lab, node="red-oak"):
    """Is the open ticket of `node` still open after three hourly runs that each find nothing of it?"""
    state = {"schema": 1, "findings": {f"node_settings:{node}": {
        "fingerprint": "f", "ticket": "acme/lab-infra#1", "action": "ticket", "repo": "lab-infra", "title": "Bring it", "check": "node_settings",
        "first_seen": "2026-12-26T00:00:00Z", "last_seen": "2026-12-27T19:00:00Z"}}}
    start = doctor.parse_time(github["taken_at"])
    for hour in range(3):
        taken = start + timedelta(hours=hour)
        changed = doctor.parse_time(github["node_settings_changed_at"])         # (each run's last change is as long ago as the first's)
        view = {**github, "checks": ["node_settings"], "taken_at": doctor.iso(taken),
                "node_settings_changed_at": doctor.iso(changed + timedelta(hours=hour)) if changed else github["node_settings_changed_at"]}
        findings, _problems, state, _changes = schedule.doctor_view(view, {"state": state}, lab)
        if f"node_settings:{node}" in {f.key for f in findings}:
            raise AssertionError("found: that is not the case asked about")
    return not doctor.due_to_close(state)


class Parse(unittest.TestCase):
    def test_each_machine_but_the_control_plane_with_its_nearest_settings(self):
        rows, waiting = doctor.parse_node_settings(INVENTORY, RUNTIMES)
        rows = {r["node"]: r for r in rows}
        self.assertEqual(sorted(rows), ["ash", "big-elm", "birch", "cedar", "fir", "maple", "red-oak", "router"])
        self.assertEqual(rows["red-oak"], {"node": "red-oak", "host": "red_oak", "runtimes": ["kata-qemu"], "args": {
            "eviction-hard": "memory.available<1Gi,nodefs.available<5%,imagefs.available<5%", "system-reserved": "memory=1Gi"}})
        self.assertEqual(rows["maple"]["args"]["eviction-soft-grace-period"], "memory.available=1s")
        self.assertEqual(rows["maple"]["args"], rows["cedar"]["args"])
        self.assertEqual((rows["maple"]["runtimes"], rows["cedar"]["runtimes"]), (["kata-qemu", "kata-qemu-reclaim"], ["kata-qemu"]))
        self.assertEqual((rows["ash"]["args"], rows["ash"]["runtimes"]), ({}, []))
        self.assertEqual(waiting, WAITING)

    def test_a_machines_own_entry_goes_before_its_groups(self):
        text = INVENTORY.replace("          kata_reclaim_trial: true\n", '          k3s_kubelet_memory_args:\n          - "system-reserved=memory=3Gi"   # its own\n')
        rows = {r["node"]: r for r in doctor.parse_node_settings(text, RUNTIMES)[0]}
        self.assertEqual(rows["maple"]["args"], {"system-reserved": "memory=3Gi"})
        self.assertEqual(rows["cedar"]["args"]["system-reserved"], "memory=2Gi")

    def test_a_file_that_does_not_say_it_is_not_read(self):
        for inventory, runtimes in ((None, RUNTIMES), (INVENTORY, None), ("all:\n  hosts:\n    a:\n", RUNTIMES), (INVENTORY, "sandboxRuntime:\n  name: x\n")):
            self.assertEqual(doctor.parse_node_settings(inventory, runtimes), (None, None))

    def test_no_notes_is_an_empty_list(self):
        self.assertEqual(doctor.parse_node_settings(re.sub(r"    node_settings_waiting:\n(?:      - .*\n)+", "", INVENTORY), RUNTIMES)[1], [])


class NodeSettings(unittest.TestCase):
    def test_december_27(self):
        """maple's grace, and red-oak's two settings; nothing about the others, nor about what waits."""
        found = by_node(data(), answer())
        self.assertEqual({n: f.facts["settings"] for n, f in found.items()},
                         {"maple": ["eviction-soft-grace-period"], "red-oak": ["eviction-hard", "resolv-conf"]})
        one = found["red-oak"]
        self.assertEqual((one.check, one.key, one.severity, one.action, one.repo, one.lane), ("node_settings", "node_settings:red-oak", "slow", "ticket", "lab-infra", "lead"))
        self.assertIn("red-oak, eviction-hard: the repository says `memory.available<1Gi,nodefs.available<5%,imagefs.available<5%`, the machine has `memory.available<1Gi`.", one.evidence)
        # One play brings both: the file it writes no longer hides the one with the resolv.conf.
        self.assertEqual(one.facts["plays"], ["playbooks/maintenance/kubelet-settings.yml -e kubelet_hosts=red_oak"])
        self.assertIn("`ansible-playbook playbooks/maintenance/kubelet-settings.yml -e kubelet_hosts=red_oak`", one.ticket_body)
        self.assertIn("--check --diff", one.ticket_body)
        self.assertIn("## Done when", one.ticket_body)

    def test_quiet_once_the_play_has_run(self):
        ran = {**RAN, "red-oak": [RESOLV, ("eviction-hard", "imagefs.available<5%,memory.available<1Gi,nodefs.available<5%"), ("system-reserved", "memory=1Gi"), *KATA]}
        ran["maple"] = [(s, "memory.available=1s" if s == "eviction-soft-grace-period" else v) for s, v in RAN["maple"]]
        self.assertEqual(doctor.check_node_settings(data(), answer(ran)), [])
        self.assertIn("node_settings", doctor.checks_that_ran({**data(), "checks": ["node_settings"]}, answer(ran), []))

    def test_the_day_ends_at_midnight_in_california_in_summer_too(self):
        """07:00 UTC in July, not 08:00."""
        note = {"changed": "2026-07-01T00:00:00Z", "node_settings_waiting": ["red-oak eviction-hard until 2026-07-03: x", "red-oak resolv-conf until 2026-07-03: x"]}
        self.assertNotIn("red-oak", by_node(data("2026-07-04T06:59:00Z", **note), answer()))
        self.assertEqual(by_node(data("2026-07-04T07:00:00Z", **note), answer())["red-oak"].facts["settings"], ["eviction-hard", "resolv-conf"])

    def test_what_waits_is_said_again_after_its_day(self):
        """Through the whole day in the lab's time (Pacific), and not after."""
        self.assertNotIn("fir", by_node(data("2026-12-30T07:59:00Z"), answer()))
        fir = by_node(data("2026-12-30T08:00:00Z"), answer())["fir"]
        self.assertEqual(fir.facts, {"node": "fir", "settings": ["runtime kata-qemu"], "plays": ["playbooks/bootstrap/ci-node-sandbox.yml -e sandbox_hosts=fir"]})
        self.assertIn("fir, runtime kata-qemu: the day it was to wait for is past.", fir.evidence)
        later = by_node(data("2027-01-12T00:00:00Z"), answer())["maple"]
        self.assertEqual(later.facts["settings"], ["eviction-soft-grace-period", "runtime kata-qemu-reclaim"])
        self.assertEqual(later.facts["plays"], ["playbooks/maintenance/kubelet-settings.yml -e kubelet_hosts=maple"])
        self.assertIn("a RuntimeClass sends its pods to this machine", " ".join(later.evidence))

    def test_a_note_is_for_one_setting_of_one_machine_and_needs_its_day(self):
        for note in ("red-oak eviction-hard until 2026-12-30: its play", "red-oak eviction-hard until 2026-12-30"):
            self.assertEqual(by_node(data(node_settings_waiting=[note]), answer())["red-oak"].facts["settings"], ["resolv-conf"])
        for note in ("red-oak eviction-hard: some day", "red-oak eviction-hard until 2026-13-45: x", "birch eviction-hard until 2026-12-30: x", "", None):
            self.assertEqual(by_node(data(node_settings_waiting=[note]), answer())["red-oak"].facts["settings"], ["eviction-hard", "resolv-conf"])

    def test_the_line_the_ticket_offers_is_one_it_reads(self):
        body = by_node(data(), answer())["red-oak"].ticket_body
        lines = [line.replace("YYYY-MM-DD", "2026-12-31") for line in re.findall(r'^- `"(.*)"`$', body, re.M)]
        self.assertEqual(len(lines), 2)
        self.assertNotIn("red-oak", by_node(data(node_settings_waiting=lines), answer()))

    def test_a_setting_the_repository_no_longer_has(self):
        found = by_node(data(), answer({"birch": [*RAN["birch"], ("max-pods", "50")]}))["birch"]
        self.assertEqual(found.evidence, ["birch, max-pods: the repository says `not set`, the machine has `50`."])

    def test_a_setting_given_twice_with_two_values(self):
        found = by_node(data(), answer({"big-elm": [*RAN["big-elm"], ("image-gc-low-threshold", "60")]}))["big-elm"]
        self.assertEqual(found.evidence, ["big-elm, image-gc-low-threshold: the repository says `65`, the machine has `60 and 65`."])

    def test_no_resolv_conf_where_the_repository_gives_no_kubelet_settings(self):
        self.assertEqual(by_node(data(), answer({"birch": KATA}))["birch"].facts["plays"], ["playbooks/bootstrap/k3s.yml --limit birch"])

    def test_a_class_that_sends_pods_where_its_runtime_is_not(self):
        """Such a pod never starts, whatever the repository says of the machine."""
        found = by_node(data(), answer({"ash": [*RAN["ash"], ("runtime-needed", "kata-qemu")]}))["ash"]
        self.assertEqual(found.facts["settings"], ["runtime kata-qemu"])

    def test_a_machine_that_names_no_runtime_at_all_is_not_said_to_lack_one(self):
        lab = answer({"birch": [RESOLV]})
        lab["results"]["node_settings"]["series"] = [s for s in lab["results"]["node_settings"]["series"] if s["labels"]["setting"] != "runtime"]
        self.assertEqual(doctor.check_node_settings(data(), lab), [])

    def test_an_open_ticket_closes_only_on_a_comparison(self):
        mended = {**RAN, "red-oak": [RESOLV, ("eviction-hard", "memory.available<1Gi,nodefs.available<5%,imagefs.available<5%"), ("system-reserved", "memory=1Gi"), *KATA]}
        self.assertFalse(still_open(data(), answer(mended)), "they agree: it closes")
        waits = data(node_settings_waiting=["red-oak eviction-hard until 2026-12-30: x", "red-oak resolv-conf until 2026-12-30: x"])
        self.assertFalse(still_open(waits, answer()), "it is to wait, and the inventory says so")

    def test_an_open_ticket_stays_through_the_hour_after_a_change_to_the_file(self):
        for changed in ("2026-12-27T19:13:01Z", "2026-12-27T20:12:00Z"):
            github = data(changed=changed)
            self.assertEqual(doctor.check_node_settings(github, answer()), [])
            self.assertNotIn("node_settings", doctor.checks_that_ran({**github, "checks": ["node_settings"]}, answer(), []))
            self.assertTrue(still_open(github, answer()))
        self.assertIn("red-oak", by_node(data(changed="2026-12-27T19:13:00Z"), answer()), "an hour on")

    def test_an_open_ticket_stays_while_nobody_knows_when_the_file_changed(self):
        for changed in (None, "", "yesterday"):
            github = data(changed=changed)
            self.assertEqual(doctor.check_node_settings(github, answer()), [])
            self.assertTrue(still_open(github, answer()))

    def test_an_open_ticket_stays_while_the_lab_says_nothing_or_too_little_of_its_machine(self):
        gone = {n: s for n, s in RAN.items() if n != "red-oak"}
        self.assertTrue(still_open(data(), answer(gone)))
        half = answer({**RAN, "red-oak": [RESOLV, ("eviction-hard", "memory.available<1Gi,nodefs.available<5%,imagefs.available<5%"), ("system-reserved", "memory=1Gi")]})
        named = half["results"]["node_settings"]["series"]
        half["results"]["node_settings"]["series"] = [x for x in named if (x["labels"]["node"], x["labels"]["setting"]) != ("red-oak", "runtime")]
        self.assertTrue(still_open(data(), half), "no runtime named: whether it has kata-qemu is not known")
        # A machine that left the inventory has nothing to be brought to.
        without = INVENTORY.replace("        red_oak:\n", "        old_oak:\n")
        self.assertFalse(still_open(data(inventory=without), answer()))

    def test_quiet_while_either_side_is_unread_and_that_closes_nothing(self):
        github = {**data(), "checks": ["node_settings"]}
        for lab in (None, {"results": {}}, {"results": {"node_settings": {"status": "error", "reason": "x"}}}, answer({})):
            self.assertEqual(doctor.check_node_settings(github, lab), [])
            self.assertNotIn("node_settings", doctor.checks_that_ran(github, lab, []))
            self.assertTrue(still_open(data(), lab))
        unread = {**github, "node_settings": None}
        self.assertEqual(doctor.check_node_settings(unread, answer()), [])
        self.assertNotIn("node_settings", doctor.checks_that_ran(unread, answer(), []))

    def test_a_default_run_raises_it_and_a_schedule_may_name_it(self):
        findings, problems = doctor.run_checks(data(), answer())
        self.assertEqual([p for p in problems if "node_settings" in p], [])
        self.assertEqual(sorted(f.key for f in findings if f.check == "node_settings"), ["node_settings:maple", "node_settings:red-oak"])
        self.assertIn("node_settings", schedules.DOCTOR_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["node_settings"], ("node", "setting", "value"))


# GitHub's REST API for the two reads, API version 2022-11-28, its documentation read 2026-12-27:
#   GET /repos/{owner}/{repo}/contents/{path}  ("Get repository content")
#     https://docs.github.com/en/rest/repos/contents?apiVersion=2022-11-28#get-repository-content
#     one query parameter, `ref`; a file as {"type": "file", "encoding": "base64", "content", ...}; 404 "Resource not found".
#   GET /repos/{owner}/{repo}/commits  ("List commits")
#     https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28#list-commits
#     `path`: "Only commits containing this file path will be returned."; `per_page`: "The number of results per page (max 100)."
# The stand-in answers exactly these two routes of one repository, with the parameters the collector sends, and refuses the rest.
CHANGED = [{"sha": "d" * 40, "commit": {"committer": {"date": "2026-12-27T18:00:00Z"}}}]


class FakeLabRepo:
    def __init__(self, texts=None, history_status=None, history=CHANGED):
        texts = {doctor.NODE_SETTINGS_FILE: INVENTORY, doctor.NODE_RUNTIME_FILE: RUNTIMES} if texts is None else texts
        self.routes = {f"repos/acme/lab-infra/contents/{name}": (name, text) for name, text in texts.items()}
        self.history_status, self.history, self.asked = history_status, history, []

    def get(self, path, **params):
        self.asked.append(path)
        if params or path not in self.routes:
            raise GitHubError(404, "GET", path, "Not Found")
        name, text = self.routes[path]
        return {"type": "file", "encoding": "base64", "path": name, "content": base64.b64encode(text.encode()).decode()}

    def request(self, method, path, params=None, body=None):
        self.asked.append(path)
        if (method, path, params, body) != ("GET", "repos/acme/lab-infra/commits", {"path": doctor.NODE_SETTINGS_FILE, "per_page": 1}, None):
            raise GitHubError(404, method, path, "Not Found")
        if self.history_status:
            raise GitHubError(self.history_status, method, path, "Server Error")
        return self.history


class Collect(unittest.TestCase):
    def collector(self, gh, **more):
        return doctor_steps.Collector(gh, "acme", [], NOW, control_repo="agents", **{"lab_repo": "lab-infra", **more})

    def test_it_reads_both_files_and_when_the_inventory_changed(self):
        rows, waiting, changed = self.collector(FakeLabRepo()).node_settings()
        self.assertEqual((len(rows), waiting, changed), (8, WAITING, "2026-12-27T18:00:00Z"))

    def test_an_unreadable_file_or_history_reads_nothing(self):
        for gh in (FakeLabRepo({}), FakeLabRepo({doctor.NODE_SETTINGS_FILE: INVENTORY}), FakeLabRepo(history_status=502)):
            self.assertEqual(self.collector(gh).node_settings(), (None, None, None))
        failed = self.collector(FakeLabRepo(history_status=502))
        failed.node_settings()
        self.assertIn("node_settings", failed.unread_checks)

    def test_no_history_or_no_date_in_it_reads_nothing(self):
        """Not knowing when the file changed, a change minutes old would read as one nobody brought to its machine."""
        for history in ([], [{}], [{"commit": None}], [{"commit": {"committer": None}}], [{"commit": {"committer": {}}}],
                        [{"commit": {"committer": {"date": None}}}], [{"commit": {"committer": {"date": "yesterday"}}}]):
            with self.subTest(history):
                self.assertEqual(self.collector(FakeLabRepo(history=history)).node_settings(), (None, None, None))

    def test_the_stand_in_refuses_every_other_route(self):
        gh = FakeLabRepo()
        for path in (doctor.NODE_SETTINGS_FILE, f"repos/acme/other/contents/{doctor.NODE_SETTINGS_FILE}", "repos/acme/lab-infra/contents/README.md",
                     f"/repos/acme/lab-infra/contents/{doctor.NODE_SETTINGS_FILE}"):
            with self.assertRaises(GitHubError):
                gh.get(path)
        for method, path, params in (("POST", "repos/acme/lab-infra/commits", None), ("GET", "repos/acme/lab-infra/commits", None),
                                     ("GET", "repos/acme/other/commits", {"path": doctor.NODE_SETTINGS_FILE, "per_page": 1})):
            with self.assertRaises(GitHubError):
                gh.request(method, path, params)

    def test_no_lab_repository_reads_nothing(self):
        gh = FakeLabRepo()
        self.assertEqual(self.collector(gh, lab_repo=None).node_settings(), (None, None, None))
        self.assertEqual(gh.asked, [])


if __name__ == "__main__":
    unittest.main()
