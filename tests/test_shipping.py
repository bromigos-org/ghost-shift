"""Shipping (docs/plane.md, "Shipping"): a merged change waits
for the lab pin, the roll-out, the publish or its Done-when check, and is
Done only once it runs where its repository's release flow puts it and its
Done when holds there (agentlib/shipping.py); projects.yml's `lab_charts`;
the tracker update's `shipping` label."""

import os
import re
import sys
import unittest
import unittest.mock
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import planner, projects, shipping, trackers  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

MERGED = "2026-12-01T10:00:00Z"
SHA = "a" * 40
PIN_OLD, PIN_NEW = "b" * 40, "c" * 40

REGISTRY = projects.parse("""\
projects:
  app:
    status: active
    about: "The company's web app, in TypeScript."
    visibility: private
    healthy: [ci-green]
    release_by: coordinator
    release_flow: "A v* tag on main runs release.yml."
    shipped_by: release
    lab_charts:
      app-api: ["api/**", "go.sum"]
  site:
    status: active
    about: "The company's website, deployed on every push."
    visibility: private
    healthy: [ci-green]
    release_by: workflow
    release_flow: "deploy.yml deploys every push to main."
    shipped_by: deploy
    deploy_workflow: deploy.yml
  hq:
    status: active
    about: "An app shipped by release, with a site deployed on every merge."
    visibility: private
    healthy: [ci-green]
    release_by: coordinator
    release_flow: "A v* tag on main runs release.yml; deploy-web.yml deploys the site."
    shipped_by: release
    deployed_paths:
      deploy-web.yml: ["site/**"]
  tool:
    status: active
    about: "A tool that runs from its default branch."
    visibility: private
    healthy: [ci-green]
  infra:
    status: active
    about: "The lab as code, applied by GitOps."
    visibility: private
    healthy: [ci-green]
""")


class Ask:
    """What `stage` asks, answered by the test."""

    def __init__(self, pins=None, contains=(), lately=(), released=False, deployed=False, checks=None, page=200, refusal="", verify=("", ""),
                 minutes=600):
        self._verify, self._minutes = verify, minutes
        self._pins, self._contains, self._lately = pins or {}, set(contains), set(lately)
        self._released, self._deployed, self._checks, self._page, self._refusal = released, deployed, checks, page, refusal
        self.asked = []

    def pins(self, chart):
        self.asked.append(("pins", chart))
        return self._pins.get(chart, [])

    def contains(self, pin):
        return pin in self._contains

    sha = SHA
    _running = None
    _source = "app-api-image"

    def pinned_lately(self, chart):
        return chart in self._lately

    def pin_commit(self, chart):
        return ("d" * 40, "2026-12-01T11:00:00Z") if self._pins.get(chart) else None

    def digest(self, chart):
        return "sha256:" + "e" * 64

    def source_of(self, chart):
        return self._source

    def running(self, source, since):
        # By default the lab's running check saw the pin run, unless the chart is "lately" pinned (still rolling).
        if self._running is not None:
            return self._running
        return ("pending", "rolling: 1 of 2 pods", "f" * 40) if self._lately else ("success", "lead/lead: runs the pin", "f" * 40)

    def released(self, merged_at):
        return self._released

    def deployed(self, workflow, merged_at):
        return self._deployed

    def checks(self):
        if self._checks is None:
            raise shipping.Later("not read")
        return self._checks

    def head_checks(self):
        return getattr(self, "_head", [])

    def page_refusal(self, url):
        return self._refusal

    def page(self, url):
        return self._page

    def lab_verify(self):
        return self._verify

    def minutes_since(self, when):
        return self._minutes


def run(name, files=("src/x.py",), done_when="", ask=None, lab="infra"):
    return shipping.stage(REGISTRY.get(name), lab, list(files), MERGED, done_when, ask or Ask())


def green(name="test"):
    return {"name": name, "status": "completed", "conclusion": "success"}


class Liveness(unittest.TestCase):
    def test_code_that_runs_from_its_default_branch_is_live_at_the_merge(self):
        found = run("tool")
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))
        self.assertIn("its default branch since the merge", found.why)

    def test_a_lab_merge_from_before_the_lab_verified_is_live_at_the_merge(self):
        # No `lab/verify` two hours after the merge (before the workflow, or a run that never came): the old rule.
        self.assertEqual(run("infra").step, "live")
        self.assertIn("GitOps", run("infra").why)
        self.assertIn("no lab/verify for it", run("infra").why)


