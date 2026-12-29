"""Lanes and architectures (docs/how-it-works.md, "Lanes and architectures";
agentlib/lanes.py): a repository's `arch` in projects.yml, the amd64 lane
(AGENT_LANE_AMD64), which runs ask for which lane, the work run's own check,
and the shift doctor's report of a run on the wrong one. With the variable
unset nothing changes."""

import contextlib
import io
import os
import re
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub
from test_act_and_work import NEW, WorkBase
from test_way_back import as_a_tick

import doctor as doctor_steps
import plan as plan_script
import work
from agentlib import config, doctor, lanes, planner, projects, schedules

AMD64 = "acme-lab-amd64"

REGISTRY = """projects:
  app:
    status: paused
    about: "The company's app; its setup downloads x86 tools."
    visibility: private
  web:
    status: paused
    about: "The web site: TypeScript only."
    visibility: private
    arch: any
  open:
    status: paused
    about: "A public library, pure Python."
    visibility: public
    arch: {open_arch}
"""

SCHEDULE = """---
name: Morning
when: weekdays 10:00
tools: [github-read]
---
Report on the repositories in scope, bluntly.
"""


def registry(open_arch="amd64"):
    return projects.parse(REGISTRY.format(open_arch=open_arch))


def same_lane():
    """A business that sends public repositories to the lab lane too."""
    return config.parse(fx.BUSINESS.replace("public: ubuntu-latest", "public: acme-lab"))


def plan(gh, cfg=None, lanes_=None, schedule_list=()):
    return planner.build_plan(cfg or fx.cfg(), gh, fx.NOW, 2, schedule_list, lanes=lanes_)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class Arch(unittest.TestCase):
    def test_a_missing_arch_reads_as_amd64(self):
        reg = registry()
        self.assertEqual(reg.get("app").arch, "amd64")
        self.assertEqual(reg.arch("app"), "amd64")
        self.assertEqual(reg.arch("web"), "any")
        self.assertEqual(reg.arch("WEB"), "any", "names are compared without case")
        self.assertEqual(reg.arch("not-listed"), "amd64", "a repository projects.yml does not list is amd64")

    def test_only_amd64_or_any(self):
        for bad in ("arm64", "x86_64", "AMD64", "true", "[any]"):
            with self.assertRaises(projects.ProjectsError, msg=bad) as caught:
                projects.parse(REGISTRY.format(open_arch=bad))
            self.assertIn("projects.open.arch", str(caught.exception))

    def test_unset_unread_or_unlisted_is_amd64(self):
        cfg = fx.cfg()
        self.assertEqual(lanes.of(cfg, AMD64, None).arch("web"), "amd64", "no projects.yml: every repository is amd64")
        with mock.patch.object(lanes.projects_mod, "load", side_effect=projects.ProjectsError("projects.web.arch must be amd64 (the default) or any")):
            unread = lanes.load(cfg, environ={lanes.ENV: AMD64})
        self.assertEqual((unread.arch("web"), unread.runner("web", False)), ("amd64", AMD64))
        self.assertIn("could not be read", unread.why("web"))


class Setting(unittest.TestCase):
    def test_the_amd64_lane_is_unset_or_the_lanes_name_with_amd64(self):
        cfg = fx.cfg()
        self.assertEqual(lanes.check_amd64(cfg, ""), "")
        self.assertEqual(lanes.check_amd64(cfg, f" {AMD64} "), AMD64)
        for bad in ("acme-lab", "ubuntu-latest", "other-agents-amd64", "acme-lab-arm64", "acme-lab-amd64-shell"):
            with self.assertRaises(lanes.LaneError, msg=bad) as caught:
                lanes.check_amd64(cfg, bad)
            self.assertIn(AMD64, str(caught.exception))

    def preflight(self, value, tick=""):
        cfg = fx.cfg()
        variables = {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "GITHUB_EVENT_NAME": "schedule", "AGENT_LANE": cfg.lane,
                     "AGENT_BROKER_URL": "http://agent-broker.agent-broker.svc.cluster.local:8080", lanes.ENV: value, lanes.TICK_ENV: tick}
        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(plan_script.config, "load", lambda path=None: cfg), contextlib.redirect_stdout(out):
            try:
                code = plan_script.main(["--preflight"])
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue()

    def test_the_ticks_preflight_stops_on_a_wrong_value(self):
        self.assertEqual(self.preflight("")[0], 0)
        code, said = self.preflight(AMD64)
        self.assertEqual(code, 0)
        self.assertIn(f"amd64 lane {AMD64}", said)
        code, said = self.preflight("acme-lab-arm64")
        self.assertEqual(code, 1)
        self.assertIn("AGENT_LANE_AMD64", said)


