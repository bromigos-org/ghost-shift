"""Which changed paths ask for the second reviewer (agentlib/highrisk.py,
`review.second_skips_docs_and_new_tests`; 2026-12-17)."""

from __future__ import annotations

import dataclasses
import json
import unittest

import fake_github as fx
import test_review_and_schedule as T

from agentlib import config, highrisk, policy
import review

CFG = dataclasses.replace(fx.cfg(), review_second_skips_plain=True, high_risk_paths=("*session*", "*auth*", "**/helm/**", ".github/**"))
TEST = "sessions/tests/test_pages.py"


class Steering(unittest.TestCase):
    # What the coordinator named, each in its own place and inside docs/ or another folder.
    NAMED = (
        "business.yml", "policy.yml", "company/policy.yml", "docs/policy.md", "docs/policies/spending.md",
        "docs/company-rules.md", "docs/house-rules.md", "rules/company.md", "review-rules.yml", "docs/rules/writing.md",
        "prompts/review.md", "prompts/scout-brief.md", "docs/prompts/review.md", "docs/review-prompt.md",
        "schedules/shift-doctor.md", "templates/schedules/stale-tickets.md", "docs/schedules/morning.md",
        "AGENTS.md", "docs/AGENTS.md", "app/AGENTS.md", "CLAUDE.md", "docs/CLAUDE.md",
        "skills/blender-render/SKILL.md", ".claude/skills/x/SKILL.md", ".agents/skills/x/SKILL.md", "docs/skills/x/notes.md", "images/agent-shell/skills/x/render.py",
        "standing-decisions.yml", "docs/decisions/20261202-160000.md", "goals.md", "projects.yml", "ghosts.yml",
    )

    def test_text_that_steers_ghosts_or_the_system_always_asks_whatever_folder_it_is_in(self):
        for path in self.NAMED:
            with self.subTest(path=path):
                self.assertEqual(highrisk.risky(CFG, [path], [path]), [path])

    def test_ordinary_documents_and_code_are_not_steering(self):
        for path in ("docs/sessions.md", "docs/egress-proxy.md", "src/rules.py", "lib/policy_engine.dart", "README.md"):
            self.assertFalse(highrisk.steers(path), path)


class DocsAndNewTests(unittest.TestCase):
    def risky(self, *paths, added=()):
        return highrisk.risky(CFG, paths, added)

    def test_a_document_and_a_new_test_do_not_ask_by_their_paths_name(self):
        self.assertEqual(self.risky("docs/sessions.md", TEST, "helm/x/tests/test_egress.py", added=(TEST, "helm/x/tests/test_egress.py")), [])

    def test_an_edited_test_asks(self):
        self.assertEqual(self.risky(TEST), [TEST])

    def test_a_new_test_asks_when_the_change_touches_a_helper_a_fixture_or_ci(self):
        for other in ("tests/conftest.py", "tests/fake_github.py", "sessions/tests/fixtures/page.json", "tests/testdata/a.txt", "pytest.ini", "jest.config.js",
                      ".github/actions/setup/action.yml", ".forgejo/workflows/ci.yml", "scripts/ci/validate.py", "Makefile"):
            with self.subTest(other=other):
                self.assertIn(TEST, self.risky(TEST, other, added=(TEST, other)))

    def test_a_moved_or_removed_test_is_not_a_new_one(self):
        for gone in ("D", "removed", "renamed"):
            self.assertEqual(highrisk.new_files([("A", TEST), (gone, "tests/test_old.py")]), [])
        self.assertEqual(highrisk.new_files([("A", TEST), ("M", "a.py"), ("added", "b.py")]), [TEST, "b.py"])

    def test_code_and_settings_on_a_high_risk_path_ask_as_before(self):
        for path in ("sessions/pages.py", "lib/auth.dart", "ops/helm/x/values.yaml", "sessions/README.md"):
            self.assertEqual(self.risky("docs/sessions.md", path, added=(path,)), [path])

    def test_off_the_patterns_alone_decide(self):
        off = dataclasses.replace(CFG, review_second_skips_plain=False)
        self.assertFalse(config.parse(fx.BUSINESS).review_second_skips_plain)
        self.assertEqual(highrisk.risky(off, ["docs/sessions.md", TEST, "prompts/review.md"], [TEST]), ["docs/sessions.md", TEST])


