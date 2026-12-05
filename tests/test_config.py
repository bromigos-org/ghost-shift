"""The strict YAML subset parser and the business.yml loader."""

import os
import unittest

import fake_github as fx
from fake_github import own_business, own_policy  # noqa: F401  (this repository's files, for what any business's hold)

from agentlib import config, miniyaml


class MiniYaml(unittest.TestCase):
    def test_mappings_lists_scalars_and_comments(self):
        data = miniyaml.loads(
            "# a comment\n"
            "name: Acme Inc   # trailing comment\n"
            "count: 12\n"
            "negative: -3\n"
            "on: true\n"
            "off: false\n"
            'quoted: "a: b # not a comment"\n'
            "single: 'it''s'\n"
            'escaped: "say \\"hi\\" \\\\ there"\n'
            "empty: \"\"\n"
            "inline: [a, \"b, c\", 3]\n"
            "none: []\n"
            "url: http://host.example:4000/v1\n"
            "nested:\n"
            "  inner:\n"
            "    key: value\n"
            "  list:\n"
            "    - one\n"
            '    - "*-archive"\n'
            "    - .github\n"
        )
        self.assertEqual(data["name"], "Acme Inc")
        self.assertEqual((data["count"], data["negative"], data["on"], data["off"]), (12, -3, True, False))
        self.assertEqual(data["quoted"], "a: b # not a comment")
        self.assertEqual(data["single"], "it's")
        self.assertEqual(data["escaped"], 'say "hi" \\ there')
        self.assertEqual(data["empty"], "")
        self.assertEqual(data["inline"], ["a", "b, c", 3])
        self.assertEqual(data["none"], [])
        self.assertEqual(data["url"], "http://host.example:4000/v1")
        self.assertEqual(data["nested"], {"inner": {"key": "value"}, "list": ["one", "*-archive", ".github"]})

    def test_empty_document_is_an_empty_mapping(self):
        self.assertEqual(miniyaml.loads("# nothing\n\n"), {})

    def test_everything_outside_the_subset_is_an_error(self):
        bad = {
            "tab": "a:\n\tb: 1\n",
            "odd indent": "a:\n   b: 1\n",
            "duplicate key": "a: 1\na: 2\n",
            "null value": "a:\n",
            "null word": "a: null\n",
            "tilde": "a: ~\n",
            "yes as a word": "a: yes\n",
            "capital True": "a: True\n",
            "anchor": "a: &x 1\n",
            "alias": "a: *x\n",
            "tag": "a: !!str 1\n",
            "block scalar": "a: |\n  text\n",
            "folded scalar": "a: >\n  text\n",
            "flow mapping": "a: {b: 1}\n",
            "nested inline list": "a: [[1], 2]\n",
            "list of mappings": "a:\n  - b: 1\n",
            "top-level list": "- a\n- b\n",
            "unterminated quote": 'a: "oops\n',
            "unterminated list": "a: [1, 2\n",
            "colon in plain value": "a: b: c\n",
            "bad escape": 'a: "\\n"\n',
            "not key value": "just words\n",
            "indented first line": "  a: 1\n",
            "value then indented block": "a: 1\n  b: 2\n",
            "list item then deeper": "a:\n  - x\n    - y\n",
        }
        for name, text in bad.items():
            with self.assertRaises(miniyaml.YamlError, msg=name):
                miniyaml.loads(text)

    def test_errors_carry_the_line_number(self):
        with self.assertRaises(miniyaml.YamlError) as caught:
            miniyaml.loads("a: 1\nb: 2\na: 3\n")
        self.assertEqual(caught.exception.line, 3)

    def test_front_matter(self):
        meta, body = miniyaml.split_front_matter("---\nname: X\nwhen: daily 18:00\n---\n\nThe prompt.\nSecond line.\n")
        self.assertEqual(meta, {"name": "X", "when": "daily 18:00"})
        self.assertEqual(body, "The prompt.\nSecond line.\n")
        for text in ("name: X\n", "---\nname: X\n"):
            with self.assertRaises(miniyaml.YamlError):
                miniyaml.split_front_matter(text)