class LabVerify(unittest.TestCase):
    """ticket 415: a merge to the lab repository is live once the lab verified it
    after Argo CD synced it (lab-infra .github/workflows/lab-verify.yml)."""

    def test_it_waits_for_the_sync_and_the_verification(self):
        found = run("infra", ask=Ask(minutes=5))
        self.assertEqual((found.step, found.check), ("roll", ""))
        self.assertIn("waits for Argo CD to sync it and for the lab to verify it (infra's lab/verify)", found.why)
        found = run("infra", ask=Ask(verify=("pending", "waits for Argo CD: lab-pins (OutOfSync, Healthy)")))
        self.assertEqual(found.step, "roll")
        self.assertIn("lab/verify pending: waits for Argo CD: lab-pins", found.why)
        self.assertIn("Shipping, waiting for the roll-out", shipping.words("infra#5", found))
        found = run("infra", ask=Ask(verify=("error", "Argo CD has not synced lab-pins (Synced, Degraded)")))
        self.assertEqual(found.step, "roll")

    def test_a_word_the_lab_stopped_looking_at_is_not_waited_for(self):
        """2026-12-16: lab-infra#1196's lab/verify said `error` (neo4j out of sync for days by
        design), the lab looks back 24 hours only, and the change sat at the roll-out for good."""
        said = "Argo CD has not synced neo4j (OutOfSync, Progressing)"
        before = shipping.VERIFY_LOOKBACK_MINUTES - 1
        self.assertEqual(run("infra", ask=Ask(verify=("error", said), minutes=before)).step, "roll")
        for state in ("error", "pending"):
            found = run("infra", ask=Ask(verify=(state, said), minutes=shipping.VERIFY_LOOKBACK_MINUTES))
            self.assertEqual((found.step, found.check), ("live", "not_checkable"), state)
            self.assertIn(f"the lab stopped verifying it at lab/verify {state} ({said})", found.why)
        # Its Done when still holds as for any change.
        found = run("infra", done_when="Done when tests/test_x.py passes.",
                    ask=Ask(verify=("error", said), minutes=shipping.VERIFY_LOOKBACK_MINUTES,
                            checks=[{"name": "validate", "status": "completed", "conclusion": "failure"}]))
        self.assertEqual((found.step, found.check), ("check", "failed"))
        # A failure is final at once, whatever its age.
        self.assertEqual(run("infra", ask=Ask(verify=("failure", "check failed"), minutes=10 ** 5)).step, "check")

    def test_verified_is_live(self):
        found = run("infra", done_when="Done when `kubectl -n web rollout status deploy/api` finishes.",
                    ask=Ask(verify=("success", "Argo CD synced web; 1 check(s) from its Done when passed")))
        self.assertEqual((found.step, found.check), ("live", "passed"))
        self.assertIn("Argo CD synced it and the lab verified it", found.why)
        self.assertEqual(found.check_words, "the lab's verification: Argo CD synced web; 1 check(s) from its Done when passed")
        found = run("infra", ask=Ask(verify=("success", "it touches no Argo CD application; no Done when to check, liveness alone decides")))
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))
        self.assertTrue(shipping.words("infra#5", found).startswith("Done: infra#5 is live"))

    def test_a_failed_verification_is_filed_on_the_item(self):
        found = run("infra", ask=Ask(verify=("failure", "check failed, pod_ready failed: 1 of 2 pods in web matching app=api Ready")))
        self.assertEqual((found.step, found.check), ("check", "failed"))
        said = shipping.words("infra#5", found)
        self.assertIn("the lab's verification failed (lab/verify: check failed, pod_ready failed: 1 of 2 pods", said)

    def test_the_engine_s_own_check_still_holds(self):
        # The lab verified it, but the Done when names a test that failed on the merge commit.
        found = run("infra", done_when="Done when tests/test_x.py passes.",
                    ask=Ask(verify=("success", "Argo CD synced web; no Done when to check, liveness alone decides"),
                            checks=[{"name": "validate", "status": "completed", "conclusion": "failure"}]))
        self.assertEqual((found.step, found.check), ("check", "failed"))

    def test_only_the_lab_s_own_workflow_counts(self):
        run_url = "https://github.com/acme/infra/actions/runs/123"
        bot = {"login": "github-actions[bot]"}
        rows = [{"context": "lab/verify", "state": "success", "description": "forged", "creator": {"login": "someone"}, "target_url": run_url},
                {"context": "lab/verify", "state": "success", "description": "elsewhere", "creator": bot,
                 "target_url": "https://github.com/acme/other/actions/runs/1"},
                {"context": "lab/running", "state": "success", "description": "x", "creator": bot, "target_url": run_url},
                {"context": "lab/verify", "state": "failure", "description": "check   failed", "creator": bot, "target_url": run_url},
                {"context": "lab/verify", "state": "pending", "description": "older", "creator": bot, "target_url": run_url}]
        self.assertEqual(shipping.lab_verified(rows, "acme", "infra"), ("failure", "check failed"))
        self.assertEqual(shipping.lab_verified(rows[:3], "acme", "infra"), ("", ""))
        self.assertEqual(shipping.lab_verified(None, "acme", "infra"), ("", ""))

    def test_at_the_forge_only_the_account_brokers_word_counts(self):
        """There a job's own token sets any status, and the engine's account has another name here."""
        row = lambda state, by, who="acme-agent[bot]", context="lab/verify": {"context": context, "state": state, "description": "d", "creator": {"login": who}, "target_url": None, "by_engine": by}  # noqa: E731
        self.assertEqual(shipping.lab_verified([row("failure", False, "github-actions[bot]"), row("success", True), row("failure", True)], "acme", "infra"), ("success", "d"))
        self.assertEqual(shipping.lab_verified([row("success", False), row("success", False, "github-actions[bot]")], "acme", "infra"), ("", ""))
        for by, state in ((True, "success"), (False, "")):
            class There(Gh):
                def commit_statuses(self, org, repo, sha, by=by):
                    return [row("success", by, "github-actions[bot]", "lab/running/app-api-image")]
            now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
            ask = shipping.GitHubAsk(There(), "acme", "app", {"merge_commit_sha": SHA}, "infra", now, shipping.Budget(20), {})
            self.assertEqual(ask.running("app-api-image", "2026-12-01T11:00:00Z")[0], state)

    def test_read_from_github_once(self):
        class Statuses:
            calls = 0

            def commit_statuses(self, org, repo, sha):
                Statuses.calls += 1
                return [{"context": "lab/verify", "state": "success", "description": "ok", "creator": {"login": "github-actions[bot]"},
                         "target_url": f"https://github.com/acme/{repo}/actions/runs/9"}]
        now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
        ask = shipping.GitHubAsk(Statuses(), "acme", "infra", {"merge_commit_sha": SHA}, "infra", now, shipping.Budget(5), {})
        self.assertEqual(ask.lab_verify(), ("success", "ok"))
        self.assertEqual(ask.lab_verify(), ("success", "ok"))
        self.assertEqual(Statuses.calls, 1)
        self.assertEqual(ask.minutes_since(MERGED), 30.0)
        with self.assertRaises(shipping.Later):
            shipping.GitHubAsk(Statuses(), "acme", "infra", {}, "infra", now, shipping.Budget(5), {}).lab_verify()

    def test_a_release_waits_for_the_publish(self):
        found = run("app", files=["web/page.ts"])
        self.assertEqual((found.step, found.check), ("publish", ""))
        self.assertIn("published app release", found.why)
        self.assertEqual(run("app", files=["web/page.ts"], ask=Ask(released=True)).step, "live")

    def test_a_deploy_waits_for_its_workflow(self):
        found = run("site")
        self.assertEqual(found.step, "roll")
        self.assertIn("deploy.yml", found.why)
        self.assertEqual(run("site", ask=Ask(deployed=True)).step, "live")

    def test_paths_a_workflow_deploys_wait_for_it_not_the_release(self):
        """2026-12-16: brodec ships by release, but brodec.ai deploys on every merge; its site
        changes (brodec#990, #1007) waited at the publish for the next app release."""
        found = run("hq", files=["site/page.tsx"])
        self.assertEqual(found.step, "roll")
        self.assertIn("waits for deploy-web.yml to deploy it", found.why)
        found = run("hq", files=["site/page.tsx"], ask=Ask(deployed=True))
        self.assertEqual(found.step, "live")
        self.assertIn("deploy-web.yml's deploy", found.why)
        # The rest of the change still waits for the release.
        self.assertEqual(run("hq", files=["site/page.tsx", "lib/app.dart"], ask=Ask(deployed=True)).step, "publish")
        self.assertEqual(run("hq", files=["lib/app.dart"]).step, "publish")
        self.assertEqual(run("hq", files=[]).step, "publish")

    def test_an_image_waits_for_the_pin_then_the_roll(self):
        files = ["api/server.go"]
        self.assertEqual(run("app", files, ask=Ask()).step, "pin")                       # the chart pins nothing by commit
        found = run("app", files, ask=Ask(pins={"app-api": [PIN_OLD]}))
        self.assertEqual(found.step, "pin")
        self.assertIn("pin app-api at or after its merge", found.why)
        found = run("app", files, ask=Ask(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW], lately=["app-api"]))
        self.assertEqual(found.step, "roll")
        # The image alone: the release does not hold it back.
        found = run("app", files, ask=Ask(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW]))
        self.assertEqual(found.step, "live")
        self.assertIn("the lab's app-api", found.why)

    def test_live_only_from_the_whole_chain(self):
        """P2-3 (field research idea 7): merge, then the pin, then the digest the lab runs, then the check."""
        files = ["api/server.go"]
        ask = Ask(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW])
        found = run("app", files, ask=ask)
        self.assertEqual(found.step, "live")
        links = dict(found.chain)
        self.assertEqual(links["merge"], SHA)
        self.assertIn(f"pins sha-{PIN_NEW[:12]}@sha256:{'e' * 64}", links["pin:app-api"])
        self.assertIn("lab/running/app-api-image success on infra@ffffffffffff", links["running:app-api"])
        self.assertEqual(links["check"], "not_checkable")
        self.assertIn("The record:\n- merge: " + SHA, shipping.words("app#5", found))
        ask._running = ("", "", "")
        found = run("app", files, ask=ask)
        self.assertEqual(found.step, "roll", "a pin with no running proof is never live, however old")
        self.assertIn("no lab/running/app-api-image since the pin", found.why)
        self.assertNotIn("running:app-api", dict(found.chain))
        ask._running = ("failure", "failing: crash-looped", "f" * 40)
        self.assertIn("lab/running/app-api-image failure: failing: crash-looped", run("app", files, ask=ask).why)
        ask._running, ask._source = None, ""
        found = run("app", files, ask=ask)
        self.assertEqual(found.step, "roll")
        self.assertIn("no pins/sources.yaml source", found.why)

    def test_a_chain_without_its_merge_commit_is_not_live(self):
        ask = Ask(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW])
        ask.sha = ""
        found = run("app", ["api/server.go"], ask=ask)
        self.assertEqual(found.step, "roll")
        self.assertIn("chain", found.why)

    def test_the_sources_file_names_each_values_files_source(self):
        text = ("sources:\n  - name: agent-lead\n    image: x\n    pins:\n      - {file: helm/lead/values.yaml, style: pair}\n"
                "  - name: agent-broker\n    pins:\n      - {file: helm/agent-broker/values.yaml, style: pair}\n"
                "      - {file: helm/agent-broker/values-sandbox.yaml, style: pair}\n"
                "  - name: other\n    pins: [{file: helm/lead/values.yaml, style: ref}]\n")
        self.assertEqual(shipping.sources_pinning(text), {"helm/lead/values.yaml": ("agent-lead", "other"), "helm/agent-broker/values.yaml": ("agent-broker",),
                                                          "helm/agent-broker/values-sandbox.yaml": ("agent-broker",)},
                         "a file two sources pin names both, in the file's order")

    def test_a_chart_two_images_run_waits_for_both(self):
        """2026-12-16: helm/brodec-vector pins the vector bridge and the wake relay; with both
        sources named, a change to it waited at the roll-out for good ("no pins/sources.yaml source")."""
        files = ["api/server.go"]

        class Two(Ask):
            said = {"bridge": ("success", "bridge: 1 of 1 ready on the pin", "f" * 40), "wake": ("success", "wake: 1 of 1 ready", "f" * 40)}

            def sources_of(self, chart):
                return ["bridge", "wake"]

            def running(self, source, since):
                return self.said[source]
        ask = Two(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW])
        found = run("app", files, ask=ask)
        self.assertEqual(found.step, "live")
        self.assertEqual(dict(found.chain)["running:app-api"],
                         f"lab/running/bridge success on infra@{'f' * 12}: bridge: 1 of 1 ready on the pin; lab/running/wake success on infra@{'f' * 12}: wake: 1 of 1 ready")
        ask.said = dict(ask.said, wake=("failure", "wake: crash-looped", "f" * 40))
        found = run("app", files, ask=ask)
        self.assertEqual(found.step, "roll")
        self.assertIn("lab/running/wake failure: wake: crash-looped", found.why)

    def test_the_lab_s_sources_file_from_github(self):
        gh = Gh()
        gh.values["pins/sources.yaml"] = ("sources:\n  - name: bridge\n    pins: [{file: helm/app-api/values.yaml, style: pair}]\n"
                                          "  - name: wake\n    pins: [{file: helm/app-api/values.yaml, style: pair}]\n")
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        ask = shipping.GitHubAsk(gh, "acme", "app", {"merge_commit_sha": SHA}, "infra", now, shipping.Budget(20), {})
        self.assertEqual(ask.sources_of("app-api"), ["bridge", "wake"])
        self.assertEqual(ask.source_of("app-api"), "")
        self.assertEqual(ask.sources_of("other"), [])

    def test_an_image_and_the_rest_wait_for_both(self):
        files = ["api/server.go", "web/page.ts"]
        ask = Ask(pins={"app-api": [PIN_NEW]}, contains=[PIN_NEW])
        self.assertEqual(run("app", files, ask=ask).step, "publish")
        ask._released = True
        self.assertEqual(run("app", files, ask=ask).step, "live")

    def test_charts(self):
        charts = REGISTRY.get("app").lab_charts
        self.assertEqual(shipping.charts_touched(charts, ["go.sum", "web/x"]), ["app-api"])
        self.assertTrue(shipping.outside_charts(charts, ["go.sum", "web/x"]))
        self.assertFalse(shipping.outside_charts(charts, ["api/a/b.go"]))
        self.assertTrue(shipping.outside_charts(charts, []))

    def test_without_a_lab_no_chart_is_asked(self):
        ask = Ask()
        self.assertEqual(run("app", ["api/server.go"], ask=ask, lab="").step, "publish")
        self.assertEqual(ask.asked, [])


