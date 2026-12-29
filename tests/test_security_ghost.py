"""The security ghost in the schedule machinery
(docs/security-ghost.md): the `security` kind and its rules, the business's
security.yml, what crosses from the scanner lane, the bundles and GitHub's
settings in the prepare job, the model job's triage, the file job's tracker
items (each finding once, a secret as a rotate step for the founders, never
its value), and the owners-only stub that keeps the tracker request.
Fixtures only: a made-up organisation.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import shutil
import unittest
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T

from agentlib import handoff, ownersdigest, repohome, schedcatalog, scheduledraft, schedules, security, ticketstyle, trackeritems
from agentlib.github import GitHubError

import schedule  # scripts/schedule.py
from test_digest_size import held_to_githubs_limit
from test_schedule_cadence import local_cfg
from test_tracker_items import TRACKER_BUSINESS

SECRET = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
COMMIT = "c0ffee" + "0" * 34
JOB = ("---\nname: Security nightly\nwhen: daily 02:40\nkind: security\nscan: nightly\ntools: [github-read]\nmodel: local\nfile_to: tracker\n"
       "may_file: {may_file}\nno_public: true\naudience: owners\npage: true\n{extra}---\nTriage tonight's findings: worst first, duplicates, false positives.\n")


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def job(may_file=3, extra=""):
    return JOB.format(may_file=may_file, extra=extra)


def tracker_cfg():
    from agentlib import config
    import dataclasses
    return dataclasses.replace(config.parse(TRACKER_BUSINESS), schedule_model="local", schedule_local_model="hive")


def leaked():
    return security.parse("gitleaks", json.dumps([{"RuleID": "github-pat", "File": "deploy/.env", "StartLine": 3, "Commit": COMMIT, "Secret": SECRET}]), "app")[0]


def _leak(path, n):
    return security.parse("gitleaks", json.dumps([{"RuleID": "github-pat", "File": path, "StartLine": n, "Commit": COMMIT}]), "app")[0]


def advisory(name="lodash", target="app", score="9.8"):
    data = {"results": [{"source": {"path": f"/scan/{target}/package-lock.json"}, "packages": [{
        "package": {"name": name, "version": "4.17.20", "ecosystem": "npm"}, "groups": [{"ids": [f"GHSA-{name}"], "max_severity": score}],
        "vulnerabilities": [{"id": f"GHSA-{name}", "summary": "Command injection",
                             "affected": [{"ranges": [{"events": [{"introduced": "0"}, {"fixed": "4.17.21"}]}]}]}]}]}]}
    return security.parse("osv-scanner", json.dumps(data), target)[0]


class TheKind(unittest.TestCase):
    def test_a_security_job_loads_with_its_scan_set(self):
        made = schedules.parse("security-nightly", job())
        self.assertEqual((made.kind, made.scan, made.audience, made.file_to, made.no_public), ("security", "nightly", "owners", "tracker", True))
        self.assertEqual(schedules.parse("security-weekly", job().replace("scan: nightly", "scan: weekly")).scan, "weekly")

    def test_its_rules(self):
        for label, text in {
            "a frontier model": job().replace("model: local", "model: frontier"),
            "no model said": job().replace("model: local\n", ""),
            "the web": job().replace("tools: [github-read]", "tools: [github-read, web]"),
            "members": job().replace("audience: owners", "audience: members"),
            "may write in public": job().replace("no_public: true\n", ""),
            "public repositories only": job(extra="visibility: public\n"),
            "files to GitHub": job().replace("file_to: tracker\n", "").replace("no_public: true", "visibility: private"),
            "no scan set": job().replace("scan: nightly\n", ""),
            "another scan set": job().replace("scan: nightly", "scan: hourly"),
            "a scan set on a digest": job().replace("kind: security\n", ""),
            "starts by itself": job(extra="auto_start: true\n"),
            "the shared shape": job(extra="shape: ticket\n"),
            "acts": job(extra="may_create: 1\n"),
        }.items():
            with self.assertRaises(schedules.ScheduleError, msg=label):
                schedules.parse("security-nightly", text)

    def test_owners_only_may_file_for_a_security_job_and_no_other(self):
        self.assertEqual(schedules.parse("security-nightly", job(may_file=10)).may_file, 10)
        self.assertEqual(schedules.parse("security-nightly", job(may_file="all")).may_file, schedules.ALL)
        digest = ("---\nname: Cost guard\nwhen: daily 07:05\ntools: [github-read]\naudience: owners\nfile_to: tracker\nmay_file: 2\n---\n"
                  "Yesterday's cost and margin, for the owners.\n")
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("cost-guard", digest)

    def test_a_copy_from_the_schedules_screen_loads_and_files_nothing(self):
        _path, copy = scheduledraft.screen_text("duplicate_job", {"job": "security-nightly", "new_id": "copy-of-it", "name": "A copy", "to": {}}, job())
        made = schedules.parse("copy-of-it", copy)
        self.assertEqual((made.kind, made.may_file, made.auto_start), ("security", 0, False))

    def test_the_store_sees_a_digest_for_owners(self):
        made = schedules.parse("security-nightly", job())
        (event,) = schedcatalog.catalog_events("example", "example", [made], None, None, "America/Los_Angeles", 3, fx.NOW)
        self.assertEqual((event["payload"]["kind"], event["payload"]["audience"]), ("digest", "owners"))

    def test_the_answer_is_never_asked_for_a_proposals_block(self):
        self.assertIsNone(schedule.proposals_follow_up(schedules.parse("security-nightly", job())))


class TheFile(unittest.TestCase):
    def test_our_own_public_names_only(self):
        spec = security.load_spec({"allowed_hosts": ["example.org"], "endpoints": {"site": {"url": "https://staging.example.org/", "stage": "staging"}},
                                   "images": {"app": {"ref": "ghcr.io/acme/app", "tag_from": "app"}}, "charts": ["infra:helm"]})
        self.assertEqual(spec["endpoints"], [{"name": "site", "url": "https://staging.example.org/", "stage": "staging"}])
        self.assertEqual(spec["charts"], [{"repo": "infra", "path": "helm"}])
        for label, data in {
            "an address": {"allowed_hosts": ["10." + "0.0.5"]},  # built, so the repository holds no address
            "a LAN name": {"allowed_hosts": ["nas" + ".lan"]},
            "a .local name": {"allowed_hosts": ["box.lab" + ".local"]},
            "localhost": {"allowed_hosts": ["localhost"]},
            "a third party": {"allowed_hosts": ["example.org"], "endpoints": {"x": {"url": "https://other.com", "stage": "production"}}},
            "plain http": {"allowed_hosts": ["example.org"], "endpoints": {"x": {"url": "http://example.org", "stage": "production"}}},
            "no stage": {"allowed_hosts": ["example.org"], "endpoints": {"x": {"url": "https://example.org", "stage": "prod"}}},
            "a tag and tag_from": {"images": {"a": {"ref": "ghcr.io/acme/a", "tag": "1", "tag_from": "a"}}},
            "a path out": {"charts": ["infra:../etc"]},
            "an unknown key": {"targets": []},
        }.items():
            with self.assertRaises(security.SpecError, msg=label):
                security.load_spec(data)

    def test_this_repositorys_file_loads_when_there_is_one(self):
        path = os.path.join(fx.ROOT if hasattr(fx, "ROOT") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))), security.SPEC_FILE)
        if not os.path.isfile(path):
            self.skipTest("this business has no security.yml")
        spec, notes = schedule.security_spec(os.path.dirname(path))
        self.assertEqual(notes, [])
        self.assertTrue(all(security._allowed(e["url"].split("/")[2], spec["allowed_hosts"]) for e in spec["endpoints"]))


class Crossing(unittest.TestCase):
    def test_a_finding_from_another_job_is_held_to_the_shape_again(self):
        good = advisory()
        self.assertEqual(security.clean(good), good)
        for bad in ({**good, "id": "nope"}, {**good, "tool": "rm"}, {**good, "kind": "money"}, {**good, "severity": "urgent"}, "text", None):
            self.assertIsNone(security.clean(bad), bad)
        planted = security.clean({**leaked(), "detail": f"value {SECRET}", "title": SECRET, "fix": SECRET})
        self.assertNotIn(SECRET, json.dumps(planted))
        self.assertEqual((planted["path"], planted["rule"], planted["commit"]), ("deploy/.env", "github-pat", COMMIT))

    def test_the_scan_document_keeps_each_finding_once_worst_first(self):
        doc = security.scan_document({"findings": [advisory(score="5.0"), leaked(), leaked(), {"id": "x"}], "ran": [{"tool": "semgrep", "target": "app", "status": "missing"},
                                                                                                                 {"tool": "evil", "status": "ok"}], "notes": ["n", 3]})
        self.assertEqual([f["kind"] for f in doc["findings"]], ["secret", "dependency"])
        self.assertEqual(doc["ran"], [{"tool": "semgrep", "target": "app", "status": "missing"}])
        self.assertEqual(doc["notes"], ["n"])

    def test_the_model_sees_no_detail_and_no_fix(self):
        (view,) = security.model_view([advisory()])
        self.assertNotIn("detail", view)
        self.assertNotIn("fix", view)


class Items(unittest.TestCase):
    def test_a_secret_goes_to_the_coordinators_lane_for_a_builder_to_check(self):
        entry = security.tracker_entry(dict(leaked(), checked="check", reason="still in that file at the head"), "Security nightly", public=True, owner="alice")
        self.assertNotIn(SECRET, json.dumps(entry))
        self.assertEqual((entry["labels"], entry["assignee"], entry["identity"]), (["for:coordinator"], "", security.key_of(leaked())))
        self.assertNotIn("needs-owner", entry["labels"])
        self.assertIn("deploy/.env", entry["text"])
        self.assertIn(COMMIT, entry["text"])
        self.assertIn("Who can start it: a builder", entry["text"])
        self.assertIn(f"secrets.app.false_positives", entry["text"])
        self.assertIn(f"`{leaked()['id']}` under `secrets.app.confirmed`", entry["text"])
        self.assertIn("What code saw: still in that file at the head", entry["text"])
        self.assertEqual(ticketstyle.title_problems(entry["title"]), [], entry["title"])

    def test_the_owners_card_is_one_card_for_every_confirmed_credential(self):
        found = [security.parse("gitleaks", json.dumps([{"RuleID": rule, "File": f"src/{n}.py", "StartLine": n + 1, "Commit": COMMIT}]), "app")[0]
                 for n, rule in enumerate(("github-pat", "aws-access-token", "stripe-access-token"))]
        card = security.rotate_entry([dict(f, checked="confirmed") for f in found], "Acme", "Security nightly", public=["app"], owner="alice")
        self.assertEqual(card["title"], "Rotate 3 credentials found in Acme repositories")
        self.assertEqual(ticketstyle.title_problems(card["title"]), [])
        self.assertEqual((card["labels"], card["assignee"]), (["needs-owner"], "alice"))
        self.assertTrue(trackeritems.IDENTITY_RE.fullmatch(card["identity"]))
        self.assertEqual(card["identity"], security.rotate_key(list(reversed(found))), "the same credentials are the same card")
        for f in found:
            self.assertIn(f"Credential {f['id']}: {COMMIT}:{f['path']}:{f['rule']}:{f['line']}", card["text"])
        self.assertIn("the AWS console", card["text"])
        self.assertIn("1. ", card["text"])
        self.assertIn("3. ", card["text"])
        self.assertIn("treat those as already seen", card["text"])
        from agentlib import ownerlane
        self.assertEqual(ownerlane.reserved_reason(ownerlane.why_lines(card["text"])), "secret")
        self.assertEqual(sorted(security.fingerprints_in(card["text"])), sorted(security.fingerprint(f) for f in found))
        self.assertEqual(security.covered_by_rotate([{"key": card["identity"], "labels": card["labels"], "text": card["text"]}]), {f["id"] for f in found})
        self.assertIsNotNone(trackeritems.item("schedule/x", "X", card["title"], card["text"], card["labels"], card["assignee"], None, None, doc=card["doc"]))

    def test_a_fix_is_decision_ready_and_a_ghost_may_take_it(self):
        entry = security.tracker_entry(advisory(), "Security nightly", public=False)
        self.assertEqual(ticketstyle.title_problems(entry["title"]), [])
        self.assertEqual(entry["labels"], [])
        for heading in ("What this is", "Why it matters", "If you accept", "If you decline", "Size and risk", "Who raised it", "Done when", "Repository: app"):
            self.assertIn(heading, entry["text"])
        self.assertNotIn("Not in scope", entry["text"])
        public = security.tracker_entry(advisory(), "Security nightly", public=True)
        self.assertIn("never the flaw", public["text"])

    def test_every_titles_meets_the_standard(self):
        settings = security.settings_finding("app", "branch-protection", "medium", "the default branch main is not protected", "Settings, Rules")
        headers = security.parse("headers", json.dumps({"sites": [{"url": "https://example.org", "tls": {"days_left": 3, "version": "TLSv1.3"}}]}), "endpoints")[0]
        for item in (leaked(), advisory(), advisory(name="@scope/pkg"), settings, headers):
            entry = security.tracker_entry(item, "Security nightly", public=False)
            self.assertEqual(ticketstyle.title_problems(entry["title"]), [], entry["title"])
        self.assertEqual(security.tracker_entry(settings, "x", False, "alice")["labels"], ["needs-owner"])

    def test_the_request_block_carries_the_finding_identity(self):
        entries = [security.tracker_entry(f, "Security nightly", False) for f in (leaked(), advisory())]
        [(sid, run, wanted)] = trackeritems.requests("x\n" + trackeritems.block("security-nightly", 9, entries))
        self.assertEqual((sid, run, [w["identity"] for w in wanted]), ("security-nightly", 9, [security.key_of(leaked()), security.key_of(advisory())]))


class Stub(unittest.TestCase):
    def test_the_stub_keeps_the_jobs_own_request_and_no_word_of_the_digest(self):
        block = trackeritems.block("security-nightly", 9, [security.tracker_entry(advisory(), "Security nightly", False)])
        other = trackeritems.block("someone-else", 9, [security.tracker_entry(advisory(), "Security nightly", False)])
        footer = ["- Note: 3 critical findings in app", block, other, "Schedule `security-nightly` (daily 02:40 America/Los_Angeles), model hive."]
        kept = ownersdigest.stub("security-nightly", footer, requests=True)
        self.assertIn(block, kept)
        self.assertNotIn(other, kept)
        self.assertNotIn("3 critical", kept)
        self.assertNotIn(block, ownersdigest.stub("security-nightly", footer), "only for a security job")


class FakeRepos:
    """The four reads `settings_findings` makes, answered per repository."""

    def __init__(self, answers):
        self.answers = answers

    def _answer(self, path):
        value = self.answers.get(path.split("/")[3] if path.startswith("/repos/") else "", {}).get(path.split("/", 4)[4].split("/")[0])
        if isinstance(value, int):
            raise GitHubError(value, "GET", path, "no")
        return value if value is not None else {}

    def request(self, method, path, params=None, body=None):
        return self._answer(path)

    def get(self, path, **params):
        if "/rules/branches/" in path:
            value = self.answers.get(path.split("/")[3], {}).get("rules", [])
            if isinstance(value, int):
                raise GitHubError(value, "GET", path, "no")
            return value
        return self._answer(path)


class Settings(unittest.TestCase):
    def test_what_can_be_read_is_a_finding_and_what_cannot_is_said(self):
        cfg = fx.cfg()
        repos = [{"name": "app", "private": False, "visibility": "public", "default_branch": "main",
                  "security_and_analysis": {"secret_scanning": {"status": "disabled"}, "secret_scanning_push_protection": {"status": "enabled"}}},
                 {"name": "api", "private": True, "visibility": "private", "default_branch": "main"}]
        gh = FakeRepos({"app": {"vulnerability-alerts": 404, "branches": {"protected": False}, "rules": [], "actions": {"default_workflow_permissions": "write"}},
                        "api": {"vulnerability-alerts": 403, "branches": {"protected": False}, "rules": [{"type": "pull_request"}], "actions": 403}})
        found, notes = schedule.settings_findings(gh, cfg, repos)
        rules = sorted((f["target"], f["rule"], f["severity"]) for f in found)
        self.assertEqual(rules, [("app", "branch-protection", "medium"), ("app", "dependabot-alerts", "medium"), ("app", "secret-scanning", "high"),
                                 ("app", "workflow-permissions", "medium")])
        self.assertTrue(all(f["kind"] == "settings" and f["tool"] == security.SETTINGS_TOOL for f in found))
        said = " ".join(notes)
        for what in ("secret scanning and push protection", "Dependabot alerts", "Actions' default workflow permissions"):
            self.assertIn(what, said)
        self.assertIn("api", said)


class Bundles(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(__import__("tempfile").TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp}))
        self.homes = repohome.Homes()
        self.calls = []

    def runner(self, argv, env, timeout):
        self.calls.append((argv, env))
        if "bundle" in argv:
            with open(argv[argv.index("create") + 1], "wb") as handle:
                handle.write(b"# v2 git bundle\n")
        return mock.Mock(returncode=0, stderr="", stdout="a" * 40 + " 1766732400\n" if "log" in argv else "")

    def test_the_token_goes_through_the_environment_never_in_an_argument(self):
        token = "ghs_" + "a" * 36
        repos = [{"name": "app", "size": 10, "private": True, "visibility": "private"}, {"name": "site", "size": 5, "private": False, "visibility": "public"}]
        with mock.patch.dict(os.environ, {"GH_TOKEN": token, "GITHUB_SERVER_URL": "http://forge.test:3000"}):   # a job on the forge
            done, skipped = schedule.bundle_repos(fx.cfg(), repos, os.path.join(self.tmp, "repos"), self.homes, runner=self.runner)
        self.assertEqual([(d["name"], d["public"]) for d in done], [("site", True), ("app", False)], "smallest first, public ones too")
        self.assertEqual(skipped, [])
        for argv, env in self.calls:
            self.assertFalse(any(token in a for a in argv), argv)
            self.assertFalse(any("@github.com" in a for a in argv), argv)
        clone_env = next(env for argv, env in self.calls if "clone" in argv)
        self.assertEqual((clone_env["GIT_CONFIG_KEY_0"], clone_env["GIT_CONFIG_COUNT"]), ("credential.https://github.com.helper", "1"))
        self.assertEqual(clone_env["AGENT_GIT_TOKEN"], token)
        self.assertFalse(any("extraheader" in str(value) for value in clone_env.values()), "git sends that header on to where a redirect leads")
        bundle_env = next(env for argv, env in self.calls if "bundle" in argv)
        self.assertFalse({"GIT_CONFIG_VALUE_0", "AGENT_GIT_TOKEN"} & set(bundle_env), "bundling needs no token")

    def test_what_is_too_big_or_fails_is_skipped_and_said_without_the_token(self):
        token = "ghs_" + "b" * 36

        def runner(argv, env, timeout):
            if "clone" in argv and argv[-1].endswith("broken"):
                return mock.Mock(returncode=128, stderr=f"fatal: could not read from {token}")
            return self.runner(argv, env, timeout)

        repos = [{"name": "huge", "size": (schedule.MAX_BUNDLE_BYTES // 1024) + 1}, {"name": "broken", "size": 1}, {"name": "ok", "size": 2}]
        with mock.patch.dict(os.environ, {"GH_TOKEN": token}):
            done, skipped = schedule.bundle_repos(fx.cfg(), repos, os.path.join(self.tmp, "repos"), self.homes, runner=runner)
        self.assertEqual([d["name"] for d in done], ["ok"])
        self.assertEqual(len(skipped), 2)
        self.assertTrue(any(s.startswith("huge: not bundled") for s in skipped))
        self.assertFalse(any(token in s for s in skipped), skipped)


    def test_a_repository_that_moved_is_cloned_from_the_forge_with_the_forges_token(self):
        self.homes = repohome.Homes((repohome.Lives("app", "forge"), repohome.Lives("site", "github"), repohome.Lives("tool", "github")))
        github, forge = "ghs_" + "a" * 36, "f" * 40
        repos = [{"name": name, "size": size} for size, name in enumerate(("app", "site", "lost"), 1)]
        env = {"GH_TOKEN": github, "FORGE_GIT_TOKEN": forge, "FORGE_INTERNAL_URL": "http://forge.test:3000"}
        with mock.patch.dict(os.environ, env):
            done, skipped = schedule.bundle_repos(fx.cfg(), repos, os.path.join(self.tmp, "repos"), self.homes, runner=self.runner)
        self.assertEqual([d["name"] for d in done], ["app", "site"])
        self.assertEqual(len(skipped), 1)
        self.assertIn("lost: not bundled, nobody knows where", skipped[0])
        clones = {argv[-2]: env for argv, env in self.calls if "clone" in argv}
        self.assertEqual(set(clones), {"http://forge.test:3000/acme/app.git", "https://github.com/acme/site.git"})
        for url, token in (("http://forge.test:3000/acme/app.git", forge), ("https://github.com/acme/site.git", github)):
            server = url.split("/acme/")[0]
            self.assertEqual((clones[url]["GIT_CONFIG_KEY_0"], clones[url]["GIT_CONFIG_COUNT"]), (f"credential.{server}.helper", "1"))
            self.assertEqual(clones[url]["AGENT_GIT_TOKEN"], token)

    def test_a_job_takes_the_copy_of_one_that_moved_and_says_so(self):
        """At GitHub and on the forge alike, unless it holds a token that reads it where it lives: it would be in no scan at all."""
        self.homes = repohome.Homes((repohome.Lives("app", "forge"), repohome.Lives("site", "github")))
        token = "ghs_" + "a" * 36
        repos = [{"name": name, "size": size} for size, name in enumerate(("app", "site", "lost"), 1)]

        def bundled(**env):
            self.calls = []
            with mock.patch.dict(os.environ, {"GH_TOKEN": token, **env}):
                for name in (n for n in ("FORGE_INTERNAL_URL", "FORGE_GIT_TOKEN", "AGENT_RUN_PLACE", "FORGEJO_ACTIONS", "GITEA_ACTIONS") if n not in env):
                    os.environ.pop(name, None)
                done, notes = schedule.bundle_repos(fx.cfg(), repos, os.path.join(self.tmp, "repos"), self.homes, runner=self.runner)
            self.copies = {d["name"]: d["copy"] for d in done if "copy" in d}
            return [d["name"] for d in done], notes, {argv[-2]: env for argv, env in self.calls if "clone" in argv}

        done, notes, clones = bundled()
        self.assertEqual(done, ["app", "site"])
        self.assertEqual(set(clones), {"https://github.com/acme/app.git", "https://github.com/acme/site.git"})
        self.assertEqual(clones["https://github.com/acme/app.git"]["AGENT_GIT_TOKEN"], token)
        self.assertEqual(self.copies, {"app": "a" * 40 + " 1766732400"}, "what is read where it lives is no copy")
        self.assertFalse(any("AGENT_GIT_TOKEN" in env for argv, env in self.calls if "log" in argv))
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("lost: not bundled, nobody knows where", notes[0])
        here = "http://forge.test:3000"
        for place in ({"AGENT_RUN_PLACE": "forge"}, {"FORGEJO_ACTIONS": "true", "FORGE_INTERNAL_URL": here}):     # the scheduled run there has no such token
            with self.subTest(place=place):
                again, said, copies = bundled(**place)
                self.assertEqual((again, said, set(copies)), (done, notes, set(clones)))
                self.assertEqual(self.copies, {"app": "a" * 40 + " 1766732400"})
        own = "f" * 40
        done, _notes, clones = bundled(FORGE_INTERNAL_URL=here, FORGE_GIT_TOKEN=own)
        self.assertEqual((done, set(clones), self.copies), (["app", "site"], {here + "/acme/app.git", "https://github.com/acme/site.git"}, {}))
        self.assertEqual(clones[here + "/acme/app.git"]["AGENT_GIT_TOKEN"], own)


class Steps(T.Base):
    """The model job and the file job of a security run."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="security-nightly", IN_ACCOUNT="1", MODEL_RESULT="success", HANDOFF_TAR=os.path.join(self.tmp.name, "out", "schedule-out.tar"))
        self.text = job()
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: tracker_cfg())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def hand_over(self, settings=(), scanned=(), scanner=True, public=(), looked=False, **known):
        """The prepare job's archive (settings, plan) and the scan's file, as the workflow leaves them."""
        area = os.path.join(self.tmp.name, "prep")
        shutil.rmtree(area, ignore_errors=True)
        os.makedirs(os.path.join(area, "security"))
        with open(os.path.join(area, "security", "settings.json"), "w") as handle:
            json.dump({"schema": 1, "findings": list(settings)}, handle)
        with open(os.path.join(area, "security", "plan.json"), "w") as handle:
            json.dump({"schema": 1, "scan": "nightly", "scanner": scanner, "notes": ["site: not bundled, about 2000 MB is past the scan's size limit"],
                       "repos": ["app"], "public": list(public), **known}, handle)
        os.makedirs(os.path.join(self.tmp.name, "doctor-tar"), exist_ok=True)
        tar = os.path.join(self.tmp.name, "doctor-tar", "schedule-in.tar")
        handoff.pack(area, tar)
        # Where each job reads it: the model job's checked copy, and the file job's download.
        for folder in ("scan-in", "scan-fetched"):
            self.put(folder, "findings.json", {"schema": 1, "findings": list(scanned), "ran": [{"tool": "semgrep", "target": "app", "status": "ok" if looked else "missing"}], "notes": []})
        os.environ["IN_SHA256"] = handoff.sha256(tar)
        os.environ["SCAN_SHA256"] = handoff.sha256(os.path.join(self.tmp.name, "scan-in", "findings.json"))
        os.environ["SCAN_RESULT"] = "success"
        return area

    def answer(self, text, result=None):
        out = os.path.join(self.tmp.name, "result")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        with open(os.path.join(out, "answer.md"), "w") as handle:
            handle.write(text)
        result = dict(result or {"ok": True, "model": "hive"})
        schedule.write_code_read(out, result.pop("code_read", None))
        with open(os.path.join(out, "run.json"), "w") as handle:
            json.dump(result, handle)
        os.makedirs(os.path.join(self.tmp.name, "out"), exist_ok=True)
        handoff.pack(out, os.path.join(self.tmp.name, "out", "schedule-out.tar"))

    def plan(self, filed=(), covered=()):
        with mock.patch.object(schedule, "filed_keys", lambda cfg, notes, with_covered=False: (set(filed), set(covered)) if with_covered else set(filed)):
            schedule.plan_tickets()
        return json.loads(self.get("schedule-file", "tickets.json"))

    def test_a_found_secret_goes_to_a_builder_first_each_finding_once_and_the_triage_held_to_code(self):
        dup, other, low = advisory("lodash"), advisory("minimist"), advisory("left-pad", score="2.0")
        settings = [security.settings_finding("app", "branch-protection", "medium", "the default branch main is not protected", "Settings")]
        self.hand_over(settings=settings, scanned=[dup, other, low, leaked()])
        self.answer(json.dumps({"order": [other["id"], "made-up"], "duplicates": {dup["id"]: other["id"]},
                                "false_positives": {leaked()["id"]: "a test fixture, clearly not real"}}))
        plan = self.plan(filed={security.key_of(settings[0])})
        identities = [i["identity"] for i in plan["tracker"]]
        self.assertEqual(identities, [security.key_of(leaked()), security.key_of(other)], "the secret first; the duplicate dropped; the setting filed before")
        self.assertEqual(plan["tracker"][0]["labels"], ["for:coordinator"], "the coordinator's lane, never the owner's")
        self.assertNotIn("needs-owner", json.dumps([i["labels"] for i in plan["tracker"]]))
        self.assertNotIn(SECRET, json.dumps(plan))
        digest = plan["digest"]
        self.assertIn("Triaged by the lab's model (hive)", digest)
        self.assertIn("is the same as", digest)
        self.assertIn("Filed by an earlier run, not again: 1.", digest)
        self.assertIn("Secrets for a builder to check (the coordinator's lane, never the owner's): 1 new.", digest)
        self.assertIn("semgrep: missing (app)", digest)
        self.assertIn("past the scan's size limit", digest)
        self.assertTrue(plan["result"]["ok"])

    def test_with_no_number_every_new_finding_is_filed_the_worst_first(self):
        self.text = job(may_file="all")
        found = [advisory(f"pkg{n}", score="9.8" if n == 40 else "7.5") for n in range(41)]
        self.hand_over(scanned=found)
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(len(plan["tracker"]), 41)
        self.assertEqual(plan["tracker"][0]["identity"], security.key_of(found[40]))
        self.assertIn("Not filed by this run, for the next one: 0.", plan["digest"])

    def test_one_ticket_for_the_same_rule_in_the_same_repository_and_the_next_run_files_none_of_them_again(self):
        self.text = job(may_file="all")
        same = [security.finding("semgrep", "code", "high" if n == 2 else "medium", "app", "x", path=f"src/{n}.py", line=n + 1, rule="eval") for n in range(3)]
        rule = security.finding("semgrep", "code", "medium", "app", "x", path="src/0.py", rule="sql")
        repo = security.finding("semgrep", "code", "medium", "site", "x", path="src/0.py", rule="eval")
        self.hand_over(scanned=[*same, rule, repo])
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(len(plan["tracker"]), 3)
        group = plan["tracker"][0]
        self.assertEqual(group["title"], "Fix 3 code security findings of one rule in app")
        for item in same:
            self.assertIn(f"Finding {item['id']}: {item['path']} line {item['line']}", group["text"])
        self.assertIn("Findings to fix, in the tracker: 5 new.", plan["digest"])
        self.assertIn("one for all that one fix covers: 3.", plan["digest"])
        # As the tick reads it back from the digest, and the next run from the ledger.
        ((_, _, read),) = trackeritems.requests(trackeritems.block("security-nightly", 9, plan["tracker"]))
        self.assertEqual(len(read), 3)
        filed = {entry["identity"] for entry in read} | security.filed_together(entry["text"] for entry in read)
        late = security.finding("semgrep", "code", "medium", "app", "x", path="src/9.py", rule="eval")
        self.hand_over(scanned=[*same, rule, repo, late])
        self.answer("{}")
        plan = self.plan(filed=filed)
        self.assertEqual([entry["identity"] for entry in plan["tracker"]], [security.key_of(late)], "only the new one")

    def test_a_ledger_the_store_holds_is_known_to_the_file_job_by_what_the_prepare_job_handed_on(self):
        """2026-12-24: the Tracker ledger had gone to the store too, this job has no copy of it, and "0 filed before" filed 36 tickets, 15 or more of them again."""
        self.text = job(may_file="all")
        old = [security.finding("semgrep", "code", "medium", "app", "x", path=f"src/{n}.py", line=1, rule="eval") for n in range(3)]
        new = security.finding("semgrep", "code", "medium", "app", "x", path="src/9.py", line=1, rule="eval")
        cfg = dataclasses.replace(tracker_cfg(), ledger_sources={"tracker": "dual"})
        os.environ["GH_TOKEN"] = "read-token"   # (put back with the rest of `env`)
        for known, asked, said in (({"filed": sorted(security.key_of(item) for item in old), "covered": []}, 1, False), ({}, 4, True), ({"filed": None, "covered": []}, 4, True)):
            with self.subTest(known=known), mock.patch.object(schedule.config, "load", lambda path=None: cfg), \
                 mock.patch.object(schedule.runtime, "STORE_LEDGERS", None), mock.patch.dict(schedule.ledgerread.AWAY, clear=True):
                self.hand_over(scanned=[*old, new], **known)
                self.answer("{}")
                schedule.plan_tickets()
                plan = json.loads(self.get("schedule-file", "tickets.json"))
                (entry,) = plan["tracker"]
                self.assertEqual(len(security.filed_together([entry["text"]]) | {entry["identity"]}), asked if asked == 1 else asked + 1)
                self.assertEqual("the Tracker ledger could not be read (503)" in plan["digest"], said)

    def test_a_credential_the_prepare_job_found_on_a_card_is_not_put_again(self):
        a = _leak("src/a.py", 1)
        self.hand_over_with([a], f"secrets:\n  app:\n    confirmed: [{a['id']}]\n", filed=[], covered=[a["id"]])
        self.answer("{}")
        self.assertEqual(self.plan()["tracker"], [])

    def test_an_upgrade_that_ends_several_advisories_is_one_ticket_with_every_version(self):
        first, second = (security.finding("osv-scanner", "dependency", "high", "app", f"lodash 4.0.0 (npm): {n}", path="package-lock.json", rule=f"GHSA-{n}",
                                          fix=f"Upgrade lodash to 4.{n}.0.", same="lodash@4.0.0") for n in (1, 2))
        ((group),) = security.together([first, second])
        entry = security.tracker_entry(group, "Security nightly", False)
        self.assertIn("Upgrade lodash to 4.1.0. Upgrade lodash to 4.2.0.", entry["text"])
        self.assertIn("GHSA-1", entry["text"])

    def test_more_places_than_one_ticket_holds_go_in_a_second_and_none_is_left_out(self):
        items = [security.finding("semgrep", "code", "high", "app", "x", path=f"src/{'d' * 200}/{n}.py", line=n + 1, rule="eval") for n in range(60)]
        groups = security.together(items)
        self.assertGreater(len(groups), 1)
        entries = [security.tracker_entry(group, "Security nightly", True) for group in groups]
        ((_, _, read),) = trackeritems.requests(trackeritems.block("security-nightly", 9, entries[:8]))
        self.assertEqual(len(read), min(8, len(entries)))
        named = security.filed_together(entry["text"] for entry in entries) | {entry["identity"] for entry in entries}
        self.assertLessEqual({security.key_of(item) for item in items}, named)
        self.assertEqual(len({entry["identity"] for entry in entries}), len(entries))

    def test_the_same_findings_from_another_nights_folder_are_not_filed_again(self):
        self.text = job(may_file="all")

        def night(folder):
            results = [{"check_id": "a.b.eval-used", "path": f"/tmp/security-{folder}/app/src/{n}.py", "start": {"line": n + 1}, "extra": {"severity": "ERROR"}}
                       for n in range(12)]
            return security.parse("semgrep", json.dumps({"results": results}), "app")

        self.hand_over(scanned=night("one"))
        self.answer("{}")
        first = self.plan()["tracker"]
        self.assertTrue(first)
        filed = {entry["identity"] for entry in first} | security.filed_together(entry["text"] for entry in first)
        self.hand_over(scanned=night("two"))
        self.answer("{}")
        self.assertEqual(self.plan(filed=filed)["tracker"], [], "without a number, a new id each night would file all of it each night")

    def test_a_groups_title_names_its_rule_but_not_for_a_public_repository(self):
        chart = [security.finding("kube-linter", "config", "medium", "app:helm", "x", path=f"helm/{n}/{security.RENDERED}", rule="run-as-non-root", same=str(n)) for n in "ab"]
        entry = security.tracker_entry(chart, "Security nightly", False)
        self.assertEqual(entry["title"], "Harden 2 places in app: run as non root")
        self.assertEqual(ticketstyle.title_problems(entry["title"]), [])
        self.assertIn("Files: helm/a/templates, helm/b/templates (found in the chart as the lab runs it)", entry["text"])
        self.assertNotIn(security.RENDERED, entry["text"])
        self.assertEqual(security.tracker_entry(chart, "Security nightly", True)["title"], "Harden one deployment setting in 2 places in app")
        code = [security.finding("checkov", "config", "medium", "app:helm", "x", path=f"{n}.yaml", rule="CKV_K8S_49") for n in "ab"]
        self.assertEqual(security.tracker_entry(code, "Security nightly", False)["title"], "Harden one deployment setting in 2 places in app")

    def test_secrets_of_one_rule_share_a_check_and_no_value_is_in_it(self):
        entry = security.tracker_entry([_leak("src/a.py", 1), _leak("src/b.py", 2)], "Security nightly", False)
        self.assertEqual((entry["labels"], entry["title"]), (["for:coordinator"], "Check if 2 github-pat matches in app are live"))
        self.assertNotIn(SECRET, json.dumps(entry))

    def test_a_request_past_one_issue_goes_in_parts_that_hold_the_request_alone(self):
        entries = [security.tracker_entry(advisory(f"pkg{n}"), "Security nightly", False) for n in range(60)]
        spec = schedules.parse("security-nightly", job(may_file="all"))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "9"}):
            block = trackeritems.block("security-nightly", 9, entries)
            footer = ["- Note: 3 critical findings in app", block, "Schedule `security-nightly` (daily 02:40), model hive."]
            control, made = mock.Mock(), []
            control.create_issue.side_effect = lambda org, repo, title, text, labels: made.append(text) or {"number": len(made), "html_url": f"https://x/{len(made)}"}
            left = schedule.security_parts(control, tracker_cfg(), spec, "Security nightly", footer, entries)
            self.assertEqual(schedule.security_parts(control, tracker_cfg(), spec, "S", footer[:1], entries[:1]), footer[:1], "one that fits stays whole")
        read = [entry["identity"] for text in made for _, _, wanted in trackeritems.requests(text) for entry in wanted]
        self.assertEqual(read, [entry["identity"] for entry in entries], "every one, in order, readable by the tick")
        self.assertGreater(len(made), 1)
        self.assertNotIn("3 critical", "".join(made))
        self.assertNotIn(block, left)
        self.assertTrue(all(len(text) <= 65536 for text in made))

    def test_over_the_limit_waits_for_the_next_run(self):
        self.text = job(may_file=1)
        self.hand_over(scanned=[advisory("lodash"), advisory("minimist")])
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(len(plan["tracker"]), 1)
        self.assertIn("Not filed by this run, for the next one: 1.", plan["digest"])

    def test_the_limit_never_holds_back_a_worse_one_whatever_the_model_put_first(self):
        self.text = job(may_file=2)
        medium, high, critical = advisory("a", score="5.0"), advisory("b", score="7.5"), advisory("c", score="9.8")
        code = security.finding("semgrep", "code", "medium", "app", "x", path="a.py", rule="r")
        self.hand_over(scanned=[medium, code, high, critical])
        self.answer(json.dumps({"order": [code["id"], medium["id"], high["id"], critical["id"]]}))
        plan = self.plan()
        self.assertEqual([i["identity"] for i in plan["tracker"]], [security.key_of(critical), security.key_of(high)])
        self.assertIn("Not filed by this run, for the next one: 1.", plan["digest"])
        self.assertEqual([f["id"] for f in security.to_file([code, high, leaked(), critical])], [leaked()["id"], critical["id"], high["id"], code["id"]])

    def test_a_scan_file_that_is_not_the_announced_one_is_not_read(self):
        self.hand_over(scanned=[advisory()])
        os.environ["SCAN_SHA256"] = "0" * 64
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(plan["tracker"], [])
        self.assertIn("not the one the scan job announced", plan["digest"])

    def test_a_scan_that_is_not_finished_never_looks_like_a_clean_one(self):
        """Its machine went or its job was stopped, its file is not the announced one, or its own time was over."""
        half = [{"tool": "semgrep", "target": "app", "status": "ok"}, {"tool": "semgrep", "target": "site", "status": security.NOT_REACHED}]
        for case, why in (("failure", "the scan job did not finish (failure)"), ("changed", "not the one the scan job announced"), ("half", "its time was over before 1 target(s): site"),
                          ("whole", "")):
            with self.subTest(case=case):
                self.hand_over(scanned=[], looked=True)
                if case == "failure":
                    os.environ["SCAN_RESULT"] = "failure"
                    for folder in ("scan-in", "scan-fetched"):
                        os.remove(os.path.join(self.tmp.name, folder, "findings.json"))
                elif case == "changed":
                    os.environ["SCAN_SHA256"] = "0" * 64
                elif case == "half":
                    for folder in ("scan-in", "scan-fetched"):
                        self.put(folder, "findings.json", {"schema": 1, "findings": [], "ran": half, "notes": []})
                    os.environ["SCAN_SHA256"] = handoff.sha256(os.path.join(self.tmp.name, "scan-in", "findings.json"))
                self.answer("{}")
                digest = self.plan()["digest"]
                self.assertEqual(digest.startswith("**THIS SCAN IS NOT FINISHED: ") and why in digest.split("\n")[0], bool(why))
                self.file_step()
                call = self.control.did("create_issue")[-1]
                self.assertEqual(call[2].endswith(" (scan not finished)"), bool(why), call[2])
                told = security.read_unread(call[3])
                self.assertEqual(bool(told) and why in told["act"][0], bool(why))
                self.assertEqual(security.SCANNED in call[3], case in ("half", "whole"))

    def test_a_scan_of_a_copy_never_looks_like_a_full_one(self):
        """The copy of a repository on the lab's forge may have stopped, and nothing in the copy itself shows it."""
        for copies, broken in ((["app was read from its copy"], False), (["app was read from its copy"], True), ([], False)):
            with self.subTest(copies=copies, broken=broken):
                self.hand_over(scanned=[], looked=True, copies=copies)
                if broken:
                    os.environ["SCAN_SHA256"] = "0" * 64
                self.answer("{}")
                plan = self.plan()
                said = "**This is not known to be a full scan: app was read from its copy. What landed there since is not in this scan.**"
                self.assertEqual(said in plan["digest"].split("\n")[:3], bool(copies))
                self.assertEqual(plan["digest"].startswith("**THIS SCAN IS NOT FINISHED: "), broken)
                self.file_step()
                title = self.control.did("create_issue")[-1][2]
                self.assertEqual(title.endswith(" (scan not finished)"), broken, title)
                self.assertEqual(title.endswith(" (read from a copy, may be behind)"), bool(copies) and not broken, title)

    def test_without_the_scanner_the_settings_are_still_filed_and_it_says_so(self):
        settings = [security.settings_finding("app", "dependabot-alerts", "medium", "Dependabot alerts are off", "Settings")]
        self.hand_over(settings=settings, scanned=[advisory()], scanner=False)
        os.environ["SCAN_RESULT"] = "skipped"
        self.answer("{}")
        plan = self.plan()
        self.assertEqual([i["identity"] for i in plan["tracker"]], [security.key_of(settings[0])])

    def test_a_model_that_did_not_answer_still_files_in_codes_order(self):
        self.hand_over(scanned=[advisory()])
        self.answer("", {"ok": False, "error": "the gateway answered 502"})
        plan = self.plan()
        self.assertEqual(len(plan["tracker"]), 1)
        self.assertIn("Not triaged: the model did not answer (the gateway answered 502)", plan["digest"])
        self.assertTrue(plan["result"]["ok"])

    def test_the_file_job_keeps_the_request_in_the_owners_stub(self):
        self.hand_over(scanned=[leaked(), advisory()])
        self.answer("{}")
        plan = self.plan()
        outputs = {}
        with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78"}), \
             mock.patch.object(schedule.runtime, "set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(schedule, "hand_on", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(schedule.runtime, "titled_issue", lambda *a, **k: {"number": 1}):
            schedule.file()
        ((_, _, _title, body, _labels, _a),) = self.control.did("create_issue")
        self.assertIn("For owners only", body)
        [(sid, _run, wanted)] = trackeritems.requests(body)
        self.assertEqual((sid, [w["identity"] for w in wanted]), ("security-nightly", [i["identity"] for i in plan["tracker"]]))
        self.assertNotIn("Worst first", body)
        self.assertNotIn(SECRET, body)
        self.assertIn("Worst first", ownersdigest.unpack(outputs["OWNERS_DIGEST"])["body"])

    def file_step(self):
        """`schedule.py file` against a GitHub that refuses a body over its limit: (how many it could not post, its log, what it hands to `keep`)."""
        outputs, log = {}, io.StringIO()
        with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78"}), mock.patch.object(schedule.runtime, "set_output", outputs.__setitem__), \
             mock.patch.object(schedule, "hand_on", outputs.__setitem__), \
             mock.patch.object(schedule.runtime, "titled_issue", lambda *a, **k: {"number": 1}), contextlib.redirect_stdout(log):
            self.assertEqual(schedule.file(), 0, "a sealed file is taken only from a job that succeeded")
        return int(outputs.get("unfiled", 0)), log.getvalue(), ownersdigest.unpack(outputs["OWNERS_DIGEST"])

    def long_night(self):
        """More requests than one issue holds, as on 2026-12-23: 136 tickets, and GitHub's 422 ended the step with none of them asked for."""
        self.text = job(may_file="all")
        self.hand_over(scanned=[advisory(f"pkg{n}") for n in range(136)] + [leaked()], looked=True)
        self.answer("{}")
        plan = self.plan()
        self.assertGreater(len(trackeritems.block("security-nightly", 78, plan["tracker"])), 65536)
        held_to_githubs_limit(self.control)
        return [entry["identity"] for entry in plan["tracker"]]

    def asked(self):
        return [entry["identity"] for call in self.control.did("create_issue") for _sid, _run, wanted in trackeritems.requests(call[3]) for entry in wanted]

    def test_a_night_with_more_requests_than_one_issue_holds_files_every_one(self):
        wanted = self.long_night()
        code, log, kept = self.file_step()
        self.assertEqual((code, self.asked()), (0, wanted), log)
        *parts, stub = self.control.did("create_issue")
        self.assertGreater(len(parts), 1)
        self.assertEqual({call[4] for call in parts}, {("digest",)}, "the tick reads each as any digest")
        self.assertIn("schedule:security-nightly", stub[4])
        self.assertIn("For owners only", stub[3])
        self.assertIn(security.SCANNED, stub[3])
        self.assertFalse(trackeritems.requests(stub[3]))
        self.assertFalse(self.control.did("comment"), "never a word of the owners' digest below it")
        self.assertNotIn(SECRET, json.dumps([call[3] for call in self.control.did("create_issue")]))
        self.assertIn("Worst first", kept["body"])

    def test_a_part_that_is_refused_costs_the_others_nothing_and_the_step_says_which(self):
        wanted, create = self.long_night(), self.control.create_issue

        def refuse(owner, name, title, *rest, **more):
            if "(part 1 of " in title:
                raise GitHubError(502, "POST", "issues", "Server Error")
            return create(owner, name, title, *rest, **more)
        self.control.create_issue = refuse
        code, log, kept = self.file_step()
        self.assertEqual(code, 1, "the shift doctor sees a run that could not file")
        self.assertRegex(log, r"::error::not filed: part 1 of \d+ of the digest, requests for the system's next tick \(502")
        self.assertIn("::error::this run could not file everything: 1 missing", log)
        self.assertEqual(self.asked(), wanted[-len(self.asked()):])
        self.assertTrue(self.asked())
        self.assertIn("schedule:security-nightly", self.control.did("create_issue")[-1][4], "the stub is there")
        self.assertIn("Worst first", kept["body"], "and the owners have their digest")
        self.assertFalse(self.control.did("delete_run_artifacts"), "what is missing is in them")

    def test_a_stub_that_is_refused_is_posted_again_with_its_requests_apart(self):
        self.hand_over(scanned=[advisory()])
        self.answer("{}")
        wanted = [entry["identity"] for entry in self.plan()["tracker"]]
        create = self.control.create_issue
        for refused, code in ((1, 0), (99, 1)):
            with self.subTest(refused=refused):
                left = [None] * refused

                def flaky(owner, name, title, body, labels, *rest):
                    if "schedule:security-nightly" in labels and left:
                        left.pop()
                        raise GitHubError(502, "POST", "issues", "Server Error")
                    return create(owner, name, title, body, labels, *rest)
                self.control.create_issue, self.control.log = flaky, []
                found, log, _kept = self.file_step()
                self.assertEqual((found, self.asked()), (code, wanted), log)
        self.assertIn("::error::not filed: the digest's own issue (502", log)

    def test_the_stub_says_whether_the_scanners_looked(self):
        """What the shift doctor counts from (doctor.py `_scan_age`): a digest of GitHub's settings alone is no scan."""
        for looked in (True, False):
            self.hand_over(scanned=[], looked=looked)
            self.answer("{}")
            self.assertIs(self.plan()["scanned"], looked)
            with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78"}), mock.patch.object(schedule.runtime, "set_output"), \
                 mock.patch.object(schedule, "hand_on"), mock.patch.object(schedule.runtime, "titled_issue", lambda *a, **k: {"number": 1}):
                schedule.file()
            stub = self.control.did("create_issue")[-1][3]
            self.assertEqual(security.SCANNED in stub, looked)
            self.assertEqual(security.read_unread(stub).get("act"), None if looked else ["semgrep on app: missing"])

    def test_the_stub_carries_what_the_scan_left_out(self):
        self.hand_over(scanned=[], looked=True)
        ran = [{"tool": "semgrep", "target": "app", "status": "ok", "left": 1, "left_out": [{"path": "a/slow.py", "why": "1 rule ran out of time: x"}]}]
        for folder in ("scan-in", "scan-fetched"):
            self.put(folder, "findings.json", {"schema": 1, "findings": [], "ran": ran, "notes": []})
        os.environ["SCAN_SHA256"] = handoff.sha256(os.path.join(self.tmp.name, "scan-in", "findings.json"))
        self.answer("{}")
        self.assertIn("1 rule ran out of time: x: a/slow.py", self.plan()["digest"])
        code, log, _kept = self.file_step()
        self.assertEqual(code, 0, log)
        self.assertEqual(security.read_unread(self.control.did("create_issue")[-1][3])["act"], ["app: a/slow.py (1 rule ran out of time: x)"])

    def test_the_model_job_triages_and_writes_the_page_by_code(self):
        area = self.hand_over(scanned=[advisory(), leaked()])
        os.makedirs(os.path.join(area, "data"), exist_ok=True)
        seen, finished, pages = {}, {}, []

        def run_claude(extra=""):
            seen["files"] = load(os.path.join(area, "data", "_findings.json"))
            return {"ok": True, "model": "hive"}, "{}"

        def finish(result, answer=""):
            finished.update(result=result, answer=answer)
            return 0

        with mock.patch.object(schedule, "write_page", lambda sched, answer, grant: pages.append(answer) or {"written": True}), \
             mock.patch.object(schedule, "ghosts_grant", lambda: None):
            schedule.run_security_model(tracker_cfg(), schedules.parse("security-nightly", self.text), area, finish, run_claude)
        (row,) = seen["files"]["findings"]
        self.assertEqual(row["findings"][0].split()[0], advisory()["id"], "the secret is a builder's to check, never the model's to judge")
        self.assertNotIn("detail", row)
        (note,) = pages
        self.assertIn("## For the page", note)
        self.assertIn("a builder checks each, and only a live one reaches the owner", note)
        self.assertNotIn("deploy/.env", note, "where a secret is goes to the founders alone")
        self.assertEqual(finished["result"]["page"], {"written": True})

    def test_a_scan_nobody_judged_says_so_on_its_page_and_in_its_digest(self):
        area, pages = self.hand_over(scanned=[advisory()]), []
        with mock.patch.object(schedule, "write_page", lambda sched, answer, grant: pages.append(answer) or {"written": True}), \
             mock.patch.object(schedule, "ghosts_grant", lambda: None):
            schedule.run_security_model(tracker_cfg(), schedules.parse("security-nightly", self.text), area, lambda result, answer="": 0,
                                        lambda extra="": ({"ok": False, "error": "the model gateway did not answer within 141 s"}, ""))
        self.assertTrue(pages[0].startswith("## For the page\nNot triaged: the model that sorts out false alarms did not answer"), pages[0][:120])
        self.answer("", {"ok": False, "error": "the model gateway did not answer within 141 s"})
        self.assertTrue(self.plan()["digest"].startswith("*Not triaged: the model did not answer (the model gateway did not answer within 141 s)."))

    def test_the_model_reads_each_rule_once_with_its_places_and_only_what_its_word_can_change(self):
        places = [security.finding("semgrep", "code", "high", "app", "One rule", path=f"src/{n}.py", line=n, rule="py.one") for n in range(1, 41)]
        low = security.finding("semgrep", "code", "low", "app", "A small one", path="src/a.py", line=1, rule="py.low")
        view = security.model_view([*places, advisory(), leaked(), low])
        self.assertEqual([len(row["findings"]) for row in view], [40, 1])
        self.assertEqual(view[0]["findings"][6], f"{places[6]['id']} src/7.py line 7")
        said = json.dumps(view)
        for hidden in (leaked()["id"], low["id"]):
            self.assertNotIn(hidden, said)
        kept, notes = security.apply_triage([*places, leaked(), low], json.dumps({"order": [places[6]["id"]], "false_positives": {places[3]["id"]: "a test's own file, never shipped"}}))
        self.assertEqual((kept[0]["id"], len(kept), len(notes)), (places[6]["id"], 41, 1), "each place is still judged by its own id")

    def test_only_secrets_and_low_findings_ask_no_model(self):
        area, finished = self.hand_over(scanned=[leaked()]), {}
        schedule.run_security_model(tracker_cfg(), schedules.parse("security-nightly", self.text.replace("page: true\n", "")), area,
                                    lambda result, answer="": finished.update(result=result) or 0, lambda extra="": self.fail("asked"))
        self.assertIn("no finding for a judgement", finished["result"]["untriaged"])

    def test_no_finding_asks_no_model(self):
        area = self.hand_over(scanned=[])
        called = []
        finished = {}
        schedule.run_security_model(tracker_cfg(), schedules.parse("security-nightly", self.text.replace("page: true\n", "")), area,
                                    lambda result, answer="": finished.update(result=result) or 0, lambda extra="": called.append(1))
        self.assertEqual(called, [])
        self.assertTrue(finished["result"]["ok"])


    def hand_over_with(self, scanned, spec="", **known):
        area = self.hand_over(scanned=scanned, **known)
        if spec:
            os.makedirs(os.path.join(area, "control"), exist_ok=True)
            with open(os.path.join(area, "control", "security.yml"), "w") as handle:
                handle.write(spec)
            tar = os.path.join(self.tmp.name, "doctor-tar", "schedule-in.tar")
            schedule.handoff.pack(area, tar)
            os.environ["IN_SHA256"] = schedule.handoff.sha256(tar)

    def test_confirmed_credentials_make_one_card_and_the_rest_go_to_a_builder(self):
        self.text = self.text.replace("may_file: 3", "may_file: 10")
        a, b, c, d = _leak("src/a.py", 1), _leak("src/b.py", 2), _leak("src/c.py", 3), dict(_leak("tests/t.py", 4), checked="dropped", reason="it is in a test path")
        self.hand_over_with([a, b, c, d, advisory()], f"secrets:\n  app:\n    confirmed: [{a['id']}, {b['id']}]\n")
        self.answer("{}")
        plan = self.plan()
        owners = [i for i in plan["tracker"] if "needs-owner" in i["labels"]]
        (card,) = owners
        self.assertTrue(card["title"].startswith("Rotate 2 credentials found in"))
        self.assertEqual(card["identity"], security.rotate_key([a, b]))
        builders = [i for i in plan["tracker"] if "for:coordinator" in i["labels"]]
        self.assertEqual([i["identity"] for i in builders], [security.key_of(c)])
        self.assertNotIn(security.key_of(d), [i["identity"] for i in plan["tracker"]], "set aside: never filed")
        self.assertIn("Credentials on the owner's card", plan["digest"])
        self.assertIn(f"{d['id']} (github-pat in app tests/t.py line 4) is not filed: it is in a test path", plan["digest"])

    def test_credentials_already_put_to_the_owner_are_not_put_again(self):
        a, b = _leak("src/a.py", 1), _leak("src/b.py", 2)
        self.hand_over_with([a, b], f"secrets:\n  app:\n    confirmed: [{a['id']}, {b['id']}]\n")
        self.answer("{}")
        plan = self.plan(covered={a["id"]})
        (card,) = plan["tracker"]
        self.assertIn(f"Credential {b['id']}", card["text"])
        self.assertNotIn(f"Credential {a['id']}", card["text"])
        self.assertTrue(card["title"].startswith("Rotate 1 credential found in"))

    def test_an_accepted_finding_is_never_filed_or_counted(self):
        a = _leak("src/a.py", 1)
        self.hand_over_with([a], f"secrets:\n  app:\n    accepted:\n      - \"{security.fingerprint(a)} | owner decided 2026-12-07: accepted, not rotated\"\n")
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(plan["tracker"], [])
        self.assertIn("**0 finding(s) to act on**", plan["digest"])
        self.assertNotIn("src/a.py", plan["digest"])


class Prepare(T.Base):
    module = schedule

    def test_the_weekly_set_hands_over_our_endpoints_and_no_repository(self):
        root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(root, "scripts"))
        with open(os.path.join(root, security.SPEC_FILE), "w") as handle:
            handle.write("allowed_hosts: [example.org]\nendpoints:\n  site:\n    url: https://staging.example.org\n    stage: staging\n")
        self.env(AGENT_SCANNER="acme-scanner")
        weekly = schedules.parse("security-weekly", job().replace("scan: nightly", "scan: weekly"))
        with mock.patch.object(schedule.config, "repo_root", lambda: root):
            schedule.prepare_security(local_cfg(), weekly, self.gh, fx.NOW, [{"name": "app"}])
        self.assertEqual((self.outputs["scan"], self.outputs["scan_set"], self.outputs["kind"], self.outputs["keep"]), ("true", "weekly", "security", "true"))
        scan_in = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "schedule-scan-in.tar"), scan_in)
        targets = load(os.path.join(scan_in, "targets.json"))
        self.assertEqual((targets["endpoints"], targets["repos"], targets["allowed_hosts"]),
                         ([{"url": "https://staging.example.org", "stage": "staging"}], [], ["example.org"]))
        self.assertEqual(self.outputs["scan_in_sha256"], handoff.sha256(os.path.join(self.tmp.name, "schedule-scan-in.tar")))

    def test_it_hands_on_what_was_filed_before_from_the_ledger_it_can_read(self):
        root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(root, "scripts"))
        self.env(GH_TOKEN="read-token")
        group = [security.finding("semgrep", "code", "medium", "app", "x", path=f"src/{n}.py", line=1, rule="eval") for n in range(2)]
        entry, card = security.tracker_entry(group, "Security nightly", False), security.rotate_entry([_leak("src/a.py", 1)], "acme", "Security nightly", (), "owner")
        comments = [{"user": {"login": schedule.ACTIONS_BOT}, "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
                     "body": trackeritems.comment("plane", "schedule:security-nightly", 9, trackeritems.item(e["identity"], "ACME", e["title"], e["text"], e["labels"]), "asked")}
                    for e in (entry, card)]
        with mock.patch.object(schedule.config, "repo_root", lambda: root), mock.patch.object(schedule, "settings_findings", lambda gh, cfg, repos: ([], [])), \
             mock.patch.object(schedule.runtime, "ledger_comments", lambda gh, cfg, title, *a, **k: comments if title == trackeritems.TITLE else []):
            schedule.prepare_security(tracker_cfg(), schedules.parse("security-nightly", job()), self.gh, fx.NOW, [{"name": "app"}])
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "schedule-in.tar"), area)
        plan = load(os.path.join(area, "security", "plan.json"))
        self.assertEqual(set(plan["filed"]), {entry["identity"], card["identity"], *(security.key_of(item) for item in group)})
        self.assertEqual(plan["covered"], [_leak("src/a.py", 1)["id"]])

    def test_a_copys_newest_commit_and_age_go_to_the_digest_and_not_to_the_scanner(self):
        root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(root, "scripts"))
        self.env(AGENT_SCANNER="acme-scanner")
        read = [{"name": "app", "bundle": "repos/app.bundle", "public": False, "copy": f"{'b' * 40} {int(fx.NOW.timestamp()) - 3 * 3600}"},
                {"name": "site", "bundle": "repos/site.bundle", "public": True}]
        with mock.patch.object(schedule.config, "repo_root", lambda: root), mock.patch.object(schedule, "bundle_repos", lambda *a, **k: (read, [])), \
             mock.patch.object(schedule, "settings_findings", lambda gh, cfg, repos: ([], [])), mock.patch.object(schedule, "resolve_images", lambda *a, **k: ([], [])):
            schedule.prepare_security(local_cfg(), schedules.parse("security-nightly", job()), self.gh, fx.NOW, [{"name": "app"}])
        area, scan_in = os.path.join(self.tmp.name, "unpacked"), os.path.join(self.tmp.name, "unpacked-scan")
        handoff.unpack(os.path.join(self.tmp.name, "schedule-in.tar"), area)
        handoff.unpack(os.path.join(self.tmp.name, "schedule-scan-in.tar"), scan_in)
        (line,) = load(os.path.join(area, "security", "plan.json"))["copies"]
        self.assertIn("app was read from its copy at GitHub, whose newest commit is bbbbbbbbbbbb of ", line)
        self.assertIn(" UTC, 3 hours before this scan; the newest commit on the lab's forge, where it lives, is not known here", line)
        self.assertEqual([sorted(r) for r in load(os.path.join(scan_in, "targets.json"))["repos"]], [["bundle", "name", "public"]] * 2)

    def test_without_the_scanner_pool_nothing_is_bundled_and_it_says_so(self):
        root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(root, "scripts"))
        self.env()
        with mock.patch.object(schedule.config, "repo_root", lambda: root), \
             mock.patch.object(schedule, "bundle_repos", side_effect=AssertionError("never bundled")), \
             mock.patch.object(schedule, "settings_findings", lambda gh, cfg, repos: ([], [])):
            schedule.prepare_security(local_cfg(), schedules.parse("security-nightly", job()), self.gh, fx.NOW, [{"name": "app"}])
        self.assertEqual(self.outputs["scan"], "false")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "schedule-scan-in.tar")))
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "schedule-in.tar"), area)
        plan = load(os.path.join(area, "security", "plan.json"))
        self.assertTrue(any("AGENT_SCANNER" in n for n in plan["notes"]))


if __name__ == "__main__":
    unittest.main()
