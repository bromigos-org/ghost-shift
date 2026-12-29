"""Lab tickets run as ghosts on a shell set that reads the lab (orchestrator
plan P2-7; agentlib/labread.py; docs/how-it-works.md, "Lab tickets run as
ghosts").

Builders existed because a ghost's shell could not see the lab. A ticket
labelled `lab` now runs on the one set business.yml marks `lab_read`, with
kubectl's `view` as `--context default` and a narrow Vault read; no other
ticket ever runs there, and without such a set a lab ticket waits."""

from __future__ import annotations

import json
import os
import stat
import unittest
from unittest import mock

import fake_github as fx
import test_shell_sets
from test_shell_sets import AMD, ARM, plan, shells_cfg, works

from agentlib import claude_cli, config, handoff, labread, lanes
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

LAB = "acme-shell-lab"


def lab_cfg(runners=1, lab_read="true"):
    return shells_cfg(1, 1, extra=f"    {LAB}:\n      arch: amd64\n      runners: {runners}\n      lab_read: {lab_read}\n")


def waits(p, number):
    return [w for w in p["waiting"] if w.get("number") == number]


class Config(unittest.TestCase):
    def test_a_set_is_marked_to_read_the_lab(self):
        sets = {s.label: s.lab_read for s in lab_cfg().shell_sets}
        self.assertEqual(sets, {AMD: False, ARM: False, LAB: True})
        self.assertEqual(lab_cfg().label("lab"), "lab")

    def test_only_true_or_false(self):
        with self.assertRaises(config.ConfigError):
            lab_cfg(lab_read="yes please")


class Pick(unittest.TestCase):
    sets = lab_cfg(runners=4).shell_sets

    def test_a_lab_ticket_only_ever_gets_the_set_that_reads_the_lab(self):
        self.assertEqual(lanes.pick_shell(self.sets, "any", "", {}, lab=True), LAB)
        self.assertEqual(lanes.pick_shell(self.sets, "amd64", "large", {LAB: 9}, lab=True), LAB, "full or another size: still that set")
        self.assertEqual(lanes.pick_shell(shells_cfg(1, 1).shell_sets, "any", "", {}, lab=True), "", "none: the planner holds it before")

    def test_any_other_ticket_never_gets_it_even_with_the_most_room(self):
        for arch in ("any", "amd64"):
            self.assertNotEqual(lanes.pick_shell(self.sets, arch, "", {AMD: 1, ARM: 1}), LAB)
            self.assertNotEqual(lanes.own_shell(self.sets, arch, ""), LAB, "a run started by hand neither")

    def test_the_prepare_jobs_check_both_ways(self):
        self.assertEqual(lanes.check_shell_input(self.sets, LAB, "amd64", lab=True), LAB)
        with self.assertRaisesRegex(lanes.LaneError, "reads the lab"):
            lanes.check_shell_input(self.sets, LAB, "amd64")
        with self.assertRaisesRegex(lanes.LaneError, "does not read the lab"):
            lanes.check_shell_input(self.sets, AMD, "amd64", lab=True)


class Plan(unittest.TestCase):
    def world(self, labels=("agent-ready",)):
        gh = fx.FakeGitHub()
        for name in ("app", "web", "site", "tiny"):
            gh.add_repo(name)
        gh.add_issue("app", 7, labels=labels)
        return gh

    def test_a_lab_ticket_starts_on_the_set_that_reads_the_lab(self):
        (run,) = works(plan(self.world(("agent-ready", "lab")), lab_cfg()))
        self.assertEqual(run["shell"], LAB)

    def test_an_ordinary_ticket_never_does(self):
        (run,) = works(plan(self.world(), lab_cfg(runners=8)))
        self.assertEqual(run["shell"], AMD)

    def test_without_such_a_set_a_lab_ticket_waits_for_one(self):
        p = plan(self.world(("agent-ready", "lab")), shells_cfg(1, 1))
        self.assertEqual(works(p), [])
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], "needs-lane")
        self.assertIn("lab ticket", wait["why"])
        self.assertIn("lab_read", wait["why"])

    def test_a_needs_line_in_anyones_text_routes_nothing(self):
        gh = self.world()
        gh.items["app"][-1]["body"] = "Look at the cluster.\n\nneeds: lab"
        (run,) = works(plan(gh, lab_cfg()))
        self.assertEqual(run["shell"], AMD, "only the label routes to the set that reads more")