class DoneWhen(unittest.TestCase):
    def test_what_it_names(self):
        for text, kind in {
            "Done when `python3 -m unittest tests.test_parser` passes.": ("test", "python3 -m unittest tests.test_parser"),
            "Done when tests/test_parser.py covers empty input.": ("test", "tests/test_parser.py"),
            "Done when test_empty_input passes on main.": ("test", "test_empty_input"),
            "Done when https://example.com/status shows the new version.": ("page", "https://example.com/status"),
            "Done when `kubectl get pods -n web` lists two pods.": ("command", "kubectl get pods -n web"),
            "Done when the founders like it.": ("", "it names no test, page or command"),
            "": ("", "the ticket has no Done when"),
        }.items():
            self.assertEqual(shipping.check_kind(text), kind, text)

    def test_read_from_the_body(self):
        body = "It crashes.\n\nDone when tests/test_parser.py passes.\n\n---\nFiled for a ghost from Plane."
        self.assertEqual(shipping.done_when_of(body), "tests/test_parser.py passes.")

    def test_a_test_must_pass_on_the_merge_commit(self):
        when = "Done when tests/test_parser.py passes."
        found = run("tool", done_when=when, ask=Ask(checks=[green(), green("lint")]))
        self.assertEqual((found.step, found.check), ("live", "passed"))
        found = run("tool", done_when=when, ask=Ask(checks=[green(), {"name": "unit", "status": "completed", "conclusion": "failure"}]))
        self.assertEqual((found.step, found.check), ("check", "failed"))
        self.assertIn("unit failed", found.check_words)
        found = run("tool", done_when=when, ask=Ask(checks=[{"name": "unit", "status": "in_progress"}]))
        self.assertEqual((found.step, found.check), ("check", "waiting"))
        self.assertEqual(run("tool", done_when=when, ask=Ask(checks=[])).check, "waiting")
        # No check runs on the merge commit (checks on pull requests only): the change's own last commit.
        ask = Ask(checks=[])
        ask._head = [green()]
        found = run("tool", done_when=when, ask=ask)
        self.assertEqual((found.step, found.check), ("live", "passed"))
        self.assertIn("the pull request's last commit", found.check_words)

    def test_a_scheduled_job_on_the_merge_commit_is_not_the_change_s_check(self):
        # 2026-12-13, control#2750: `schedule agent-summary`, dispatched on main while the merge commit was its head,
        # failed; the change's own CI was green, and the card read "check failed" for a day.
        when = "Done when sessions/tests/test_emoji_bundled.py passes."
        job = "https://github.com/o/tool/actions/runs/{}/job/1"
        ci = dict(green("CI"), details_url=job.format(11))
        side = {"name": "Run the job", "status": "completed", "conclusion": "failure", "details_url": job.format(22)}
        ask = Ask(checks=[ci, side])
        ask.side_runs = lambda head=False: {22}
        self.assertEqual(run("tool", done_when=when, ask=ask).check, "passed")
        # The change's own red check still fails it.
        own = {"name": "unit", "status": "completed", "conclusion": "failure", "details_url": job.format(11)}
        ask = Ask(checks=[ci, own, side])
        ask.side_runs = lambda head=False: {22}
        found = run("tool", done_when=when, ask=ask)
        self.assertEqual(found.check, "failed")
        self.assertIn("unit failed", found.check_words)
        self.assertNotIn("Run the job", found.check_words)
        # A side run still going holds nothing either.
        ask = Ask(checks=[ci, dict(side, status="in_progress", conclusion=None)])
        ask.side_runs = lambda head=False: {22}
        self.assertEqual(run("tool", done_when=when, ask=ask).check, "passed")

    def test_a_check_that_passed_again_on_the_branch_passes(self):
        """2026-12-16: control#3515's merge commit kept a flaky "Unit tests (as a copy)" red in a test it
        never touched, and the change waited at the check for good while main ran green."""
        red = {"name": "Unit tests (as a copy)", "status": "completed", "conclusion": "failure",
               "details_url": "https://github.com/acme/app/actions/runs/7/job/70"}

        class Later(Ask):
            where = "main@" + "9" * 12
            given = None

            def passed_later(self, runs):
                self.given = runs
                return self.where
        ask = Later(checks=[green(), red])
        found = shipping.done_check("Done when tests/test_x.py passes.", ask)
        self.assertEqual(found[0], "passed")
        self.assertIn("Unit tests (as a copy) failed on the merge commit, then passed on main@999999999999, which carries it", found[1])
        self.assertEqual(ask.given, [red])
        ask.where = ""
        self.assertEqual(shipping.done_check("Done when tests/test_x.py passes.", ask)[0], "failed")

    def test_a_green_commit_asks_nothing_more(self):
        ask = Ask(checks=[green()])
        ask.side_runs = lambda head=False: self.fail("a green commit needs no read of its runs")
        self.assertEqual(run("tool", done_when="Done when tests/test_parser.py passes.", ask=ask).check, "passed")

    def test_a_page(self):
        when = "Done when https://example.com/status answers."
        self.assertEqual(run("tool", done_when=when, ask=Ask(page=200)).check, "passed")
        self.assertEqual(run("tool", done_when=when, ask=Ask(page=301)).check, "passed")
        self.assertEqual(run("tool", done_when=when, ask=Ask(page=404)).step, "check")
        self.assertEqual(run("tool", done_when=when, ask=Ask(page=0)).check, "waiting")
        found = run("tool", done_when=when, ask=Ask(refusal="a private host name"))
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))

    def test_not_checkable_goes_by_liveness_alone(self):
        for when in ("Done when `kubectl get pods` lists two.", "Done when the founders like it.", ""):
            found = run("tool", done_when=when)
            self.assertEqual((found.step, found.check), ("live", "not_checkable"), when)
            self.assertIn("Done when not checkable by the system", found.check_words)
            self.assertIn("Done when not checkable by the system", shipping.words("tool#3", found))
        # Not live yet: no check is asked, the step says what it waits for.
        self.assertEqual(run("site", done_when="Done when the founders like it.").check, "")

    def test_the_words(self):
        self.assertIn("Shipping, waiting for the publish", shipping.words("app#3", run("app", files=["web/x"])))
        self.assertIn("waiting for the lab pin", shipping.words("app#3", run("app", files=["api/x"])))
        self.assertIn("waiting for the roll-out", shipping.words("site#3", run("site")))
        failed = run("tool", done_when="Done when tests/test_x.py passes.", ask=Ask(checks=[{"name": "u", "status": "completed", "conclusion": "failure"}]))
        self.assertIn("waiting for the Done-when check", shipping.words("tool#3", failed))
        self.assertTrue(shipping.words("tool#3", run("tool")).startswith("Done: tool#3 is live"))


