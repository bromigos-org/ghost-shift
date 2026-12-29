"""The security ghost's findings (ticket 1117; docs/security-ghost.md).

Each company's nightly and weekly security jobs run open scanners over its
own code, images, charts, settings and endpoints, in the lab's scanner lane
(scripts/security_scan.py). This module turns what each scanner wrote into
one shape, and decides by code what happens to each finding; the lab's model
only ranks them, merges duplicates and marks a false positive with its
reason (`apply_triage`), and its answer is held to the findings code made.

    Finding      {id, tool, kind, severity, target, path, line, rule, title,
                 detail, commit, fix}: `id` is a digest of what makes the
                 finding the same finding (tool, target, path, rule, and for a
                 dependency its package and version), so the same finding is
                 filed once
    parse        one scanner's output (its JSON) -> [Finding]: osv-scanner
                 (dependencies, every ecosystem with a lock file: pip, npm,
                 cargo, go), pip-audit, npm audit, cargo audit, govulncheck,
                 semgrep, gitleaks, trivy and grype (images), kube-linter and
                 checkov (charts and Terraform), ZAP baseline, nuclei, and
                 the engine's own TLS and header check
    redact       a secret's finding never carries the secret: its path, its
                 rule and its commit only (gitleaks runs with --redact, and
                 every text field is put through the sanitizer again)
    check_secret is a found secret a live one? By code, in the scan job,
                 from the one line at that commit (held in memory, never
                 written): a test, fixture, example, docs or mock path, a
                 placeholder, or an identifier public by design is set aside
                 with its reason; the rest is for a builder to check
    apply_allowlist  the business's word in security.yml `secrets:`, per
                 repository: false positives and rotated ones are never
                 filed again; confirmed ones go to the owner
    where_to     where a finding goes: never a public repository's issues,
                 digests or pages; tickets to the company's private tracker,
                 a found secret to the coordinator's lane for a builder to
                 check, a confirmed one into the owner's one card a scan
                 ("Rotate N credentials"), the rest into the owners-only
                 digest and the company's security page

Standard library only.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from datetime import datetime, timezone

from . import sanitizer, seccode

__all__ = ["KINDS", "SEVERITIES", "TOOLS", "finding", "parse", "worked", "log_line", "to_file", "redact", "where_to", "apply_triage", "rank", "MAX_FINDINGS",
           "SETTINGS_TOOL", "SpecError", "load_spec", "clean", "scan_document", "settings_finding", "key_of", "tracker_entry", "counts",
           "digest_text", "page_note", "model_view", "TRIAGE_SHAPE", "SECRET_CHECKS", "path_reason", "secret_value", "check_secret",
           "secret_spots", "apply_allowlist", "set_aside", "rotate_entry", "rotate_key", "covered_by_rotate", "MAX_ROTATE", "load_secrets",
           "FINGERPRINT_RE", "fingerprint", "fingerprints_in", "left_out", "not_read", "unread_marker", "read_unread", "unfinished", "read_again",
           "NOT_REACHED"]

_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
KINDS = ("dependency", "code", "secret", "image", "config", "settings", "web", "tls")
SEVERITIES = ("critical", "high", "medium", "low", "info")
MAX_FINDINGS = 2000
MAX_TEXT = 400
_SEVERITY_WORDS = {
    "critical": "critical", "high": "high", "error": "high", "medium": "medium", "moderate": "medium", "warning": "medium",
    "low": "low", "note": "low", "info": "info", "informational": "info", "unknown": "medium", "negligible": "info",
}


def _sev(value, default: str = "medium") -> str:
    return _SEVERITY_WORDS.get(str(value or "").strip().lower(), default)


def _text(value, limit: int = MAX_TEXT) -> str:
    """Text from a scanner: one line, capped, credential-shaped strings out."""
    text = sanitizer.redact_secrets(sanitizer.strip_invisible_characters(str(value if value is not None else "")))
    return " ".join(text.split())[:limit]


def log_line(said) -> str:
    """The end of what a tool said on stderr, for the scan job's own log."""
    return _text(_COLOUR.sub("", str(said or "")), 10_000)[-300:]


def finding(tool: str, kind: str, severity: str, target: str, title: str, path: str = "", line: int = 0, rule: str = "", detail: str = "",
            commit: str = "", fix: str = "", same: str = "") -> dict:
    """One finding in the shape every scanner's is put into. `same` adds to
    what makes it the same finding (a dependency's package and version)."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    key = json.dumps([tool, target, path, rule, same], separators=(",", ":"))
    out = {"id": hashlib.sha256(key.encode()).hexdigest()[:16], "tool": tool, "kind": kind, "severity": severity if severity in SEVERITIES else "medium",
           "target": _text(target, 200), "path": _text(path, 300), "line": int(line) if isinstance(line, int) and not isinstance(line, bool) else 0,
           "rule": _text(rule, 160), "title": _text(title, 200), "detail": _text(detail), "commit": commit if re.fullmatch(r"[0-9a-f]{7,40}", commit or "") else "",
           "fix": _text(fix, 300)}
    return redact(out)


def redact(item: dict) -> dict:
    """A secret's finding keeps where it is and what found it, never what it
    is: no detail, no title but the rule's, and nothing in any field that
    looks like a credential."""
    if item.get("kind") == "secret":
        item = dict(item, detail="", title=f"A secret ({item.get('rule') or 'credential'}) is in the repository's history",
                    fix="Rotate it where it is issued, then remove it from the history or mark it revoked.")
    # `code`: held to its own shape by seccode.py, line by line; `finding` makes none and a secret's never has it.
    return {k: (_text(v, 400) if isinstance(v, str) and k not in ("id", "commit", "kind", "severity", "tool", "code") else v) for k, v in item.items()}


# ------------------------------------------------------------------ the scanners

def _osv(data: dict, target: str) -> list[dict]:
    out = []
    for result in data.get("results") or []:
        source = ((result.get("source") or {}).get("path") or "")
        for package in result.get("packages") or []:
            info = package.get("package") or {}
            name, version, ecosystem = info.get("name"), info.get("version"), info.get("ecosystem")
            groups = {v: g.get("max_severity") for g in package.get("groups") or [] for v in g.get("ids") or []}
            for vuln in package.get("vulnerabilities") or []:
                vid = vuln.get("id") or "?"
                score = groups.get(vid)
                severity = "info"
                try:
                    number = float(score)
                    severity = "critical" if number >= 9 else "high" if number >= 7 else "medium" if number >= 4 else "low"
                except (TypeError, ValueError):
                    severity = _sev((vuln.get("database_specific") or {}).get("severity"))
                fixed = sorted({e.get("fixed") for a in vuln.get("affected") or [] for r in a.get("ranges") or [] for e in r.get("events") or [] if e.get("fixed")})
                out.append(finding("osv-scanner", "dependency", severity, target, f"{name} {version} ({ecosystem}): {vuln.get('summary') or vid}",
                                   path=_rel(source, target), rule=vid, detail=vuln.get("details") or "",
                                   fix=f"Upgrade {name} to {', '.join(fixed[:3])}." if fixed else "", same=f"{name}@{version}"))
    return out


def _pip_audit(data, target: str) -> list[dict]:
    deps = data.get("dependencies") if isinstance(data, dict) else data
    out = []
    for dep in deps or []:
        for vuln in dep.get("vulns") or []:
            fixed = vuln.get("fix_versions") or []
            out.append(finding("pip-audit", "dependency", "high", target, f"{dep.get('name')} {dep.get('version')}: {vuln.get('id')}",
                               rule=vuln.get("id") or "", detail=vuln.get("description") or "",
                               fix=f"Upgrade {dep.get('name')} to {', '.join(fixed[:3])}." if fixed else "", same=f"{dep.get('name')}@{dep.get('version')}"))
    return out


def _npm_audit(data: dict, target: str) -> list[dict]:
    out = []
    for name, vuln in (data.get("vulnerabilities") or {}).items():
        via = [v for v in vuln.get("via") or [] if isinstance(v, dict)]
        rule = (via[0].get("url") or via[0].get("source") or "") if via else ""
        title = via[0].get("title") if via else "a vulnerable dependency"
        fix = vuln.get("fixAvailable")
        out.append(finding("npm-audit", "dependency", _sev(vuln.get("severity")), target, f"{name} {vuln.get('range') or ''}: {title}",
                           rule=str(rule), fix=(f"Upgrade to {fix.get('name')} {fix.get('version')}." if isinstance(fix, dict) else
                                                "npm audit fix" if fix else ""), same=f"{name}@{vuln.get('range')}"))
    return out


def _cargo_audit(data: dict, target: str) -> list[dict]:
    out = []
    for item in ((data.get("vulnerabilities") or {}).get("list") or []):
        adv, package = item.get("advisory") or {}, item.get("package") or {}
        patched = (item.get("versions") or {}).get("patched") or []
        out.append(finding("cargo-audit", "dependency", _sev(adv.get("cvss") and "high"), target,
                           f"{package.get('name')} {package.get('version')}: {adv.get('title') or adv.get('id')}", path="Cargo.lock",
                           rule=adv.get("id") or "", detail=adv.get("description") or "",
                           fix=f"Upgrade {package.get('name')} to {', '.join(patched[:3])}." if patched else "",
                           same=f"{package.get('name')}@{package.get('version')}"))
    return out


def _govulncheck(lines, target: str) -> list[dict]:
    """govulncheck -json writes a stream of objects; a finding that has a
    trace into our code is a vulnerability we call."""
    osv, out, seen = {}, [], set()
    for obj in lines:
        if obj.get("osv"):
            osv[obj["osv"].get("id")] = obj["osv"]
        found = obj.get("finding")
        if found and found.get("trace") and found.get("osv") not in seen:
            seen.add(found["osv"])
            entry = osv.get(found["osv"]) or {}
            out.append(finding("govulncheck", "dependency", "high", target, f"{found['osv']}: {entry.get('summary') or 'a called vulnerability'}",
                               rule=found["osv"], fix=f"Upgrade to {found.get('fixed_version')}." if found.get("fixed_version") else ""))
    return out


def _semgrep(data: dict, target: str) -> list[dict]:
    out = []
    for item in data.get("results") or []:
        extra = item.get("extra") or {}
        out.append(finding("semgrep", "code", _sev(extra.get("severity")), target, extra.get("message") or item.get("check_id") or "",
                           path=_rel(item.get("path") or "", target), line=(item.get("start") or {}).get("line") or 0, rule=item.get("check_id") or ""))
    return out


def _gitleaks(data, target: str) -> list[dict]:
    out = []
    for item in data or []:
        out.append(finding("gitleaks", "secret", "critical", target, "", path=item.get("File") or "", line=item.get("StartLine") or 0,
                           rule=item.get("RuleID") or "", commit=item.get("Commit") or "", same=item.get("Commit") or ""))
    return out


def _trivy(data: dict, target: str) -> list[dict]:
    out = []
    for result in data.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            out.append(finding("trivy", "image", _sev(vuln.get("Severity")), target,
                               f"{vuln.get('PkgName')} {vuln.get('InstalledVersion')}: {vuln.get('Title') or vuln.get('VulnerabilityID')}",
                               path=result.get("Target") or "", rule=vuln.get("VulnerabilityID") or "",
                               fix=f"Rebuild with {vuln.get('PkgName')} {vuln.get('FixedVersion')}." if vuln.get("FixedVersion") else "",
                               same=f"{vuln.get('PkgName')}@{vuln.get('InstalledVersion')}"))
        for item in result.get("Misconfigurations") or []:
            out.append(finding("trivy", "config", _sev(item.get("Severity")), target, item.get("Title") or item.get("ID") or "",
                               path=result.get("Target") or "", rule=item.get("ID") or "", fix=item.get("Resolution") or ""))
    return out


def _grype(data: dict, target: str) -> list[dict]:
    out = []
    for match in data.get("matches") or []:
        vuln, art = match.get("vulnerability") or {}, match.get("artifact") or {}
        fixed = (vuln.get("fix") or {}).get("versions") or []
        out.append(finding("grype", "image", _sev(vuln.get("severity")), target, f"{art.get('name')} {art.get('version')}: {vuln.get('id')}",
                           rule=vuln.get("id") or "", fix=f"Rebuild with {art.get('name')} {', '.join(fixed[:2])}." if fixed else "",
                           same=f"{art.get('name')}@{art.get('version')}"))
    return out


def _kube_linter(data: dict, target: str) -> list[dict]:
    out = []
    for item in data.get("Reports") or []:
        obj = ((item.get("Object") or {}).get("K8sObject") or {})
        where = f"{obj.get('GroupVersionKind', {}).get('Kind', '')}/{obj.get('Name', '')}"
        severity = "high" if item.get("Check") in _THE_MACHINE else "medium"
        out.append(finding("kube-linter", "config", severity, target, (item.get("Diagnostic") or {}).get("Message") or item.get("Check") or "",
                           path=_rel(((item.get("Object") or {}).get("Metadata") or {}).get("FilePath") or where, target), rule=item.get("Check") or "",
                           fix=item.get("Remediation") or "", same=where))
    return out


def _checkov(data, target: str) -> list[dict]:
    reports = data if isinstance(data, list) else [data]
    out = []
    for report in reports:
        for item in ((report or {}).get("results") or {}).get("failed_checks") or []:
            lines = item.get("file_line_range") or [0]
            out.append(finding("checkov", "config", _sev(item.get("severity") or "medium"), target, item.get("check_name") or item.get("check_id") or "",
                               path=item.get("file_path") or "", line=lines[0] if lines else 0, rule=item.get("check_id") or "",
                               fix=item.get("guideline") or "", same=item.get("resource") or ""))
    return out


def _zap(data: dict, target: str) -> list[dict]:
    out = []
    risk = {"3": "high", "2": "medium", "1": "low", "0": "info"}
    for site in data.get("site") or []:
        for alert in site.get("alerts") or []:
            out.append(finding("zap-baseline", "web", risk.get(str(alert.get("riskcode")), "medium"), target, alert.get("alert") or alert.get("name") or "",
                               path=site.get("@name") or "", rule=f"zap-{alert.get('pluginid')}", detail=re.sub(r"<[^>]+>", " ", alert.get("desc") or ""),
                               fix=re.sub(r"<[^>]+>", " ", alert.get("solution") or "")))
    return out


def _nuclei(lines, target: str) -> list[dict]:
    out = []
    for obj in lines:
        info = obj.get("info") or {}
        out.append(finding("nuclei", "web", _sev(info.get("severity")), target, info.get("name") or obj.get("template-id") or "",
                           path=obj.get("matched-at") or obj.get("host") or "", rule=obj.get("template-id") or "", fix=info.get("remediation") or ""))
    return out


def _headers(data: dict, target: str) -> list[dict]:
    """scripts/security_scan.py's own TLS and header check: {url, tls:
    {days_left, version}, missing: [header], error}."""
    out = []
    for site in data.get("sites") or []:
        url = site.get("url") or ""
        if site.get("error"):
            out.append(finding("headers", "tls", "medium", target, f"{url} did not answer the check: {site['error']}", path=url, rule="unreachable"))
            continue
        tls = site.get("tls") or {}
        days = tls.get("days_left")
        if isinstance(days, int) and days < 21:
            out.append(finding("headers", "tls", "high" if days < 7 else "medium", target, f"{url}'s certificate expires in {days} day(s)", path=url,
                               rule="certificate-expiry", fix="Renew the certificate (cert-manager, or the issuer)."))
        if tls.get("version") in ("TLSv1", "TLSv1.1"):
            out.append(finding("headers", "tls", "high", target, f"{url} accepts {tls['version']}", path=url, rule="old-tls"))
        for header in site.get("missing") or []:
            out.append(finding("headers", "web", "low", target, f"{url} sends no {header} header", path=url, rule=f"missing-{header.lower()}"))
    return out


TOOLS = {
    "osv-scanner": _osv, "pip-audit": _pip_audit, "npm-audit": _npm_audit, "cargo-audit": _cargo_audit, "govulncheck": _govulncheck,
    "semgrep": _semgrep, "gitleaks": _gitleaks, "trivy": _trivy, "grype": _grype, "kube-linter": _kube_linter, "checkov": _checkov,
    "zap-baseline": _zap, "nuclei": _nuclei, "headers": _headers,
}
_STREAMS = ("govulncheck", "nuclei")


def _rel(path: str, target: str) -> str:
    """The path inside its repository. The folder before it has another name each night, and a finding's id holds its path."""
    path = str(path or "")
    marker = f"/{target.split(':', 1)[0]}/"
    return path.split(marker, 1)[1] if marker in path else path.lstrip("./")