class Prepare(test_shell_sets.WorkBase):
    prepare_with = test_shell_sets.Prepare.prepare_with

    def label_issue(self, *names):
        self.gh.items["app"][0]["labels"] = [{"name": n} for n in ("agent-ready", "agent-working", *names)]

    def test_a_lab_ticket_on_its_set_gets_the_role_and_the_note(self):
        self.label_issue("lab")
        self.prepare_with(lab_cfg(), IN_SHELL=LAB)
        self.assertEqual((self.outputs["status"], self.outputs["shell"], self.outputs["lab_read"]), ("ready", LAB, "shell-lab-acme"))
        with open(os.path.join(self.area_dir(), "prompt.md"), encoding="utf-8") as handle:
            self.assertIn("## You can read the lab", handle.read())

    def test_an_ordinary_ticket_gets_neither(self):
        self.prepare_with(lab_cfg(), IN_SHELL=AMD)
        self.assertEqual(self.outputs["lab_read"], "")
        with open(os.path.join(self.area_dir(), "prompt.md"), encoding="utf-8") as handle:
            self.assertNotIn("You can read the lab", handle.read())

    def test_an_ordinary_ticket_sent_to_the_lab_set_stops(self):
        with self.assertRaises(SystemExit):
            self.prepare_with(lab_cfg(), IN_SHELL=LAB)
        self.assertNotIn("lab_read", self.outputs)

    def test_a_lab_ticket_started_without_the_set_stops(self):
        self.label_issue("lab")
        with self.assertRaises(SystemExit):
            self.prepare_with(lab_cfg())
        with self.assertRaises(SystemExit):
            self.prepare_with(lab_cfg(), IN_SHELL=AMD)

    def on_the_forge(self, word, sets, shell, role):
        self.prepare_with(sets, IN_SHELL=shell, IN_LAB=word, AGENT_RUN_PLACE="forge")
        self.assertEqual((self.outputs["status"], self.outputs["lab_read"]), ("ready", role))
        with open(os.path.join(self.area_dir(), "prompt.md"), encoding="utf-8") as handle:
            self.assertEqual("## You can read the lab" in handle.read(), bool(role))

    def test_on_the_labs_forge_the_starts_word_decides(self):
        self.label_issue("lab")
        self.on_the_forge("yes", lab_cfg(), LAB, "shell-lab-acme")

    def test_there_no_set_at_github_has_to_read_the_lab(self):
        self.on_the_forge("yes", shells_cfg(1, 1), "", "shell-lab-acme")        # and the label is gone since the start

    def test_there_the_label_alone_gives_nothing(self):
        self.label_issue("lab")
        self.on_the_forge("", lab_cfg(), AMD, "")

    def test_at_github_that_word_is_nothing(self):
        self.prepare_with(lab_cfg(), IN_SHELL=AMD, IN_LAB="yes")
        self.assertEqual((self.outputs["shell"], self.outputs["lab_read"]), (AMD, ""))

    def area_dir(self):
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "agent-in.tar"), area)
        return area