class Pages(unittest.TestCase):
    def resolve(self, address):
        return lambda host, port, proto=0: [(2, 1, 6, "", (address, port))]

    def test_only_a_public_https_host(self):
        public = self.resolve("93.184.216.34")
        self.assertEqual(shipping.page_refusal("https://example.org/x", public), "")
        self.assertEqual(shipping.page_refusal("http://example.org/x", public), "not an https address")
        self.assertEqual(shipping.page_refusal("https://plane.home/x", public), "a private host name")
        self.assertEqual(shipping.page_refusal("https://localhost/x", public), "a private host name")
        self.assertEqual(shipping.page_refusal("https://198.51.100.7/x", public), "an IP address, not a host name")
        self.assertEqual(shipping.page_refusal("https://example.org/x", self.resolve("100.64" + ".0.1")), "its host resolves to a private address")

        def gone(host, port, proto=0):
            raise OSError("no such host")
        self.assertEqual(shipping.page_refusal("https://example.org/x", gone), "its host name does not resolve")


class Gh:
    """The reads GitHubAsk makes, from a fake."""

    def __init__(self):
        self.calls = []
        self.values = {"helm/app-api/values.yaml": f"image:\n  tag: sha-{PIN_NEW}\n  digest: sha256:{'e' * 64}\n",
                       "pins/sources.yaml": "sources:\n  - name: app-api-image\n    pins: [{file: helm/app-api/values.yaml, style: pair}]\n"}
        self.compares = {(SHA, PIN_NEW): "ahead", (SHA, "v1.2.0"): "ahead"}

    def file_text(self, org, repo, path, ref):
        self.calls.append(("file", repo, path))
        return self.values.get(path), "blob"

    def compare_status(self, org, repo, base, head):
        self.calls.append(("compare", base, head))
        return self.compares.get((base, head), "diverged")

    def path_changed_since(self, org, repo, path, since):
        self.calls.append(("since", path, since))
        return False

    def commits_touching(self, org, repo, path, most=1):
        self.calls.append(("touching", repo, path))
        return [{"sha": "d" * 40, "commit": {"committer": {"date": "2026-12-01T11:00:00Z"}}}]

    def commits_since(self, org, repo, since, most=10):
        self.calls.append(("since_commits", repo, since))
        return [{"sha": "f" * 40}, {"sha": "d" * 40}]

    def commit_statuses(self, org, repo, sha):
        self.calls.append(("statuses", repo, sha))
        if sha != "d" * 40:
            return [{"context": "lab/running/app-api-image", "state": "success", "description": "forged", "creator": {"login": "mallory"}}]
        return [{"context": "lab/running/app-api-image", "state": "success", "description": "app/api: runs the pin", "creator": {"login": "github-actions[bot]"}}]

    def releases(self, org, repo):
        return [{"tag_name": "v1.2.0", "draft": False, "published_at": "2026-12-02T00:00:00Z"},
                {"tag_name": "v1.1.0", "draft": False, "published_at": "2026-11-01T00:00:00Z"}]

    def workflow_runs(self, org, repo, workflow=None, created=None):
        return [{"conclusion": "success", "head_branch": "main", "created_at": "2026-12-01T10:05:00Z"}]

    def check_runs(self, org, repo, sha):
        raise GitHubError(502, "GET", "check-runs", "Bad Gateway")


