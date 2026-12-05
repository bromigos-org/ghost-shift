#!/usr/bin/env python3
"""The security ghost's scan (the related change; docs/security-ghost.md).

    python3 scripts/security_scan.py scan IN OUT --set nightly|weekly

Runs in the lab's scanner lane (the repository variable AGENT_SCANNER, the
infrastructure's scanner pool: these tools on its PATH, its way out only the
lane's egress proxy with our own endpoints and the vulnerability databases
on its list). It holds no token of any kind. IN is what the prepare job
handed over, checked against its hash before this runs:

    IN/targets.json   {"repos": [{"name", "bundle", "public"}], "charts":
                      [{"repo", "path"}], "images": [ref], "endpoints":
                      [{"url", "stage"}], "allowed_hosts": [host]}
    IN/repos/<name>.bundle   each repository with its whole history

OUT/findings.json gets {"findings": [...], "ran": [{tool, target, status,
seconds}], "notes": [...]} (agentlib/security.py's shape; a found secret's
path, rule and commit, never the secret).

What runs, never anything destructive and never a third party's address:

    nightly  every repository: osv-scanner (every lock file: pip, npm, cargo,
             go), semgrep (its default rules, no metrics), gitleaks over the
             whole history, redacted; charts and Terraform: kube-linter,
             checkov; our images: trivy (vulnerabilities and
             misconfigurations), grype when trivy is missing
    weekly   our endpoints, staging first: the TLS and header check (one GET
             each), ZAP's baseline (passive: it only spiders and reads), and
             on staging only nuclei with rate limits and without its
             intrusive, fuzzing, brute-force and DoS templates. Production
             is read-only: the header check and ZAP's passive baseline.

An endpoint whose host is not in `allowed_hosts` (the business's
security.yml) is refused before anything is sent. A tool that is missing or
times out is said in `ran`, never a failed job: the digest says what did
not run. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import security  # noqa: E402

TIMEOUT = 20 * 60          # one tool on one target
WEB_TIMEOUT = 30 * 60
SETS = ("nightly", "weekly")
HEADERS = ("Strict-Transport-Security", "Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy")
NUCLEI_EXCLUDED_TAGS = "dos,intrusive,fuzz,fuzzing,bruteforce,brute-force,rce,sqli"
NUCLEI_RATE = "5"           # requests a second
STAGES = ("staging", "production")


def run_tool(argv: list[str], timeout: int, cwd: str | None = None) -> tuple[int | None, str, str]:
    """(exit code or None for a timeout, stdout, stderr's tail)."""
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "SEMGREP_SEND_METRICS": "off", "DO_NOT_TRACK": "1"})
    except subprocess.TimeoutExpired:
        return None, "", "timed out"
    except OSError as error:
        return 127, "", str(error)
    return done.returncode, done.stdout, done.stderr[-2000:]


