#!/usr/bin/env python3
"""The security ghost's scan (ticket 1117; docs/security-ghost.md).

    python3 scripts/security_scan.py scan IN OUT --set nightly|weekly

Runs in the lab's scanner lane (the repository variable AGENT_SCANNER, the
the lab repository's scanner pool: these tools on its PATH, its way out only the
lane's egress proxy with our own endpoints and the vulnerability databases
on its list). It holds no token of any kind. IN is what the prepare job
handed over, checked against its hash before this runs:

    IN/targets.json   {"repos": [{"name", "bundle", "public"}], "charts":
                      [{"repo", "path"}], "images": [ref], "endpoints":
                      [{"url", "stage"}], "allowed_hosts": [host]}
    IN/repos/<name>.bundle   each repository with its whole history

OUT/findings.json gets {"findings": [...], "ran": [{tool, target, status,
seconds, left_out: [{path, why}]}], "notes": [...]}
(agentlib/security.py's shape; a found secret's path, rule and commit,
never the secret). Each found secret is checked by code first
(`check_secrets`): its one line at its commit, read in memory, says whether it is a test value, a placeholder or a public identifier
(`checked: dropped`, with the reason) or one a builder must look at
(`checked: check`). The value never leaves memory.

What runs, never anything destructive and never a third party's address:

    nightly  every repository: osv-scanner (every lock file: pip, npm, cargo,
             go), semgrep (its default rules, no metrics, files of any size;
             what it still leaves out is named), gitleaks over the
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
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import seccode, security  # noqa: E402

TIMEOUT = 20 * 60          # one tool on one target
# semgrep reads every file, however large (its own default leaves out those over 1 MB), and one rule may take RULE_SECONDS on one file: the
# slowest took 197 s on our largest (1.4 MB) on 2026-12-25, where its default of 5 s and "three such rules, then the file is dropped" read
# little of it. One repository may take SEMGREP_TIMEOUT and all of them SEMGREP_BUDGET of the job's 180 minutes; one that would need more is
# read again with semgrep's own quick limits, and what those leave out is named like the rest.
RULE_SECONDS = 600
SEMGREP_TIMEOUT = 60 * 60
SEMGREP_BUDGET = 105 * 60
# The whole scan's own time, inside the job's 180 minutes (schedule.yml): when it is over, the scan hands on what it has and names every tool
# and target it did not reach. A job that is stopped from outside hands on nothing.
SCAN_MINUTES = 160
EVERY_FILE = ("--max-target-bytes", "0", "--timeout", str(RULE_SECONDS), "--timeout-threshold", "0")
# What semgrep leaves out by name: its built-in list without `build/`, a folder our own pages have too (only tracked files are read, so no
# built file comes with it). Written over a repository's own `.semgrepignore`, which could hide a file from this scan without a word.
IGNORED = ("vendor/", "dist/", "node_modules/", "*.min.js", ".env/", ".venv/", ".tox/", ".npm/", ".yarn/", "test/", "tests/", "testsuite/", "*_test.go")
QUICK = ("--max-target-bytes", "0", "--timeout", "5", "--timeout-threshold", "3")
WEB_TIMEOUT = 30 * 60
CHART_TIMEOUT = 60         # helm on one chart
SETS = ("nightly", "weekly")
HEADERS = ("Strict-Transport-Security", "Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy")
NUCLEI_EXCLUDED_TAGS = "dos,intrusive,fuzz,fuzzing,bruteforce,brute-force,rce,sqli"
ZAP_FOLDER = "/zap/wrk"    # where ZAP in a container puts its report, whatever path it is given; elsewhere it takes the folder it is started in
NUCLEI_RATE = "5"           # requests a second
STAGES = ("staging", "production")


class Memory:
    """The least memory this machine had to spare, and what ran then. The scanner is a virtual machine: from outside, all it ever used
    counts as used, so only from inside can a tool's own memory be told from files the kernel keeps (`MemAvailable` counts those as spare)."""

    def __init__(self, path: str = "/proc/meminfo", every: float = 2.0):
        self.path, self.every, self.doing, self.least = path, every, "", None
        self._over = threading.Event()

    def look(self) -> None:
        try:
            with open(self.path, encoding="ascii") as handle:
                rows = {key: int(value.split()[0]) // 1024 for key, _, value in (line.partition(":") for line in handle) if key in ("MemTotal", "MemAvailable")}
            if self.least is None or rows["MemAvailable"] < self.least[0]:
                self.least = (rows["MemAvailable"], rows["MemTotal"], self.doing)
        except (OSError, ValueError, KeyError, IndexError):
            pass

    def _watch(self) -> None:
        while not self._over.wait(self.every):
            self.look()

    def __enter__(self):
        self.look()
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._over.set()
        if self.least:
            spare, total, doing = self.least
            print(f"Memory: at least {spare} of {total} MiB were to spare all the time; least " + (f"during {doing}." if doing else "before the first tool."))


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


def repo_commands(path: str, out: str, limits: tuple) -> list[tuple[str, list[str]]]:
    """--verbose, never --quiet: only then does semgrep's report say which files it left out (security.left_out)."""
    return [
        ("osv-scanner", ["osv-scanner", "scan", "source", "--recursive", "--format", "json", path]),
        ("semgrep", ["semgrep", "scan", "--config", "p/default", "--json", "--metrics=off", "--verbose", *limits, path]),
        ("gitleaks", ["gitleaks", "git", "--redact", "--no-banner", "--exit-code", "0", "--report-format", "json", "--report-path", out, path]),
    ]


def own_ignores(path: str) -> None:
    """The scan's ignore list in this throwaway clone, in place of any of the repository's own (a link too, which is never written through)."""
    for folder, folders, files in os.walk(path):
        folders[:] = [f for f in folders if f != ".git"]
        if ".semgrepignore" in files:
            os.remove(os.path.join(folder, ".semgrepignore"))
    if os.path.isdir(path):
        with open(os.path.join(path, ".semgrepignore"), "x", encoding="utf-8") as handle:
            handle.write("\n".join(IGNORED) + "\n")


def chart_commands(path: str) -> list[tuple[str, list[str]]]:
    return [
        ("kube-linter", ["kube-linter", "lint", "--format", "json", path]),
        ("checkov", ["checkov", "--directory", path, "--framework", "helm", "kubernetes", "terraform", "--output", "json", "--quiet", "--compact"]),
    ]


def lab_apps(repo: str) -> dict[str, list[dict]]:
    """How Argo CD runs each chart of a repository: {the chart's folder: [{"release", "namespace", "values": [file]}]}, from its Application
    files. Read by line, for there is no YAML reader here; values written into the Application itself are not read. What is misread does not
    render, and is then said."""
    found: dict[str, list[dict]] = {}
    for folder, folders, files in os.walk(repo):
        folders[:] = sorted(f for f in folders if f != ".git")
        for name in sorted(f for f in files if f.endswith((".yaml", ".yml"))):
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                    text = handle.read(MAX_BLOB)
            except OSError:
                continue
            for part in re.split(r"^---.*$", text, flags=re.M) if "kind: Application" in text else []:
                path = re.search(r"^ +path: *[\"']?([^\s\"'#]+)", part, re.M)
                if not path or not re.search(r"^kind: Application\s*$", part, re.M):
                    continue
                values = re.search(r"^ +valueFiles:[^\n]*\n((?: +(?:-|#)[^\n]*\n)+)", part, re.M)
                release = re.search(r"^ +releaseName: *[\"']?([a-z0-9-]+)", part, re.M) or re.search(r"^  name: *[\"']?([a-z0-9-]+)", part, re.M)
                space = re.search(r"^  destination:\n(?:    [^\n]*\n)*?    namespace: *[\"']?([a-z0-9-]+)", part, re.M)
                found.setdefault(path[1].strip("/"), []).append({
                    "release": release[1] if release else "app", "namespace": space[1] if space else "default",
                    "values": re.findall(r"^ +- *[\"']?([^\s\"'#]+)", values[1], re.M) if values else []})
    return found


def render_charts(repo: str, path: str, out: str, runner) -> tuple[int, list[str]]:
    """Both chart tools leave out a chart that does not render on its own, kube-linter without a word. So each is tried here, and one that
    does not is rendered as the lab runs it, every instance into one file under `out`. (How many charts there are, those nobody can read.)"""
    charts, unread, apps = [], [], None
    for folder, folders, files in os.walk(os.path.join(repo, path)):
        folders.sort()
        if "Chart.yaml" in files:
            charts.append(folder)
            folders[:] = [f for f in folders if f != "charts"]      # its parts are read with it
    for chart in charts:
        code, _out, said = runner(["helm", "template", "chart", chart], CHART_TIMEOUT, None)
        if code == 0 or "library charts are not installable" in said:
            continue
        apps = lab_apps(repo) if apps is None else apps
        name, texts, inside = os.path.relpath(chart, repo), [], os.path.realpath(repo) + os.sep
        for app in apps.get(name, []):
            values = [os.path.realpath(os.path.join(chart, v)) for v in app["values"]]
            if not all(v.startswith(inside) for v in values):
                continue
            argv = ["helm", "template", app["release"], chart, "--namespace", app["namespace"], *(x for v in values for x in ("--values", v))]
            code, text, said = runner(argv, CHART_TIMEOUT, None)
            if code == 0:
                texts.append(text)
            else:
                print(f"helm on {name} as {app['release']}: {security.log_line(said)}")
        if not texts:
            unread.append(name)
            continue
        os.makedirs(os.path.join(out, os.path.relpath(chart, os.path.join(repo, path))), exist_ok=True)
        with open(os.path.join(out, os.path.relpath(chart, os.path.join(repo, path)), security.RENDERED), "w", encoding="utf-8") as handle:
            handle.write("\n---\n".join(texts))
    return len(charts), unread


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


MAX_BLOB = 2 * 1024 * 1024    # a file larger than this is not read for the secret check
MAX_SECRET_CHECKS = 600       # matches whose line is read, a repository; the rest go to a builder unchecked


def read_blob(repo: str, rev: str, path: str) -> str | None:
    """One file at one commit of a cloned repository, in memory: never
    written, never printed, never in a note. None when it is not there, is
    too large, or git fails."""
    if not re.fullmatch(r"[0-9a-f]{7,40}|HEAD", rev or "") or not path or path.startswith("-"):
        return None
    try:
        done = subprocess.run(["git", "-C", repo, "show", f"{rev}:{path}"], capture_output=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if done.returncode != 0 or len(done.stdout) > MAX_BLOB:
        return None
    return done.stdout.decode("utf-8", errors="replace")


def check_secrets(repo: str, report_text: str, target: str, findings: list[dict], reader=read_blob) -> None:
    """The code check of each secret gitleaks found in one repository
    (security.check_secret; docs/security-ghost.md): its one line at its
    commit and the file at the head, read in memory, never kept. Each
    finding gets `checked` (dropped or check) and `reason`; a finding that
    holds several matches is set aside only when every one of them is."""
    verdicts: dict = {}
    lines_at: dict = {}
    head_of: dict = {}
    read = 0
    for spot in security.secret_spots(report_text, target):
        # The path rule first: it reads nothing, so it is never over the
        # limit. The limit counts only matches whose line is read (ticket 2429
        # to 2627: 30 test, fixture and lock-file matches went to a builder
        # unchecked because they came after the limit).
        why = security.path_reason(spot["path"])
        if why:
            verdicts.setdefault(spot["id"], []).append(("dropped", why))
            continue
        if read >= MAX_SECRET_CHECKS:
            verdicts.setdefault(spot["id"], []).append(("check", "not checked by code: over this run's limit of matches"))
            continue
        read += 1
        key = (spot["commit"], spot["path"])
        if key not in lines_at:
            text = reader(repo, spot["commit"], spot["path"]) if spot["commit"] else None
            lines_at[key] = text.splitlines() if text is not None else None
        if spot["path"] not in head_of:
            head_of[spot["path"]] = reader(repo, "HEAD", spot["path"])
        lines = lines_at[key]
        line = lines[spot["line"] - 1] if lines is not None and 0 < spot["line"] <= len(lines) else None
        verdicts.setdefault(spot["id"], []).append(security.check_secret(spot["rule"], spot["path"], line, spot["match"], spot["start"], spot["end"],
                                                                         head=head_of[spot["path"]]))
    for item in findings:
        said = verdicts.get(item["id"]) if item.get("kind") == "secret" and item.get("target") == target else None
        if not said:
            continue
        live = [v for v in said if v[0] != "dropped"]
        item["checked"], item["reason"] = live[0] if live else said[0]
    lines_at.clear()
    head_of.clear()


def show_code(work: str, found: list[dict], ranked: list[dict]) -> int:
    """Put the code around its places beside each finding of a code or chart scanner that would become a ticket (agentlib/seccode.py):
    every line the scanner named for it, since one finding is all of one rule in one file. Never of a file in which a secret
    was found and not ruled out. How many have it."""
    places: dict = {}
    for item in found:
        places.setdefault(item["id"], []).append(item["line"])
    held = {(security.repo_of(item), item["path"]) for item in found if item["kind"] == "secret" and item.get("checked") != "dropped"}
    shown = 0
    for item in ranked:
        repo, _, folder = item["target"].partition(":")
        if item["kind"] not in seccode.KINDS or security.where_to(item) != "ticket" or (repo, item["path"]) in held or not repo:
            continue
        # A chart's scanner names its files from the chart's folder or from the repository's.
        for path in dict.fromkeys((item["path"], os.path.join(folder.strip("/"), item["path"]))):
            code = seccode.code_at(os.path.join(work, repo), path, places[item["id"]]) if 0 not in places[item["id"]] else ""
            if code:
                item["code"] = code
                shown += 1
                break
    return shown


def scan(in_dir: str, out_dir: str, which: str, **how) -> dict:
    """`_scan`, and a line in the log on the memory it left."""
    with Memory() as memory:
        return _scan(in_dir, out_dir, which, memory, **how)


def _scan(in_dir: str, out_dir: str, which: str, memory: Memory, runner=run_tool, check=header_check, which_tool=shutil.which, reader=read_blob,
          minutes: float = SCAN_MINUTES) -> dict:
    """The scan itself; `runner`, `check`, `which_tool` and `reader` are the
    tests' to replace. Returns (and writes) the findings document."""
    with open(os.path.join(in_dir, "targets.json"), encoding="utf-8") as handle:
        targets = json.load(handle)
    findings, ran, notes = [], [], []
    budget, ends, start = SEMGREP_BUDGET, time.monotonic() + minutes * 60, runner
    work = tempfile.mkdtemp(prefix="security-")

    def over() -> bool:
        return ends - time.monotonic() < 5

    def runner(argv: list[str], timeout: int, cwd: str | None):
        """No tool runs past the scan's own end."""
        return start(argv, min(timeout, max(5, int(ends - time.monotonic()))), cwd)

    def one(tool: str, argv: list[str], target: str, report: str = "", timeout: int = TIMEOUT, cwd: str | None = None):
        if not which_tool(argv[0]):
            ran.append({"tool": tool, "target": target, "status": "missing"})
            return
        if over():
            ran.append({"tool": tool, "target": target, "status": security.NOT_REACHED})
            return
        started, memory.doing = time.monotonic(), f"{tool} on {target}"
        code, out, err = runner(argv, timeout, cwd)
        text = out
        if report and os.path.isfile(report):
            with open(report, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        status = security.worked(tool, code, text, err)
        if status != "ok":
            print(f"{tool} on {target}: {status}. {security.log_line(err)}")
        found = security.parse(tool, text, target) if code is not None else []
        findings.extend(found)
        entry = {"tool": tool, "target": target, "status": status, "seconds": round(time.monotonic() - started), "found": len(found)}
        left = security.left_out(tool, text, target) if code is not None else []
        if left:
            entry.update(left=len(left), left_out=left[:security.MAX_LEFT])
            print(f"{tool} on {target}: {len(left)} file(s) not read, or not whole.")
        ran.append(entry)

    if which == "nightly":
        for repo in targets.get("repos") or []:
            name = str(repo.get("name") or "")
            bundle = os.path.join(in_dir, "repos", f"{name}.bundle")
            path = os.path.join(work, name)
            if not os.path.isfile(bundle):
                notes.append(f"{name}: no bundle was handed over")
                continue
            if over():
                ran += [{"tool": tool, "target": name, "status": security.NOT_REACHED} for tool, _argv in repo_commands(path, "", EVERY_FILE)]
                continue
            code, _out, err = runner(["git", "clone", "--quiet", bundle, path], TIMEOUT, None)
            if code != 0:
                notes.append(f"{name}: the bundle did not clone ({err[-200:]})")
                continue
            report = os.path.join(work, f"{name}.gitleaks.json")
            for tool, argv in repo_commands(path, report, EVERY_FILE):
                if tool != "semgrep":
                    one(tool, argv, name, report=report if tool == "gitleaks" else "")
                    continue
                own_ignores(path)
                began = time.monotonic()
                one(tool, argv, name, timeout=max(60, min(SEMGREP_TIMEOUT, int(budget))))
                budget -= time.monotonic() - began
                if ran[-1]["status"] == "timed out" and not over():
                    ran.pop()
                    one(tool, dict(repo_commands(path, report, QUICK))[tool], name)
            if os.path.isfile(report):
                with open(report, encoding="utf-8", errors="replace") as handle:
                    check_secrets(path, handle.read(), name, findings, reader)
                os.remove(report)
        for chart in targets.get("charts") or []:
            path = os.path.join(work, str(chart.get("repo") or ""), str(chart.get("path") or "").strip("/"))
            if over():
                ran += [{"tool": tool, "target": f"{chart.get('repo')}:{chart.get('path')}", "status": security.NOT_REACHED} for tool, _argv in chart_commands(path)]
                continue
            if not os.path.isdir(path):
                notes.append(f"{chart.get('repo')}:{chart.get('path')}: not in the handed-over repositories")
                continue
            if not which_tool("helm") and any("Chart.yaml" in files for _folder, _folders, files in os.walk(path)):
                # checkov leaves every Helm chart out without a word when it can't run helm.
                ran.append({"tool": "checkov", "target": f"{chart.get('repo')}:{chart.get('path')}", "status": "no helm here: its charts are not read"})
            target, rendered = f"{chart.get('repo')}:{chart.get('path')}", ""
            if which_tool("helm"):
                rendered = os.path.join(work, "rendered", str(chart.get("repo") or ""), str(chart.get("path") or "").strip("/"))
                total, unread = render_charts(os.path.join(work, str(chart.get("repo") or "")), str(chart.get("path") or "").strip("/"), rendered, runner)
                if total:
                    ran.append({"tool": "helm", "target": target, "status": "ok", "read": total - len(unread), "of": total})
                if unread:
                    notes.append(f"{target}: {len(unread)} of {total} charts were not read, they don't render: {', '.join(unread)}")
            for folder in (path, rendered):
                for tool, argv in chart_commands(folder) if folder and os.path.isdir(folder) else ():
                    one(tool, argv, target)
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
            if not over():
                sites.append(check(url))
            report = os.path.join(ZAP_FOLDER if os.path.isdir(ZAP_FOLDER) else work, "zap.json")
            if os.path.isfile(report):
                os.remove(report)          # the endpoint's before this one
            for tool, argv in web_commands(url, stage, os.path.basename(report)):
                one(tool, argv, url, report=report if tool == "zap-baseline" else "", timeout=WEB_TIMEOUT, cwd=work)
        findings.extend(security.parse("headers", json.dumps({"sites": sites}), "endpoints"))
        ran.append({"tool": "headers", "target": "endpoints", "status": "ok", "found": len(sites)})
    unique = {f["id"]: f for f in findings}
    ranked = security.rank(security.folded(list(unique.values())))
    print(f"The code is beside {show_code(work, findings, ranked[:security.MAX_FINDINGS])} finding(s).")
    if len(ranked) > security.MAX_FINDINGS:
        notes.insert(0, f"{len(ranked) - security.MAX_FINDINGS} findings of the lowest severity were left out: a scan hands on {security.MAX_FINDINGS} at most")
    if len(notes) > security.MAX_NOTES:
        print("\n".join(notes[security.MAX_NOTES - 1:]))
        notes[security.MAX_NOTES - 1:] = [f"and {len(notes) - security.MAX_NOTES + 1} more notes like these, in the scan job's log"]
    document = {"schema": 1, "set": which, "findings": ranked[:security.MAX_FINDINGS], "ran": ran, "notes": notes}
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
    one.add_argument("--minutes", type=float, default=SCAN_MINUTES, help="the scan's own time; less than its job's")
    args = parser.parse_args(argv)
    document = scan(args.in_dir, args.out_dir, args.set, minutes=args.minutes)
    missing = sorted({r["tool"] for r in document["ran"] if r["status"] == "missing"})
    print(f"Security scan ({args.set}): {len(document['findings'])} finding(s) from {len(document['ran'])} run(s)"
          + (f"; not on this machine: {', '.join(missing)}" if missing else "") + ".")
    if security.unfinished(document["ran"]):
        print(f"::error::The security scan is NOT FINISHED: {security.unfinished(document['ran'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
