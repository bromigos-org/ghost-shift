"""The security ghost's findings (agentlib/security.py;
docs/security-ghost.md): each scanner's output in one shape, a found secret
never printed, where each finding goes, and the lab model's triage held to
what code found."""

import json
import unittest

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

    def test_output_that_does_not_parse_is_no_findings(self):
        self.assertEqual(security.parse("trivy", "{not json", "x"), [])
        self.assertEqual(security.parse("checkov", json.dumps({"results": "odd"}), "x"), [])
        with self.assertRaises(ValueError):
            security.parse("rm", "{}", "x")


class Routing(unittest.TestCase):
    def item(self, kind="dependency", severity="high", n=1):
        return security.finding("osv-scanner" if kind != "secret" else "gitleaks", kind, severity, "app", f"finding {n}", path=f"p{n}", rule=f"R{n}")

    def test_where_each_goes(self):
        self.assertEqual(security.where_to(self.item("secret", "critical")), "rotate")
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
        self.assertIn(s, kept, "a secret is never dropped as a false positive: a person rotates it or says so")
        self.assertIn(c, kept, "a false positive needs a reason")
        self.assertTrue(any("same as" in n for n in notes))
        kept, notes = security.apply_triage([a, s], "no json at all")
        self.assertEqual([f["id"] for f in kept], [s["id"], a["id"]])

    def test_rank_puts_the_worst_first(self):
        items = [self.item("web", "low", 1), self.item("dependency", "critical", 2), self.item("secret", "critical", 3)]
        self.assertEqual([f["kind"] for f in security.rank(items)], ["secret", "dependency", "web"])


if __name__ == "__main__":
    unittest.main()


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
        return 0, "", ""

    def test_nightly_scans_each_repository_and_image(self):
        import os
        self.targets()
        doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=self.runner, which_tool=lambda t: t != "grype")
        tools = [c[0] for c in self.calls]
        self.assertEqual(tools, ["git", "osv-scanner", "semgrep", "gitleaks", "trivy"])
        self.assertIn("--redact", self.calls[3], "gitleaks never writes a secret")
        self.assertIn("--metrics=off", self.calls[2])
        self.assertEqual([f["rule"] for f in doc["findings"]], ["PYSEC-1"])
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

    def test_a_missing_tool_is_said_not_failed(self):
        import os
        self.targets(images=[])
        doc = self.mod.scan(self.in_dir, os.path.join(self.tmp.name, "out"), "nightly", runner=self.runner,
                            which_tool=lambda t: t in ("git", "osv-scanner"))
        self.assertEqual({r["tool"]: r["status"] for r in doc["ran"]}, {"osv-scanner": "ok", "semgrep": "missing", "gitleaks": "missing"})

    def test_host_allowed(self):
        self.assertTrue(self.mod.host_allowed("https://api.example.org/x", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("https://example.org.evil.net", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("ftp://example.org", ["example.org"]))
        self.assertFalse(self.mod.host_allowed("https://example.org", []))