class BusinessConfig(unittest.TestCase):
    def test_local_work_can_require_the_configured_second_reviewer(self):
        text = fx.BUSINESS.replace("second_reviewer: claude", "second_reviewer: gateway\n  second_models: [gpt-6.2-sol]")
        cfg = config.parse(text + "\nwork_local:\n  model: hive\n  merge: after_review\n")
        self.assertEqual(cfg.work_local_merge, "after_review")
        self.assertTrue(cfg.gateway_second("lab"))
        legacy = config.parse(text + "\nwork_local:\n  model: hive\n  merge: after_claude\n")
        self.assertFalse(legacy.gateway_second("lab"))
        for second in ('""', 'claude'):
            with self.subTest(second=second):
                source = fx.BUSINESS.replace("second_reviewer: claude", f"second_reviewer: {second}") + "\nwork_local:\n  model: hive\n  merge: after_review\n"
                if second == '""':
                    with self.assertRaises(config.ConfigError):
                        config.parse(source)
                else:
                    self.assertFalse(config.parse(source).gateway_second("lab"))

    def test_gateway_second_review_requires_an_explicit_bounded_model_list(self):
        text = fx.BUSINESS.replace("second_reviewer: claude", "second_reviewer: gateway\n  second_models: [gpt-6.2-sol, gpt-5.6-sol]")
        cfg = config.parse(text + "\nwork_gpt:\n  model: gpt-6.2-sol\n  merge: after_review\n")
        self.assertEqual(cfg.review_second_models, ("gpt-6.2-sol", "gpt-5.6-sol"))
        for models in ("[]", "[x, x]", "[a, b, c, d, e]", "wrong", "[false]", "[bad name]"):
            with self.subTest(models=models), self.assertRaises(config.ConfigError):
                config.parse(text.replace("[gpt-6.2-sol, gpt-5.6-sol]", models))
        with self.assertRaises(config.ConfigError):
            config.parse(text.replace("second_reviewer: gateway", "second_reviewer: claude"))

    def test_loads_the_example(self):
        cfg = fx.cfg()
        self.assertEqual((cfg.business, cfg.org, cfg.control_repo, cfg.bot_login), ("Acme", "acme", "control", "acme-agent[bot]"))
        self.assertEqual((cfg.lane, cfg.public_runner), ("acme-lab", "ubuntu-latest"))
        self.assertEqual(cfg.label("ready"), "agent-ready")
        self.assertEqual(cfg.label("lead"), "agent-lead", "a label a business.yml may leave out has its default")
        self.assertEqual(config.parse(fx.BUSINESS.replace("  state: agent-state\n", "  state: agent-state\n  lead: from-the-lead\n")).label("lead"), "from-the-lead")
        self.assertEqual((cfg.limit("max_fix_attempts"), cfg.start_cap), (2, 4), "the first run, two fix rounds, one clean restart")
        self.assertEqual((cfg.review_gate_model, cfg.review_prefilter_model, cfg.review_second), ("big-model", "hive", "claude"))
        self.assertTrue(cfg.high_risk("src/auth/login.py") and cfg.high_risk("helm/values.yaml") and cfg.high_risk(".github/dependabot.yml") and cfg.high_risk("db/migrations/0001.sql"))
        self.assertFalse(cfg.high_risk("src/parser.py"))

    def test_public_repositories_are_in_scope_only_when_the_business_says_so(self):
        public, private = fx.repo("site", public=True), fx.repo("app")
        included = fx.cfg()
        self.assertTrue(included.include_public)
        self.assertIsNone(included.excluded_reason(public))
        # The default, and what this business ships with for now.
        for text in (fx.BUSINESS.replace("  include_public: true", "  include_public: false"), fx.BUSINESS.replace("scope:\n  include_public: true\n", "")):
            cfg = config.parse(text)
            self.assertFalse(cfg.include_public)
            self.assertEqual(cfg.excluded_reason(public), "public (`scope.include_public` is false)")
            self.assertIsNone(cfg.excluded_reason(private))
            self.assertEqual(cfg.runner_for(public), "ubuntu-latest", "the routing for public repositories stays")
        # This repository's own value is its business's to choose: the
        # loader reads what business.yml says, whichever it is.
        with open(os.path.join(config.repo_root(), "business.yml"), encoding="utf-8") as handle:
            written = (miniyaml.loads(handle.read()).get("scope") or {}).get("include_public", False)
        self.assertIs(own_business().include_public, written)
        for bad in ("  include_public: maybe", "  include_public: 1", "  include_private: true"):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS.replace("  include_public: true", bad))

    def test_the_default_high_risk_paths(self):
        cfg = fx.cfg()
        for path in ("src/auth/login.py", "lib/OAuthClient.ts", "app/Session.php", "billing/invoice.py", "svc/stripe_webhook.go", "db/migrations/0001.sql",
                     "helm/values.yaml", "deploy/helm/templates/x.yaml", "gitops/prod/app.yaml", "ops/ansible/site.yml", "Dockerfile", "svc/Dockerfile.prod", ".github/dependabot.yml",
                     "src/permissions/checks.py", "permissions/x.py", "lib/acl.py", "pkg/user_acl_test.go", "firestore.rules", "db/storage.rules", "infra/main/vpc.py",
                     "ops/roles/web/tasks/main.yml", "policies/admin.json", "cloud/iam/bindings.yaml", "config/secrets/prod.enc", "main.tf", "modules/net/variables.tf",
                     "k8s/deployment.yaml", "deploy/k8s/base/svc.yaml", "manifests/app.yaml", "cluster/manifests/ns.yaml", "terraform/x.hcl",
                     "deploy/run.sh", "scripts/deploy.sh", "ops/deploy-prod.yml", "functions/index.js", "firebase.json", "web/firebase.json", "cloudbuild.yaml",
                     "ci/cloudbuild.prod.yaml", "docker/Dockerfile.dev", "compose.yaml", "docker-compose.yml" if False else "infra/compose.prod.yml", "charts/app/values.yaml",
                     "k/charts/x/Chart.yaml"):
            self.assertTrue(cfg.high_risk(path), path)
        for path in ("src/parser.py", "docs/guide.md", "README.md", "src/infrastructure.md", "web/roles.ts", "docs/k8s.md", "src/main.tfx", "notes/policies.txt",
                     "src/functions.py", "lib/functions/x.py", "docs/compose.md", "src/charts.ts"):
            self.assertFalse(cfg.high_risk(path), path)
        self.assertEqual(cfg.limit("max_turns"), 150, "limits left out take the default")
        self.assertEqual(str(cfg.tz), "America/Los_Angeles")

    def change(self, old, new):
        self.assertIn(old, fx.BUSINESS)
        return fx.BUSINESS.replace(old, new)

    def test_the_heartbeats_interval(self):
        """`limits.tick_minutes`: how often the heartbeat starts a tick.
        Optional, 10 by default, 2 to 30."""
        self.assertNotIn("tick_minutes", fx.BUSINESS)
        self.assertEqual(config.parse(fx.BUSINESS).limit("tick_minutes"), 10, "left out: the default")
        for minutes in (2, 3, 10, 15, 30):
            cfg = config.parse(self.change("  timeout_minutes: 90\n", f"  timeout_minutes: 90\n  tick_minutes: {minutes}\n"))
            self.assertEqual(cfg.limit("tick_minutes"), minutes)
        for bad in ("0", "1", "31", "60", "-10", "ten", "10.5", '"10"', "true", "[10]", ""):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(self.change("  timeout_minutes: 90\n", f"  timeout_minutes: 90\n  tick_minutes: {bad}\n"))
        with self.assertRaises(config.ConfigError):
            config.parse(self.change("  timeout_minutes: 90\n", "  timeout_minutes: 90\n  tick_seconds: 30\n"))
        self.assertEqual((config.LIMIT_DEFAULTS["tick_minutes"], config.LIMIT_RANGES["tick_minutes"]), (10, (2, 30)))
        # This repository's own file loads, and says what it means.
        self.assertTrue(2 <= own_business().limit("tick_minutes") <= 30)

    def test_rejects_what_it_does_not_understand(self):
        bad = {
            "unknown key": fx.BUSINESS + "surprise: 1\n",
            "unknown limit": self.change("  timeout_minutes: 90\n", "  timeout_minutes: 90\n  max_everything: 1\n"),
            "limit out of range": self.change("max_parallel_work: 2", "max_parallel_work: 0"),
            "limit not a number": self.change("max_parallel_work: 2", "max_parallel_work: lots"),
            "no allowed actors": self.change("allowed_actors:\n  - alice\n", "allowed_actors: []\n"),
            "bot in allowed actors": self.change("  - alice\n", '  - "x[bot]"\n'),
            "org with a slash": self.change("org: acme", "org: acme/evil"),
            "repo glob with a slash": self.change('  - "*-archive"', '  - "../x"'),
            "label with a space": self.change("ready: agent-ready", 'ready: "agent ready"'),
            "two labels the same": self.change("stuck: agent-stuck", "stuck: agent-working"),
            "no blocked label": self.change("  blocked: agent-blocked\n", ""),
            "lead label the same as another": self.change("  state: agent-state\n", "  state: agent-state\n  lead: agent-filed\n"),
            "lead label with a space": self.change("  state: agent-state\n", '  state: agent-state\n  lead: "agent lead"\n'),
            "no gate reviewer": self.change("  gate_model: big-model\n", ""),
            "empty gate reviewer": self.change("gate_model: big-model", 'gate_model: ""'),
            "unknown second reviewer": self.change("second_reviewer: claude", "second_reviewer: psychic"),
            "old review keys": self.change("  prefilter_model: hive\n", "  engine: local\n"),
            "high-risk paths not a list": self.change("  second_reviewer: claude\n", "  second_reviewer: claude\n  high_risk_paths: everything\n"),
            "gateway not a url": self.change("http://gateway.example:4000", '"gateway; rm -rf /"'),
            "unknown merge method": self.change("merge_method: squash", "merge_method: yolo"),
            "unknown timezone": self.change("America/Los_Angeles", "Mars/Olympus"),
            "missing org": self.change("org: acme\n", ""),
            "runner with a space": self.change("lane: acme-lab", 'lane: "self hosted"'),
            "skip_forks not a boolean": self.change("skip_forks: true", "skip_forks: 1"),
        }
        for name, text in bad.items():
            with self.assertRaises(config.ConfigError, msg=name):
                config.parse(text)

    def test_fallback_gate_models_are_an_ordered_list_of_other_models(self):
        self.assertEqual(fx.cfg().review_gate_fallback_models, (), "none unless the business names some")
        line = "  gate_model: big-model\n"
        for text, expected in (("  gate_fallback_models: [spare-model, third.model:x/1]\n", ("spare-model", "third.model:x/1")),
                               ("  gate_fallback_models:\n    - spare-model\n", ("spare-model",)), ("  gate_fallback_models: []\n", ())):
            cfg = config.parse(self.change(line, line + text))
            self.assertEqual((cfg.review_gate_model, cfg.review_gate_fallback_models), ("big-model", expected))
        bad = {
            "not a list": "  gate_fallback_models: spare-model\n",
            "a number": "  gate_fallback_models: [5]\n",
            "an empty name": '  gate_fallback_models: [""]\n',
            "a name with a space": '  gate_fallback_models: ["spare model"]\n',
            "the same model twice": "  gate_fallback_models: [spare-model, spare-model]\n",
            "the gate model again": "  gate_fallback_models: [big-model]\n",
            "more than three": "  gate_fallback_models: [a, b, c, d]\n",
            "another spelling of the key": "  gate_fallback_model: spare-model\n",
        }
        for name, text in bad.items():
            with self.assertRaises(config.ConfigError, msg=name):
                config.parse(self.change(line, line + text))
        # This business: a fallback, if it names one, is not the gate model.
        real = own_business()
        self.assertNotIn(real.review_gate_model, real.review_gate_fallback_models)

    def test_fallback_design_judges_are_an_ordered_list_of_other_models(self):
        """EXAMPLE-646: `review.vision_fallback_models`, as the gate's."""
        line = "  gate_model: big-model\n"
        cfg = config.parse(self.change(line, line + "  vision_model: eye-model\n  vision_fallback_models: [spare-eye, other.eye:x/1]\n"))
        self.assertEqual((cfg.review_vision_model, cfg.review_vision_fallback_models), ("eye-model", ("spare-eye", "other.eye:x/1")))
        for name, text in {"not a list": "  vision_fallback_models: spare-eye\n", "a number": "  vision_fallback_models: [5]\n",
                           "the same model twice": "  vision_fallback_models: [a, a]\n", "the judge again": "  vision_fallback_models: [eye-model]\n",
                           "more than three": "  vision_fallback_models: [a, b, c, d]\n"}.items():
            with self.assertRaises(config.ConfigError, msg=name):
                config.parse(self.change(line, line + "  vision_model: eye-model\n" + text))

    def test_exclusions(self):
        cfg = fx.cfg()
        self.assertIsNone(cfg.excluded_reason(fx.repo("app")))
        self.assertIn("paused", cfg.excluded_reason(fx.repo("paused")))
        self.assertIn("*-archive", cfg.excluded_reason(fx.repo("thing-archive")))
        self.assertIn("*-archive", cfg.excluded_reason(fx.repo("Thing-Archive")), "matching ignores case")
        self.assertEqual(cfg.excluded_reason(fx.repo("x", archived=True)), "archived")
        self.assertEqual(cfg.excluded_reason(fx.repo("x", fork=True)), "fork")
        self.assertEqual(cfg.excluded_reason(fx.repo("control")), "the control repo")
        self.assertEqual(cfg.excluded_reason(fx.repo("Control")), "the control repo")
        self.assertIsNotNone(cfg.excluded_reason({"name": "bad name"}))

    def test_the_control_repo_is_excluded_even_when_not_listed(self):
        cfg = config.parse(fx.BUSINESS.replace("  - paused\n", ""))
        self.assertEqual(cfg.excluded_reason(fx.repo("control")), "the control repo")

    def test_public_repositories_never_get_the_lab_lane(self):
        cfg = fx.cfg()
        self.assertEqual(cfg.runner_for(fx.repo("x", public=True)), "ubuntu-latest")
        self.assertEqual(cfg.runner_for(fx.repo("x")), "acme-lab")
        self.assertEqual(cfg.runner_for({"name": "x", "private": False}), "ubuntu-latest")
        self.assertEqual(cfg.runner_for({"name": "x"}), "acme-lab", "unknown visibility is treated as private")
        self.assertEqual(cfg.runner_for({"name": "x", "visibility": "internal"}), "acme-lab")


