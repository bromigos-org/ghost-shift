"""The security ghost's findings (agentlib/security.py;
docs/security-ghost.md): each scanner's output in one shape, a found secret
never printed, where each finding goes, and the lab model's triage held to
what code found."""

import json
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import security

SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class Parse(unittest.TestCase):
    def test_osv_scanner(self):
        data = {"results": [{"source": {"path": "/scan/app/package-lock.json"}, "packages": [{
            "package": {"name": "lodash", "version": "4.17.20", "ecosystem": "npm"},
            "groups": [{"ids": ["GHSA-35jh-r3h4-6jhm"], "max_severity": "7.2"}],
            "vulnerabilities": [{"id": "GHSA-35jh-r3h4-6jhm", "summary": "Command injection in lodash",
                                 "affected": [{"ranges": [{"events": [{"introduced": "0"}, {"fixed": "4.17.21"}]}]}]}]}]}]}
        (item,) = security.parse("osv-scanner", json.dumps(data), "app")
        self.assertEqual((item["kind"], item["severity"], item["path"], item["rule"]), ("dependency", "high", "package-lock.json", "GHSA-35jh-r3h4-6jhm"))
        self.assertEqual(item["fix"], "Upgrade lodash to 4.17.21.")
        self.assertEqual(security.parse("osv-scanner", json.dumps(data), "app")[0]["id"], item["id"], "the same finding has the same id")

    def test_gitleaks_never_carries_the_secret(self):
        data = [{"RuleID": "github-pat", "File": "deploy/.env", "StartLine": 3, "Commit": "a" * 40, "Secret": SECRET, "Match": f"TOKEN={SECRET}"}]
        (item,) = security.parse("gitleaks", json.dumps(data), "app")
        self.assertEqual((item["kind"], item["severity"], item["path"], item["rule"], item["commit"]), ("secret", "critical", "deploy/.env", "github-pat", "a" * 40))
        self.assertNotIn(SECRET, json.dumps(item))
        self.assertNotIn("ghp_", json.dumps(item))

    def test_a_secret_in_any_field_of_any_scanner_is_redacted(self):
        data = {"results": [{"check_id": "hardcoded-token", "path": "app.py", "start": {"line": 9}, "extra": {"message": f"token {SECRET} in code", "severity": "ERROR"}}]}
        (item,) = security.parse("semgrep", json.dumps(data), "app")
        self.assertNotIn(SECRET, json.dumps(item))
        self.assertEqual((item["severity"], item["line"]), ("high", 9))

    def test_images_charts_and_web(self):
        trivy = {"Results": [{"Target": "alpine 3.19", "Vulnerabilities": [{"VulnerabilityID": "CVE-2024-1", "PkgName": "openssl", "InstalledVersion": "3.1",
                                                                             "FixedVersion": "3.2", "Severity": "CRITICAL", "Title": "a bug"}]}]}
        self.assertEqual(security.parse("trivy", json.dumps(trivy), "ghcr.io/acme/app:1")[0]["severity"], "critical")
        kube = {"Reports": [{"Check": "run-as-non-root", "Diagnostic": {"Message": "runs as root"}, "Remediation": "set runAsNonRoot",
                             "Object": {"Metadata": {"FilePath": "helm/app/templates/deploy.yaml"}, "K8sObject": {"Name": "app", "GroupVersionKind": {"Kind": "Deployment"}}}}]}
        self.assertEqual(security.parse("kube-linter", json.dumps(kube), "infra")[0]["kind"], "config")
        zap = {"site": [{"@name": "https://staging.example.org", "alerts": [{"pluginid": "10038", "alert": "CSP header not set", "riskcode": "2"}]}]}
        self.assertEqual(security.parse("zap-baseline", json.dumps(zap), "staging")[0]["severity"], "medium")
        nuclei = '{"template-id": "tls-version", "info": {"name": "Old TLS", "severity": "low"}, "matched-at": "example.org:443"}\nnot json\n'
        self.assertEqual(len(security.parse("nuclei", nuclei, "site")), 1)
        headers = {"sites": [{"url": "https://example.org", "tls": {"days_left": 5, "version": "TLSv1.3"}, "missing": ["Strict-Transport-Security"]}]}
        found = security.parse("headers", json.dumps(headers), "site")
        self.assertEqual(sorted(f["rule"] for f in found), ["certificate-expiry", "missing-strict-transport-security"])

    def test_a_finding_keeps_its_id_from_night_to_night(self):
        """The scan's folder has a random name. semgrep's and kube-linter's ids held it until December 2026."""
        def found(night):
            folder = f"/tmp/security-{night}"
            kube = {"Reports": [{"Check": "host-network", "Object": {"Metadata": {"FilePath": f"{folder}/infra/helm/x.yaml"}}}]}
            code = {"results": [{"check_id": "r.x", "path": f"{folder}/app/src/a b.py", "start": {"line": 7}, "extra": {"severity": "ERROR"}}]}
            return security.parse("kube-linter", json.dumps(kube), "infra:helm") + security.parse("semgrep", json.dumps(code), "app")
        self.assertEqual([f["path"] for f in found("a1")], ["helm/x.yaml", "src/a b.py"])
        self.assertEqual([f["id"] for f in found("a1")], [f["id"] for f in found("b2")])
        filed = "Details\nFinding: scan tool semgrep, rule r.x, path /tmp/security-c3/app/src/a b.py line 7\nFiles: /tmp/security-c3/app/src/a b.py"
        self.assertEqual(security.keys_before([filed, "Finding: scan tool semgrep, rule r.x, path src/new.py line 7", None]), {security.key_of(found("d4")[1])})

    def test_chart_rules_that_are_no_ticket_are_one_line_each(self):
        def checkov(*rules):
            return json.dumps({"results": {"failed_checks": [{"check_id": r, "check_name": r, "file_path": f"/x/{n}.yaml", "resource": str(n)}
                                                             for n, r in enumerate(rules)]}})
        def read(*rules):
            return security.folded(security.parse("checkov", checkov(*rules), "infra:helm"))
        found = read("CKV_K8S_21", "CKV_K8S_25", "CKV_K8S_21", "CKV_K8S_NEW")
        self.assertEqual([(f["rule"], f["severity"], security.where_to(f)) for f in found],
                         [("CKV_K8S_25", "medium", "ticket"), ("CKV_K8S_NEW", "medium", "ticket"), ("CKV_K8S_21", "low", "digest")])
        self.assertIn("CKV_K8S_21 in 2 place(s): the charts are read without the namespace", found[-1]["title"])
        self.assertEqual(found[-1]["id"], read("CKV_K8S_21")[0]["id"], "one finding, however many places")
        many = read(*["CKV_K8S_11"] * (security.MAX_FINDINGS + 5), "CKV_K8S_49")
        self.assertEqual([f["rule"] for f in many], ["CKV_K8S_49", "CKV_K8S_11"], "they take no real finding's place")
        kube = {"Reports": [{"Check": c, "Object": {"Metadata": {"FilePath": f"/tmp/s/infra/helm/lead/{security.RENDERED}"}}} for c in ("run-as-non-root", "host-network")]}
        first = security.rank(security.parse("kube-linter", json.dumps(kube), "infra:helm"))[0]
        self.assertEqual((first["rule"], first["severity"]), ("host-network", "high"), "the machine itself comes first")
        self.assertIn("Files: helm/lead/templates (found in the chart as the lab runs it)", security.tracker_entry(first, "Nightly", False)["text"])
        for rules in security.NO_TICKET.values():
            self.assertTrue(all(len(why) > 20 for why in rules.values()), "each says why")
        for rule in ("privileged-container", "host-network", "docker-sock", "run-as-non-root", "latest-tag", "env-var-secret", "sensitive-host-mounts"):
            self.assertNotIn(rule, security.NO_TICKET["kube-linter"])

    def test_output_that_does_not_parse_is_no_findings(self):
        self.assertEqual(security.parse("trivy", "{not json", "x"), [])
        self.assertEqual(security.parse("checkov", json.dumps({"results": "odd"}), "x"), [])
        with self.assertRaises(ValueError):
            security.parse("rm", "{}", "x")


