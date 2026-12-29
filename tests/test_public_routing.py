from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import fake_github as fx
from agentlib import groom, miniyaml, planner, schedules
import test_groom as groom_fixtures
import test_split_parts as split_fixtures

sys.path.insert(0, str(Path(__file__).parents[1] / "broker"))
import pubsub


class ShippingGitHub:
    def __init__(self):
        self.reads = []

    def file_text(self, org, repo, path, ref):
        self.reads.append((repo, path))
        return "image: sha-" + "a" * 40, "blob"

    def compare_status(self, org, repo, before, after):
        return "identical"

    def pull(self, org, repo, number):
        return {"merged_at": fx.ago(hours=1), "merge_commit_sha": "a" * 40}

    def pull_files(self, org, repo, number, max_pages=5):
        return [{"filename": "src/main.py"}]

    def issue(self, org, repo, number):
        return {"body": ""}

    def path_changed_since(self, org, repo, path, since):
        return True

    def commits_touching(self, org, repo, path, most=1):
        self.reads.append((repo, "commits:" + path))
        return [{"sha": "b" * 40, "commit": {"committer": {"date": fx.ago(minutes=5)}}}]

class PublicBehavior(unittest.TestCase):
    def test_chart_pin_and_shipping_read_the_configured_lab_repository(self) -> None:
        for lab in ("infrastructure", "customer-platform"):
            with self.subTest(case=lab):
                gh = ShippingGitHub()
                plan = planner._Planner(fx.cfg(), gh, fx.NOW, 1, [SimpleNamespace(lab_repo=lab)])
                plan._project_registry = {"app": SimpleNamespace(name="app", lab_charts=(("app", ("src/**",)),))}
                assert plan._waits_one({"kind": "pin", "chart": "app", "repo": "app", "sha": "a" * 40}, set(), False)
                shipping = plan.shipping_stage("app", 1, 2)
                assert shipping is not None and shipping.step == "roll"
                # The pin's commit and the sources file come from the same lab repository, and the
                # chart's values are read once for its pins and digest.
                assert gh.reads == [(lab, "helm/app/values.yaml"), (lab, "helm/app/values.yaml"), (lab, "commits:helm/app/values.yaml"),
                                    (lab, "pins/sources.yaml")], gh.reads
                assert "no pins/sources.yaml source" in shipping.why, shipping.why

    def test_absent_or_ambiguous_lab_never_reads_a_guessed_repository(self) -> None:
        for labs in ([], ["one-lab", "another-lab"]):
            with self.subTest(case=labs):
                gh = ShippingGitHub()
                plan = planner._Planner(fx.cfg(), gh, fx.NOW, 1, [SimpleNamespace(lab_repo=lab) for lab in labs])
                plan._project_registry = {"app": SimpleNamespace(name="app", lab_charts=(("app", ("src/**",)),))}
                assert not plan._waits_one({"kind": "pin", "chart": "app", "repo": "app", "sha": "a" * 40}, set(), False)
                assert plan.shipping_stage("app", 1, 2) is None
                assert gh.reads == []

    def test_grooming_uses_explicit_lab_names_and_keeps_generic_security_rules(self) -> None:
        fields = {"title": "Update the service", "what": "Refresh its configuration"}
        repositories = groom.RepositoryRoles(lab=("customer-platform",))
        assert groom.builders_kind(fields, "customer-platform", repositories) == "lab"
        assert groom.builders_kind(fields, "different-company", repositories) == "builders"
        assert groom.private_subject({"title": "customer-platform topology"}, lab_repos=("customer-platform",)) == "the lab's internals"
        assert groom.private_subject({"title": "different-company topology"}, lab_repos=("customer-platform",)) == ""
        assert groom.private_subject({"title": "A security finding in the parser"}) == "a security finding"
        assert groom.builders_kind({"title": "Repair the cluster"}, "app") == "lab"
        assert groom.parse_text("Paint a scene", "Use comfyui:customer-platform", ("customer-platform",))["lab_art"]
        assert not groom.parse_text("Paint a scene", "Use comfyui:another-company", ("customer-platform",))["lab_art"]

    def test_generated_public_parts_cannot_publish_the_configured_lab_name(self) -> None:
        fixture = split_fixtures.Split()
        fixture.setUp()
        policy = groom_fixtures.pol()
        schedule = schedules.parse("lab", "---\nname: Lab\nkind: doctor\nwhen: hourly :20\n"
                                   "lab_repo: customer-platform\ntools: [github-read, lab-read]\n---\nCheck the configured lab.\n")
        parts = split_fixtures.parts()
        parts[1]["what"] += " It also discloses customer-platform topology."
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            plan = planner.build_plan(fixture.cfg, fixture.gh, fx.NOW, 2, [schedule],
                                      plane=groom_fixtures.document(split_fixtures.multi()),
                                      ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": [fixture.request(parts)], "policy": policy, "autostart": True})
        assert fixture.rules(plan) == ["parts.refused"]
        assert fixture.created(plan) == []

    def test_vendor_classification_requires_the_exact_service_domain(self) -> None:
        for local, kind in (("payments-noreply", "billing"), ("billing-noreply", "billing"), ("googlecloud-billing", "billing"), ("alerting-noreply", "cloud-alert"), ("monitoring-noreply", "cloud-alert"), ("noreply-monitoring", "cloud-alert")):
            with self.subTest(case=(local, kind)):
                assert pubsub.classify(local + "@" + "google.com", "status") == kind
                assert pubsub.classify((local + "@" + "google.com").upper(), "status") == kind
                for domain in ("google.com.example.com", "notgoogle.com", "mail.google.com"):
                    assert pubsub.classify(local + "@" + domain, "status") not in {"billing", "cloud-alert"}

    # The plain workflows' runners as this business names them. A public
    # copy's are its self-hosted ones (`ghost-shift`, `ghost-shift-docker`):
    # the public build rewrites these lines and the workflows alike.
    OWN_TESTS = """${{ github.event.repository.private && fromJSON(format('["self-hosted","{0}"]', vars.CI_RUNNER || 'ghost-shift')) || 'ubuntu-latest' }}"""
    OWN_DOCKER_IMAGE = """${{ github.event.repository.private && fromJSON(format('["self-hosted","{0}"]', vars.CI_RUNNER_DOCKER || 'ghost-shift-docker')) || 'ubuntu-latest' }}"""
    OWN_GATES = """${{ github.event.repository.private && (startsWith(vars.CI_RUNNER, 'lab-infra-') && (vars.CI_RUNNER_GATES || ((github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/heads/merge-queue/')) && 'lab-infra-amd64-gates-line' || 'lab-infra-amd64-gates')) || vars.CI_RUNNER) || 'ubuntu-latest' }}"""
    HAND_STARTED = """[self-hosted, "${{ vars.CI_RUNNER_DOCKER || 'ghost-shift-docker' }}"]"""

    def test_docker_image_jobs_always_require_self_hosted_runners(self) -> None:
        """qa-environment, started by hand, needs the business's own Docker
        runner, never GitHub's. The lead image runs on pull requests, so a
        public repository builds it on GitHub's hosted runners and a private
        one on its own Docker runner."""
        for name in ("lead", "qa-environment"):
            with self.subTest(case=name):
                workflow = Path(__file__).parents[1] / ".github/workflows" / (name + ".yml")
                lines = [line.strip() for line in workflow.read_text().splitlines() if line.strip().startswith("runs-on:")]
                assert lines
                selectors = [line.split(":", 1)[1].strip() for line in lines]
                if name == "qa-environment":
                    assert selectors == [self.HAND_STARTED]
                    for selector in selectors:
                        assert "CI_RUNNER_DOCKER" in selector and "ubuntu-latest" not in selector
                        if selector.startswith("["):
                            assert miniyaml.loads("runs-on: " + selector)["runs-on"][0] == "self-hosted"
                else:
                    assert set(selectors) == {self.OWN_TESTS, self.OWN_DOCKER_IMAGE, self.OWN_GATES}