class TickRunner(unittest.TestCase):
    """The tick's own runner (lab-infra helm/business `laneTick`, 2026-12-19): `<lane>-tick` by default, from tick.yml
    itself; AGENT_TICK_LANE only overrides it, to that label or the lane."""

    def test_the_default_and_the_only_overrides(self):
        cfg = fx.cfg()
        self.assertEqual(lanes.check_tick(cfg, ""), f"{cfg.lane}-tick")
        self.assertEqual(lanes.check_tick(cfg, f" {cfg.lane}-tick "), f"{cfg.lane}-tick")
        self.assertEqual(lanes.check_tick(cfg, cfg.lane), cfg.lane, "back on the lane, if ever needed")
        for bad in ("ubuntu-latest", f"{cfg.lane}-amd64", "other-agents-tick", f"{cfg.lane}-ticker"):
            with self.assertRaises(lanes.LaneError, msg=bad):
                lanes.check_tick(cfg, bad)

    def test_the_ticks_preflight_says_it_and_stops_on_a_wrong_one(self):
        cfg = fx.cfg()
        code, said = Setting.preflight(self, "")
        self.assertEqual(code, 0)
        self.assertIn(f"the tick on {cfg.lane}-tick", said, "the default, with no variable")
        code, said = Setting.preflight(self, "", tick="ubuntu-latest")
        self.assertEqual(code, 1)
        self.assertIn("AGENT_TICK_LANE", said)

    def test_tick_yml_asks_for_the_lanes_tick_runner_by_itself(self):
        flow = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "tick.yml")).read()
        flow = as_a_tick(flow)          # by hand with `way_back` it is no tick, and runs on the lane itself (tests/test_way_back.py)
        self.assertIn("runs-on: ${{ vars.AGENT_TICK_LANE || (vars.AGENT_LANE && format('{0}-tick', vars.AGENT_LANE)) || 'ubuntu-latest' }}", flow)
        self.assertIn("AGENT_TICK_LANE: ${{ vars.AGENT_TICK_LANE }}", flow)


class Unset(unittest.TestCase):
    """Without AGENT_LANE_AMD64 every run asks for exactly the lane it asked
    for before: the plan is the same, with or without projects.yml's
    `arch`."""

    def world(self):
        gh = FakeGitHub()
        for name, public in (("app", False), ("web", False), ("open", True)):
            gh.add_repo(name, public=public)
        for name in ("app", "open"):
            gh.add_issue(name, 7)
        gh.add_pull("web", 12, 3, created=fx.ago(minutes=11))
        return gh

    def test_the_plan_is_todays(self):
        morning = schedules.parse("morning", SCHEDULE)
        for cfg in (fx.cfg(), same_lane()):
            before = plan(self.world(), cfg, schedule_list=[morning])
            for given in (lanes.of(cfg, "", registry("any")), lanes.load(cfg, environ={}), lanes.load(cfg, environ={lanes.ENV: ""})):
                after = plan(self.world(), cfg, given, schedule_list=[morning])
                self.assertEqual(after["actions"], before["actions"])
                self.assertEqual(after["repos"], before["repos"])
            runners = {(a["type"], a.get("repo") or a.get("id")): (a["runner"], a.get("review_runner")) for a in before["actions"] if "runner" in a}
            public = cfg.public_runner
            self.assertEqual(runners, {("work", "app"): ("acme-lab", "acme-lab"), ("work", "open"): (public, "acme-lab"), ("review", "web"): ("acme-lab", None),
                                       ("schedule", "morning"): ("acme-lab", None)})

    def test_a_work_run_checks_its_lane_as_before(self):
        cfg = fx.cfg()
        unset = lanes.load(cfg, environ={})
        self.assertEqual(unset.runner("app", False), cfg.runner_for(fx.repo("app")))
        self.assertEqual(unset.runner("open", True), cfg.runner_for(fx.repo("open", public=True)))
        self.assertFalse(unset.held("app"))