def parse(tool: str, text: str, target: str) -> list[dict]:
    """One scanner's output -> findings. A stream (JSON lines) for
    govulncheck and nuclei, one JSON document otherwise. Output that does
    not parse is no findings, never an exception: the scan's record says the
    tool's output could not be read (`worked`)."""
    if tool not in TOOLS:
        raise ValueError(f"unknown tool {tool!r}")
    try:
        if tool in _STREAMS:
            data = [json.loads(line) for line in str(text or "").splitlines() if line.strip().startswith("{")]
        else:
            data = json.loads(text) if str(text or "").strip() else {}
    except ValueError:
        return []
    try:
        return TOOLS[tool](data, target)
    except (AttributeError, TypeError, KeyError):
        return []


# The chart rules that are no ticket, each with why. Every other rule is one, a rule nobody has thought about included.
# Neither tool gives a severity, so all of them came as "medium": tried on 2026-12-22 on the lab's 80 charts, 536 findings of
# kube-linter and 2,529 of checkov. These are counted in the digest, one line a rule.
_UPKEEP = "it keeps a service running well, and stops nobody"
_SECOND = "a second wall: it only counts once somebody is already inside the container"
_KUBE_LINTER = "kube-linter reads the same charts for it, and files it"
NO_TICKET = {
    "kube-linter": {
        **dict.fromkeys(("job-ttl-seconds-after-finished", "unset-cpu-requirements", "unset-memory-requirements", "no-anti-affinity", "liveness-port",
                         "readiness-port", "startup-port", "pdb-max-unavailable", "pdb-min-available", "pdb-unhealthy-pod-eviction-policy",
                         "dangling-service", "mismatching-selector", "invalid-target-ports", "duplicate-env-var", "no-extensions-v1beta",
                         "deprecated-service-account-field", "non-existent-service-account"), _UPKEEP),
        "no-read-only-root-fs": _SECOND,
    },
    "checkov": {
        **dict.fromkeys(("CKV_K8S_8", "CKV_K8S_9", "CKV_K8S_10", "CKV_K8S_11", "CKV_K8S_12", "CKV_K8S_13", "CKV_K8S_15"), _UPKEEP),
        **dict.fromkeys(("CKV_K8S_20", "CKV_K8S_22", "CKV_K8S_28", "CKV_K8S_29", "CKV_K8S_30", "CKV_K8S_31", "CKV_K8S_37", "CKV_K8S_40"), _SECOND),
        **dict.fromkeys(("CKV_K8S_14", "CKV_K8S_16", "CKV_K8S_17", "CKV_K8S_18", "CKV_K8S_19", "CKV_K8S_23", "CKV_K8S_27"), _KUBE_LINTER),
        "CKV_K8S_21": "the charts are read without the namespace the lab gives them, so everything looks like it is in the default one",
        "CKV_K8S_35": "a secret as a variable or as a file is open to the same process",
        "CKV_K8S_38": "a mounted account does harm by its rights, and the rules on roles look at those",
        "CKV_K8S_43": "a version without a digest is no opening by itself; no fixed version at all is, and kube-linter files that",
    },
}


# A container that is the machine, or as good as. First of all chart findings.
_THE_MACHINE = ("privileged-container", "host-network", "host-pid", "host-ipc", "docker-sock", "sensitive-host-mounts")
RENDERED = "as-the-lab-runs-it.yaml"        # scripts/security_scan.py `render_charts`: no file of the repository's


def folded(items: list[dict]) -> list[dict]:
    """The scan's findings, with those of each NO_TICKET rule on one target as one, low: how many places, and why it is no ticket."""
    out, places = [], {}
    for item in items:
        if item["rule"] in NO_TICKET.get(item["tool"], ()):
            places.setdefault((item["tool"], item["target"], item["rule"]), {})[item["id"]] = item
        else:
            out.append(item)
    for (tool, target, rule), same in places.items():
        out.append(finding(tool, "config", "low", target, f"{rule} in {len(same)} place(s): {NO_TICKET[tool][rule]}", rule=rule,
                           detail="For example " + ", ".join(sorted({i["path"] for i in same.values() if i["path"]})[:3])))
    return out


# What a tool that worked says, with the flags scripts/security_scan.py gives it. Tried on 2026-12-22 with each tool at the
# version the scanner image pins (docs/security-ghost.md, "Did the tool work?"): the exit codes, and what its document always holds.
_WORKED = {
    "osv-scanner": ((0, 1), "results"), "semgrep": ((0,), "results"), "gitleaks": ((0,), None), "trivy": ((0,), "SchemaVersion"),
    "grype": ((0,), "matches"), "kube-linter": ((0, 1), "Reports"), "checkov": ((0, 1), None), "nuclei": ((0,), None),
    "zap-baseline": ((0, 1, 2), "site"),
}


def worked(tool: str, code: int | None, text: str, said: str) -> str:
    """`ok`, or what the scan's record says instead (at most 40 characters): a tool that broke is never one that found nothing.
    `code`: None for a timeout. `said`: the end of its stderr."""
    codes, key = _WORKED[tool]
    said = _COLOUR.sub("", str(said or ""))
    if code is None:
        return "timed out"
    if tool == "osv-scanner" and "Error during extraction" in said:
        return "a lock file could not be read" if code in (1, 128, 0) else f"failed (exit {code})"
    if tool == "osv-scanner" and code == 128 and "No package sources found" in said:
        return "ok"          # a repository without a lock file
    if code not in codes:
        return f"failed (exit {code})"
    if tool == "gitleaks" and (re.search(r"\b(ERR|FTL)\b", said) or re.search(r"\b0 commits scanned", said)):
        return "failed: git gave it no whole history"      # and it still exits with 0 and writes an empty report
    if tool == "kube-linter" and "no valid objects found" in said:
        return "read nothing"
    if tool == "nuclei":
        return "ok"          # it writes a line for each finding, and nothing without one
    try:
        data = json.loads(text)
        if tool == "gitleaks":
            whole = isinstance(data, list)
        elif tool == "checkov":
            counts = [(r.get("summary") or r).get("resource_count") for r in (data if isinstance(data, list) else [data])]
            if not any(counts):
                return "read nothing"
            whole = True
        else:
            whole = key in data
    except (ValueError, TypeError, AttributeError):
        whole = False
    if not whole:
        return "its output could not be read"
    if tool == "semgrep" and any(isinstance(e, dict) and e.get("level") == "error" for e in data.get("errors") or []):
        return "partly failed"
    return "ok"


# What semgrep leaves out because nobody wants it read: its own list of tests, other people's code and built files, and what no rule is for.
# Every other reason it gives, one it learns tomorrow included, is a file nobody read (`left_out`).
_MEANT = ("always_skipped", "semgrepignore_patterns_match", "gitignore_patterns_match", "cli_include_flags_do_not_match", "cli_exclude_flags_match",
          "excluded_by_config", "wrong_language", "irrelevant_rule", "binary", "dotfile", "nonexistent_file")