class Reserved(unittest.TestCase):
    """Payments, secrets, access rights, keys, Terraform, migrations, SQL,
    CI and the licence: high-risk whatever business.yml lists."""
    NAMES = ("iam@2/reader.py", "migrations[1].js", "iam.py", "main.tf", "deploy/main.tf", ".env", "src/passwd", "id_rsa", "db/4.sql", "rbac.yaml", "src/secrets.py",
             "x/acl.json", "CODEOWNERS", "LICENSE", ".github/workflows/ci.yml", "src/payments/card.py", "infra/iam/reader.json", "certs/site.pem", "db/migrations/4.py", "db/migrate/20261222_add_users.rb", "id_ecdsa", ".netrc", "prod.tfstate", "deploy/kubeconfig", "ops/.ssh/config",
             "home/.config/gcloud/adc.json",
             ".forgejo/workflows/ci.yml", ".gitea/workflows/README.md", ".gitea", ".forgejo", ".github")
    NONE = dataclasses.replace(CFG, high_risk_paths=())

    def test_a_reserved_file_asks_at_the_commit_as_it_does_before_the_start(self):
        for plain in (True, False):
            cfg = dataclasses.replace(self.NONE, review_second_skips_plain=plain)
            for path in self.NAMES:
                with self.subTest(path=path, plain=plain):
                    self.assertEqual(highrisk.risky(cfg, ["src/parser.py", path], [path]), [path])
                    self.assertTrue(policy.ask_path(cfg, path), "the same list decides whether its ticket may start by itself")

    # The two lists that were in agentlib/policy.py until this one took their place (2026-12-22), word for word.
    BEFORE = ("CODEOWNERS", "LICENSE*", "LICENCE*", "COPYING*", "NOTICE*", "*.sql", ".github/**", ".forgejo/**", ".gitea/**",
              "*payment*", "*billing*", "*stripe*", "*secret*", "*credential*", "*vault*", "**/policies/**", "**/iam/**", "*permission*", "**/roles/**",
              "iam*", "*-iam*", "*rbac*",
              "acl*", "*-acl*", "*_acl*", "*.acl", "*.rules", "*migrations*",
              "*passwords*", "*passwd*", "id_rsa*", "id_ed25519*", "*.pem", "*.key", ".env*",
              "*access*polic*", "*.tf", "*.tf.json", "*.tfvars", "*.tfvars.json", "*terraform*")

    def test_the_one_list_has_all_the_two_before_it_had(self):
        self.assertEqual(set(self.BEFORE) - set(highrisk.RESERVED), set())

    def test_every_pattern_of_the_list_holds_in_both_places(self):
        for pattern in highrisk.RESERVED:
            path = pattern.replace("**/", "a/").replace("/**", "/x").replace("*", "x")
            with self.subTest(pattern=pattern):
                self.assertEqual((highrisk.risky(self.NONE, [path]), policy.ask_path(self.NONE, path)), ([path], True))

    def test_a_document_or_a_new_test_among_them_is_no_exception(self):
        for path in ("db/migrations/001.test.sql", "main.test.tf", "docs/LICENSE.md", "docs/secrets.md", "pay/tests/test_payments.py"):
            with self.subTest(path=path):
                self.assertTrue(policy.ask_path(self.NONE, path))
                self.assertEqual(highrisk.risky(self.NONE, [path], [path]), [path])

    def test_other_files_do_not_ask(self):
        for path in ("src/parser.py", "README.md", "src/keyboard.py", "web/environment.ts", "docs/sessions.md"):
            self.assertEqual(highrisk.risky(self.NONE, [path]), [], path)


class InTheReview(T.Base):
    module = review

    def second(self, *files, **more):
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=T.SHA, IN_ACCOUNT="0", GITHUB_REPOSITORY=f"{fx.ORG}/{more.get('control_repo', fx.CONTROL)}")
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        self.gh.files[("app", 12)] = [{"filename": name, "status": status, **({"previous_filename": old[0]} if old else {})} for name, status, *old in files]
        with unittest.mock.patch.object(review.config, "load", lambda path=None: dataclasses.replace(CFG, review_second="gateway", review_second_models=("x-1",), **more)):
            review.fetch()
        return json.loads(self.get("agent-review", "meta.json"))["second"]

    def test_the_published_pull_request_is_judged_by_the_same_rule(self):
        self.assertFalse(self.second(("docs/sessions.md", "modified"), (TEST, "added")))
        self.assertTrue(self.second((TEST, "modified")))
        self.assertTrue(self.second(("prompts/review.md", "modified")))

    def test_a_reserved_file_gets_the_second_reviewer_under_its_new_name_or_its_old_one(self):
        for name in Reserved.NAMES:
            with self.subTest(name=name):
                self.assertTrue(self.second((name, "modified")))
                self.assertTrue(self.second(("src/plain.py", "renamed", name)), "moved out from under its reserved name")
                self.assertTrue(self.second((name, "renamed", "src/plain.py")))
        self.assertFalse(self.second(("src/plain.py", "renamed", "src/older.py")))

    def test_a_closed_engine_file_a_ghost_wrote_takes_both_reviews(self):
        """2026-12-22: as a gated one does; a person merges it all the same."""
        control = {"control_repo": "app", "control_repo_mode": "gated"}
        for path in ("scripts/agentlib/markers.py", "tests/run_suite.sh", "scripts/work.py"):
            self.assertTrue(self.second((path, "modified"), **control), path)
            self.assertFalse(self.second((path, "modified")), "another repository's own")
        self.assertFalse(self.second(("scripts/agentlib/feed.py", "modified"), **control))


if __name__ == "__main__":
    unittest.main()