class Set(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()

    def test_a_work_run_on_an_amd64_repository_is_held_to_the_amd64_lane(self):
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        (run,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "work")
        self.assertEqual((run["runner"], run["review_runner"]), (AMD64, AMD64))

    def test_a_work_run_on_an_any_repository_takes_the_wide_lane(self):
        self.gh.add_repo("web")
        self.gh.add_issue("web", 7)
        (run,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "work")
        self.assertEqual((run["runner"], run["review_runner"]), ("acme-lab", "acme-lab"))

    def test_a_repository_projects_yml_does_not_list_is_held(self):
        self.gh.add_repo("tools")
        self.gh.add_issue("tools", 7)
        (run,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "work")
        self.assertEqual(run["runner"], AMD64)

    def test_fix_and_review_runs_follow_the_same_rule(self):
        self.gh.add_repo("app")
        self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", fx.SHA)] = [fx.check(conclusion="failure")]
        (fix,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "work")
        self.assertEqual((fix["mode"], fix["runner"], fix["review_runner"]), ("fix", AMD64, AMD64))
        gh = FakeGitHub()
        for name in ("app", "web"):
            gh.add_repo(name)
            gh.add_pull(name, 12, 7, created=fx.ago(minutes=11))
        reviews = {a["repo"]: a["runner"] for a in actions(plan(gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "review")}
        self.assertEqual(reviews, {"app": AMD64, "web": "acme-lab"})

    def test_a_scheduled_job_always_gets_the_wide_lane(self):
        (run,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry()), schedule_list=[schedules.parse("morning", SCHEDULE)]), "schedule")
        self.assertEqual(run["runner"], "acme-lab")

    def test_public_repositories(self):
        # A business whose public repositories run on a runner of their own
        # keeps it; one that sends them to the lab lane holds them to amd64
        # like any other repository.
        self.gh.add_repo("open", public=True)
        self.gh.add_issue("open", 7, labeled_at=fx.ago(hours=2))
        (own,) = actions(plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry())), "work")
        self.assertEqual((own["runner"], own["review_runner"]), ("ubuntu-latest", AMD64))
        (lab,) = actions(plan(self.gh, same_lane(), lanes.of(same_lane(), AMD64, registry())), "work")
        self.assertEqual((lab["runner"], lab["review_runner"]), (AMD64, AMD64))
        (wide,) = actions(plan(self.gh, same_lane(), lanes.of(same_lane(), AMD64, registry("any"))), "work")
        self.assertEqual(wide["runner"], "acme-lab")

    def test_the_status_shows_each_repositorys_lane(self):
        for name in ("app", "web"):
            self.gh.add_repo(name)
        p = plan(self.gh, lanes_=lanes.of(fx.cfg(), AMD64, registry()))
        self.assertEqual({r["repo"]: r["runner"] for r in p["repos"]["included"]}, {"app": AMD64, "web": "acme-lab"})