TOO_LARGE, NO_MEMORY, NO_PARSE, PARTLY, LATE = ("too large for it", "it ran out of memory on it", "it can't parse it", "it can't parse all of it",
                                                "some rules ran out of time")
_ERRORS = {"PartialParsing": PARTLY, "Syntax error": NO_PARSE, "Lexical error": NO_PARSE, "Other syntax error": NO_PARSE, "AST builder error": NO_PARSE,
           "Out of memory": NO_MEMORY, "OutOfMemory": NO_MEMORY, "Stack overflow": NO_MEMORY, "StackOverflow": NO_MEMORY, "Timeout": LATE,
           "Fixpoint timeout": LATE, "FixpointTimeout": LATE}
# A chart's template is no YAML until it is rendered: 552 of one repository on 2026-12-25. Named by folder, after everything else.
TEMPLATE = "a Helm template, which it can't parse (kube-linter and checkov read the chart)"
_TEMPLATE = re.compile(r"(?:^|/)templates/.+\.(?:ya?ml|tpl)$")
MAX_LEFT = 1000      # files kept of one repository, the most telling first; how many there are in all is kept beside them
MAX_NAMED = 60       # of them on one line of the digest


def left_out(tool: str, text: str, target: str) -> list[dict]:
    """The files a scanner that worked did not read, or not whole: [{"path", "why"}], each once, by its worst reason. Only semgrep says so
    (with --verbose alone: until 2026-12-25 it ran with --quiet, and never read a file over 1 MB, without a word)."""
    if tool != "semgrep":
        return []
    try:
        data = json.loads(text)
        skipped, errors = (data.get("paths") or {}).get("skipped") or [], data.get("errors") or []
    except (ValueError, AttributeError):
        return []
    found: dict[str, dict] = {}

    def say(path, why: str, over: bool = True) -> None:
        path = _rel(path, target) if path else "a file it doesn't name"
        if over or path not in found:
            found[path] = {"path": path, "why": why}
    late: dict[str, set] = {}
    for entry in errors if isinstance(errors, list) else []:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("type")
        kind = str((kind[0] if kind else "") if isinstance(kind, list) else kind or "an error")
        why = _ERRORS.get(kind, f"it broke off: {kind}")
        if why in (NO_PARSE, PARTLY) and _TEMPLATE.search(str(entry.get("path") or "")):
            why = TEMPLATE
        if why == LATE:
            late.setdefault(str(entry.get("path") or ""), set()).add(str(entry.get("rule_id") or "").rsplit(".", 1)[-1])
        say(entry.get("path"), why, over=why not in (LATE, PARTLY, TEMPLATE))
    for path, rules in late.items():
        named = found[_rel(path, target) if path else "a file it doesn't name"]
        if named["why"] == LATE:
            named["why"] = f"{len(rules)} rule{'s' * (len(rules) != 1)} ran out of time: {', '.join(sorted(rules)[:3])}" + (" and others" if len(rules) > 3 else "")
    for entry in skipped if isinstance(skipped, list) else []:
        reason = str(entry.get("reason") or "no reason given") if isinstance(entry, dict) else ""
        if not reason or reason in _MEANT:
            continue
        # A file with an error is in here too, as "analysis failed": the error says which.
        say(entry.get("path"), TOO_LARGE if reason in ("exceeded_size_limit", "too_big") else f"left out: {reason.replace('_', ' ')}",
            over=reason in ("exceeded_size_limit", "too_big"))
    return [{"path": _text(one["path"], 300), "why": _text(one["why"], 200)} for one in sorted(found.values(), key=lambda o: (not _fixable(o["why"]), o["why"] == TEMPLATE, o["path"]))]


# ------------------------------------------------------------------ is a found secret a live one?
#
# 50 "Rotate the ... credential" cards reached the owner's list in four days
# (2026-12-03 to 12-07), most of them test fixtures, examples, placeholders
# and Firebase web keys: every gitleaks match went to him as his rotate step.
# Now code looks first, in the scan job (scripts/security_scan.py), at the one
# line each match is on, at its commit, held in memory and never written or
# logged. What it sets aside it says why; the rest goes to a builder.

# What the scan's code check may say of a secret (`checked`): set aside, with
# its reason, or for a builder to check. "confirmed" is never the scan's to
# say: only the business's security.yml (`apply_allowlist`) makes one.
SECRET_CHECKS = ("dropped", "check")

_PATH_KINDS = (
    ("test", re.compile(r"(?:^|/)(?:tests?|__tests__|spec|specs|e2e|testdata|test[_-]data|testing)(?:/|$)"
                        r"|(?:^|/)(?:test_[^/]*|[^/]*_test\.[a-z0-9]+|[^/]*\.(?:test|spec)\.[a-z0-9]+|[^/]*Tests?\.(?:java|kt|cs|swift|scala)|conftest\.py)$")),
    ("fixture", re.compile(r"(?:^|/)(?:__)?fixtures?(?:__)?(?:/|$)|(?:^|/)__snapshots__/|\.snap$", re.I)),
    ("example", re.compile(r"(?:^|/)(?:examples?|samples?)(?:/|$)|\.(?:example|sample|template|dist)$", re.I)),
    ("docs", re.compile(r"(?:^|/)docs?(?:/|$)|\.(?:md|mdx|rst|adoc)$", re.I)),
    ("mock", re.compile(r"(?:^|/)(?:__)?mocks?(?:__)?(?:/|$)|(?:^|/)[^/]*[._-]mocks?\.[a-z0-9]+$|(?:^|/)mock[_-][^/]*$", re.I)),
)
_PLACEHOLDER = re.compile(r"x{3,}|\*{3,}|change[_-]?me|example|placeholder|dummy|fake|sample|redacted|"
                          r"your[_-]?(?:own[_-]?)?(?:api[_-]?)?(?:key|token|secret|password)|replace[_-]?(?:me|this|with)|insert[_-]|not[_-]?a[_-]?real|todo", re.I)
_REFERENCE = re.compile(r"<[^<>]{1,80}>|\$\{[^}]{1,100}\}|\$\([^)]{1,100}\)|\{\{[^}]{1,100}\}\}|^\$[A-Za-z_][A-Za-z0-9_]*$|^%[A-Za-z_][A-Za-z0-9_]*%$"
                        r"|^(?:process\.env|os\.environ|import\.meta\.env)\b")
# Keys published in services' own documentation, by length and then by their
# SHA-256 (the values are not kept here): Stripe's docs test keys, Google's
# docs example API key, jwt.io's example token.
DUMMY_KEYS = {
    32: {"2cafc0970149a84f3b9e62eaf169f36f59907a3b3e31f7b82e68c69cd27f7326", "c4341ce2cfcb5209124439c61efbae3ceb5d10b48997f67face25578db0918a2"},
    39: {"ac9265e56c79b234607ec72c53753cfea9f88c99eb713790ddf9be5593bb4465"},
    155: {"7f75367e7881255134e1375e723d1dea8ad5f6a4fdb79d938df1f1754a830606"},
}
_CLIENT_FILES = re.compile(r"\.(?:js|jsx|mjs|cjs|ts|tsx|vue|svelte|astro|html?|json|plist|dart|kt|swift|xml|env(?:\.[a-z]+)?)$|(?:^|/)\.env(?:\.[a-z]+)?$", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=.~]+")
MAX_LINE = 4000


def path_reason(path: str) -> str:
    """Why a match's path is not where a live secret is kept: '' when it
    is. A test, fixture, example, docs or mock path."""
    path = str(path or "").replace("\\", "/")
    for kind, pattern in _PATH_KINDS:
        if pattern.search(path):
            return f"it is in a {kind} path, where a live credential is not kept"
    return ""


def secret_value(line: str, match: str = "", start: int = 0, end: int = 0) -> str:
    """The matched value on its line, in memory only: from gitleaks's
    redacted match (the text around REDACTED, found on the line), else its
    columns, else the line's longest quoted or assigned token. '' when none
    can be told."""
    line = str(line or "")[:MAX_LINE]
    if not line:
        return ""
    match = str(match or "")
    if "REDACTED" in match:
        before, after = match.split("REDACTED", 1)
        after = after.split("REDACTED", 1)[0]
        if before and before in line:
            begin = line.index(before) + len(before)
            stop = line.find(after, begin) if after else -1
            found = line[begin:stop] if stop > begin else (_TOKEN.match(line, begin).group(0) if _TOKEN.match(line, begin) else "")
            if found:
                return found
        elif after and after in line:
            tokens = _TOKEN.findall(line[:line.index(after)])
            if tokens:
                return tokens[-1]
    segment = line
    if isinstance(start, int) and isinstance(end, int) and 0 < start <= end:
        segment = line[max(0, start - 2):end + 1] or line
    quoted = [m.group(2) for m in re.finditer(r"([\"'`])(.+?)\1", segment)]
    assigned = [m.group(1) for m in re.finditer(r"(?:=>|:=|[:=])\s*([^\s\"'`,;]+)", segment)]
    candidates = [c for c in quoted + assigned if c] or _TOKEN.findall(segment)
    return max(candidates, key=len) if candidates else ""


def _key_name(line: str, value: str) -> str:
    """The name the value is given on its line (`apiKey: "..."` -> apiKey)."""
    at = line.find(value) if value else -1
    if at < 0:
        return ""
    found = re.search(r"([A-Za-z_][A-Za-z0-9_.-]*)[\"'\]]?\s*(?:=>|:=|[:=])\s*[\"'`]?\s*$", line[:at])
    return found.group(1) if found else ""


def _placeholder_reason(value: str) -> str:
    if _REFERENCE.search(value):
        return "the value is a reference or a placeholder (<...>, ${VAR}, {{...}}), not a credential"
    if _PLACEHOLDER.search(value):
        return "the value is a placeholder (xxx, changeme, example, dummy, your-key and the like), not a credential"
    core = re.sub(r"[-_.:/]", "", value)
    if core and (len(set(core.lower())) <= 1 or re.fullmatch(r"(.{1,4})\1{3,}", core)):
        return "the value is one character, or a short run, repeated: a placeholder, not a credential"
    if hashlib.sha256(value.encode()).hexdigest() in DUMMY_KEYS.get(len(value), ()):
        return "the value is a dummy key published in a service's own documentation"
    return ""


def _public_reason(value: str, rule: str, path: str, line: str) -> str:
    rule, low_path, low_line = str(rule or "").lower(), str(path or "").lower(), str(line or "").lower()
    if rule.endswith("-client-id"):
        return "it is a client id, public by design (a client secret is not)"
    if "publishable" in rule or value.startswith(("pk_live_", "pk_test_", "pk.eyJ")):
        return "it is a publishable key (pk_...), public by design: made to sit in a web page"
    if (value.startswith("AIza") and len(value) == 39 and _CLIENT_FILES.search(low_path)
            and ("firebase" in low_line or "firebase" in low_path or re.search(r"api[_-]?key|current_key", low_line)
                 or os.path.basename(low_path) in ("google-services.json", "googleservice-info.plist"))):
        return ("it is a Firebase web apiKey in a client config, public by design: "
                "what limits it is its API restrictions and the Firebase rules")
    if re.fullmatch(r"[0-9]{6,30}-[a-z0-9]{20,40}\.apps\.googleusercontent\.com", value):
        return "it is a Google OAuth client id, public by design (a client secret is not)"
    key = _key_name(line, value)
    if key and re.search(r"client[_-]?id|application[_-]?id", key, re.I) and not re.search(r"secret|token|key|password", key, re.I):
        return "it is a client id, public by design (a client secret is not)"
    return ""