class Routing(unittest.TestCase):
    def item(self, kind="dependency", severity="high", n=1):
        return security.finding("osv-scanner" if kind != "secret" else "gitleaks", kind, severity, "app", f"finding {n}", path=f"p{n}", rule=f"R{n}")

    def test_where_each_goes(self):
        secret = self.item("secret", "critical")
        self.assertEqual(security.where_to(secret), "check", "a found secret goes to a builder first, never straight to the owner")
        self.assertEqual(security.where_to(dict(secret, checked="confirmed")), "rotate")
        self.assertEqual(security.where_to(dict(secret, checked="dropped")), "dropped")
        self.assertEqual(security.where_to(dict(secret, checked="accepted")), "dropped")
        self.assertEqual(security.where_to(self.item("dependency", "high")), "ticket")
        self.assertEqual(security.where_to(self.item("config", "medium")), "ticket")
        self.assertEqual(security.where_to(self.item("web", "low")), "digest")
        self.assertEqual(security.where_to(self.item("dependency", "medium")), "digest")

    def test_the_models_triage_is_held_to_what_code_found(self):
        a, b, c, s = self.item(n=1), self.item(n=2), self.item("web", "low", 3), self.item("secret", "critical", 4)
        answer = "Here it is:\n" + json.dumps({"order": [c["id"], "made-up", a["id"]], "duplicates": {b["id"]: a["id"]},
                                               "false_positives": {s["id"]: "a test fixture's fake key, not a real secret", c["id"]: "short"}})
        kept, notes = security.apply_triage([a, b, c, s], answer)
        self.assertEqual([f["id"] for f in kept], [c["id"], a["id"], s["id"]], "the model's order; the duplicate gone; the rest in code's order")
        self.assertIn(s, kept, "a secret is never dropped by the model: code reads its line, or security.yml says so")
        self.assertIn(c, kept, "a false positive needs a reason")
        self.assertTrue(any("same as" in n for n in notes))
        kept, notes = security.apply_triage([a, s], "no json at all")
        self.assertEqual([f["id"] for f in kept], [s["id"], a["id"]])

    def test_rank_puts_the_worst_first(self):
        items = [self.item("web", "low", 1), self.item("dependency", "critical", 2), self.item("secret", "critical", 3)]
        self.assertEqual([f["kind"] for f in security.rank(items)], ["secret", "dependency", "web"])