class Workflows(unittest.TestCase):
    """The model's job keeps the shell pool; every job of a work run that
    does not run a model asks for the run's lane, which the planner chose."""

    def test_the_model_step_stays_on_the_shell(self):
        root = config.repo_root()
        with open(os.path.join(root, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        jobs = dict(re.findall(r"(?ms)^  ([a-z]+):\n(.*?)(?=^  [a-z]+:\n|\Z)", text.split("\njobs:\n", 1)[1]))
        runs_on = {name: re.search(r"(?m)^    runs-on: (.*)$", body).group(1) for name, body in jobs.items()}
        self.assertEqual(runs_on["agent"], "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.runner }}")
        # The second reviewer takes the run's own set too (the planner counts
        # the run there), not every run's on AGENT_SHELL's one set; it needs
        # prepare for that.
        self.assertEqual(runs_on["claude"], "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.review_runner }}")
        self.assertIn("prepare", re.search(r"(?m)^    needs: \[(.*)\]$", jobs["claude"]).group(1).split(", "))
        self.assertIn("      arch: ${{ steps.prepare.outputs.arch }}\n", jobs["prepare"])
        self.assertIn("      shell: ${{ steps.prepare.outputs.shell }}\n", jobs["prepare"])
        self.assertIn("          AGENT_SHELL_SIZES: ${{ vars.AGENT_SHELL_SIZES }}\n", jobs["prepare"])
        self.assertIn("          AGENT_SHELL_ANY: ${{ vars.AGENT_SHELL_ANY }}\n", jobs["prepare"])
        self.assertIn("EGRESS_TARGET: ${{ needs.prepare.outputs.shell || vars.AGENT_SHELL }}\n", jobs["ticket"])
        for name in ("prepare", "verify", "finish"):
            self.assertEqual(runs_on[name], "${{ inputs.runner }}", name)
        self.assertIn("  AGENT_LANE_AMD64: ${{ vars.AGENT_LANE_AMD64 }}\n", text.split("\njobs:\n", 1)[0])


class ShellAny(unittest.TestCase):
    """The shell pool's wide label (AGENT_SHELL_ANY): only `<AGENT_SHELL>-any`,
    and only an `arch: any` repository's author job asks for it."""

    def test_the_variable_is_the_shells_label_plus_any_or_unset(self):
        self.assertEqual(lanes.check_shell_any("acme-shell", ""), "")
        self.assertEqual(lanes.check_shell_any("acme-shell", " acme-shell-any "), "acme-shell-any")
        self.assertEqual(lanes.check_shell_any("", ""), "")
        for shell, value, said in (("acme-shell", "acme-shell", "can only be `acme-shell-any`"),
                                   ("acme-shell", "acme-lab", "can only be `acme-shell-any`"),
                                   ("acme-shell", "other-shell-any", "can only be `acme-shell-any`"),
                                   ("", "acme-shell-any", "AGENT_SHELL is unset")):
            with self.subTest(value=value):
                with self.assertRaises(lanes.LaneError) as caught:
                    lanes.check_shell_any(shell, value)
                self.assertIn(said, str(caught.exception))

    def test_the_label_the_model_job_asks_for(self):
        """lanes.model_shell is the workflow's expression: `arch: any` and the
        wide label set gives the wide label; anything else the shell; no
        shell pool at all, the run's lane ('')."""
        cases = {("any", "s", "s-any"): "s-any", ("amd64", "s", "s-any"): "s", ("any", "s", ""): "s",
                 ("amd64", "s", ""): "s", ("any", "", ""): "", ("", "s", "s-any"): "s"}
        for (arch, shell, wide), want in cases.items():
            with self.subTest(arch=arch, shell=shell, wide=wide):
                self.assertEqual(lanes.model_shell(arch, shell, wide), want)
                # GitHub's `a && b || c`: b when a holds and b is not empty, else c.
                expression = ((wide if arch == "any" and wide else "") or shell or "")
                self.assertEqual(expression, want)

    def test_the_converter_keeps_the_ticket_job_on_the_lane(self):
        import account_source  # noqa: PLC0415
        self.assertEqual(account_source.lane_runner(
            "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.runner }}"), "${{ inputs.runner }}")
        self.assertEqual(account_source.lane_runner("${{ vars.AGENT_SHELL || inputs.review_runner }}"), "${{ inputs.review_runner }}")
        # The second reviewer's ticket job, from work.yml's second reviewer.
        self.assertEqual(account_source.lane_runner(
            "${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.review_runner }}"), "${{ inputs.review_runner }}")


class SandboxSize(unittest.TestCase):
    """The model job's label from the repository's `sandbox` size and `arch`
    (docs/how-it-works.md, "Sandbox sizes"), from the labels the lab has."""
    S = "acme-shell"

    def test_the_sizes_variable_is_the_shells_own_sets(self):
        self.assertEqual(lanes.check_shell_sizes(self.S, ""), ())
        self.assertEqual(lanes.check_shell_sizes(self.S, "acme-shell-small acme-shell-large-any"), ("acme-shell-small", "acme-shell-large-any"))
        for value, said in (("acme-shell-tiny", "must be `acme-shell-small`"), ("other-shell-small", "must be"), ("acme-shell", "must be")):
            with self.subTest(value=value):
                with self.assertRaises(lanes.LaneError) as caught:
                    lanes.check_shell_sizes(self.S, value)
                self.assertIn(said, str(caught.exception))
        with self.assertRaises(lanes.LaneError):
            lanes.check_shell_sizes("", "acme-shell-small")

    def test_the_label_for_each_size_and_architecture(self):
        any_, sizes = "acme-shell-any", ("acme-shell-small", "acme-shell-large")
        cases = {
            ("amd64", "standard"): "acme-shell",
            ("amd64", "small"): "acme-shell-small",
            ("amd64", "large"): "acme-shell-large",
            ("any", "standard"): "acme-shell-any",
            # No small set on arm64: the small amd64 set, never a bigger arm64 one.
            ("any", "small"): "acme-shell-small",
        }
        for (arch, size), want in cases.items():
            with self.subTest(arch=arch, size=size):
                self.assertEqual(lanes.shell_label(arch, size, self.S, any_, sizes), want)
        self.assertEqual(lanes.shell_label("any", "small", self.S, any_, sizes + ("acme-shell-small-any",)), "acme-shell-small-any")

    def test_a_size_the_lab_has_no_set_for_falls_back_to_standard(self):
        self.assertEqual(lanes.shell_label("amd64", "small", self.S, "", ()), "acme-shell")
        self.assertEqual(lanes.shell_label("any", "large", self.S, "acme-shell-any", ()), "acme-shell-any")

    def test_no_shell_pool_is_the_lane_and_the_default_is_unchanged(self):
        self.assertEqual(lanes.shell_label("amd64", "small", "", "", ()), "")
        self.assertEqual(lanes.shell_label("amd64", "standard", self.S, "acme-shell-any", ("acme-shell-small",)), "acme-shell")

    def test_projects_yml_says_the_size(self):
        text = REGISTRY.format(open_arch="amd64").replace("    arch: amd64\n", "    arch: amd64\n    sandbox: small\n", 1)
        reg = projects.parse(text)
        sizes = {p.name: p.sandbox for p in reg.projects}
        self.assertIn("small", sizes.values())
        self.assertEqual(lanes.of(fx.cfg(), AMD64, reg).sandbox([n for n, v in sizes.items() if v == "small"][0]), "small")
        self.assertEqual(lanes.of(fx.cfg(), AMD64, reg).sandbox("not-listed"), "standard")
        with self.assertRaises(projects.ProjectsError):
            projects.parse(REGISTRY.format(open_arch="amd64").replace("    arch: amd64\n", "    arch: amd64\n    sandbox: huge\n", 1))


class WorkCheck(WorkBase):
    """A work run's own check of its lane (scripts/work.py `in_scope`)."""

    def check(self, runner, value=AMD64, reg=None, name="app"):
        self.gh.repos = [fx.repo(name)]
        inputs = dict(NEW, repo=name, runner=runner)
        said = []
        with mock.patch.dict(os.environ, {lanes.ENV: value}), mock.patch.object(lanes.projects_mod, "load", lambda path=None: reg or registry()), \
                mock.patch.object(work.runtime, "summary", said.append):
            try:
                work.in_scope(fx.cfg(), self.gh, inputs)
                code = 0
            except SystemExit as stop:
                code = stop.code
        return code, "".join(said)

    def test_an_amd64_repository_on_the_wide_lane_stops(self):
        code, _ = self.check("acme-lab")
        self.assertEqual(code, 1)

    def test_an_amd64_repository_on_the_amd64_lane_says_why(self):
        code, said = self.check(AMD64)
        self.assertEqual(code, 0)
        self.assertIn("Held to amd64: `app` is `arch: amd64` in projects.yml", said)

    def test_an_any_repository_takes_either(self):
        self.assertEqual(self.check("acme-lab", name="web"), (0, ""))
        self.assertEqual(self.check(AMD64, name="web"), (0, ""))

    def test_unset_is_todays_check(self):
        self.assertEqual(self.check("acme-lab", value=""), (0, ""))
        # The amd64 lane is only ever narrower: a run started while the
        # variable was set goes on after it was removed.
        self.assertEqual(self.check(AMD64, value="")[0], 0)
        self.assertEqual(self.check("ubuntu-latest", value="")[0], 1)

    def test_the_inputs_accept_the_amd64_lane(self):
        self.env(IN_RUNNER=AMD64, IN_REVIEW_RUNNER=AMD64)
        inputs = work.read_inputs(fx.cfg(), 2)
        self.assertEqual((inputs["runner"], inputs["review_runner"]), (AMD64, AMD64))
        self.env(IN_RUNNER="acme-lab-arm64")
        with self.assertRaises(SystemExit):
            work.read_inputs(fx.cfg(), 2)


def arch_github(amd64=AMD64, runs=(), any_=("web",)):
    return {"control_repo": fx.CONTROL, "arch": {"lane": "acme-lab", "amd64": amd64, "any": list(any_), "unread": ""}, "arch_runs": list(runs)}


def arch_run(repo, labels, run_id=1, workflow="Work", created="2026-11-27T19:00:00Z", runner="acme-lab-abcde-runner-fghij"):
    jobs = [{"name": "Prepare", "labels": [labels], "runner_name": runner}, {"name": "Agent", "labels": ["acme-lab-shell"], "runner_name": ""},
            {"name": "Verify", "labels": [labels], "runner_name": runner}]
    return {"repo": repo, "run_id": run_id, "workflow": workflow, "url": f"https://github.com/acme/control/actions/runs/{run_id}", "created_at": created, "jobs": jobs}


class Doctor(unittest.TestCase):
    def test_a_run_on_the_wrong_lane_is_reported_in_plain_words(self):
        (finding,) = doctor.check_arch(arch_github(runs=[arch_run("app", "acme-lab")]))
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo), ("arch:app", "arch", "ticket", fx.CONTROL))
        self.assertEqual(finding.summary, "1 work run(s) of `app` asked for `acme-lab`, the lane that may run on arm64, but `app` is `arch: amd64` in "
                                          "projects.yml: they belong on `acme-lab-amd64` (amd64 machines only).")
        self.assertIn("Prepare, Verify on runner `acme-lab-abcde-runner-fghij`", finding.evidence[1])
        self.assertIn("set `arch: any`", finding.ticket_body)

    def test_right_lanes_and_any_repositories_are_not(self):
        runs = [arch_run("app", AMD64, 1), arch_run("web", "acme-lab", 2), arch_run("web", AMD64, 3)]
        self.assertEqual(doctor.check_arch(arch_github(runs=runs)), [])

    def test_nothing_is_compared_while_the_variable_is_unset(self):
        self.assertEqual(doctor.check_arch(arch_github(amd64="", runs=[arch_run("app", "acme-lab")])), [])
        self.assertEqual(doctor.check_arch({}), [])

    def test_runs_from_before_the_switch_are_left_out(self):
        runs = [arch_run("app", "acme-lab", 1, created="2026-11-27T17:00:00Z"), arch_run("app", AMD64, 2, created="2026-11-27T18:00:00Z")]
        self.assertEqual(doctor.check_arch(arch_github(runs=runs)), [])
        late = arch_run("app", "acme-lab", 3, workflow="Review", created="2026-11-27T19:00:00Z")
        (finding,) = doctor.check_arch(arch_github(runs=runs + [late]))
        self.assertTrue(finding.summary.startswith("1 review run(s) of `app`"))

    def test_it_is_one_of_the_doctors_checks(self):
        self.assertIn("arch", schedules.DOCTOR_CHECKS)
        self.assertIn(("arch", doctor.check_arch), doctor.CHECKS)