def check_secret(rule: str, path: str, line: str | None = None, match: str = "", start: int = 0, end: int = 0,
                 head: str | None = None) -> tuple[str, str]:
    """Is one gitleaks match a live secret? ("dropped", why) when code can
    tell it is not: a test, fixture, example, docs or mock path, a
    placeholder, a documented dummy key, or an identifier public by design.
    ("check", what code saw) otherwise, for a builder. `line` is the matched
    line at its commit and `head` the file at the default branch's head
    (None when it could not be read), both in memory only;
    neither the value nor the line is ever in what this returns."""
    why = path_reason(path)
    if why:
        return "dropped", why
    value = secret_value(line, match, start, end) if line else ""
    if not value and str(rule or "").lower().endswith("-client-id"):
        return "dropped", _public_reason("", rule, path, "")
    if not value:
        return "check", "code could not read the matched line, so nothing was ruled out"
    why = _placeholder_reason(value) or _public_reason(value, rule, path, line or "")
    if why:
        return "dropped", why
    note = "not a test path, a placeholder or a public identifier"
    if head is not None and len(value) >= 8:
        if value in head:
            note += "; it is still in that file at the default branch's head"
        else:
            # Removed later. Whether the company's Vault holds a different value
            # is not asked: the scan job holds no token by design, and Vault
            # cannot compare a hash without the value being read or sent to it.
            note += "; it is no longer in that file at the default branch's head (removed later; the secret store was not compared)"
    return "check", note


def secret_spots(text: str, target: str) -> list[dict]:
    """gitleaks's report -> where each match is, keyed by the finding it
    makes: {id, rule, path, line, commit, match, start, end}. `match` is
    gitleaks's own redacted match (the text around REDACTED), for the scan
    job to find the value on its line in memory; it never leaves that job."""
    try:
        data = json.loads(text) if str(text or "").strip() else []
    except ValueError:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        made = _gitleaks([item], target)
        if not made:
            continue
        line = item.get("StartLine")
        out.append({"id": made[0]["id"], "rule": made[0]["rule"], "path": str(item.get("File") or ""), "line": line if isinstance(line, int) else 0,
                    "commit": made[0]["commit"], "match": str(item.get("Match") or "") if "REDACTED" in str(item.get("Match") or "") else "",
                    "start": item.get("StartColumn") if isinstance(item.get("StartColumn"), int) else 0,
                    "end": item.get("EndColumn") if isinstance(item.get("EndColumn"), int) and item.get("EndLine") == line else 0})
    return out


# gitleaks's own fingerprint of a match in history: commit:path:rule:line.
FINGERPRINT_RE = re.compile(r"([0-9a-f]{7,40}):([^\n|]{1,300}):([A-Za-z0-9._-]{1,160}):([0-9]{1,7})")


def fingerprint(item: dict) -> str:
    """A secret's finding as gitleaks names it: commit:path:rule:line."""
    return f"{item.get('commit') or ''}:{item.get('path') or ''}:{item.get('rule') or ''}:{int(item.get('line') or 0)}"


def _names(fingerprint_text: str, item: dict) -> bool:
    """Does this fingerprint name this finding? Its commit (either may be
    the short form), path and rule: a finding holds every line gitleaks
    matched for them, so the line is kept but not compared."""
    found = FINGERPRINT_RE.fullmatch(str(fingerprint_text or "").strip())
    commit = str(item.get("commit") or "")
    if not found or len(commit) < 7:
        return False
    short = min(len(commit), len(found.group(1)))
    return commit[:short] == found.group(1)[:short] and found.group(2) == item.get("path") and found.group(3) == item.get("rule")


def fingerprints_in(text: str) -> list[str]:
    """The fingerprints a rotate card names: the grouped card's
    `Credential <id>: <fingerprint>` lines, or a card of before 2026-12-08 (one per finding),
    by its "Finding" line (rule, path, line and commit)."""
    text = str(text or "")
    out = [m.group(1) for m in re.finditer(r"^Credential [0-9a-f]{16}: (\S[^\n]*?)\s*$", text, re.M) if FINGERPRINT_RE.fullmatch(m.group(1))]
    for m in re.finditer(r"scan tool gitleaks, rule ([A-Za-z0-9._-]{1,160}), path ([^\n,]{1,300}?) line ([0-9]{1,7}), commit ([0-9a-f]{7,40})", text):
        out.append(f"{m.group(4)}:{m.group(2)}:{m.group(1)}:{m.group(3)}")
    return list(dict.fromkeys(out))


def apply_allowlist(items: list[dict], secrets: dict, accepted=()) -> list[dict]:
    """The business's word on its secrets (security.yml `secrets:`, per
    repository), over code's: a false positive, a rotated one, or one under
    a path it lists is set aside, and never filed again; one the owner
    accepted as it is (security.yml `accepted`, or a rotate card he
    declined: `accepted`, the Security accepted ledger's fingerprints) is
    left out altogether, never filed and never counted; a confirmed one is
    the owner's to rotate."""
    out = []
    for item in items:
        mine = (secrets or {}).get(item.get("target")) if item.get("kind") == "secret" else None
        if item.get("kind") == "secret":
            said = next((note for fp, note in ((mine or {}).get("accepted") or {}).items() if _names(fp, item)), None)
            if said is None and any(_names(fp, item) for fp in accepted or ()):
                said = "the owner declined its rotate card"
            if said is not None:
                out.append(dict(item, checked="accepted", reason=_text(f"accepted as it is: {said}", 300)))
                continue
        if mine:
            fid = item["id"]
            if fid in mine.get("false_positives", {}):
                item = dict(item, checked="dropped", reason=_text("security.yml says it is not a live secret: " + mine["false_positives"][fid], 300))
            elif fid in mine.get("rotated", {}):
                item = dict(item, checked="dropped", reason=_text("security.yml says it was rotated: " + mine["rotated"][fid], 300))
            elif any(fnmatch.fnmatchcase(item.get("path") or "", pattern) for pattern in mine.get("paths", ())):
                item = dict(item, checked="dropped", reason="security.yml lists its path as one that holds no live secret")
            elif fid in mine.get("confirmed", ()):
                item = dict(item, checked="confirmed", reason="a builder confirmed it is a live credential (security.yml)")
        out.append(item)
    return out


def set_aside(items: list[dict]) -> tuple[list[dict], list[str]]:
    """(the findings to act on, a note for each secret set aside and why).
    A set-aside secret is never filed; the owners' digest says where it is
    and why, never what it is."""
    kept, notes = [], []
    for item in items:
        if item.get("kind") == "secret" and item.get("checked") == "accepted":
            continue                    # the owner's decision: never filed, never counted, never listed again
        if item.get("kind") == "secret" and item.get("checked") == "dropped":
            where = f"{item.get('target')} {item.get('path')}" + (f" line {item['line']}" if item.get("line") else "")
            notes.append(f"{item['id']} ({item.get('rule') or 'secret'} in {where}) is not filed: {item.get('reason') or 'set aside'}")
        else:
            kept.append(item)
    return kept, notes


# ------------------------------------------------------------------ where each goes

_ORDER = {s: n for n, s in enumerate(SEVERITIES)}


def rank(items: list[dict]) -> list[dict]:
    """Worst first: severity, then secrets, then the rest by kind and id."""
    return sorted(items, key=lambda f: (_ORDER.get(f.get("severity"), 9), f.get("kind") != "secret", f.get("kind") or "", f.get("id") or ""))


def to_file(kept: list[dict]) -> list[dict]:
    """The findings that become tickets, the worst severity first: the tick files them in this order. Within a
    severity, secrets to check come first, then the order `kept` has (the triage's)."""
    wanted = [f for f in kept if where_to(f) in ("check", "ticket")]
    return sorted(wanted, key=lambda f: (_ORDER.get(f.get("severity"), 9), where_to(f) != "check"))


def where_to(item: dict, public_targets=()) -> str:
    """`check`: a found secret code did not set aside, to the coordinator's
    lane for a builder to check (never the owner's). `rotate`: one a
    builder confirmed (security.yml), into the owner's one card a scan.
    `dropped`: one set aside, by code or by security.yml, never filed.
    `ticket`: a fix a ghost can start, in the company's private tracker
    (critical and high, and medium code or config findings). `digest`: the
    owners-only digest and the security page only. A finding in a public
    repository goes the same way: into the private tracker and the owners'
    digest, never into that repository's issues, digests or pages
    (`public_targets` only says so in the words)."""
    if item.get("kind") == "secret":
        return {"confirmed": "rotate", "dropped": "dropped", "accepted": "dropped"}.get(item.get("checked"), "check")
    if item.get("severity") in ("critical", "high") or (item.get("severity") == "medium" and item.get("kind") in ("code", "config", "settings")):
        return "ticket"
    return "digest"


def apply_triage(items: list[dict], answer: str, read=None) -> tuple[list[dict], list[str]]:
    """The lab model's triage, held to the findings code made: a JSON object
    {"order": [id, ...], "duplicates": {id: id}, "false_positives": {id:
    reason}}. Unknown ids are ignored; a secret is never dropped as a false
    positive (a person rotates or says it is not one); a false positive
    needs a reason of at least 12 characters. (A secret is set aside by
    code, which reads its line, or by the business's security.yml, never by
    a model that sees only its path and rule.) (the findings to act on in
    the model's order, then code's for those it left out; notes on what was
    dropped and why). `read`: {id: [code sum, verdict, why]}, what a model
    that read the code said (seccode.py). A clear "false" there drops the
    finding, and one that has its code beside it is never dropped by a
    triage that saw its rule and path alone. None: this job reads no code."""
    known = {f["id"]: f for f in items}
    notes = []
    try:
        data = json.loads(_json_part(answer)) if answer else {}
    except ValueError:
        data = {}
        notes.append("the model's triage did not parse: every finding is kept, in code's order")
    if not isinstance(data, dict):
        data = {}
    dropped = set()
    for dup, of in (data.get("duplicates") or {}).items() if isinstance(data.get("duplicates"), dict) else ():
        if dup in known and of in known and dup != of and known[dup]["kind"] != "secret" and (read or {}).get(of, ("", ""))[1] != "false":
            dropped.add(dup)
            notes.append(f"{dup} is the same as {of}")
    for fid, reason in (data.get("false_positives") or {}).items() if isinstance(data.get("false_positives"), dict) else ():
        if fid in known and known[fid]["kind"] != "secret" and len(str(reason or "").strip()) >= 12 and not (read is not None and known[fid].get("code")):
            dropped.add(fid)
            notes.append(f"{fid} is a false positive: {_text(reason, 300)}")
    for fid, (_sum, verdict, why) in (read or {}).items():
        if fid in known and known[fid]["kind"] != "secret" and verdict == "false" and fid not in dropped:
            dropped.add(fid)
            notes.append(f"{fid} is no problem, read in the code: {_text(why, 300)}")
    order = [fid for fid in (data.get("order") or []) if isinstance(fid, str) and fid in known and fid not in dropped] if isinstance(data.get("order"), list) else []
    seen = set(order)
    rest = [f["id"] for f in rank(items) if f["id"] not in seen and f["id"] not in dropped]
    return [known[fid] for fid in dict.fromkeys(order + rest)], notes


def _json_part(text: str) -> str:
    text = str(text or "")
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


# ------------------------------------------------------------------ the business's file

# GitHub's own settings, read by the prepare job with its read token
# (scripts/schedule.py `settings_findings`), in the same shape as the rest.
SETTINGS_TOOL = "github-settings"
STAGES = ("staging", "production")
_HOST = re.compile(r"(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(?:\.(?!-)[a-z0-9-]{1,63}(?<!-))+")
_PRIVATE_SUFFIX = (".local", ".lan", ".internal", ".home", ".localdomain", ".arpa")
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,40}")
_IMAGE = re.compile(r"[a-z0-9.-]{1,100}(?::[0-9]{1,5})?(?:/[a-z0-9._-]{1,100}){1,4}")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
_REPO_PATH = re.compile(r"([A-Za-z0-9._-]{1,100}):([A-Za-z0-9._/-]{1,200})")
SPEC_FILE = "security.yml"


