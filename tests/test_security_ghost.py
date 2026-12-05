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

import json
import os
import shutil
import unittest
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T

from agentlib import handoff, ownersdigest, schedcatalog, scheduledraft, schedules, security, ticketstyle, trackeritems
from agentlib.github import GitHubError

import schedule  # scripts/schedule.py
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
    def test_a_secret_is_a_rotate_step_for_the_founders_by_where_it_is(self):
        entry = security.tracker_entry(leaked(), "Security nightly", public=True, owner="alice")
        self.assertNotIn(SECRET, json.dumps(entry))
        self.assertEqual((entry["labels"], entry["assignee"], entry["identity"]), (["needs-owner"], "alice", security.key_of(leaked())))
        self.assertIn("deploy/.env", entry["text"])
        self.assertIn(COMMIT, entry["text"])
        self.assertIn("Who can start it: only your account can issue", entry["text"])
        self.assertIn("treat it as already seen", entry["text"])
        from agentlib import ownerlane
        self.assertTrue(ownerlane.why_lines(entry["text"]))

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
        self.calls = []

    def runner(self, argv, env, timeout):
        self.calls.append((argv, env))
        if "bundle" in argv:
            with open(argv[argv.index("create") + 1], "wb") as handle:
                handle.write(b"# v2 git bundle\n")
        return mock.Mock(returncode=0, stderr="")

    def test_the_token_goes_in_a_header_from_the_environment_never_in_an_argument(self):
        token = "ghs_" + "a" * 36
        repos = [{"name": "app", "size": 10, "private": True, "visibility": "private"}, {"name": "site", "size": 5, "private": False, "visibility": "public"}]
        done, skipped = schedule.bundle_repos(fx.cfg(), token, repos, os.path.join(self.tmp, "repos"), runner=self.runner)
        self.assertEqual([(d["name"], d["public"]) for d in done], [("site", True), ("app", False)], "smallest first, public ones too")
        self.assertEqual(skipped, [])
        for argv, env in self.calls:
            self.assertFalse(any(token in a for a in argv), argv)
            self.assertFalse(any("@github.com" in a for a in argv), argv)
        clone_env = next(env for argv, env in self.calls if "clone" in argv)
        self.assertEqual(clone_env["GIT_CONFIG_KEY_0"], "http.https://github.com/.extraheader")
        self.assertTrue(clone_env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic "))
        bundle_env = next(env for argv, env in self.calls if "bundle" in argv)
        self.assertNotIn("GIT_CONFIG_VALUE_0", bundle_env, "bundling needs no token")

    def test_what_is_too_big_or_fails_is_skipped_and_said_without_the_token(self):
        token = "ghs_" + "b" * 36

        def runner(argv, env, timeout):
            if "clone" in argv and argv[-1].endswith("broken"):
                return mock.Mock(returncode=128, stderr=f"fatal: could not read from {token}")
            return self.runner(argv, env, timeout)

        repos = [{"name": "huge", "size": (schedule.MAX_BUNDLE_BYTES // 1024) + 1}, {"name": "broken", "size": 1}, {"name": "ok", "size": 2}]
        done, skipped = schedule.bundle_repos(fx.cfg(), token, repos, os.path.join(self.tmp, "repos"), runner=runner)
        self.assertEqual([d["name"] for d in done], ["ok"])
        self.assertEqual(len(skipped), 2)
        self.assertTrue(any(s.startswith("huge: not bundled") for s in skipped))
        self.assertFalse(any(token in s for s in skipped), skipped)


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

    def hand_over(self, settings=(), scanned=(), scanner=True, public=()):
        """The prepare job's archive (settings, plan) and the scan's file, as the workflow leaves them."""
        area = os.path.join(self.tmp.name, "prep")
        shutil.rmtree(area, ignore_errors=True)
        os.makedirs(os.path.join(area, "security"))
        with open(os.path.join(area, "security", "settings.json"), "w") as handle:
            json.dump({"schema": 1, "findings": list(settings)}, handle)
        with open(os.path.join(area, "security", "plan.json"), "w") as handle:
            json.dump({"schema": 1, "scan": "nightly", "scanner": scanner, "notes": ["site: not bundled, about 2000 MB is past the scan's size limit"],
                       "repos": ["app"], "public": list(public)}, handle)
        os.makedirs(os.path.join(self.tmp.name, "doctor-tar"), exist_ok=True)
        tar = os.path.join(self.tmp.name, "doctor-tar", "schedule-in.tar")
        handoff.pack(area, tar)
        # Where each job reads it: the model job's checked copy, and the file job's download.
        for folder in ("scan-in", "scan-fetched"):
            self.put(folder, "findings.json", {"schema": 1, "findings": list(scanned), "ran": [{"tool": "semgrep", "target": "app", "status": "missing"}], "notes": []})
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
        with open(os.path.join(out, "run.json"), "w") as handle:
            json.dump(result or {"ok": True, "model": "hive"}, handle)
        os.makedirs(os.path.join(self.tmp.name, "out"), exist_ok=True)
        handoff.pack(out, os.path.join(self.tmp.name, "out", "schedule-out.tar"))

    def plan(self, filed=()):
        with mock.patch.object(schedule, "filed_keys", lambda cfg, notes: set(filed)):
            schedule.plan_tickets()
        return json.loads(self.get("schedule-file", "tickets.json"))

    def test_rotate_steps_first_each_finding_once_and_the_triage_held_to_code(self):
        dup, other, low = advisory("lodash"), advisory("minimist"), advisory("left-pad", score="2.0")
        settings = [security.settings_finding("app", "branch-protection", "medium", "the default branch main is not protected", "Settings")]
        self.hand_over(settings=settings, scanned=[dup, other, low, leaked()])
        self.answer(json.dumps({"order": [other["id"], "made-up"], "duplicates": {dup["id"]: other["id"]},
                                "false_positives": {leaked()["id"]: "a test fixture, clearly not real"}}))
        plan = self.plan(filed={security.key_of(settings[0])})
        identities = [i["identity"] for i in plan["tracker"]]
        self.assertEqual(identities, [security.key_of(leaked()), security.key_of(other)], "the secret first; the duplicate dropped; the setting filed before")
        self.assertNotIn(SECRET, json.dumps(plan))
        digest = plan["digest"]
        self.assertIn("Triaged by the lab's model (hive)", digest)
        self.assertIn("is the same as", digest)
        self.assertIn("Filed by an earlier run, not again: 1.", digest)
        self.assertIn("semgrep: missing (app)", digest)
        self.assertIn("past the scan's size limit", digest)
        self.assertTrue(plan["result"]["ok"])

    def test_over_the_limit_waits_for_the_next_run(self):
        self.text = job(may_file=1)
        self.hand_over(scanned=[advisory("lodash"), advisory("minimist")])
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(len(plan["tracker"]), 1)
        self.assertIn("Over this run's limit, for the next run: 1.", plan["digest"])

    def test_a_scan_file_that_is_not_the_announced_one_is_not_read(self):
        self.hand_over(scanned=[advisory()])
        os.environ["SCAN_SHA256"] = "0" * 64
        self.answer("{}")
        plan = self.plan()
        self.assertEqual(plan["tracker"], [])
        self.assertIn("not the one the scan job announced", plan["digest"])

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
             mock.patch.object(schedule.runtime, "titled_issue", lambda *a, **k: {"number": 1}):
            schedule.file()
        ((_, _, _title, body, _labels, _a),) = self.control.did("create_issue")
        self.assertIn("For owners only", body)
        [(sid, _run, wanted)] = trackeritems.requests(body)
        self.assertEqual((sid, [w["identity"] for w in wanted]), ("security-nightly", [i["identity"] for i in plan["tracker"]]))
        self.assertNotIn("Worst first", body)
        self.assertNotIn(SECRET, body)
        self.assertIn("Worst first", ownersdigest.unpack(outputs["owners_digest"])["body"])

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
        self.assertEqual(len(seen["files"]["findings"]), 2)
        self.assertNotIn("detail", seen["files"]["findings"][0])
        (note,) = pages
        self.assertIn("## For the page", note)
        self.assertIn("the founders have the rotate steps", note)
        self.assertNotIn("deploy/.env", note, "where a secret is goes to the founders alone")
        self.assertEqual(finished["result"]["page"], {"written": True})

    def test_no_finding_asks_no_model(self):
        area = self.hand_over(scanned=[])
        called = []
        finished = {}
        schedule.run_security_model(tracker_cfg(), schedules.parse("security-nightly", self.text.replace("page: true\n", "")), area,
                                    lambda result, answer="": finished.update(result=result) or 0, lambda extra="": called.append(1))
        self.assertEqual(called, [])
        self.assertTrue(finished["result"]["ok"])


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