class Reads(unittest.TestCase):
    def ask(self, gh, budget=20, memo=None):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        return shipping.GitHubAsk(gh, "acme", "app", {"merge_commit_sha": SHA}, "infra", now, shipping.Budget(budget), {} if memo is None else memo)

    def test_from_github(self):
        gh = Gh()
        ask = self.ask(gh)
        self.assertEqual(ask.pins("app-api"), [PIN_NEW])
        self.assertTrue(ask.contains(PIN_NEW))
        self.assertFalse(ask.pinned_lately("app-api"))
        self.assertIn(("since", "helm/app-api/values.yaml", "2026-12-02T11:45:00Z"), gh.calls)
        self.assertTrue(ask.released(MERGED))
        self.assertFalse(ask.released("2026-12-03T00:00:00Z"))   # no release published after the merge
        self.assertTrue(ask.deployed("deploy.yml", MERGED))
        self.assertFalse(ask.deployed("deploy.yml", "2026-12-01T11:00:00Z"))
        with self.assertRaises(shipping.Later):
            ask.checks()                                           # GitHub refused: later, never an answer

    def test_each_read_once_and_within_the_budget(self):
        gh, memo = Gh(), {}
        ask = self.ask(gh, budget=2, memo=memo)
        ask.pins("app-api")
        ask.pins("app-api")
        self.assertEqual([c for c in gh.calls if c[0] == "file"], [("file", "infra", "helm/app-api/values.yaml")])
        ask.contains(PIN_NEW)
        with self.assertRaises(shipping.Later):
            ask.pinned_lately("app-api")
        # Another change of the same tick shares what was read.
        self.assertEqual(self.ask(gh, budget=0, memo=memo).pins("app-api"), [PIN_NEW])

    def test_a_whole_stage_from_github(self):
        gh = Gh()
        found = shipping.stage(REGISTRY.get("app"), "infra", ["api/server.go"], MERGED, "", self.ask(gh))
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))
        self.assertIn(f"success on infra@{'d' * 12}", dict(found.chain)["running:app-api"], "only the lab's own workflow's status counts")
        self.assertIn(("since_commits", "infra", "2026-12-01T11:00:00Z"), gh.calls, "only statuses at or after the pin")