class SpecError(ValueError):
    pass


def _host(value, where: str) -> str:
    host = str(value or "").strip().lower().rstrip(".")
    if not _HOST.fullmatch(host) or re.fullmatch(r"[0-9.]+", host) or host.endswith(_PRIVATE_SUFFIX) or host == "localhost":
        raise SpecError(f"{where}: {value!r} is not a public host name (no address, no LAN or .local name)")
    return host


def _allowed(host: str, allowed) -> bool:
    return any(host == h or host.endswith("." + h) for h in allowed)


def load_spec(data) -> dict:
    """The business's security.yml (docs/security-ghost.md), checked: our
    own public host names (`allowed_hosts`), the endpoints the weekly job
    reads (`url`, `stage` staging or production, each host one of them), the
    images the nightly job scans (`ref`, and `tag` or `tag_from`: the
    repository whose default branch head names the tag `sha-<head>`), and the
    chart and Terraform folders (`repo:path`). Raises SpecError naming what is
    wrong; never a LAN name or an address."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SpecError("security.yml is a mapping")
    extra = set(data) - {"allowed_hosts", "endpoints", "images", "charts", "terraform", "secrets"}
    if extra:
        raise SpecError(f"security.yml: unknown key(s): {', '.join(sorted(extra))}")
    hosts = data.get("allowed_hosts") or []
    if not isinstance(hosts, list) or len(hosts) > 40:
        raise SpecError("allowed_hosts: a list of at most 40 host names")
    allowed = [_host(h, "allowed_hosts") for h in hosts]
    endpoints = []
    raw = data.get("endpoints") or {}
    if not isinstance(raw, dict) or len(raw) > 40:
        raise SpecError("endpoints: a mapping of at most 40 names, each {url, stage}")
    for name, entry in raw.items():
        if not _NAME.fullmatch(str(name)) or not isinstance(entry, dict) or set(entry) != {"url", "stage"}:
            raise SpecError(f"endpoints.{name}: url and stage, and nothing else")
        url, stage = str(entry["url"]), entry["stage"]
        match = re.fullmatch(r"https://([^/:?#]+)(?::[0-9]{1,5})?(?:/[!-~]{0,300})?", url)
        if not match or stage not in STAGES:
            raise SpecError(f"endpoints.{name}: an https address, and stage staging or production")
        host = _host(match.group(1), f"endpoints.{name}")
        if not _allowed(host, allowed):
            raise SpecError(f"endpoints.{name}: {host} is not one of allowed_hosts")
        endpoints.append({"name": str(name), "url": url, "stage": stage})
    images = []
    raw = data.get("images") or {}
    if not isinstance(raw, dict) or len(raw) > 40:
        raise SpecError("images: a mapping of at most 40 names, each {ref, tag or tag_from}")
    for name, entry in raw.items():
        if (not _NAME.fullmatch(str(name)) or not isinstance(entry, dict) or "ref" not in entry or set(entry) - {"ref", "tag", "tag_from"}
                or ("tag" in entry) == ("tag_from" in entry)):
            raise SpecError(f"images.{name}: ref, and one of tag or tag_from")
        if (not _IMAGE.fullmatch(str(entry["ref"])) or ("tag" in entry and not _TAG.fullmatch(str(entry["tag"])))
                or ("tag_from" in entry and not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(entry["tag_from"])))):
            raise SpecError(f"images.{name}: a registry reference without a tag, a tag, or a repository name in tag_from")
        images.append({"name": str(name), "ref": str(entry["ref"]), **({"tag": str(entry["tag"])} if "tag" in entry else {"tag_from": str(entry["tag_from"])})})
    folders = []
    for key in ("charts", "terraform"):
        raw = data.get(key) or []
        if not isinstance(raw, list) or len(raw) > 40:
            raise SpecError(f"{key}: a list of at most 40 `repo:path`")
        for entry in raw:
            match = _REPO_PATH.fullmatch(str(entry))
            if not match or ".." in match.group(2).split("/"):
                raise SpecError(f"{key}: {entry!r} is not `repo:path`")
            folders.append({"repo": match.group(1), "path": match.group(2).strip("/")})
    return {"allowed_hosts": allowed, "endpoints": endpoints, "images": images, "charts": folders, "secrets": load_secrets(data.get("secrets"))}


_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_GLOB = re.compile(r"[A-Za-z0-9._/*?\[\]{}-]{1,200}")


def _finding_id(value, where: str) -> str:
    fid = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not _ID.fullmatch(fid):
        raise SpecError(f"{where}: {value!r} is not a finding id (16 hex characters, as the digest and the card show it)")
    return fid


def load_secrets(raw) -> dict:
    """security.yml `secrets:`, the business's word on what the scan found,
    per repository: `false_positives` and `rotated` ({finding id: why}, set
    aside and never filed again), `paths` (globs that hold no live secret),
    `accepted` (["<gitleaks fingerprint> | <who decided, when>"]: the owner
    accepted it as it is; never filed, never counted) and `confirmed`
    ([finding id]: a builder checked it is live, so it goes on the owner's
    card). Raises SpecError naming what is wrong."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 200:
        raise SpecError("secrets: a mapping of at most 200 repository names")
    out = {}
    for repo, entry in raw.items():
        where = f"secrets.{repo}"
        if not _REPO.fullmatch(str(repo)) or not isinstance(entry, dict):
            raise SpecError(f"{where}: a repository name, then a mapping")
        extra = set(entry) - {"false_positives", "rotated", "paths", "confirmed", "accepted"}
        if extra:
            raise SpecError(f"{where}: unknown key(s): {', '.join(sorted(extra))}")
        made = {"false_positives": {}, "rotated": {}, "paths": [], "confirmed": [], "accepted": {}}
        for key, least in (("false_positives", 12), ("rotated", 4)):
            given = entry.get(key) or {}
            if not isinstance(given, dict) or len(given) > 2000:
                raise SpecError(f"{where}.{key}: a mapping of finding id to why")
            for fid, why in given.items():
                if not isinstance(why, str) or len(why.strip()) < least:
                    raise SpecError(f"{where}.{key}.{fid}: say why, in at least {least} characters")
                made[key][_finding_id(fid, f"{where}.{key}")] = _text(why, 200)
        paths = entry.get("paths") or []
        if not isinstance(paths, list) or len(paths) > 100 or not all(isinstance(p, str) and _GLOB.fullmatch(p) and ".." not in p.split("/") for p in paths):
            raise SpecError(f"{where}.paths: a list of at most 100 path patterns (tests/**, *.example)")
        made["paths"] = list(paths)
        confirmed = entry.get("confirmed") or []
        if not isinstance(confirmed, list) or len(confirmed) > 500:
            raise SpecError(f"{where}.confirmed: a list of finding ids")
        made["confirmed"] = [_finding_id(fid, f"{where}.confirmed") for fid in confirmed]
        accepted = entry.get("accepted") or []
        if not isinstance(accepted, list) or len(accepted) > 2000:
            raise SpecError(f"{where}.accepted: a list of \"<gitleaks fingerprint> | <who decided, when>\"")
        for line in accepted:
            fingerprint, _bar, note = str(line).partition(" | ")
            if not isinstance(line, str) or not FINGERPRINT_RE.fullmatch(fingerprint.strip()) or len(note.strip()) < 4:
                raise SpecError(f"{where}.accepted: {line!r} is not \"<commit>:<path>:<rule>:<line> | <who decided, when>\"")
            made["accepted"][fingerprint.strip()] = _text(note, 200)
        out[str(repo)] = made
    return out


# ------------------------------------------------------------------ what crosses a job

_ID = re.compile(r"[0-9a-f]{16}")
MAX_RAN = 500
MAX_NOTES = 60


def clean(item) -> dict | None:
    """A finding that came from another job (the scanner lane's findings
    file, or the prepare job's settings), held to the shape again: known
    tool, kind and severity, every text field capped and put through the
    sanitizer, a secret's finding stripped to path, rule and commit. None
    for anything else."""
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not _ID.fullmatch(item["id"]):
        return None
    if item.get("tool") not in TOOLS and item.get("tool") != SETTINGS_TOOL:
        return None
    if item.get("kind") not in KINDS or item.get("severity") not in SEVERITIES:
        return None
    out = {"id": item["id"], "tool": item["tool"], "kind": item["kind"], "severity": item["severity"]}
    for key, most in (("target", 200), ("path", 300), ("rule", 160), ("title", 200), ("detail", MAX_TEXT), ("fix", 300)):
        out[key] = _text(item.get(key), most) if isinstance(item.get(key), str) else ""
    line = item.get("line")
    out["line"] = line if isinstance(line, int) and not isinstance(line, bool) and 0 <= line < 10_000_000 else 0
    out["commit"] = item["commit"] if isinstance(item.get("commit"), str) and re.fullmatch(r"[0-9a-f]{7,40}", item["commit"]) else ""
    # A secret's code check from the scan job: set aside, or for a builder.
    # Never "confirmed": only the business's security.yml says that.
    if out["kind"] == "secret" and item.get("checked") in SECRET_CHECKS:
        out["checked"] = item["checked"]
        out["reason"] = _text(item.get("reason"), 300) if isinstance(item.get("reason"), str) else ""
    if out["kind"] in seccode.KINDS and seccode.clean_code(item.get("code")):
        out["code"] = seccode.clean_code(item["code"])
    return redact(out)


def scan_document(data) -> dict:
    """The scanner lane's findings file (scripts/security_scan.py), held to
    its shape: {findings, ran, notes}, each finding `clean`, at most
    MAX_FINDINGS, each one once."""
    data = data if isinstance(data, dict) else {}
    found = {}
    for item in (data.get("findings") or [])[:MAX_FINDINGS * 2] if isinstance(data.get("findings"), list) else []:
        made = clean(item)
        if made is not None and made["id"] not in found:
            found[made["id"]] = made
    ran = []
    for entry in (data.get("ran") or [])[:MAX_RAN] if isinstance(data.get("ran"), list) else []:
        if isinstance(entry, dict) and entry.get("tool") in (*TOOLS, "git", "helm") and isinstance(entry.get("status"), str):
            ran.append({"tool": entry["tool"], "target": _text(entry.get("target"), 200), "status": _text(entry["status"], 40),
                        **{k: entry[k] for k in ("read", "of", "left") if type(entry.get(k)) is int and 0 <= entry[k] <= 1_000_000}})
            named = [{"path": _text(one["path"], 300), "why": _text(one["why"], 200)} for one in entry.get("left_out") or [] if isinstance(one, dict)
                     and isinstance(one.get("path"), str) and isinstance(one.get("why"), str)][:MAX_LEFT] if isinstance(entry.get("left_out"), list) else []
            if named:
                ran[-1]["left_out"] = named
    notes = [_text(n, 300) for n in (data.get("notes") or [])[:MAX_NOTES] if isinstance(n, str)] if isinstance(data.get("notes"), list) else []
    return {"findings": rank(list(found.values()))[:MAX_FINDINGS], "ran": ran, "notes": notes}


# In the digest of a run whose scanners looked, whatever they found: a run without them (no scanner machine, a scan that broke) has none,
# so the shift doctor never takes its digest for a scan (`agent-schedule-`: ownersdigest.py `stub` keeps such a line).
SCANNED = "<!-- agent-schedule-scanned -->"


def scanned(ran: list[dict]) -> bool:
    return any(entry.get("status") == "ok" for entry in ran)