def host_allowed(url: str, allowed) -> bool:
    """Only an https or http address whose host is one of ours, exactly or
    a subdomain of one listed."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http") or not host:
        return False
    return any(host == h or host.endswith("." + h) for h in (str(a).lower().strip(".") for a in allowed or ()) if h)


def repo_commands(path: str, out: str) -> list[tuple[str, list[str]]]:
    return [
        ("osv-scanner", ["osv-scanner", "scan", "source", "--recursive", "--format", "json", path]),
        ("semgrep", ["semgrep", "scan", "--config", "p/default", "--json", "--metrics=off", "--quiet", path]),
        ("gitleaks", ["gitleaks", "git", "--redact", "--no-banner", "--exit-code", "0", "--report-format", "json", "--report-path", out, path]),
    ]


def chart_commands(path: str) -> list[tuple[str, list[str]]]:
    return [
        ("kube-linter", ["kube-linter", "lint", "--format", "json", path]),
        ("checkov", ["checkov", "--directory", path, "--framework", "helm", "kubernetes", "terraform", "--output", "json", "--quiet", "--compact"]),
    ]


def image_commands(ref: str, which_tool=shutil.which) -> list[tuple[str, list[str]]]:
    if which_tool("trivy"):
        return [("trivy", ["trivy", "image", "--quiet", "--format", "json", "--scanners", "vuln,misconfig", ref])]
    return [("grype", ["grype", ref, "-o", "json", "-q"])]


def web_commands(url: str, stage: str, out: str) -> list[tuple[str, list[str]]]:
    commands = [("zap-baseline", ["zap-baseline.py", "-t", url, "-J", out, "-m", "1", "-I"])]
    if stage == "staging":
        commands.append(("nuclei", ["nuclei", "-u", url, "-jsonl", "-silent", "-rl", NUCLEI_RATE, "-c", "2", "-severity", "low,medium,high,critical",
                                    "-etags", NUCLEI_EXCLUDED_TAGS, "-disable-update-check"]))
    return commands


def header_check(url: str, timeout: int = 20) -> dict:
    """One GET: the certificate's days left and TLS version, and the headers
    from HEADERS it does not send."""
    site = {"url": url}
    parts = urllib.parse.urlsplit(url)
    try:
        if parts.scheme == "https":
            context = ssl.create_default_context()
            with socket.create_connection((parts.hostname, parts.port or 443), timeout=timeout) as raw:
                with context.wrap_socket(raw, server_hostname=parts.hostname) as tls:
                    cert = tls.getpeercert()
                    ends = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), timezone.utc)
                    site["tls"] = {"days_left": (ends - datetime.now(timezone.utc)).days, "version": tls.version()}
        request = urllib.request.Request(url, headers={"User-Agent": "security-ghost/1 (own endpoints only)"}, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310 - an address on our own list
            have = {k.lower() for k in answer.headers.keys()}
        site["missing"] = [h for h in HEADERS if h.lower() not in have]
    except (OSError, ssl.SSLError, ValueError, KeyError) as error:
        site["error"] = type(error).__name__
    return site


def scan(in_dir: str, out_dir: str, which: str, runner=run_tool, check=header_check, which_tool=shutil.which) -> dict:
    """The scan itself; `runner`, `check` and `which_tool` are the tests' to
    replace. Returns (and writes) the findings document."""
    with open(os.path.join(in_dir, "targets.json"), encoding="utf-8") as handle:
        targets = json.load(handle)
    findings, ran, notes = [], [], []
    work = tempfile.mkdtemp(prefix="security-")

    def one(tool: str, argv: list[str], target: str, report: str = "", timeout: int = TIMEOUT, cwd: str | None = None):
        if not which_tool(argv[0]):
            ran.append({"tool": tool, "target": target, "status": "missing"})
            return
        started = time.monotonic()
        code, out, err = runner(argv, timeout, cwd)
        status = "timed out" if code is None else "ok" if code in (0, 1) or tool in ("semgrep", "zap-baseline") else f"exit {code}"
        text = out
        if report and os.path.isfile(report):
            with open(report, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        found = security.parse(tool, text, target) if code is not None else []
        findings.extend(found)
        ran.append({"tool": tool, "target": target, "status": status, "seconds": round(time.monotonic() - started), "found": len(found)})

    if which == "nightly":
        for repo in targets.get("repos") or []:
            name = str(repo.get("name") or "")
            bundle = os.path.join(in_dir, "repos", f"{name}.bundle")
            path = os.path.join(work, name)
            if not os.path.isfile(bundle):
                notes.append(f"{name}: no bundle was handed over")
                continue
            code, _out, err = runner(["git", "clone", "--quiet", bundle, path], TIMEOUT, None)
            if code != 0:
                notes.append(f"{name}: the bundle did not clone ({err[-200:]})")
                continue
            for tool, argv in repo_commands(path, os.path.join(work, f"{name}.gitleaks.json")):
                one(tool, argv, name, report=os.path.join(work, f"{name}.gitleaks.json") if tool == "gitleaks" else "")
        for chart in targets.get("charts") or []:
            path = os.path.join(work, str(chart.get("repo") or ""), str(chart.get("path") or "").strip("/"))
            if not os.path.isdir(path):
                notes.append(f"{chart.get('repo')}:{chart.get('path')}: not in the handed-over repositories")
                continue
            for tool, argv in chart_commands(path):
                one(tool, argv, f"{chart.get('repo')}:{chart.get('path')}")
        for ref in targets.get("images") or []:
            for tool, argv in image_commands(str(ref), which_tool):
                one(tool, argv, str(ref))
    else:
        allowed = targets.get("allowed_hosts") or []
        endpoints = sorted(targets.get("endpoints") or [], key=lambda e: STAGES.index(e.get("stage")) if e.get("stage") in STAGES else 9)
        sites = []
        for endpoint in endpoints:
            url, stage = str(endpoint.get("url") or ""), str(endpoint.get("stage") or "")
            if stage not in STAGES or not host_allowed(url, allowed):
                notes.append(f"refused {url!r}: not one of our own endpoints (security.yml `allowed_hosts`) or no stage")
                continue
            sites.append(check(url))
            for tool, argv in web_commands(url, stage, os.path.join(work, "zap.json")):
                one(tool, argv, url, report=os.path.join(work, "zap.json") if tool == "zap-baseline" else "", timeout=WEB_TIMEOUT, cwd=work)
        findings.extend(security.parse("headers", json.dumps({"sites": sites}), "endpoints"))
        ran.append({"tool": "headers", "target": "endpoints", "status": "ok", "found": len(sites)})
    unique = {f["id"]: f for f in findings}
    document = {"schema": 1, "set": which, "findings": security.rank(list(unique.values()))[:security.MAX_FINDINGS], "ran": ran, "notes": notes}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "findings.json"), "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=1)
    shutil.rmtree(work, ignore_errors=True)
    return document


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("scan")
    one.add_argument("in_dir")
    one.add_argument("out_dir")
    one.add_argument("--set", choices=SETS, required=True)
    args = parser.parse_args(argv)
    document = scan(args.in_dir, args.out_dir, args.set)
    missing = sorted({r["tool"] for r in document["ran"] if r["status"] == "missing"})
    print(f"Security scan ({args.set}): {len(document['findings'])} finding(s) from {len(document['ran'])} run(s)"
          + (f"; not on this machine: {', '.join(missing)}" if missing else "") + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