if __name__ == "__main__":
    unittest.main()


class Worked(unittest.TestCase):
    """What each tool really did on 2026-12-22, at the scanner image's versions, with our own flags: exit code, output, stderr."""

    CASES = {
        "ok": [
            ("semgrep", 0, '{"results": [], "errors": []}', ""),
            ("semgrep", 0, '{"results": [{}], "errors": [{"code": 3, "level": "warn", "type": "Syntax error"}]}', ""),
            ("osv-scanner", 0, '{"results": []}', ""), ("osv-scanner", 1, '{"results": [{}]}', ""),
            ("osv-scanner", 128, "", "End status: 1 dirs visited\nNo package sources found, --help for usage information."),
            ("gitleaks", 0, "[]", "INF 1 commits scanned."), ("gitleaks", 0, "[{}]", "INF 10 commits scanned.\nWRN leaks found: 1"),
            ("trivy", 0, '{"SchemaVersion": 2, "Results": []}', ""), ("grype", 0, '{"matches": []}', ""),
            ("kube-linter", 1, '{"Checks": [], "Reports": [{}], "Summary": {}}', "Error: found 7 lint errors"),
            ("checkov", 1, '{"check_type": "helm", "results": {}, "summary": {"resource_count": 1}}', ""),
            ("checkov", 0, '[{"summary": {"resource_count": 0}}, {"summary": {"resource_count": 4}}]', ""), ("nuclei", 0, "", ""),
            ("zap-baseline", 0, '{"site": []}', "WARN-NEW: 7"),
        ],
        "failed (exit 1)": [
            ("trivy", 1, "", "UNAUTHORIZED: authentication required"), ("nuclei", 1, "", "FTL Could not run nuclei: no templates provided for scan"),
            ("gitleaks", 1, "", "FTL Report path is not writable"), ("grype", 1, "", "x"),
        ],
        "failed (exit 2)": [("semgrep", 2, "", "")],                       # no network: nothing on stdout or stderr
        "failed (exit 3)": [("zap-baseline", 3, "", "Job spider failed to access URL")],
        "failed (exit 7)": [("semgrep", 7, '{"results": [], "errors": [{"code": 7, "level": "error"}]}', "")],
        "failed (exit 127)": [("osv-scanner", 127, '{"results": []}', "Error during extraction: (extracting as vulnmatch/osvdev) max retries exceeded"),
                              ("osv-scanner", 127, "", "failed to resolve path")],
        "a lock file could not be read": [("osv-scanner", 1, '{"results": [{}]}', "Error during extraction: (extracting as javascript/packagelockjson)"),
                                          ("osv-scanner", 128, "", "Error during extraction: x\nNo package sources found, --help for usage information.")],
        "failed: git gave it no whole history": [("gitleaks", 0, "[]", '\x1b[31mERR\x1b[0m error="stderr is not empty"\nINF 0 commits scanned.')],
        "read nothing": [("checkov", 0, '{"passed": 0, "failed": 0, "resource_count": 0}', ""), ("kube-linter", 0, "", "Warning: no valid objects found.")],
        "its output could not be read": [
            ("semgrep", 0, "", ""), ("semgrep", 0, "{", ""), ("trivy", 0, "[]", ""), ("gitleaks", 0, "", "INF 5 commits scanned."), ("checkov", 0, "", ""),
            ("kube-linter", 1, "", "Error: loading from path"), ("osv-scanner", 1, "null", ""), ("grype", 0, '{"other": 1}', ""),
            ("zap-baseline", 0, "PASS: 61", "Job report failed to generate report: NoSuchFileException /zap/wrk/zap/wrk/z.json")],
        "partly failed": [("semgrep", 0, '{"results": [], "errors": [{"level": "error"}]}', "")],
        "timed out": [("semgrep", None, "", "timed out")],
    }

    def test_each_tool_s_word(self):
        from agentlib import security
        for word, cases in self.CASES.items():
            for case in cases:
                with self.subTest(word=word, case=case):
                    self.assertEqual(security.worked(*case), word)
                    self.assertLessEqual(len(word), 40, "the findings file keeps 40 characters of it")