def settings_finding(repo: str, rule: str, severity: str, title: str, fix: str, detail: str = "") -> dict:
    """One GitHub setting of one repository that is not as it should be."""
    return finding(SETTINGS_TOOL, "settings", severity, repo, title, path="settings", rule=rule, detail=detail, fix=fix)


def model_view(items: list[dict]) -> list[dict]:
    """What the lab's model reads to triage the findings: those its word can change alone, the ones that become a ticket to fix (a secret
    is never its to drop, a low one is filed nowhere), each rule in one repository once with its places. No detail, no fix, never a
    secret (none is held). On 2026-12-23 it had 1,158 findings one by one, 464,000 characters, and the job's time ended while it read."""
    rows: dict = {}
    for f in items:
        if where_to(f) == "ticket":
            same = tuple(f[k] for k in ("tool", "kind", "severity", "target", "rule", "title"))
            rows.setdefault(same, []).append(f"{f['id']} {f['path']}" + (f" line {f['line']}" if f["line"] else ""))
    return [dict(zip(("tool", "kind", "severity", "target", "rule", "title"), same), findings=places) for same, places in rows.items()]


TRIAGE_SHAPE = ('{"order": ["<id>", ...], "duplicates": {"<id>": "<id of the finding it repeats>"}, '
                '"false_positives": {"<id>": "<why it is not a real problem, at least 12 characters>"}}')


# ------------------------------------------------------------------ tracker items

_OLD_PATH = re.compile(r"scan tool semgrep, rule (\S+), path /tmp/security-[^/\s]+/([^/\s]+)/(.+?)(?: line [0-9]+)?$", re.M)


def keys_before(texts) -> set[str]:
    """The keys today's code gives the semgrep findings filed until December 2026 (`texts`, the filed items'). Their ids held the scan's
    folder, which has another name each night, so the same finding was filed again and again. Without this each comes once more."""
    return {f"security/{finding('semgrep', 'code', 'low', repo, '', path=path, rule=rule)['id']}"
            for text in texts for rule, repo, path in _OLD_PATH.findall(str(text or ""))}


def key_of(item: dict) -> str:
    """A finding's key in the tracker (agentlib/trackeritems.py): the same
    finding is filed once, whichever run or job finds it again."""
    return f"security/{item['id']}"


def _plain(text: str, most: int = 60) -> str:
    """A name fit for a title: no code-shaped characters, cut short."""
    text = re.sub(r"[`<>{}\[\]#@:]", " ", str(text or ""))
    return " ".join(text.split())[:most].strip()


def _package(item: dict) -> str:
    head = str(item.get("title") or "").split(" ", 1)[0]
    head = head.rsplit("/", 1)[-1]
    return head if re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,40}", head) else ""


_SETTING_TITLES = {
    "secret-scanning": "Turn on secret scanning for {repo}",
    "push-protection": "Turn on push protection for secrets in {repo}",
    "dependabot-alerts": "Turn on Dependabot alerts for {repo}",
    "branch-protection": "Protect the default branch of {repo}",
    "workflow-permissions": "Make workflows read-only by default in {repo}",
    "actions-approve-reviews": "Stop workflows approving pull requests in {repo}",
}


def _title(item: dict) -> str:
    target, kind, sev = _plain(item.get("target"), 40), item["kind"], item["severity"]
    if kind == "secret":
        return f"Check if the {_plain(item.get('rule'), 30) or 'credential'} match in {target} is live"[:70]
    if kind == "settings":
        return _SETTING_TITLES.get(item.get("rule"), "Fix a security setting of {repo}").format(repo=target)[:70]
    if kind == "dependency":
        package = _package(item)
        return (f"Upgrade {package} in {target} past a known security flaw" if package else f"Upgrade a {sev} risk dependency in {target}")[:70]
    if kind == "image":
        return f"Rebuild the {_plain(target.rsplit('/', 1)[-1].split(':')[0], 40)} image to fix a {sev} security flaw"[:70]
    if kind == "config":
        return f"Harden a {sev} risk deployment setting in {_plain(target.split(' ')[0], 40)}"[:70]
    if kind == "code":
        return f"Fix a {sev} risk code security finding in {target}"[:70]
    host = re.sub(r"^https?://", "", str(item.get("path") or item.get("target") or "")).split("/", 1)[0]
    if item.get("rule") == "certificate-expiry":
        return f"Renew the certificate of {_plain(host, 50)}"[:70]
    return f"Fix a {sev} risk web security finding on {_plain(host, 50) or target}"[:70]


def repo_of(item: dict) -> str:
    """The repository a finding's target names (`app`, or `lab:helm/app`)."""
    return str(item.get("target") or "").split(":", 1)[0]


def _one_fix(item: dict) -> tuple:
    """What one ticket covers: the same rule in the same repository. For a
    dependency the rule is the advisory, and one upgrade ends all of a
    package's; for an image one rebuild does."""
    kind = item["kind"]
    if kind == "dependency":
        return kind, repo_of(item), _package(item) or item.get("rule") or item["id"]
    if kind == "image":
        return kind, str(item.get("target") or "")
    if kind in ("code", "config", "secret"):
        return kind, item.get("tool"), repo_of(item), item.get("rule") or item["id"]
    return kind, item["id"]


def _shown(path: str) -> str:
    """A path as a ticket names it: a chart as the lab runs it is no file of the repository's (`RENDERED`)."""
    chart = path.removesuffix("/" + RENDERED)
    return path if chart == path else f"{chart}/templates"


def _place(item: dict) -> str:
    """One finding on its line of a ticket for several; `filed_together` reads the id back."""
    where = _shown(str(item.get("path") or item.get("target") or "")) + (f" line {item['line']}" if item.get("line") else "")
    commit = f", commit {str(item['commit'])[:12]}" if item.get("commit") else ""
    advisory = f", {str(item.get('rule'))[:60]}" if item["kind"] in ("dependency", "image") and item.get("rule") else ""
    return f"Finding {item['id']}: {where}{commit}{advisory}"


def filed_together(texts) -> set:
    """The keys of the findings that filed tickets name one by one."""
    return {f"security/{found}" for text in texts for found in re.findall(r"^Finding ([0-9a-f]{16}): ", str(text or ""), re.M)}


MAX_PLACES_CHARS = 3600       # of a ticket's text (trackeritems.MAX_TEXT_CHARS): the findings it names; more go in a second one


def together(items: list[dict]) -> list[list[dict]]:
    """The findings by ticket (`_one_fix`), in the order they came: a ticket
    stands where its first, worst finding does, and names every one of its."""
    groups: dict = {}
    for item in items:
        parts = groups.setdefault(_one_fix(item), [[]])
        if sum(len(_place(held)) + 1 for held in parts[-1]) + len(_place(item)) > MAX_PLACES_CHARS:
            parts.append([])
        parts[-1].append(item)
    order = {item["id"]: n for n, item in enumerate(items)}
    return sorted((part for parts in groups.values() for part in parts), key=lambda part: order[part[0]["id"]])


def _rule_words(rule) -> str:
    """A rule's own name in words (`run-as-non-root`), '' when it is a code (`CKV_K8S_8`) or too long for a title."""
    name = str(rule or "").rsplit(".", 1)[-1]
    return name.replace("-", " ") if re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+", name) and len(name) <= 30 else ""


def _group_title(items: list[dict], public: bool) -> str:
    """A ticket's title when it covers more than one finding: with the rule,
    which tells two of them apart, but not for a public repository, where a
    title may end up on the branch or the pull request."""
    first, n = items[0], len(items)
    rule = "" if public else _rule_words(first.get("rule"))
    repo = _plain(repo_of(first), 40)
    if first["kind"] == "secret":
        return f"Check if {n} {_plain(first.get('rule'), 30) or 'credential'} matches in {repo} are live"[:70]
    if first["kind"] == "code":
        return (f"Fix {n} places in {repo}: {rule}" if rule else f"Fix {n} code security findings of one rule in {repo}")[:70]
    if first["kind"] == "config":
        return (f"Harden {n} places in {repo}: {rule}" if rule else f"Harden one deployment setting in {n} places in {repo}")[:70]
    return _title(first)


def _where(item: dict) -> str:
    parts = [f"scan tool {item['tool']}"]
    if item.get("rule"):
        parts.append(f"rule {item['rule']}")
    if item.get("path"):
        parts.append(f"path {item['path']}" + (f" line {item['line']}" if item.get("line") else ""))
    if item.get("commit"):
        parts.append(f"commit {item['commit']}")
    return ", ".join(parts)


