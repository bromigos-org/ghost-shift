"""Shipping (docs/plane.md, "Shipping"; EXAMPLE-1233): a merged change waits
for the lab pin, the roll-out, the publish or its Done-when check, and is
Done only once it runs where its repository's release flow puts it and its
Done when holds there (agentlib/shipping.py); projects.yml's `lab_charts`;
the tracker update's `shipping` label."""

import os
import sys
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import projects, shipping, trackers  # noqa: E402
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

    def __init__(self, pins=None, contains=(), lately=(), released=False, deployed=False, checks=None, page=200, refusal=""):
        self._pins, self._contains, self._lately = pins or {}, set(contains), set(lately)
        self._released, self._deployed, self._checks, self._page, self._refusal = released, deployed, checks, page, refusal
        self.asked = []

    def pins(self, chart):
        self.asked.append(("pins", chart))
        return self._pins.get(chart, [])

    def contains(self, pin):
        return pin in self._contains

    def pinned_lately(self, chart):
        return chart in self._lately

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


def run(name, files=("src/x.py",), done_when="", ask=None, lab="infra"):
    return shipping.stage(REGISTRY.get(name), lab, list(files), MERGED, done_when, ask or Ask())


def green(name="test"):
    return {"name": name, "status": "completed", "conclusion": "success"}


class Liveness(unittest.TestCase):
    def test_code_that_runs_from_its_default_branch_is_live_at_the_merge(self):
        found = run("tool")
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))
        self.assertIn("its default branch since the merge", found.why)

    def test_the_lab_repository_is_live_at_the_merge(self):
        self.assertEqual(run("infra").step, "live")
        self.assertIn("GitOps", run("infra").why)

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
        self.assertEqual(shipping.page_refusal("https://example.org/x", self.resolve(".".join(map(str, (100, 64, 0, 1))))), "its host resolves to a private address")

        def gone(host, port, proto=0):
            raise OSError("no such host")
        self.assertEqual(shipping.page_refusal("https://example.org/x", gone), "its host name does not resolve")


class Gh:
    """The reads GitHubAsk makes, from a fake."""

    def __init__(self):
        self.calls = []
        self.values = {"helm/app-api/values.yaml": f"image:\n  tag: sha-{PIN_NEW}\n"}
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
        found = shipping.stage(REGISTRY.get("app"), "infra", ["api/server.go"], MERGED, "", self.ask(Gh()))
        self.assertEqual((found.step, found.check), ("live", "not_checkable"))


class Registry(unittest.TestCase):
    def test_lab_charts_are_strict(self):
        base = "projects:\n  app:\n    status: active\n    about: \"The company's web app.\"\n    visibility: private\n    healthy: [ci-green]\n"
        self.assertEqual(projects.parse(base + "    lab_charts:\n      api: [\"api/**\"]\n").get("app").lab_charts, (("api", ("api/**",)),))
        self.assertEqual(projects.parse(base).get("app").lab_charts, ())
        for bad in ("    lab_charts: [api]\n", "    lab_charts:\n      Api: [\"api/**\"]\n", "    lab_charts:\n      api: []\n",
                    "    lab_charts:\n      api: [\"../x\"]\n"):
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


class Update(unittest.TestCase):
    def test_the_label_goes_only_when_named(self):
        self.assertNotIn("shipping", trackers.update("i", "p", "k", "t"))
        self.assertEqual(trackers.update("i", "p", "k", "t", shipping="pin")["shipping"], "pin")
        self.assertEqual(trackers.update("i", "p", "k", "t", shipping="none")["shipping"], "none")
        self.assertNotIn("shipping", trackers.update("i", "p", "k", "t", shipping="later"))


if __name__ == "__main__":
    unittest.main()