class ControlRepository(unittest.TestCase):
    """`scope.control_repo` (docs/security.md, "What ghosts never change")."""

    def test_closed_by_default_gated_when_said(self):
        self.assertEqual(fx.cfg().excluded_reason({"name": fx.CONTROL}), "the control repo")
        self.assertIsNone(fx.gated_cfg().excluded_reason({"name": fx.CONTROL}))
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: open\n"))

    def test_the_closed_paths(self):
        for path, entry in ((".github/workflows/tick.yml", ".github/**"), ("./.GitHub/x", ".github/**"), ("broker/broker.py", "broker/broker.py"),
                            ("broker/new.py", "broker/**"), ("scripts/account_token.py", "scripts/account_token.py"), ("AGENTS.md", "steering"),
                            ("POLICY.yml", ""),   # the stricter path since 2026-12-02
                            ("scripts/agentlib/controlpaths.py", "scripts/agentlib/controlpaths.py"),
                            ("scripts/agentlib/planner.py", ""),   # gated since 2026-12-01: open for authoring, a person merges
                            ("scripts/agentlib/groom.py", ""), ("brokerage.py", ""), ("docs/security.md", "")):
            self.assertEqual(config.control_closed(path), entry, path)


class ThisRepository(unittest.TestCase):
    """The real business.yml and schedules/ must always load."""

    def test_business_yml_loads(self):
        cfg = own_business()
        self.assertTrue(cfg.org and cfg.allowed_actors and cfg.lane)
        # Closed to ghosts, unless the business chose the gate (a person merges, CONTROL_CLOSED stays closed).
        self.assertTrue(cfg.excluded_reason({"name": cfg.control_repo}) is not None or cfg.control_repo_mode == "gated")

    def test_schedules_load_and_web_jobs_do_not_start_agents(self):
        from agentlib import schedules

        loaded = schedules.load_all(os.path.join(config.repo_root(), "schedules"))
        self.assertGreaterEqual(len(loaded), 1)
        for schedule in loaded:
            if "web" in schedule.tools:
                self.assertFalse(schedule.auto_start, f"{schedule.id}: web-derived tickets wait for a person")
            if schedule.auto_start:
                self.assertEqual(schedule.tools, ("github-read",), schedule.id)
                self.assertIn(schedule.visibility, ("private", "public"), f"{schedule.id}: one run per visibility, so public tickets are possible at all")

    def test_every_job_s_model_resolves(self):
        """docs/schedules.md, "Which model": each job is local or frontier
        under this business.yml, and would be under `schedule_model: local`."""
        import dataclasses

        from agentlib import schedules

        cfg = own_business()
        for schedule in schedules.load_all(os.path.join(config.repo_root(), "schedules")):
            self.assertIn(schedules.model_of(schedule, cfg), schedules.MODELS, schedule.id)
            if cfg.schedule_local_model:
                self.assertIn(schedules.model_of(schedule, dataclasses.replace(cfg, schedule_model="local")), schedules.MODELS, schedule.id)

    def test_the_lab_model_settings(self):
        good = config.parse(open(os.path.join(config.repo_root(), "business.yml"), encoding="utf-8").read())
        self.assertIsInstance(good.schedule_local_model, str)
        text = open(os.path.join(config.repo_root(), "business.yml"), encoding="utf-8").read()
        for bad in ("schedule_local: hive\n", "schedule_local:\n  model: hive\n  other: 1\n", "schedule_local:\n  search_url: not a url\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(_without_local(text) + bad)
        with self.assertRaises(config.ConfigError):
            config.parse("".join(line for line in _without_local(text).splitlines(keepends=True) if not line.startswith("schedule_model:"))
                         + "schedule_model: local\n")
        made = config.parse(_without_local(text) + "schedule_local:\n  model: hive\n  search_url: http://search.example:8080/\n")
        self.assertEqual((made.schedule_local_model, made.schedule_search_url), ("hive", "http://search.example:8080"))

    def test_public_repositories_route_to_whatever_the_business_file_says(self):
        cfg = own_business()
        self.assertEqual(cfg.runner_for({"name": "x", "visibility": "public"}), cfg.public_runner)
        self.assertEqual(cfg.runner_for({"name": "x", "visibility": "private"}), cfg.lane)


def _without_local(text: str) -> str:
    """business.yml without its `schedule_local` block."""
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        if line.startswith("schedule_local:"):
            skipping = True
            continue
        if skipping and (line.startswith("  ") or not line.strip()):
            continue
        skipping = False
        out.append(line)
    return "".join(out)


if __name__ == "__main__":
    unittest.main()