def tracker_entry(found, schedule_name: str, public: bool, owner: str = "") -> dict:
    """A finding, or all that one fix covers (`together`), as a tracker item the system's next tick creates
    (agentlib/trackeritems.py `requests`): decision-ready (docs/ticket-style.md:
    the six sections, then the details), keyed by the finding (`identity`),
    so it is filed once. A secret code did not set aside is the
    coordinator's (`for:coordinator`): a builder checks whether it is live,
    then marks it in security.yml, a false positive or confirmed; only a
    confirmed one reaches the owner, on the scan's one card (`rotate_entry`).
    A GitHub setting is the owner's (only an organisation owner changes
    one); every other finding is a fix a ghost can do, which VECTOR may hand
    on (kind `fix`). A finding in a public repository says so: its fix
    never describes the finding in that repository's issues or commits."""
    items = [found] if isinstance(found, dict) else list(found)
    item, many = items[0], len(items) > 1
    target = (repo_of(item) if many and item["kind"] != "image" else item.get("target")) or "the repository"
    who = f"The scheduled job \"{_plain(schedule_name, 80)}\", in its owners-only digest."
    details = [{"label": "Finding", "text": _where(item)}]
    if many:
        # Each on a line of its own, whole: what is named here is never filed again (`filed_together`).
        details = [{"label": "Findings", "text": f"scan tool {item['tool']}" + (f", rule {item['rule']}" if item.get("rule") and item["kind"] in (
            "code", "config", "secret") else "")}]
        lines: list[str] = []
        for line in [_place(one) for one in items] + [None]:
            if line is None or sum(len(x) + 1 for x in lines) + len(line) > 1900:
                details.append({"label": "Each one", "text": "\n" + "\n".join(lines)})
                lines = []
            lines.append(line or "")
    labels: list[str] = []
    assignee = ""
    if item["kind"] == "secret":
        repo = _plain(target, 100) or "the-repository"
        sections = [
            ("What this is", f"The nightly scan matched the rule {item.get('rule') or 'for credentials'} in the history of {target}, and code "
                             "could not rule it out. A builder checks whether it is a live credential before anyone is asked to rotate it. "
                             "Its value was never copied anywhere: the scan kept only where it is."),
            ("Why it matters", "A live credential in the history can be used by anyone who reads it, until it is rotated."
                               + (" The repository is public, so a live one counts as already seen." if public else "")
                               + "\nWho can start it: a builder; it needs a look at one line, not the owner's account."),
            ("If you accept", f"1. Open {item.get('path') or 'the file'} at line {item.get('line') or '?'} at commit {item.get('commit') or '?'} in a "
                              "private checkout. Never paste the value anywhere, not even here.\n"
                              f"2. Not a live credential (a test value, a placeholder, a public id): add `{item['id']}: <why>` under "
                              f"`secrets.{repo}.false_positives` in security.yml, in a pull request to the control repository. It is never filed again.\n"
                              f"3. A live credential: add `{item['id']}` under `secrets.{repo}.confirmed`. The next nightly scan puts it on the owner's "
                              "one card, \"Rotate N credentials\", with the exact steps.\n"
                              "4. Close this item and say which it was."),
            ("If you decline", "Nobody looks, and nothing reaches the owner: a live credential stays usable. It is filed only once."),
            ("Size and risk", "Small: a few minutes for one line. Nothing changes but security.yml."),
            ("Who raised it", who),
        ]
        if many:
            sections[0] = ("What this is", f"The nightly scan matched the rule {item.get('rule') or 'for credentials'} in {len(items)} places in the history "
                                           f"of {target}, and code could not rule them out. A builder checks each before anyone is asked to rotate it. "
                                           "No value was ever copied anywhere: the scan kept only where each one is.")
            sections[2] = ("If you accept", "1. Open each place listed under \"Each one\", at its commit, in a private checkout. Never paste a value "
                                            "anywhere, not even here.\n"
                                            f"2. Not a live credential (a test value, a placeholder, a public id): add `<its id>: <why>` under "
                                            f"`secrets.{repo}.false_positives` in security.yml, in one pull request to the control repository. It is never "
                                            "filed again.\n"
                                            f"3. A live credential: add its id under `secrets.{repo}.confirmed`. The next nightly scan puts it on the "
                                            "owner's one card, \"Rotate N credentials\", with the exact steps.\n"
                                            "4. Close this item and say which was which.")
            sections[4] = ("Size and risk", f"Small: a few minutes for each of {len(items)} lines. Nothing changes but security.yml.")
        elif item.get("reason"):
            details.append({"label": "What code saw", "text": item["reason"]})
        ids = "each id above" if many else item["id"]
        details.append({"label": "Done when", "text": f"security.yml lists {ids} under false_positives or confirmed for {repo}"})
        details.append({"label": "Kind", "text": "security check; a builder's, not a ghost ticket"})
        labels = ["for:coordinator"]
    elif item["kind"] == "settings":
        sections = [
            ("What this is", f"A GitHub setting of {target} is not as it should be: {_plain(item.get('title'), 160)}."),
            ("Why it matters", "It is one of the guards that stop a leaked secret or an unreviewed change from reaching the code."
                               "\nWho can start it: only an organisation owner can change this repository's settings, so it is filed as yours."),
            ("If you accept", "You change one setting in the repository's settings on GitHub; nothing else changes."),
            ("If you decline", "The repository keeps going without that guard, and the owners' digest keeps counting it. It is filed only once."),
            ("Size and risk", "Small: one setting, a minute. A protection rule can block a push that skipped review, which is its purpose."),
            ("Who raised it", who),
        ]
        details.append({"label": "Starting point", "text": item.get("fix") or "the repository's settings on GitHub"})
        details.append({"label": "Done when", "text": "the next nightly scan no longer reports this setting"})
        labels, assignee = ["needs-owner"], owner
    else:
        sections = [
            ("What this is", f"{len(items)} security findings in {target} that one change ends, the worst of {item['severity']} risk, for a ghost to fix."
                             if many else f"The {item['severity']} risk security finding the scan made in {target}, for a ghost to fix."),
            ("Why it matters", f"The scan found it ({item['kind']}); left as it is, the flaw stays open to anyone who can reach that "
                               f"{'service' if item['kind'] in ('web', 'tls') else 'code'}."),
            ("If you accept", "A ghost makes the change and opens a pull request, reviewed like any other. Users see only the fix."),
            ("If you decline", "The flaw stays open and the owners' digest keeps counting it. It is filed only once."),
            ("Size and risk", "Usually small: one upgrade, a rebuild or a few lines. A version bump can break a build, which its checks catch."),
            ("Who raised it", who),
        ]
        paths = list(dict.fromkeys(one["path"] for one in items if one.get("path")))
        if paths and item["kind"] in ("code", "dependency", "config"):
            places = list(dict.fromkeys(_shown(path) for path in paths))
            as_run = " (found in the chart as the lab runs it)" if places != paths else ""
            details.append({"label": "Files", "text": ", ".join(places) + as_run if len(", ".join(places)) <= 900 else f"{len(places)} files, each named above"})
        fixes = list(dict.fromkeys(one["fix"] for one in items if one.get("fix")))
        if fixes:
            # Several advisories of one package may name different versions: the highest that ends them all is the builder's to pick.
            details.append({"label": "Starting point", "text": " ".join(fixes)[:1900]})
        details.append({"label": "Done when", "text": "the next scan reports none of these findings" if many else "the next scan no longer reports this finding"})
        details.append({"label": "Kind", "text": "fix; about 20 changed lines"})
        if item["kind"] in ("code", "dependency", "config"):
            details.append({"label": "Repository", "text": str(target).split(":", 1)[0]})
        if public:
            details.append({"label": "Not in scope", "text": "This repository is public: its issues, pull request and commits name the change only, "
                                                             "never the flaw."})
    doc = {"sections": [{"heading": h, "text": t[:2000]} for h, t in sections], "details": [{"label": d["label"], "text": d["text"][:2000]} for d in details]}
    text = "\n\n".join(f"{s['heading']}\n{s['text']}" for s in doc["sections"])
    text += "\n\nDetails for whoever does the work\n" + "\n".join(f"{d['label']}: {d['text']}" for d in doc["details"])
    key = key_of(item)
    if many:
        key = "security/" + hashlib.sha256(("together\n" + "\n".join(sorted(one["id"] for one in items))).encode()).hexdigest()[:16]
    return {"title": _group_title(items, public) if many else _title(item), "text": text[:8000], "labels": labels, "assignee": assignee, "identity": key, "doc": doc}


def read_again(entry: dict, item: dict, key: str) -> dict:
    """`tracker_entry` for a finding that was no problem until its code changed: filed under `key` (seccode.py `again`), and it says so."""
    said = {"label": "Read again", "text": f"finding {item['id']}, which was no problem when it was last read; its code has changed since"}
    return dict(entry, identity=key, text=(entry["text"] + f"\n{said['label']}: {said['text']}")[-8000:],
                doc=dict(entry["doc"], details=[*entry["doc"]["details"], said]))


# ------------------------------------------------------------------ the owner's one card

MAX_ROTATE = 10          # credentials on one card (fewer when their paths are long); the rest on the next run's
_ISSUERS = (
    ("aws", "the AWS console, IAM, the access key's user"), ("github", "GitHub, Settings, Developer settings, the token"),
    ("gitlab", "GitLab, the token's settings"), ("stripe", "the Stripe dashboard, Developers, API keys"),
    ("gcp", "the Google Cloud console, APIs and Services, Credentials"), ("google", "the Google Cloud console, APIs and Services, Credentials"),
    ("firebase", "the Firebase console, Project settings"), ("slack", "the Slack app's settings at api.slack.com"),
    ("discord", "the Discord developer portal, the application"), ("openai", "the OpenAI platform, API keys"),
    ("anthropic", "the Anthropic console, API keys"), ("twilio", "the Twilio console, API keys"), ("sendgrid", "the SendGrid settings, API keys"),
    ("npm", "npmjs.com, Access Tokens"), ("pypi", "pypi.org, Account settings, API tokens"), ("cloudflare", "the Cloudflare dashboard, API Tokens"),
    ("private-key", "wherever the key pair is used: make a new pair and replace the public half there"),
    ("jwt", "the service that signs these tokens: change its signing secret"),
)


def _issuer(rule: str) -> str:
    rule = str(rule or "").lower()
    return next((where for word, where in _ISSUERS if word in rule), "the service the file's code calls with it")


def rotate_key(items: list[dict]) -> str:
    """The owner's card's key in the tracker: the set of findings on it, so
    the same credentials are put to him once."""
    digest = hashlib.sha256(("rotate\n" + "\n".join(sorted(f["id"] for f in items))).encode()).hexdigest()[:16]
    return f"security/{digest}"


def covered_by_rotate(filed: list[dict]) -> set:
    """The finding ids already put to the owner, from the Tracker ledger's
    items ({key, labels, text}): the ids a grouped card lists, and a card
    of before 2026-12-08 (one per finding, `security/<id>`, needs-owner)."""
    out = set()
    for entry in filed:
        key, labels, text = str(entry.get("key") or ""), entry.get("labels") or [], str(entry.get("text") or "")
        if not key.startswith("security/") or "needs-owner" not in labels:
            continue
        found = re.findall(r"^Credential ([0-9a-f]{16}):", text, re.M)
        out.update(found)
        if not found and "scan tool gitleaks" in text:
            out.add(key.split("/", 1)[1])
    return out


def rotate_entry(items: list[dict], company: str, schedule_name: str, public=(), owner: str = "") -> dict:
    """The owner's one card for this scan: every credential a builder
    confirmed live (security.yml `confirmed`) and not put to him before,
    at most MAX_ROTATE, as "Rotate N credentials", with exact steps for
    each: where it is (path, line, commit), where it is issued, and what to
    do after. Never the value. In his lane (`needs-owner`): only his
    account can issue a replacement."""
    picked, steps, lines = [], [], []
    for item in rank(items)[:MAX_ROTATE]:
        repo = _plain(item.get("target"), 100)
        step = (f"{len(picked) + 1}. {_plain(item.get('rule'), 40) or 'A credential'} in {repo}, {str(item.get('path') or '')[:90]} line "
                f"{item.get('line') or '?'}, commit {(item.get('commit') or '?')[:12]}: revoke it at {_issuer(item.get('rule'))}, and put the new "
                "value in the secret store.")
        line = f"Credential {item['id']}: {fingerprint(item)}"
        if sum(len(x) + 1 for x in steps) + len(step) > 1700 or sum(len(x) + 1 for x in lines) + len(line) > 1900:
            break                       # the rest go on the next run's card
        picked.append(item)
        steps.append(step)
        lines.append(line)
    items = picked
    n = len(items)
    word = "credential" if n == 1 else "credentials"
    who = f"The scheduled job \"{_plain(schedule_name, 80)}\", after a builder checked each one."
    repos = sorted({str(f.get("target") or "") for f in items})
    exposed = [r for r in repos if r in set(public or ())]
    steps.append(f"{n + 1}. Say here which are done. A builder then lists each under `rotated` in security.yml and may take it out of the history.")
    sections = [
        ("What this is", f"{n} {word} in {company}'s repositories, each checked by a builder and found live. Their values were never copied "
                         "anywhere: the scan kept only where each one is."),
        ("Why it matters", "Anyone who can read the history can use each one until it is rotated."
                           + (f" {', '.join(exposed)} {'is' if len(exposed) == 1 else 'are'} public, so treat those as already seen." if exposed else "")
                           + "\nWho can start it: only your account can issue a replacement for these credentials, so it is filed as yours."),
        ("If you accept", "\n".join(steps)),
        ("If you decline", "Declining or cancelling this card accepts them as they are: their fingerprints go on the allowlist by themselves, "
                           "and the scan never files or counts them again."),
        ("Size and risk", f"Small: a few minutes each where it was issued, {n} in all. Whatever used an old value stops until it has the new one."),
        ("Who raised it", who),
    ]
    details = [{"label": "Credentials", "text": "\n" + "\n".join(lines)}]
    details.append({"label": "Done when", "text": f"each of the {n} is revoked where it was issued and marked rotated in security.yml"})
    doc = {"sections": [{"heading": h, "text": t[:2000]} for h, t in sections], "details": [{"label": d["label"], "text": d["text"][:2000]} for d in details]}
    text = "\n\n".join(f"{s['heading']}\n{s['text']}" for s in doc["sections"])
    text += "\n\nDetails for whoever does the work\n" + "\n".join(f"{d['label']}: {d['text']}" for d in doc["details"])
    title = f"Rotate {n} {word} found in {_plain(company, 30) or 'our'} repositories"[:70]
    return {"title": title, "text": text[:8000], "labels": ["needs-owner"], "assignee": owner, "identity": rotate_key(items), "doc": doc}


# ------------------------------------------------------------------ the digest and the page

def counts(items: list[dict]) -> dict:
    """{severity: n} and {kind: n} of these findings."""
    by_sev = {s: 0 for s in SEVERITIES}
    by_kind: dict = {}
    for f in items:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    return {"severity": by_sev, "kind": dict(sorted(by_kind.items()))}


