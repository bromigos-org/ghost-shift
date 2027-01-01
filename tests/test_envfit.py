"""What a ticket needs of its lane (agentlib/envfit.py;
docs/how-it-works.md, "What a ticket needs of its lane"): the needs a text
says and a stop shows, the planner holding such a ticket off the shell and
never restarting it on the same lane, out of memory going one size up,
business.yml's `environment`, and the shift doctor's `lane_needs` check."""

import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import config, doctor, envfit, feed, planner

# brodec #579's stop, 2 Dec 2026, as work.py posted it.
BRODEC_579 = (envfit.STOP_HEADING + "\n\n> The `site-desktop` job could not run on this agent machine, so nothing was re-shot or committed. "
              "`desktop/tools/render.sh` builds `brodec-desktop`, whose `livekit` dependency pulls in `webrtc-sys v0.3.51`; its build script "
              "downloads a prebuilt libwebrtc from `https://github.com/livekit/rust-sdks/releases/download/...`, and this lane's egress proxy "
              "refuses github.com (`failed to download webrtc: 403 Forbidden`, webrtc-sys-0.3.51/build.rs:113).\n> The re-shoot needs a machine "
              "that can reach GitHub release downloads.")


def env_cfg(**block):
    """The fixture business with an `environment:` block."""
    lines = []
    for key, value in block.items():
        lines.append(f"  {key}: " + ("[" + ", ".join(value) + "]" if isinstance(value, list) else (value if isinstance(value, str) else str(value))))
    return config.parse(fx.BUSINESS.rstrip("\n") + "\nenvironment:\n" + "\n".join(lines) + "\n")


def plan(gh, cfg=None, accounts=2):
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, accounts, ())


def works(p):
    return [a for a in p["actions"] if a["type"] == "work"]


def waits(p, number):
    return [w for w in p["waiting"] if w.get("number") == number]


class Needs(unittest.TestCase):
    def test_a_text_says_what_it_needs(self):
        self.assertEqual(envfit.text_needs("Fix the parser", "It crashes."), set())
        self.assertEqual(envfit.text_needs("Train it", "Do it.\n\nneeds: gpu, device, nonsense"), {"gpu", "device"})
        self.assertEqual(envfit.text_needs("x", "y", labels=["needs:github_downloads", "needs:wings", "bug"]), {"github_downloads"})
        self.assertEqual(envfit.text_needs("x", "Fetch https://github.com/livekit/rust-sdks/releases/download/v1/webrtc.zip"), {"github_downloads"})
        self.assertEqual(envfit.text_needs("Check it on a real phone", "adb install the build"), {"device"})
        self.assertEqual(envfit.text_needs("Say a GPU is optional", "The page mentions GPU support."), set(), "a mention in passing holds nothing")
        self.assertEqual(envfit.text_needs("Render the ship", "The final needs a GPU."), set(), "the broker renders on the lab's GPUs")
        self.assertEqual(envfit.text_needs("Badge the models", "Say which packs need GPU memory."), set())
        self.assertEqual(envfit.text_needs("Port the kernel", "The benchmark needs CUDA."), {"gpu"})

    def test_a_stop_says_what_the_machine_lacked(self):
        need, why = envfit.stop_need(BRODEC_579)
        self.assertEqual(need, "github_downloads")
        self.assertIn("403 Forbidden", why)
        self.assertEqual(envfit.stop_need(envfit.STOP_HEADING + "\n\n> pnpm: command not found, so the tests could not run.")[0], "tool")
        self.assertEqual(envfit.stop_need(envfit.STOP_HEADING + "\n\n> The build was killed: exit code 137, out of memory.")[0], "memory")
        self.assertEqual(envfit.stop_need(envfit.STOP_HEADING + "\n\n> curl: could not resolve host registry.example.org")[0], "network")
        self.assertIsNone(envfit.stop_need(envfit.STOP_HEADING + "\n\n> The issue asks for two things that contradict each other."))


class Config(unittest.TestCase):
    def test_the_default_and_the_block(self):
        self.assertEqual(fx.cfg().environment_lacks, envfit.DEFAULT_LACKS)
        self.assertIsNone(fx.cfg().environment_fixed_since)
        cfg = env_cfg(lacks=["gpu"], fixed_since="2026-11-27T18:00:00Z")
        self.assertEqual((cfg.environment_lacks, cfg.environment_fixed_since), (("gpu",), datetime(2026, 11, 27, 18, tzinfo=timezone.utc)))
        for bad in ({"lacks": ["wings"]}, {"lacks": "gpu"}, {"fixed_since": "yesterday"}, {"fixed_since": "2026-11-27T18:00:00"}, {"other": 1}):
            with self.assertRaises(config.ConfigError, msg=bad):
                env_cfg(**bad)