class PassedLater(unittest.TestCase):
    LATER = "9" * 40

    def gh(self, later_green=True, compare="ahead", conclusion="success"):
        test = self

        class LaterGh(Gh):
            def workflow_run(self, org, repo, run_id):
                self.calls.append(("run", run_id))
                return {"id": run_id, "workflow_id": 42, "created_at": "2026-12-01T10:05:00Z"}

            def workflow_runs(self, org, repo, workflow=None, created=None):
                self.calls.append(("runs", workflow))
                return [{"head_branch": "feature", "event": "push", "status": "completed", "conclusion": "success", "head_sha": "8" * 40,
                         "created_at": "2026-12-01T12:00:00Z"},
                        {"head_branch": "main", "event": "push", "status": "completed", "conclusion": conclusion, "head_sha": test.LATER,
                         "created_at": "2026-12-01T11:00:00Z"},
                        {"head_branch": "main", "event": "push", "status": "completed", "conclusion": "failure", "head_sha": SHA,
                         "created_at": "2026-12-01T10:05:00Z"}]

            def compare_status(self, org, repo, base, head):
                self.calls.append(("compare", base, head))
                return compare

            def check_runs(self, org, repo, sha):
                self.calls.append(("checks", sha))
                return [{"name": "Unit tests (as a copy)", "status": "completed", "conclusion": "success" if later_green else "failure"}]
        return LaterGh()

    def ask(self, gh, sha=SHA):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        return shipping.GitHubAsk(gh, "acme", "app", {"merge_commit_sha": sha}, "infra", now, shipping.Budget(20), {})

    RED = [{"name": "Unit tests (as a copy)", "status": "completed", "conclusion": "failure", "details_url": "https://github.com/acme/app/actions/runs/7/job/70"}]

    def test_the_same_workflow_passed_later_on_a_commit_that_carries_it(self):
        gh = self.gh()
        self.assertEqual(self.ask(gh).passed_later(self.RED), "main@" + "9" * 12)
        self.assertIn(("runs", "42"), gh.calls)
        self.assertIn(("compare", SHA, self.LATER), gh.calls)

    def test_not_when_anything_is_missing(self):
        self.assertEqual(self.ask(self.gh(later_green=False)).passed_later(self.RED), "", "the check is red there too")
        self.assertEqual(self.ask(self.gh(compare="behind")).passed_later(self.RED), "", "the later commit does not carry the change")
        self.assertEqual(self.ask(self.gh(conclusion="failure")).passed_later(self.RED), "", "no later green run")
        other = [dict(self.RED[0], details_url="https://ci.example.org/build/1")]
        self.assertEqual(self.ask(self.gh()).passed_later(other), "", "a check of another app")
        self.assertEqual(self.ask(self.gh(), sha="").passed_later(self.RED), "")


class Registry(unittest.TestCase):
    def test_lab_charts_are_strict(self):
        base = "projects:\n  app:\n    status: active\n    about: \"The company's web app.\"\n    visibility: private\n    healthy: [ci-green]\n"
        self.assertEqual(projects.parse(base + "    lab_charts:\n      api: [\"api/**\"]\n").get("app").lab_charts, (("api", ("api/**",)),))
        self.assertEqual(projects.parse(base).get("app").lab_charts, ())
        for bad in ("    lab_charts: [api]\n", "    lab_charts:\n      Api: [\"api/**\"]\n", "    lab_charts:\n      api: []\n",
                    "    lab_charts:\n      api: [\"../x\"]\n"):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(base + bad)

    def test_deployed_paths_are_strict(self):
        base = ("projects:\n  app:\n    status: active\n    about: \"The company's web app.\"\n    visibility: private\n    healthy: [ci-green]\n"
                "    release_by: coordinator\n    release_flow: \"A v* tag runs release.yml.\"\n    shipped_by: release\n")
        self.assertEqual(projects.parse(base + "    deployed_paths:\n      deploy-web.yml: [\"web/**\"]\n").get("app").deployed_paths,
                         (("deploy-web.yml", ("web/**",)),))
        self.assertEqual(projects.parse(base).get("app").deployed_paths, ())
        for bad in ("    deployed_paths: [web]\n", "    deployed_paths:\n      deploy web: [\"web/**\"]\n",
                    "    deployed_paths:\n      deploy.yml: []\n", "    deployed_paths:\n      deploy.yml: [\"../x\"]\n"):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(base + bad)

    def test_this_business_names_the_engine_images(self):
        registry = projects.load()
        if registry is None:
            self.skipTest("no projects.yml")
        agents = dict(registry.get("agents").lab_charts) if registry.get("agents") else {}
        if agents:
            self.assertEqual(shipping.charts_touched(tuple(agents.items()), ["broker/broker.py"]), ["agent-broker"])
            self.assertEqual(shipping.charts_touched(tuple(agents.items()), ["scripts/plan.py"]), [])
            # The tick's own code runs from main at the next tick: no image carries it (control#3537, 2026-12-16).
            for path in ("scripts/agentlib/planner.py", "scripts/agentlib/doctor.py", "scripts/agentlib/tooltraits.py", "tests/test_x.py"):
                self.assertEqual(shipping.charts_touched(tuple(agents.items()), [path]), [], path)
            self.assertEqual(shipping.charts_touched(tuple(agents.items()), ["scripts/agentlib/standing.py"]), ["lead"])


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Each engine image: its chart, its workflow, its Dockerfile and the folder it is built from.
ENGINE_IMAGES = {"lead": ("lead.yml", "lead/Dockerfile", ""), "session-store": ("sessions.yml", "sessions/Dockerfile", ""),
                 "agent-broker": ("broker.yml", "broker/Dockerfile", "broker/"), "deskview": ("deskview.yml", "deskview/Dockerfile", ""),
                 "shift-controller": ("controller.yml", "controller/Dockerfile", "scripts/")}