NOT_REACHED = "not reached: the scan's time was over"


def unfinished(ran: list[dict]) -> str:
    """Why a scan that handed something on is still not a whole one: its own time was over (security_scan.py SCAN_MINUTES). '' for a whole one."""
    missed = [e for e in ran if e.get("status") == NOT_REACHED]
    targets = list(dict.fromkeys(str(e.get("target") or "") for e in missed))
    return (f"its time was over before {len(targets)} target(s): {', '.join(targets[:10])}" + (f" and {len(targets) - 10} more" if len(targets) > 10 else "")
            if missed else "")


def copy_line(name: str, newest: str, now: datetime) -> str:
    """What a digest says of a repository on the lab's forge that a job at GitHub read from its copy there: `newest` is the copy's newest
    commit and its time (`<sha> <seconds>`), or anything else when git didn't say. The forge's own newest commit can't be asked for from there, so a
    copy that has stopped looks like one where nothing landed: each says how old it is, and none passes for a full scan."""
    found = re.fullmatch(r"([0-9a-f]{40,64}) ([0-9]{1,11})", newest)
    if not found:
        read = "at a commit that could not be read"
    else:
        at = datetime.fromtimestamp(int(found.group(2)), timezone.utc)
        hours = max(0, int((now - at).total_seconds() // 3600))
        old = "less than an hour" if hours < 1 else f"{hours} hour{'s' * (hours > 1)}" if hours < 48 else f"{hours // 24} days"
        read = f"whose newest commit is {found.group(1)[:12]} of {at:%Y-%m-%d %H:%M} UTC, {old} before this scan"
    return f"{name} was read from its copy at GitHub, {read}; the newest commit on the lab's forge, where it lives, is not known here"


def _copied(copies) -> str:
    return f"not known to be a full scan: {'; '.join(copies)}. What landed there since is not in this scan."


def did_not_run(ran: list[dict], notes: list[str]) -> list[str]:
    """What did not run, in lines: a tool missing on the scanner, one that
    timed out or failed, and the scan's own notes (a repository skipped, an
    endpoint refused)."""
    out = []
    by = {}
    for entry in ran:
        if entry.get("status") not in ("ok",):
            by.setdefault((entry.get("tool"), entry.get("status")), []).append(entry.get("target") or "")
    for (tool, status), targets in sorted(by.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        shown = ", ".join(t for t in targets[:5] if t) + (f" and {len(targets) - 5} more" if len(targets) > 5 else "")
        out.append(f"{tool}: {status}" + (f" ({shown})" if shown else ""))
    return out + list(notes)


def not_read(ran: list[dict]) -> list[str]:
    """The files a tool that worked did not read, or not whole, by name: a line for each repository and reason."""
    out = []
    for entry in ran:
        named = entry.get("left_out") or []
        by: dict = {}
        for one in named:
            by.setdefault(one["why"], []).append(one["path"])
        if TEMPLATE in by:
            folders = [path[:path.rindex("templates/") + len("templates")] for path in by[TEMPLATE]]
            by[TEMPLATE] = [f"{folder} ({folders.count(folder)})" for folder in dict.fromkeys(folders)]
        out += [f"{entry.get('tool')} on {entry.get('target')}, {why}: {', '.join(paths[:MAX_NAMED])}"
                + (f" and {len(paths) - MAX_NAMED} more" if len(paths) > MAX_NAMED else "") for why, paths in sorted(by.items())]
        if entry.get("left", 0) > len(named):
            out.append(f"{entry.get('tool')} on {entry.get('target')}: {entry['left'] - len(named)} more files, not named here")
    return out


# What the shift doctor reads of it (doctor.py `_scan_unread`), in the digest's stub: `stub` keeps such a line.
_UNREAD = re.compile(r"<!-- agent-schedule-unread (\{[^\n]*\}) -->")
MAX_UNREAD = 30


def _fixable(why: str) -> bool:
    """Work for somebody: a file too large, too slow or too heavy for the scan. One the tool can't parse is named, and is nobody's fault."""
    return why not in (NO_PARSE, PARTLY, TEMPLATE)


def unread_marker(ran: list[dict], broken: str = "") -> str:
    """The stub's line on what the scan did not look at: `broken`, why it is not finished; each tool that did not work, and the files left
    out. Empty when it read everything."""
    # At most 300 characters of each: the stub is one GitHub issue, and holds the tracker's requests too.
    lines = [f"the scan is not finished: {broken}"[:300]] if broken else []
    lines += [f"{e.get('tool')} on {e.get('target')}: {e.get('status')}"[:300] for e in ran if e.get("status") != "ok"]
    files = [(f"{e.get('target')}: {one['path']}", one["why"]) for e in ran for one in e.get("left_out") or []]
    rest = sum(max(0, e.get("left", 0) - len(e.get("left_out") or [])) for e in ran)
    act = lines + [f"{where} ({why})"[:300] for where, why in files if _fixable(why)]
    said = [f"{where} ({why})"[:300] for where, why in files if why in (NO_PARSE, PARTLY)]
    if not act and not said and not rest:
        return ""
    body = json.dumps({"act": act[:MAX_UNREAD], "acts": len(act) + rest, "said": said[:MAX_UNREAD], "saids": len(said)},
                      ensure_ascii=True, separators=(",", ":"))
    # A file's name can't end the comment.
    return "<!-- agent-schedule-unread " + body.replace("--", "-\\u002d").replace(">", "\\u003e") + " -->"


def read_unread(body: str) -> dict:
    """`unread_marker` read back, held to its shape; {} without one."""
    found = _UNREAD.search(body or "")
    try:
        data = json.loads(found[1]) if found else {}
    except ValueError:
        return {}
    out = {k: [_text(x, 600) for x in data.get(k) or [] if isinstance(x, str)][:MAX_UNREAD] for k in ("act", "said") if isinstance(data.get(k) or [], list)}
    out.update({k: data[k] if type(data.get(k)) is int else len(out.get(k[:-1], [])) for k in ("acts", "saids")})
    return out if out.get("act") or out.get("said") or out["acts"] or out["saids"] else {}


def what_was_read(ran: list[dict]) -> str:
    """How much the nightly scan read, in a line: a gap shows as a number too, not only as a missing finding. Empty for the weekly one."""
    parts = []
    for tools, what in ((("gitleaks",), "repositories with their history"), (("helm",), "charts"), (("trivy", "grype"), "images")):
        rows = [r for r in ran if r.get("tool") in tools]
        if rows:
            read = sum(r.get("read", 0) if tools == ("helm",) else r.get("status") == "ok" for r in rows)
            parts.append(f"{read} of {sum(r.get('of', 0) if tools == ('helm',) else 1 for r in rows)} {what}")
    return f"Read: {', '.join(parts)}." if parts else ""


def digest_text(scan: str, kept: list[dict], dropped: list[str], ran: list[dict], notes: list[str], filed: dict, triaged: str,
                broken: str = "", copies=()) -> str:
    """The owners-only digest, written by code: what was found by severity
    and kind, what was filed, what did not run, the model's triage notes,
    and the worst findings (a secret by path, rule and commit only)."""
    tally = counts(kept)
    lines = [f"**THIS SCAN IS NOT FINISHED: {broken}.** What it did not reach may hold anything.", ""] if broken else []
    lines += [f"**This is {_copied(copies)}**", ""] if copies else []
    lines += [f"*{triaged}*", "", f"**{len(kept)} finding(s) to act on** from the {scan} scan."
             + (f" The triage set {len(dropped)} aside (below)." if dropped else ""), ""]
    lines += ["| Severity | " + " | ".join(SEVERITIES) + " |", "| --- |" + " --- |" * len(SEVERITIES),
              "| Findings | " + " | ".join(str(tally["severity"][s]) for s in SEVERITIES) + " |", ""]
    if tally["kind"]:
        lines += ["By kind: " + ", ".join(f"{k} {n}" for k, n in tally["kind"].items()) + ".", ""]
    lines += ["## Filed", "",
              f"- Credentials on the owner's card (\"Rotate N credentials\", one card a scan, each checked by a builder first): {filed.get('rotate', 0)} new.",
              f"- Secrets for a builder to check (the coordinator's lane, never the owner's): {filed.get('check', 0)} new.",
              f"- Secrets set aside by code or by security.yml, never filed: {filed.get('dropped', 0)} (why, under Triage notes).",
              f"- Findings to fix, in the tracker: {filed.get('ticket', 0)} new.",
              f"- Tickets for the new secrets and findings, one for all that one fix covers: {filed.get('tickets', 0)}.",
              f"- Filed by an earlier run, not again: {filed.get('before', 0)}.",
              f"- Not filed by this run, for the next one: {filed.get('waiting', 0)}.",
              f"- In this digest and the page only (low and informational): {filed.get('digest', 0)}.", ""]
    missing, read = did_not_run(ran, notes), what_was_read(ran)
    lines += [read, ""] if read else []
    lines += ["## What did not run", ""] + ([f"- {m}" for m in missing] or ["- Everything ran."]) + [""]
    unread = not_read(ran)
    lines += ["## Files not read, or not whole", ""] + [f"- {u}" for u in unread] + [""] if unread else []
    if dropped:
        lines += ["## Triage notes", ""] + [f"- {d}" for d in dropped[:40]] + [""]
    if kept:
        lines += ["## Worst first", ""]
        for f in kept[:25]:
            where = f"{f['target']}" + (f" {f['path']}" if f.get("path") else "") + (f" line {f['line']}" if f.get("line") else "")
            extra = f", commit {f['commit']}" if f.get("commit") else ""
            lines.append(f"- **{f['severity']}** {f['kind']}: {f['title']} ({where}; {f['tool']} {f['rule']}{extra})")
        if len(kept) > 25:
            lines.append(f"- and {len(kept) - 25} more.")
    return "\n".join(lines).rstrip() + "\n"


def page_note(scan: str, kept: list[dict], ran: list[dict], notes: list[str], filed: dict, broken: str = "", copies=()) -> str:
    """The security Dossier's note (the job's page), by code: counts, what
    went where, what did not run, the worst fixes by title. A secret is
    counted, never placed: where it is goes to the owners' digest and the tracker alone."""
    tally = counts(kept)
    sev = ", ".join(f"{tally['severity'][s]} {s}" for s in SEVERITIES if tally["severity"][s])
    secrets = sum(1 for f in kept if f["kind"] == "secret")
    out = [f"The last {scan} scan IS NOT FINISHED: {broken}. What it did not reach may hold anything."] if broken else []
    out += [f"The last {scan} scan is {_copied(copies)}"] if copies else []
    out += [f"The last {scan} scan: {len(kept)} finding(s) to act on" + (f" ({sev})." if sev else "."),
           f"New this run: {filed.get('ticket', 0)} fix(es) in the tracker, {filed.get('check', 0)} secret(s) for a builder to check, "
           f"{filed.get('rotate', 0)} credential(s) on the owner's rotate card."]
    if secrets:
        out.append(f"{secrets} secret(s) found in history and not ruled out by code: a builder checks each, and only a live one reaches the owner.")
    missing = did_not_run(ran, notes)
    if missing:
        out.append("Did not run: " + "; ".join(missing[:8]) + ("." if len(missing) <= 8 else f"; and {len(missing) - 8} more."))
    unread = sum(e.get("left", 0) - sum(one["why"] == TEMPLATE for one in e.get("left_out") or []) for e in ran)
    if unread:
        out.append(f"{unread} file(s) not read, or not whole: the owners' digest names them.")
    worst = [f for f in kept if f["kind"] != "secret"][:10]
    if worst:
        out += ["", "Worst first:"] + [f"- {f['severity']}: {_title(f)}" for f in worst]
    return "\n".join(out)