class Scan(unittest.TestCase):
    """scripts/security_scan.py with the tools replaced: what runs on what,
    our own endpoints only, staging first, and a missing tool said, not failed."""

    def setUp(self):
        import os
        import tempfile

        import security_scan

        self.mod = security_scan
        self.tmp = tempfile.TemporaryDirectory()
        self.in_dir = os.path.join(self.tmp.name, "in")
        os.makedirs(os.path.join(self.in_dir, "repos"))
        open(os.path.join(self.in_dir, "repos", "app.bundle"), "w").close()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def targets(self, **over):
        import os
        data = {"repos": [{"name": "app", "public": False}], "charts": [], "images": ["ghcr.io/acme/app:1"],
                "endpoints": [{"url": "https://example.org", "stage": "production"}, {"url": "https://staging.example.org", "stage": "staging"},
                              {"url": "https://someone-else.net", "stage": "staging"}],
                "allowed_hosts": ["example.org"], **over}
        with open(os.path.join(self.in_dir, "targets.json"), "w") as handle:
            json.dump(data, handle)

    def runner(self, argv, timeout, cwd):
        self.calls.append(argv)
        if argv[0] == "osv-scanner":
            return 1, json.dumps({"results": [{"source": {"path": "x/requirements.txt"}, "packages": [{"package": {"name": "jinja2", "version": "2.0", "ecosystem": "PyPI"},
                                                                                                    "vulnerabilities": [{"id": "PYSEC-1", "summary": "xss"}]}]}]}), ""
        if argv[0] == "gitleaks":
            with open(argv[argv.index("--report-path") + 1], "w") as handle:
                handle.write("[]")
            return 0, "", "INF 12 commits scanned."
        return 0, {"semgrep": '{"results": [], "errors": []}', "trivy": '{"SchemaVersion": 2}'}.get(argv[0], ""), ""

    def test_nightly_scans_each_repository_and_image(self):
        import os
        self.targets()
        doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=self.runner, which_tool=lambda t: t != "grype")
        tools = [c[0] for c in self.calls]
        self.assertEqual(tools, ["git", "osv-scanner", "semgrep", "gitleaks", "trivy"])
        self.assertIn("--redact", self.calls[3], "gitleaks never writes a secret")
        self.assertIn("--metrics=off", self.calls[2])
        self.assertEqual([f["rule"] for f in doc["findings"]], ["PYSEC-1"])
        self.assertEqual({r["status"] for r in doc["ran"]}, {"ok"})
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "out", "findings.json")))

    def test_weekly_only_our_endpoints_staging_first_production_read_only(self):
        import os
        self.targets()
        checked = []
        doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "weekly", runner=self.runner,
                            check=lambda url: checked.append(url) or {"url": url, "missing": []}, which_tool=lambda t: True)
        self.assertEqual(checked, ["https://staging.example.org", "https://example.org"], "staging first; never someone else's")
        nuclei = [c for c in self.calls if c[0] == "nuclei"]
        self.assertEqual(len(nuclei), 1, "nuclei on staging only")
        self.assertIn("https://staging.example.org", nuclei[0])
        self.assertIn("dos,intrusive", " ".join(nuclei[0]))
        self.assertTrue(any("someone-else.net" in n for n in doc["notes"]))
        self.assertFalse(any("someone-else.net" in " ".join(c) for c in self.calls))

    def test_zap_gets_a_bare_name_and_its_report_is_read_from_its_own_folder(self):
        """In a container ZAP puts /zap/wrk before any path: until 2026-12-22 no weekly scan got its report."""
        import os
        from unittest import mock
        self.targets()
        folder = os.path.join(self.tmp.name, "wrk")
        os.makedirs(folder)
        sites = iter(['{"site": [{"@name": "s", "alerts": [{"pluginid": "10038", "alert": "CSP", "riskcode": "2"}]}]}', None])

        def runner(argv, timeout, cwd):
            text = next(sites) if argv[0] == "zap-baseline.py" else None
            if text:
                self.assertEqual(argv[argv.index("-J") + 1], "zap.json")
                with open(os.path.join(folder, "zap.json"), "w") as handle:
                    handle.write(text)
            return self.runner(argv, timeout, cwd)
        with mock.patch.object(self.mod, "ZAP_FOLDER", folder):
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "weekly", runner=runner, check=lambda url: {"url": url, "missing": []},
                                which_tool=lambda t: True)
        self.assertEqual([f["target"] for f in doc["findings"] if f["tool"] == "zap-baseline"], ["https://staging.example.org"])
        self.assertEqual([r["status"] for r in doc["ran"] if r["tool"] == "zap-baseline"], ["ok", "its output could not be read"], "never the endpoint's before it")

    def test_a_missing_tool_is_said_not_failed(self):
        import os
        self.targets(images=[])
        doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=self.runner,
                            which_tool=lambda t: t in ("git", "osv-scanner"))
        self.assertEqual({r["tool"]: r["status"] for r in doc["ran"]}, {"osv-scanner": "ok", "semgrep": "missing", "gitleaks": "missing"})

    def test_a_tool_that_broke_is_named_under_what_did_not_run(self):
        """Until 2026-12-22 exit 1 counted as "ok" for every tool, and semgrep's whatever it was."""
        import contextlib
        import io
        import os
        from agentlib import security
        login = "remote error: GET https://ghcr.io/token: UNAUTHORIZED: authentication required"

        def runner(argv, timeout, cwd):
            return {"semgrep": (7, '{"results": [], "errors": [{"level": "error"}]}', ""), "trivy": (1, "", login)}.get(argv[0]) or self.runner(argv, timeout, cwd)
        self.targets()
        with contextlib.redirect_stdout(io.StringIO()) as log:
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=runner, which_tool=lambda t: t != "grype")
        self.assertIn("authentication required", log.getvalue())
        doc = security.scan_document(doc)
        self.assertEqual(security.did_not_run(doc["ran"], doc["notes"]), ["semgrep: failed (exit 7) (app)", "trivy: failed (exit 1) (ghcr.io/acme/app:1)"])

    def test_without_helm_the_charts_left_out_are_said(self):
        import os
        self.targets(repos=[{"name": "app"}], images=[], charts=[{"repo": "app", "path": "helm"}])

        def runner(argv, timeout, cwd):
            if argv[0] == "git":
                os.makedirs(os.path.join(argv[-1], "helm", "x"))
                open(os.path.join(argv[-1], "helm", "x", "Chart.yaml"), "w").close()
            return self.runner(argv, timeout, cwd)
        for tools, said in ((lambda t: t not in ("helm", "kube-linter"), True), (lambda t: t != "kube-linter", False)):
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=runner, which_tool=tools)
            self.assertEqual(any(r["status"].startswith("no helm here") for r in doc["ran"]), said)

    APPS = """# the lab's
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: lead-{0}
spec:
  source:
    path: helm/lead
    helm:
      releaseName: the-{0}
      valueFiles:
        # its own
        - businesses/{0}.yaml
  destination:
    server: "https://kubernetes.default.svc"
    namespace: lead-{0}
"""

    def test_a_chart_that_does_not_render_alone_is_read_as_the_lab_runs_it(self):
        """checkov and kube-linter leave such a chart out, and until 2026-12-22 nothing said so."""
        import contextlib
        import io
        import os
        from agentlib import security
        self.targets(repos=[{"name": "app"}], images=[], charts=[{"repo": "app", "path": "helm"}])
        asked, read = [], []

        def runner(argv, timeout, cwd):
            if argv[0] == "git":
                for name in ("good", "good/charts/part", "lead", "odd", "out"):
                    os.makedirs(os.path.join(argv[-1], "helm", name))
                    open(os.path.join(argv[-1], "helm", name, "Chart.yaml"), "w").close()
                os.makedirs(os.path.join(argv[-1], "apps"))
                with open(os.path.join(argv[-1], "apps", "all.yaml"), "w") as handle:
                    handle.write("---\n".join([self.APPS.format("a"), self.APPS.format("b"),
                                                self.APPS.format("c").replace("helm/lead", "helm/out").replace("businesses/", "../../../../etc/")]))
            if argv[0] == "helm":
                chart = argv[3].split("/app/helm/")[1]
                asked.append((argv[2], chart, *argv[4:6], *(a.split("/app/")[-1] for a in argv[7:])))
                return (0, f"release: {argv[2]}\n", "") if chart == "good" or "--values" in argv else (1, "", "Error: business is needed")
            if argv[0] == "checkov":
                for folder, _folders, files in os.walk(argv[2]):
                    read.extend((name, open(os.path.join(folder, name)).read()) for name in files if name != "Chart.yaml")
                return 0, '{"summary": {"resource_count": 1}}', ""
            return self.runner(argv, timeout, cwd)
        with contextlib.redirect_stdout(io.StringIO()):
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=runner, which_tool=lambda t: t != "kube-linter")
        self.assertEqual(asked, [("chart", "good"), ("chart", "lead"),
                                 ("the-a", "lead", "--namespace", "lead-a", "helm/lead/businesses/a.yaml"),
                                 ("the-b", "lead", "--namespace", "lead-b", "helm/lead/businesses/b.yaml"),
                                 ("chart", "odd"), ("chart", "out")], "a chart's part comes with it, and no file outside the repository is read")
        self.assertEqual(read, [("as-the-lab-runs-it.yaml", "release: the-a\n\n---\nrelease: the-b\n")])
        doc = security.scan_document(doc)
        self.assertEqual(security.did_not_run(doc["ran"], doc["notes"])[1:], ["app:helm: 2 of 4 charts were not read, they don't render: helm/odd, helm/out"])
        self.assertEqual(security.what_was_read(doc["ran"]), "Read: 1 of 1 repositories with their history, 2 of 4 charts.")

    @staticmethod
    def semgrep(argv, slow=(), broken=(), hangs=False):
        """semgrep 1.186.0 as it was on 2026-12-25, on one rule (`eval(`): what it leaves out by --max-target-bytes, --timeout and
        --timeout-threshold and by the ignore list in the folder, and that its report names it with --verbose alone."""
        import os
        flag = {k: int(argv[argv.index(k) + 1]) if k in argv else default for k, default in (("--max-target-bytes", 1_000_000), ("--timeout", 5), ("--timeout-threshold", 3))}
        root, results, skipped, errors = argv[-1], [], [], []
        if hangs and flag["--timeout"] > 5:
            return None, "", "timed out"
        with open(os.path.join(root, ".semgrepignore")) as handle:
            ignored = [line.strip("/\n") for line in handle]
        for folder, folders, files in os.walk(root):
            folders[:] = sorted(f for f in folders if f not in ignored)
            for path in (os.path.join(folder, name) for name in sorted(files) if name.endswith(".py")):
                if 0 < flag["--max-target-bytes"] < os.path.getsize(path):
                    skipped.append({"path": path, "reason": "exceeded_size_limit"})
                    continue
                late = [f"py.{n}" for n in range(4)] if path.endswith(tuple(slow)) and flag["--timeout"] <= 5 else ["py.slowest"] if path.endswith(tuple(slow)) else []
                errors += [{"code": 2, "level": "warn", "type": "Timeout", "rule_id": rule, "path": path} for rule in late]
                errors += [{"code": 3, "level": "warn", "type": ["PartialParsing", []], "path": path}] if path.endswith(tuple(broken)) else []
                skipped += [{"path": path, "reason": "analysis_failed_parser_or_internal_error"}] if late or path.endswith(tuple(broken)) else []
                if 0 < flag["--timeout-threshold"] <= len(late):
                    continue
                with open(path) as handle:
                    results += [{"check_id": "py.eval", "path": path, "start": {"line": n}, "extra": {"message": "eval", "severity": "ERROR"}}
                                for n, line in enumerate(handle, 1) if "eval(" in line]
        skipped.append({"path": os.path.join(root, "tests"), "reason": "semgrepignore_patterns_match"})
        return 0, json.dumps({"results": results, "errors": errors, "paths": {"scanned": [], **({"skipped": skipped} if "--verbose" in argv else {})}}), ""

    def semgrep_scan(self, files: dict, ignore: str = "", **how):
        import contextlib
        import io
        import os
        from agentlib import security
        self.targets(images=[])

        def runner(argv, timeout, cwd):
            if argv[0] == "git":
                for name, text in {**files, "sub/.semgrepignore": ignore, ".semgrepignore": ignore}.items():
                    os.makedirs(os.path.dirname(os.path.join(argv[-1], name)), exist_ok=True)
                    with open(os.path.join(argv[-1], name), "w") as handle:
                        handle.write(text)
            if argv[0] == "semgrep":
                self.calls.append(argv)
                self.timeouts.append(timeout)
                return self.semgrep(argv, **how)
            return self.runner(argv, timeout, cwd)
        self.timeouts = []
        with contextlib.redirect_stdout(io.StringIO()):
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=runner, which_tool=lambda t: t in ("git", "semgrep"))
        return security.scan_document(json.loads(json.dumps(doc)))

    def digest(self, doc):
        from agentlib import security
        return security.digest_text("nightly", doc["findings"], [], doc["ran"], doc["notes"], {}, "x")

    BIG = "x = 1\n" * 200_000 + "eval(input())\n"

    def test_a_file_over_a_megabyte_is_read_and_its_finding_is_there(self):
        """Until 2026-12-25 the three largest files of the engine were never read, and nothing said so."""
        from agentlib import security
        self.assertGreater(len(self.BIG), 1_100_000)
        doc = self.semgrep_scan({"broker/big.py": self.BIG, "build/page.py": "eval(1)\n", "sub/hidden.py": "eval(2)\n", "tests/t.py": "eval(3)\n"}, ignore="*.py\nsub\n")
        self.assertEqual(sorted((f["path"], f["line"]) for f in doc["findings"]), [("broker/big.py", 200_001), ("build/page.py", 1), ("sub/hidden.py", 1)],
                         "a repository's own ignore list hides nothing from the scan")
        ran = [r for r in doc["ran"] if r["tool"] == "semgrep"]
        self.assertEqual((security.not_read(ran), security.unread_marker(ran)), ([], ""), "a test left out on purpose is no gap")
        self.assertNotIn("Files not read", self.digest(doc))

    def test_a_file_the_scan_leaves_out_is_named_to_the_owners_and_to_the_doctor(self):
        """A file that times out: every other rule is read on it, and which one was not is said. The size limit again, should it ever come back."""
        from unittest import mock
        from agentlib import security
        files = {"broker/big.py": self.BIG, "a/slow.py": "eval(1)\n", "a/odd.py": "eval(2)\n"}
        doc = self.semgrep_scan(files, slow=("slow.py",), broken=("odd.py",))
        self.assertEqual(sorted(f["path"] for f in doc["findings"]), ["a/odd.py", "a/slow.py", "broker/big.py"])
        self.assertEqual([r["status"] for r in doc["ran"]], ["missing", "ok", "missing"])
        self.assertEqual(security.not_read(doc["ran"]), ["semgrep on app, 1 rule ran out of time: slowest: a/slow.py", "semgrep on app, it can't parse all of it: a/odd.py"])
        self.assertIn("## Files not read, or not whole\n\n- semgrep on app, 1 rule ran out of time: slowest: a/slow.py\n", self.digest(doc))
        self.assertIn("2 file(s) not read, or not whole", security.page_note("nightly", [], doc["ran"], [], {}))
        self.assertNotIn("slow.py", security.page_note("nightly", [], doc["ran"], [], {}), "the names are the owners'")
        told = security.read_unread("a stub\n" + security.unread_marker(doc["ran"]) + "\nmore")
        self.assertIn("app: a/slow.py (1 rule ran out of time: slowest)", told["act"])
        self.assertEqual((told["said"], told["saids"]), (["app: a/odd.py (it can't parse all of it)"], 1))
        with mock.patch.object(self.mod, "EVERY_FILE", ("--timeout", "5")):
            old = self.semgrep_scan(files, slow=("slow.py",))
        self.assertEqual([f["path"] for f in old["findings"]], ["a/odd.py"])
        self.assertEqual(security.not_read(old["ran"]), ["semgrep on app, 4 rules ran out of time: 0, 1, 2 and others: a/slow.py", "semgrep on app, too large for it: broker/big.py"])

    def test_a_repository_that_takes_too_long_is_read_with_the_quick_limits(self):
        from agentlib import security
        doc = self.semgrep_scan({"a/slow.py": "eval(1)\n", "b.py": "eval(1)\n"}, slow=("slow.py",), hangs=True)
        self.assertEqual(self.timeouts, [self.mod.SEMGREP_TIMEOUT, self.mod.TIMEOUT])
        self.assertEqual(([f["path"] for f in doc["findings"]], [r["status"] for r in doc["ran"] if r["tool"] == "semgrep"]), (["b.py"], ["ok"]))
        self.assertEqual(len(security.not_read(doc["ran"])), 1)

    def test_a_scan_whose_time_is_over_hands_on_what_it_has_and_says_it_is_not_finished(self):
        """The job ends after 180 minutes and would hand on nothing at all: the scan ends itself before that."""
        import contextlib
        import io
        import os
        from unittest import mock
        from agentlib import security
        import yaml
        for name in ("site", "docs"):
            open(os.path.join(self.in_dir, "repos", f"{name}.bundle"), "w").close()
        self.targets(repos=[{"name": "app"}, {"name": "site"}, {"name": "docs"}], charts=[{"repo": "site", "path": "helm"}])
        now, given = [0.0], []

        def runner(argv, timeout, cwd):
            given.append((argv[0], timeout))
            if argv[0] == "osv-scanner" and "/site" in argv[-1]:
                now[0] += timeout                     # it hangs, and takes what is left
                return None, "", "timed out"
            now[0] += 7 * 60
            return self.runner(argv, timeout, cwd)
        out = io.StringIO()
        with mock.patch.object(self.mod.time, "monotonic", lambda: now[0]), contextlib.redirect_stdout(out):
            doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=runner, which_tool=lambda t: t != "helm", minutes=40)
        self.assertLessEqual(now[0], 40 * 60, "no tool runs past the scan's end")
        self.assertEqual(given[-1], ("osv-scanner", 5 * 60), "what was left, not the tool's own twenty minutes")
        doc = security.scan_document(json.loads(json.dumps(doc)))
        self.assertEqual(sum(r["status"] == "ok" for r in doc["ran"]), 3, "the first repository's results are there")
        why = security.unfinished(doc["ran"])
        self.assertEqual(why, "its time was over before 4 target(s): site, docs, site:helm, ghcr.io/acme/app:1")
        self.assertTrue(security.digest_text("nightly", [], [], doc["ran"], [], {}, "x", why).startswith("**THIS SCAN IS NOT FINISHED: its time was over"))
        self.assertTrue(security.page_note("nightly", [], doc["ran"], [], {}, why).startswith("The last nightly scan IS NOT FINISHED"))
        self.assertEqual(security.unfinished([{"tool": "semgrep", "target": "app", "status": "ok"}]), "")
        self.assertNotIn("NOT FINISHED", security.digest_text("nightly", [], [], [], [], {}, "x"))
        # Its own end comes before the job's, with time to hand the findings on; semgrep's share is inside it.
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            job = yaml.safe_load(handle)["jobs"]["scan"]["timeout-minutes"]
        self.assertLessEqual(self.mod.SCAN_MINUTES + 15, job)
        self.assertLess(self.mod.SEMGREP_BUDGET, self.mod.SCAN_MINUTES * 60)

    def test_the_least_spare_memory_is_said_with_what_ran_then(self):
        import contextlib, io, os, tempfile
        with tempfile.TemporaryDirectory() as folder:
            path, said = os.path.join(folder, "meminfo"), io.StringIO()

            def has(spare):
                with open(path, "w", encoding="ascii") as handle:
                    handle.write(f"MemTotal:        4096000 kB\nMemFree:         1 kB\nMemAvailable:    {spare * 1024} kB\n")

            has(3000)
            with contextlib.redirect_stdout(said), self.mod.Memory(path, 3600) as memory:
                for spare, doing in ((900, "semgrep on app"), (2000, "trivy on site")):
                    has(spare)
                    memory.doing = doing
                    memory.look()
            self.assertEqual(said.getvalue(), "Memory: at least 900 of 4000 MiB were to spare all the time; least during semgrep on app.\n")
            os.remove(path)
            with contextlib.redirect_stdout(said), self.mod.Memory(path, 3600):
                pass
            self.assertEqual(said.getvalue().count("Memory:"), 1, "a machine that can't say it stops nothing")

    def test_a_copy_says_how_old_it_is_or_that_it_can_not(self):
        now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        for ago, old in ((-60, "less than an hour"), (600, "less than an hour"), (3600, "1 hour"), (47 * 3600, "47 hours"), (9 * 86400, "9 days")):
            with self.subTest(ago=ago):
                self.assertIn(f", {old} before this scan; ", security.copy_line("app", f"{'c' * 40} {int(now.timestamp()) - ago}", now))
        for newest in ("", "not a commit", "c" * 40):
            self.assertIn("at a commit that could not be read; ", security.copy_line("app", newest, now))
        line = security.copy_line("app", "", now)
        self.assertTrue(security.page_note("nightly", [], [], [], {}, "", [line]).startswith("The last nightly scan is not known to be a full scan: app was read from its copy"))

    def test_what_is_cut_is_counted(self):
        """The limits on what crosses the job: files named, findings and notes."""
        from unittest import mock
        from agentlib import security
        files = {f"f{n:03}.py": "eval(1)\n" for n in range(70)}
        with mock.patch.object(security, "MAX_LEFT", 65), mock.patch.object(security, "MAX_FINDINGS", 60):
            doc = self.semgrep_scan(files, slow=(".py",))
        self.assertIn("10 findings of the lowest severity were left out: a scan hands on 60 at most", doc["notes"])
        first, more = security.not_read(doc["ran"])
        self.assertTrue(first.endswith("f059.py and 5 more"), first)
        self.assertEqual(more, "semgrep on app: 5 more files, not named here")
        told = security.read_unread(security.unread_marker(doc["ran"]))
        self.assertEqual((len(told["act"]), told["acts"]), (30, 72), "70 files and the two tools that are missing here")

    def test_a_chart_s_templates_are_named_by_folder_and_crowd_nothing_out(self):
        from agentlib import security
        errors = [{"type": "Other syntax error", "path": f"/w/app/helm/{chart}/templates/{n}.yaml"} for chart in ("a", "b") for n in range(300)]
        errors += [{"type": ["PartialParsing", []], "path": "/w/app/helm/a/templates/tests/t.yaml"}, {"type": "Syntax error", "path": "/w/app/z.sh"}]
        left = security.left_out("semgrep", json.dumps({"errors": errors}), "app")
        ran = [{"tool": "semgrep", "target": "app", "status": "ok", "left": len(left), "left_out": left}]
        self.assertEqual((left[0]["path"], len(left)), ("z.sh", 602))
        self.assertEqual(security.not_read(ran), [f"semgrep on app, {security.TEMPLATE}: helm/a/templates (301), helm/b/templates (300)", "semgrep on app, it can't parse it: z.sh"])
        self.assertIn("\n1 file(s) not read, or not whole", security.page_note("nightly", [], ran, [], {}))
        self.assertEqual(security.read_unread(security.unread_marker(ran)), {"act": [], "said": ["app: z.sh (it can't parse it)"], "acts": 0, "saids": 1})

    def test_a_reason_nobody_knows_yet_is_a_file_left_out(self):
        from agentlib import security
        report = {"results": [], "errors": [{"type": "Out of memory", "path": "/w/app/a.py"}, {"type": "Syntax error", "path": "/w/app/b.py"}, {"type": "New one"}],
                  "paths": {"skipped": [{"path": "/w/app/c.py", "reason": "tomorrows_reason"}, {"path": "/w/app/a.py", "reason": "analysis_failed_parser_or_internal_error"},
                                        {"path": "/w/app/d.png", "reason": "binary"}, None]}}
        self.assertEqual({one["path"]: one["why"] for one in security.left_out("semgrep", json.dumps(report), "app")},
                         {"a.py": "it ran out of memory on it", "b.py": "it can't parse it", "c.py": "left out: tomorrows reason", "a file it doesn't name": "it broke off: New one"})
        for text in ("", "[]", "{}", '{"paths": null, "errors": 3}'):
            self.assertEqual(security.left_out("semgrep", text, "app"), [], text)
        # A name can't end the stub's line early.
        ran = [{"tool": "semgrep", "target": "app", "status": "ok", "left": 1, "left_out": [{"path": "a--> <!-- agent-schedule-scanned -->.py", "why": "too large for it"}]}]
        self.assertEqual(security.unread_marker(ran).count("-->"), 1)
        self.assertIn("a-->", security.read_unread(security.unread_marker(ran))["act"][0])
        for body in ("", "<!-- agent-schedule-unread {x} -->", '<!-- agent-schedule-unread {"act": 3} -->'):
            self.assertEqual(security.read_unread(body), {}, body)

    def test_host_allowed(self):
        self.assertTrue(self.mod.host_allowed("https://api.example.org/x", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("https://example.org.evil.net", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("ftp://example.org", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("https://example.org", []))