def push_paths(workflow: str) -> list:
    """The `on: push: paths:` of a workflow, read as text."""
    out, inside, listing = [], False, False
    with open(os.path.join(ROOT, ".github", "workflows", workflow), encoding="utf-8") as handle:
        text = handle.read()
    for line in text.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.strip().endswith(":"):
            inside, listing = line.strip() == "push:", False
            continue
        if inside and line.strip() == "paths:":
            listing = True
            continue
        if inside and listing:
            found = re.match(r'^\s+-\s+"([^"]+)"', line)
            if found:
                out.append(found.group(1))
            elif line.strip() and not line.strip().startswith("#"):
                listing = False
    return out


def copied(dockerfile: str, context: str) -> list:
    """The repository paths a Dockerfile copies (no `--from`), a folder ending in /."""
    out = []
    with open(os.path.join(ROOT, dockerfile), encoding="utf-8") as handle:
        text = handle.read()
    for line in text.splitlines():
        words = line.split()
        if words[:1] != ["COPY"] or any(w.startswith("--from") for w in words):
            continue
        out += [context + w for w in words[1:-1] if not w.startswith("--")]
    return out


class EngineImages(unittest.TestCase):
    """2026-12-16: projects.yml said lead and session-store carry scripts/agentlib/**; neither image copies
    most of it, and neither workflow builds on it, so control#3537 waited at the pin for good. The three
    are held equal here: what an image copies, the paths its workflow builds on, and `lab_charts`."""


def lab_charts_match(test, charts: dict) -> None:
    """Each engine image the lab moves has its chart in projects.yml `lab_charts`, naming what the image copies and
    what its workflow builds on: the engine's home holds its own projects.yml to it (tests/test_this_business.py);
    a copy has no lab of its own to move."""
    test.assertEqual(set(charts), set(ENGINE_IMAGES), "every engine image the lab moves has its chart, and only those")
    for chart, (workflow, dockerfile, context) in ENGINE_IMAGES.items():
        globs = charts[chart]
        builds_on = push_paths(workflow)
        test.assertTrue(builds_on, workflow)
        for path in copied(dockerfile, context):
            probe = path + "x" if path.endswith("/") else path
            test.assertTrue(any(shipping.globs.match(g, probe) for g in globs), f"{dockerfile} copies {path}; lab_charts.{chart} does not name it")
            test.assertTrue(any(shipping.globs.match(g, probe) for g in builds_on), f"{dockerfile} copies {path}; {workflow} does not build on it")
        for g in globs:
            test.assertIn(g, builds_on, f"lab_charts.{chart} names {g}; {workflow} does not build on it, so its pin never comes")
            test.assertTrue(any(shipping.globs.match(g, p + "x" if p.endswith("/") else p) for p in copied(dockerfile, context) + [dockerfile]),
                            f"lab_charts.{chart} names {g}; {dockerfile} copies nothing of it")


class Update(unittest.TestCase):
    def test_the_label_goes_only_when_named(self):
        self.assertNotIn("shipping", trackers.update("i", "p", "k", "t"))
        self.assertEqual(trackers.update("i", "p", "k", "t", shipping="pin")["shipping"], "pin")
        self.assertEqual(trackers.update("i", "p", "k", "t", shipping="none")["shipping"], "none")
        self.assertNotIn("shipping", trackers.update("i", "p", "k", "t", shipping="later"))


if __name__ == "__main__":
    unittest.main()