class DoctorCollection(unittest.TestCase):
    def setUp(self):
        from test_doctor_schedule import FakeApi
        self.api = FakeApi()
        self.api.pages[f"repos/acme/{fx.CONTROL}/actions/runs"] = [
            {"id": 5, "name": "Work", "path": ".github/workflows/work.yml", "display_title": "work app#7 new a1", "status": "completed",
             "conclusion": "success", "created_at": "2026-11-27T19:00:00Z", "html_url": "r5"},
            {"id": 6, "name": "Tick", "path": ".github/workflows/tick.yml", "display_title": "Tick", "status": "completed", "conclusion": "success",
             "created_at": "2026-11-27T19:00:00Z", "html_url": "r6"}]
        self.api.pages[f"repos/acme/{fx.CONTROL}/actions/runs/5/jobs"] = [
            {"id": 51, "name": "Prepare", "labels": ["acme-lab"], "runner_name": "acme-lab-abcde-runner-fghij"}]

    def collect(self, value):
        given = lanes.of(fx.cfg(), value, registry())
        return doctor_steps.Collector(self.api, "acme", [], fx.NOW, control_repo=fx.CONTROL, lanes=given).collect()

    def test_unset_reads_nothing_more(self):
        data = self.collect("")
        self.assertEqual((data["arch"]["amd64"], data["arch_runs"]), ("", []))
        # Nothing of the arch check's: the control repository's ledger issues
        # are the same_family check's, and the tick's and the heartbeat's
        # runs the tick_gaps check's (agents docs/shift-doctor.md).
        # And the runs listed by their status, the ghost_runs check's, and the
        # workflows' states the planner_stopped check's. And the last commit of
        # each path a decision record in force cites, the decision_records
        # check's (doctor.py `decision_records`, from this checkout's
        # docs/decisions): read since a record first cited code (20261216-210831).
        # And the newest weekly run with the clock ahead, the clock_ahead check's (docs/clock-ahead.md).
        theirs = (f"{fx.CONTROL}/issues", f"{fx.CONTROL}/actions/workflows/tick.yml/runs", f"{fx.CONTROL}/actions/workflows/heartbeat.yml/runs",
                  f"{fx.CONTROL}/actions/workflows/clock-ahead.yml/runs",
                  f"{fx.CONTROL}/actions/workflows/work.yml/runs",      # the failed ones, the early_deaths check's
                  f"{fx.CONTROL}/actions/runs", f"{fx.CONTROL}/actions/workflows", f"{fx.CONTROL}/commits")
        self.assertFalse([path for path in self.api.asked if fx.CONTROL in path and not path.endswith(theirs)])
        self.assertEqual(doctor.check_arch(data), [])

    def test_set_reads_the_work_and_review_runs(self):
        data = self.collect(AMD64)
        self.assertEqual([(r["repo"], r["run_id"]) for r in data["arch_runs"]], [("app", 5)])
        self.assertEqual(data["arch"]["any"], ["web"])
        (finding,) = doctor.check_arch(data)
        self.assertEqual(finding.key, "arch:app")


if __name__ == "__main__":
    unittest.main()