class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def stopped(self, text=BRODEC_579, at=None, title="Fix the parser"):
        self.gh.add_issue("app", 7)
        self.gh.items["app"][-1]["title"] = title
        self.gh.run_ledger(fx.started("app", 7, at=fx.ago(minutes=50)))
        self.gh.comment_map[("app", 7)] = [fx.comment(text, user=fx.BOT, at=at or fx.ago(minutes=20))]

    def test_a_ticket_that_needs_what_the_shell_lacks_is_not_started(self):
        self.gh.add_issue("app", 7)
        self.gh.items["app"][-1]["body"] = "Benchmark the model.\n\nneeds: gpu"
        p = plan(self.gh)
        self.assertEqual(works(p), [])
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], "needs-lane")
        self.assertIn("a GPU", wait["why"])
        self.assertIn("the shift doctor files the lab's fix", wait["why"])
        self.assertEqual(len(works(plan(self.gh, cfg=env_cfg(lacks=["device"])))), 1, "a lane that has a GPU starts it")

    def test_after_a_stop_on_its_machine_never_the_same_lane_again(self):
        self.stopped()
        p = plan(self.gh)
        self.assertEqual(works(p), [], "no second run on a shell whose egress refused it")
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], "needs-lane")
        self.assertIn("its last run stopped on its machine", wait["why"])
        self.assertIn("403 Forbidden", wait["why"])

    def test_a_refused_github_address_still_holds_when_downloads_are_not_listed(self):
        self.stopped()
        (wait,) = waits(plan(self.gh, cfg=env_cfg(lacks=["gpu", "device"])), 7)
        self.assertEqual(wait["kind"], "needs-lane")
        self.assertIn("a GitHub address the shell's egress refuses", wait["why"])

    def test_once_the_lab_changed_the_shell_it_starts_again_by_itself(self):
        self.stopped()
        cfg = env_cfg(fixed_since=(NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(len(works(plan(self.gh, cfg=cfg))), 1)

    def test_a_reason_that_is_not_the_machine_is_started_as_before(self):
        self.stopped(text=envfit.STOP_HEADING + "\n\n> The issue asks for two things that contradict each other.")
        self.assertEqual(len(works(plan(self.gh))), 1)

    def test_out_of_memory_goes_one_size_up_once(self):
        self.stopped(text=envfit.STOP_HEADING + "\n\n> The test run was killed: exit code 137, out of memory.")
        (work,) = works(plan(self.gh))
        self.assertEqual(work.get("sandbox"), "large")

    def test_a_reshoot_goes_to_the_repositorys_ci_when_it_has_the_workflow(self):
        self.stopped(title="Media doctor: app: re-shoot 2 picture(s) of `desktop-board`")
        self.gh.contents[("app", "main", ".github/workflows/media-reshoot.yml")] = "name: media re-shoot\n"
        (wait,) = waits(plan(self.gh), 7)
        self.assertIn("media-reshoot workflow makes it in CI", wait["why"])

    def test_the_card_says_it_needs_another_lane(self):
        rule = next(r for r in feed.WAIT_RULES if r[0] == "needs-lane")
        self.assertEqual((rule[2], rule[3]), ("waiting", "Needs another lane"))


class LaneNeedsCheck(unittest.TestCase):
    def stop(self, repo, issue, need, why="egress refused github.com (403 Forbidden)"):
        return {"repo": repo, "issue": issue, "need": need, "why": why, "at": "2026-12-02T20:00:00Z", "title": "t"}

    def test_one_ticket_per_need_for_the_lab_with_the_stops_as_evidence(self):
        data = {"lab_repo": "infra", "agent_stops": [self.stop("brodec", n, "github_downloads") for n in (558, 559, 579)]
                + [self.stop("app", 3, "tool", "pnpm: command not found"), self.stop("app", 4, "memory", "out of memory")]}
        found = {f.key: f for f in doctor.check_lane_needs(data)}
        self.assertEqual(sorted(found), ["lane_needs:github_downloads", "lane_needs:tool"], "memory goes one size up by itself")
        github = found["lane_needs:github_downloads"]
        self.assertEqual((github.action, github.repo, github.facts), ("ticket", "infra", {"need": "github_downloads"}))
        self.assertIn("brodec#558, brodec#559, brodec#579", github.summary)
        self.assertIn("environment.fixed_since", github.ticket_body)
        self.assertEqual(github.fingerprint, doctor.check_lane_needs({"lab_repo": "infra", "agent_stops": [self.stop("x", 1, "github_downloads")]})[0].fingerprint,
                         "one ticket per need while the stops go on")
        self.assertEqual(doctor.check_lane_needs({"agent_stops": [self.stop("x", 1, "tool")]})[0].action, "none", "no lab repository: reported only")

    def test_one_ticket_per_missing_program(self):
        data = {"lab_repo": "infra", "agent_stops": [self.stop("app", 3, "tool", "pnpm: command not found", ) | {"tool": "pnpm"},
                                                     self.stop("brodec", 9, "tool", "`flutter` is not installed") | {"tool": "flutter"},
                                                     self.stop("brodec", 10, "tool", "flutter: command not found") | {"tool": "flutter"},
                                                     self.stop("x", 1, "tool", "a tool is missing")]}
        found = {f.key: f for f in doctor.check_lane_needs(data)}
        self.assertEqual(sorted(found), ["lane_needs:tool", "lane_needs:tool:flutter", "lane_needs:tool:pnpm"])
        flutter = found["lane_needs:tool:flutter"]
        self.assertEqual(flutter.facts, {"need": "tool", "tool": "flutter"})
        self.assertIn("lacks `flutter`: 2 ticket(s)", flutter.title)
        self.assertIn("images/agent-shell", flutter.ticket_body)

    def test_the_stop_names_its_program(self):
        for text, tool in (("pnpm: command not found, so the tests could not run.", "pnpm"),
                           ("bash: helm: command not found", "helm"),
                           ("`promtool` is not installed on this shell", "promtool"),
                           ("there is no `flutter` in the sandbox", "flutter"),
                           ("/opt/x/bin/thing: command not found", ""),
                           ("The issue asks for two things that contradict each other.", "")):
            with self.subTest(text=text):
                self.assertEqual(envfit.stop_tool(envfit.STOP_HEADING + "\n\n> " + text), tool)

    def test_it_is_a_doctor_check(self):
        from agentlib import schedules
        self.assertIn("lane_needs", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