class FollowOrder(unittest.TestCase):
    """2026-12-14: newest first alone asked the same ten merges every tick; the
    older ones kept the step they had when they left the top (planner
    `shipping_order`)."""

    def lines(self, now, n):
        from datetime import timedelta
        return [{"repo": "app", "issue": i, "pr": 100 + i, "at": now - timedelta(hours=i)} for i in range(n)]

    def test_every_merge_of_the_week_takes_its_turn(self):
        now = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
        lines = self.lines(now, 30)
        first = set()
        for tick in range(40):
            order = planner.shipping_order(lines, now + tick * planner.SHIPPING_TURN)
            self.assertEqual([l["pr"] for l in order[:planner.SHIPPING_FRESH]], [100, 101], "the newest still first")
            self.assertEqual(len(order), 30)
            first |= {l["pr"] for l in order[planner.SHIPPING_FRESH:planner.SHIPPING_FRESH + planner.SHIPPING_STRIDE]}
        self.assertEqual(first, {100 + i for i in range(planner.SHIPPING_FRESH, 30)}, "each older merge comes right after the newest in turn")

    def test_a_round_of_the_week_takes_hours_not_a_day(self):
        """2026-12-16: moving one place a turn, each of 150 older merges was asked on four ticks in a
        row, then not for a day; control#3424 read "pin" in the store long after it ran."""
        import math
        now = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
        lines = self.lines(now, 154)
        seen, turns = set(), 0
        while len(seen) < 150:
            order = planner.shipping_order(lines, now + turns * planner.SHIPPING_TURN)
            seen |= {l["pr"] for l in order[planner.SHIPPING_FRESH:planner.SHIPPING_FRESH + planner.SHIPPING_STRIDE]}
            turns += 1
        self.assertLessEqual(turns, math.ceil(150 / planner.SHIPPING_STRIDE) + 1)
        self.assertLessEqual(turns * planner.SHIPPING_TURN.total_seconds() / 3600, 8)

    def test_the_merges_an_item_waits_for_have_places_of_their_own(self):
        """2026-12-25: 143 merged items stood in progress, because the week's merges, most of them live for days,
        spent every tick's reads, and one older than a week was never asked again. Today's still come first."""
        now = datetime(2026, 12, 25, 23, 0, tzinfo=timezone.utc)
        lines = self.lines(now, 480)            # 20 days, one an hour
        young, old = set(range(2, 20)), set(range(200, 340))
        fresh, reach = planner.SHIPPING_FRESH, planner.SHIPPING_FRESH + planner.SHIPPING_STRIDE
        self.assertEqual(sum(planner.SHIPPING_SHARES), planner.SHIPPING_STRIDE)

        def turns(waits, n):
            out = [[l["issue"] for l in planner.shipping_order(lines, now + t * planner.SHIPPING_TURN, {("app", i) for i in waits})] for t in range(n)]
            self.assertTrue(all(len(o) == len(set(o)) and o[:2] == [0, 1] for o in out), "each merge once, the newest first")
            return [o[fresh:reach] for o in out], out[0]
        asked, whole = turns(young | old, 5)
        self.assertEqual(set(whole), set(range(169)) | old, "the week's, and each one waited for however old")
        self.assertTrue(all(len(set(t) & young) >= 3 and len(set(t) & old) == 1 for t in asked), asked)
        self.assertLessEqual(young, {i for t in turns(young | old, 6)[0] for i in t}, "today's all had a turn within six rounds")
        self.assertGreater(whole[fresh + 3], whole[reach + 3], "the older one first")
        asked, _whole = turns(young, 5)
        self.assertTrue(all(len(set(t) & young) >= 4 for t in asked), "no old one left: its place goes to the others")
        asked, _whole = turns(old, 140)
        self.assertEqual(old, {i for t in asked for i in t} & old, "each old one within a round of the pile")
        self.assertEqual(turns(set(), 1)[0][0], [l["issue"] for l in planner.shipping_order(lines, now)][fresh:reach], "none waits: as before")

    def test_an_older_merge_without_an_answer_does_not_wait_behind_those_that_have_one(self):
        """2026-12-27: 76 older merges that wait for a release took the older ones' one place again and again, and 39
        (ticket 915 and ticket 1002, merged on 3 and 4 December) were never asked where they stand."""
        now = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
        lines = self.lines(now, 480)
        young, told, unasked = set(range(2, 17)), set(range(200, 276)), set(range(300, 339))
        reach = planner.SHIPPING_FRESH + planner.SHIPPING_STRIDE

        def asked(turns, waits, stepped):
            orders = [[l["issue"] for l in planner.shipping_order(lines, now + t * planner.SHIPPING_TURN, {("app", i) for i in waits},
                                                                  {("app", i) for i in stepped})] for t in range(turns)]
            self.assertTrue(all(len(o) == len(set(o)) for o in orders), "each merge once")
            return [set(o[planner.SHIPPING_FRESH:reach]) for o in orders]
        rounds = asked(39, young | told | unasked, told)
        self.assertTrue(all(len(t & young) >= 3 and len(t & unasked) == 1 and len(t & told) == 1 for t in rounds), rounds)
        self.assertLessEqual(unasked, set().union(*rounds), "each had its turn within as many rounds as there are of them")
        self.assertLessEqual(told, set().union(*asked(76, young | told | unasked, told)), "and those with an answer are still asked again")
        self.assertTrue(all(len(t & told) >= 1 and not t & unasked for t in asked(5, young | told, told)), "none unasked: its place goes to the others")

    def test_the_round_knows_which_items_say_their_step_already(self):
        from types import SimpleNamespace
        lines = {ref: {"item": ref, "repo": "app", "issue": n, "pr": 100 + n} for n, ref in enumerate(("told", "unasked", "backlog", "open"), 1)}
        rows = {"told": {"labels": ["repo:app", "shipping:publish"]}, "unasked": {"labels": ["repo:app"]}, "backlog": {"labels": ["shipping:pin"]}, "open": {"labels": []}}
        source = SimpleNamespace(kind="plane", settings=lambda cfg: object())
        me = SimpleNamespace(cfg=None, ticket_lines={"plane": list(lines.values())}, ghost_started=lambda source: {},
                             tracker_listed_states=lambda source: {ref: "backlog" if ref == "backlog" else "started" for ref in rows},
                             copy_closed=lambda line: line["item"] != "open", backlog_row=lambda source, item: rows.get(item))
        with unittest.mock.patch.object(planner.trackers, "SOURCES", (source,)):
            waiting, stepped = planner._Planner.merges_waited_for(me)
        self.assertEqual((waiting, stepped), ({("app", 1), ("app", 2)}, {("app", 1)}))

    def test_old_trial_and_repeated_lines_are_left_out(self):
        from datetime import timedelta
        now = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
        lines = [{"repo": "app", "issue": 1, "pr": 5, "at": now}, {"repo": "app", "issue": 1, "pr": 5, "at": now - timedelta(hours=1)},
                 {"repo": "app", "issue": 2, "pr": 6, "at": now - timedelta(days=8)}, {"repo": "app", "issue": 3, "pr": 7, "at": now, "trial": True},
                 {"repo": "app", "issue": 4, "pr": 8, "at": None}]
        self.assertEqual([l["pr"] for l in planner.shipping_order(lines, now)], [5])