class Opener:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.sent = answer, error, []

    def __call__(self, request, timeout=None):
        self.sent.append((request.full_url, json.loads(request.data.decode())))
        if self.error:
            raise self.error
        body = json.dumps(self.answer).encode()
        return mock.MagicMock(__enter__=lambda s: mock.MagicMock(read=lambda: body), __exit__=lambda *a: False)


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = mkdtemp()
        self.sa = os.path.join(self.tmp, "sa")
        os.makedirs(self.sa)
        for name, text in (("token", "pod-jwt\n"), ("ca.crt", "CA")):
            with open(os.path.join(self.sa, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        self.out = os.path.join(self.tmp, "lab-read")
        self.environ = {"KUBERNETES_SERVICE_HOST": "192.0.2.10", "KUBERNETES_SERVICE_PORT": "443"}

    def test_a_kubeconfig_whose_one_context_is_default_and_a_vault_token(self):
        opener = Opener({"auth": {"client_token": "hvs." + "x" * 30}})
        self.assertEqual(labread.setup(self.environ, self.out, "shell-lab-acme", sa_dir=self.sa, opener=opener), [])
        self.assertEqual(opener.sent, [("http://vault.vault.svc.cluster.local:8200/v1/auth/kubernetes/login", {"role": "shell-lab-acme", "jwt": "pod-jwt"})])
        with open(os.path.join(self.out, "kubeconfig"), encoding="utf-8") as handle:
            cfg = json.load(handle)
        self.assertEqual(cfg["current-context"], "default")
        self.assertEqual([c["name"] for c in cfg["contexts"]], ["default"])
        self.assertEqual(cfg["clusters"][0]["cluster"]["server"], "https://192.0.2.10:443")
        self.assertEqual(cfg["users"][0]["user"], {"tokenFile": os.path.join(self.sa, "token")}, "the pod's own token, never a copy")
        for name in ("kubeconfig", "vault-token"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.out, name)).st_mode), 0o600)
        env = labread.tools_env({labread.DIR_ENV: self.out, "NO_PROXY": "localhost,litellm.litellm.svc"})
        self.assertEqual(env["KUBECONFIG"], os.path.join(self.out, "kubeconfig"))
        self.assertEqual((env["VAULT_ADDR"], env["VAULT_TOKEN"]), ("http://vault.vault.svc.cluster.local:8200", "hvs." + "x" * 30))
        self.assertEqual(env["NO_PROXY"], "localhost,litellm.litellm.svc,192.0.2.10,vault.vault.svc.cluster.local", "neither goes through the egress proxy")

    def test_the_shells_blank_service_host_uses_the_api_servers_name(self):
        # The lab's shell template blanks KUBERNETES_SERVICE_HOST (lab-infra helm/business).
        labread.setup({"KUBERNETES_SERVICE_HOST": "", "KUBERNETES_SERVICE_PORT": ""}, self.out, "shell-lab-acme", sa_dir=self.sa,
                      opener=Opener({"auth": {"client_token": "hvs." + "z" * 30}}))
        with open(os.path.join(self.out, "kubeconfig"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["clusters"][0]["cluster"]["server"], "https://kubernetes.default.svc.cluster.local")
        self.assertIn("kubernetes.default.svc.cluster.local", labread.tools_env({labread.DIR_ENV: self.out})["NO_PROXY"])

    def test_vault_refused_still_leaves_kubectl(self):
        problems = labread.setup(self.environ, self.out, "shell-lab-acme", sa_dir=self.sa, opener=Opener(error=OSError("403")))
        self.assertEqual(len(problems), 1)
        self.assertIn("the shell-lab Vault step", problems[0])
        env = labread.tools_env({labread.DIR_ENV: self.out})
        self.assertIn("KUBECONFIG", env)
        self.assertNotIn("VAULT_TOKEN", env)

    def test_an_ordinary_shell_has_no_token_to_read_with(self):
        problems = labread.setup({}, self.out, "shell-lab-acme", sa_dir=os.path.join(self.tmp, "none"), opener=Opener())
        self.assertIn("not a lab-read shell", problems[0])
        self.assertEqual(labread.tools_env({labread.DIR_ENV: self.out}), {})

    def test_the_writers_tools_get_it_only_on_a_lab_read_run(self):
        labread.setup(self.environ, self.out, "shell-lab-acme", sa_dir=self.sa, opener=Opener({"auth": {"client_token": "hvs." + "y" * 30}}))
        with mock.patch.dict(os.environ, {labread.DIR_ENV: self.out}):
            self.assertEqual(claude_cli.tools_env(self.tmp)["KUBECONFIG"], os.path.join(self.out, "kubeconfig"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(labread.DIR_ENV, None)
            self.assertNotIn("KUBECONFIG", claude_cli.tools_env(self.tmp))


class Marks(unittest.TestCase):
    def test_only_the_label(self):
        self.assertTrue(labread.marked([{"name": "lab"}], "lab"))
        self.assertTrue(labread.marked({"lab", "agent-ready"}, "lab"))
        self.assertFalse(labread.marked([{"name": "needs:lab"}, {"name": "Lab"}], "lab"))
        self.assertFalse(labread.marked([{"name": "lab"}], ""))

    def test_the_role_is_the_labs_name_for_the_business(self):
        self.assertEqual(labread.vault_role("Acme Works"), "shell-lab-acme-works")
        self.assertEqual(labread.vault_role("Acme"), "shell-lab-acme")


if __name__ == "__main__":
    unittest.main()
