"""The security ghost's findings (the related change; docs/security-ghost.md).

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
    where_to     where a finding goes: never a public repository's issues,
                 digests or pages; tickets to the company's private tracker,
                 a found secret to the founders as a rotate step, the rest
                 into the owners-only digest and the company's security page

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import sanitizer

__all__ = ["KINDS", "SEVERITIES", "TOOLS", "finding", "parse", "redact", "where_to", "apply_triage", "rank", "MAX_FINDINGS",
           "SETTINGS_TOOL", "SpecError", "load_spec", "clean", "scan_document", "settings_finding", "key_of", "tracker_entry", "counts",
           "digest_text", "page_note", "model_view", "TRIAGE_SHAPE"]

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
    return {k: (_text(v, 400) if isinstance(v, str) and k not in ("id", "commit", "kind", "severity", "tool") else v) for k, v in item.items()}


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
                           path=item.get("path") or "", line=(item.get("start") or {}).get("line") or 0, rule=item.get("check_id") or ""))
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
        out.append(finding("kube-linter", "config", "medium", target, (item.get("Diagnostic") or {}).get("Message") or item.get("Check") or "",
                           path=((item.get("Object") or {}).get("Metadata") or {}).get("FilePath") or where, rule=item.get("Check") or "",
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
    path = str(path or "")
    marker = f"/{target}/"
    return path.split(marker, 1)[1] if marker in path else path.lstrip("./")


def parse(tool: str, text: str, target: str) -> list[dict]:
    """One scanner's output -> findings. A stream (JSON lines) for
    govulncheck and nuclei, one JSON document otherwise. Output that does
    not parse is no findings, never an exception: the scan's record says the
    tool's output could not be read."""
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
        return TOOLS[tool](data, target)[:MAX_FINDINGS]
    except (AttributeError, TypeError, KeyError):
        return []


# ------------------------------------------------------------------ where each goes

_ORDER = {s: n for n, s in enumerate(SEVERITIES)}


def rank(items: list[dict]) -> list[dict]:
    """Worst first: severity, then secrets, then the rest by kind and id."""
    return sorted(items, key=lambda f: (_ORDER.get(f.get("severity"), 9), f.get("kind") != "secret", f.get("kind") or "", f.get("id") or ""))


def where_to(item: dict, public_targets=()) -> str:
    """`rotate`: a found secret, to the founders as a rotate step (path,
    rule, commit; never the secret). `ticket`: a fix a ghost can start, in
    the company's private tracker (critical and high, and medium code or
    config findings). `digest`: the owners-only digest and the security
    page only. A finding in a public repository goes the same way: into the
    private tracker and the owners' digest, never into that repository's
    issues, digests or pages (`public_targets` only says so in the words)."""
    if item.get("kind") == "secret":
        return "rotate"
    if item.get("severity") in ("critical", "high") or (item.get("severity") == "medium" and item.get("kind") in ("code", "config", "settings")):
        return "ticket"
    return "digest"


def apply_triage(items: list[dict], answer: str) -> tuple[list[dict], list[str]]:
    """The lab model's triage, held to the findings code made: a JSON object
    {"order": [id, ...], "duplicates": {id: id}, "false_positives": {id:
    reason}}. Unknown ids are ignored; a secret is never dropped as a false
    positive (a person rotates or says it is not one); a false positive
    needs a reason of at least 12 characters. (the findings to act on in
    the model's order, then code's for those it left out; notes on what was
    dropped and why)."""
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
        if dup in known and of in known and dup != of and known[dup]["kind"] != "secret":
            dropped.add(dup)
            notes.append(f"{dup} is the same as {of}")
    for fid, reason in (data.get("false_positives") or {}).items() if isinstance(data.get("false_positives"), dict) else ():
        if fid in known and known[fid]["kind"] != "secret" and len(str(reason or "").strip()) >= 12:
            dropped.add(fid)
            notes.append(f"{fid} is a false positive: {_text(reason, 300)}")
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
    extra = set(data) - {"allowed_hosts", "endpoints", "images", "charts", "terraform"}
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
    return {"allowed_hosts": allowed, "endpoints": endpoints, "images": images, "charts": folders}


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
        if isinstance(entry, dict) and entry.get("tool") in (*TOOLS, "git") and isinstance(entry.get("status"), str):
            ran.append({"tool": entry["tool"], "target": _text(entry.get("target"), 200), "status": _text(entry["status"], 40)})
    notes = [_text(n, 300) for n in (data.get("notes") or [])[:MAX_NOTES] if isinstance(n, str)] if isinstance(data.get("notes"), list) else []
    return {"findings": rank(list(found.values()))[:MAX_FINDINGS], "ran": ran, "notes": notes}


def settings_finding(repo: str, rule: str, severity: str, title: str, fix: str, detail: str = "") -> dict:
    """One GitHub setting of one repository that is not as it should be."""
    return finding(SETTINGS_TOOL, "settings", severity, repo, title, path="settings", rule=rule, detail=detail, fix=fix)


def model_view(items: list[dict]) -> list[dict]:
    """What the lab's model reads of each finding to triage it: no detail,
    no fix, never a secret (none is held)."""
    return [{k: f[k] for k in ("id", "tool", "kind", "severity", "target", "path", "line", "rule", "title")} for f in items]


TRIAGE_SHAPE = ('{"order": ["<id>", ...], "duplicates": {"<id>": "<id of the finding it repeats>"}, '
                '"false_positives": {"<id>": "<why it is not a real problem, at least 12 characters>"}}')


# ------------------------------------------------------------------ tracker items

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
        return f"Rotate the {_plain(item.get('rule'), 30) or 'leaked'} credential found in {target}"[:70]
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


def _where(item: dict) -> str:
    parts = [f"scan tool {item['tool']}"]
    if item.get("rule"):
        parts.append(f"rule {item['rule']}")
    if item.get("path"):
        parts.append(f"path {item['path']}" + (f" line {item['line']}" if item.get("line") else ""))
    if item.get("commit"):
        parts.append(f"commit {item['commit']}")
    return ", ".join(parts)


def tracker_entry(item: dict, schedule_name: str, public: bool, owner: str = "") -> dict:
    """A finding as a tracker item the system's next tick creates
    (agentlib/trackeritems.py `requests`): decision-ready (docs/ticket-style.md:
    the six sections, then the details), keyed by the finding (`identity`),
    so it is filed once. A secret is a rotate step for the founders (the
    owner's lane, `needs-owner`: path, rule and commit, never the secret);
    a GitHub setting is the owner's too (only an organisation owner changes
    one); every other finding is a fix a ghost can do, which VECTOR may hand
    on (kind `fix`). A finding in a public repository says so: its fix
    never describes the finding in that repository's issues or commits."""
    target = item.get("target") or "the repository"
    who = f"The scheduled job \"{_plain(schedule_name, 80)}\", in its owners-only digest."
    details = [{"label": "Finding", "text": _where(item)}]
    labels: list[str] = []
    assignee = ""
    if item["kind"] == "secret":
        sections = [
            ("What this is", f"A credential matched the rule {item.get('rule') or 'for credentials'} in the history of {target}. Its value was "
                             "never copied anywhere: the scan kept only where it is."),
            ("Why it matters", "Anyone who can read that history can use it until it is rotated."
                               + (" The repository is public, so treat it as already seen." if public else "")
                               + "\nWho can start it: only your account can issue a replacement for this credential, so it is filed as yours."),
            ("If you accept", "1. Revoke or rotate it at the service that issued it.\n2. Put the new value in the secret store, never in a "
                              "repository.\n3. Say here that it is rotated; a ghost may then take it out of the history."),
            ("If you decline", "It stays valid and readable in the history, and the owners' digest keeps counting it. It is filed only once."),
            ("Size and risk", "Small: a few minutes where it was issued. Whatever used the old value stops until it has the new one."),
            ("Who raised it", who),
        ]
        details.append({"label": "Done when", "text": "the credential is revoked where it was issued and the next scan's finding is marked rotated"})
        labels, assignee = ["needs-owner"], owner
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
            ("What this is", f"The {item['severity']} risk security finding the scan made in {target}, for a ghost to fix."),
            ("Why it matters", f"The scan found it ({item['kind']}); left as it is, the flaw stays open to anyone who can reach that "
                               f"{'service' if item['kind'] in ('web', 'tls') else 'code'}."),
            ("If you accept", "A ghost makes the change and opens a pull request, reviewed like any other. Users see only the fix."),
            ("If you decline", "The flaw stays open and the owners' digest keeps counting it. It is filed only once."),
            ("Size and risk", "Usually small: one upgrade, a rebuild or a few lines. A version bump can break a build, which its checks catch."),
            ("Who raised it", who),
        ]
        if item.get("path") and item["kind"] in ("code", "dependency", "config"):
            details.append({"label": "Files", "text": item["path"]})
        if item.get("fix"):
            details.append({"label": "Starting point", "text": item["fix"]})
        details.append({"label": "Done when", "text": "the next scan no longer reports this finding"})
        details.append({"label": "Kind", "text": "fix; about 20 changed lines"})
        if item["kind"] in ("code", "dependency", "config"):
            details.append({"label": "Repository", "text": str(target).split(":", 1)[0]})
        if public:
            details.append({"label": "Not in scope", "text": "This repository is public: its issues, pull request and commits name the change only, "
                                                             "never the flaw."})
    doc = {"sections": [{"heading": h, "text": t[:2000]} for h, t in sections], "details": [{"label": d["label"], "text": d["text"][:2000]} for d in details]}
    text = "\n\n".join(f"{s['heading']}\n{s['text']}" for s in doc["sections"])
    text += "\n\nDetails for whoever does the work\n" + "\n".join(f"{d['label']}: {d['text']}" for d in doc["details"])
    return {"title": _title(item), "text": text[:8000], "labels": labels, "assignee": assignee, "identity": key_of(item), "doc": doc}


# ------------------------------------------------------------------ the digest and the page

def counts(items: list[dict]) -> dict:
    """{severity: n} and {kind: n} of these findings."""
    by_sev = {s: 0 for s in SEVERITIES}
    by_kind: dict = {}
    for f in items:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    return {"severity": by_sev, "kind": dict(sorted(by_kind.items()))}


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


def digest_text(scan: str, kept: list[dict], dropped: list[str], ran: list[dict], notes: list[str], filed: dict, triaged: str) -> str:
    """The owners-only digest, written by code: what was found by severity
    and kind, what was filed, what did not run, the model's triage notes,
    and the worst findings (a secret by path, rule and commit only)."""
    tally = counts(kept)
    lines = [f"*{triaged}*", "", f"**{len(kept)} finding(s) to act on** from the {scan} scan."
             + (f" The triage set {len(dropped)} aside (below)." if dropped else ""), ""]
    lines += ["| Severity | " + " | ".join(SEVERITIES) + " |", "| --- |" + " --- |" * len(SEVERITIES),
              "| Findings | " + " | ".join(str(tally["severity"][s]) for s in SEVERITIES) + " |", ""]
    if tally["kind"]:
        lines += ["By kind: " + ", ".join(f"{k} {n}" for k, n in tally["kind"].items()) + ".", ""]
    lines += ["## Filed", "",
              f"- Rotate steps for the founders: {filed.get('rotate', 0)} new.",
              f"- Fixes in the tracker: {filed.get('ticket', 0)} new.",
              f"- Filed by an earlier run, not again: {filed.get('before', 0)}.",
              f"- Over this run's limit, for the next run: {filed.get('waiting', 0)}.",
              f"- In this digest and the page only (low and informational): {filed.get('digest', 0)}.", ""]
    missing = did_not_run(ran, notes)
    lines += ["## What did not run", ""] + ([f"- {m}" for m in missing] or ["- Everything ran."]) + [""]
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


def page_note(scan: str, kept: list[dict], ran: list[dict], notes: list[str], filed: dict) -> str:
    """The security Dossier's note (the job's page), by code: counts, what
    went where, what did not run, the worst fixes by title. A secret is
    counted, never placed: where it is goes to the founders alone."""
    tally = counts(kept)
    sev = ", ".join(f"{tally['severity'][s]} {s}" for s in SEVERITIES if tally["severity"][s])
    secrets = sum(1 for f in kept if f["kind"] == "secret")
    out = [f"The last {scan} scan: {len(kept)} finding(s) to act on" + (f" ({sev})." if sev else "."),
           f"New this run: {filed.get('ticket', 0)} fix(es) in the tracker, {filed.get('rotate', 0)} rotate step(s) for the founders."]
    if secrets:
        out.append(f"{secrets} secret(s) found in history: the founders have the rotate steps.")
    missing = did_not_run(ran, notes)
    if missing:
        out.append("Did not run: " + "; ".join(missing[:8]) + ("." if len(missing) <= 8 else f"; and {len(missing) - 8} more."))
    worst = [f for f in kept if f["kind"] != "secret"][:10]
    if worst:
        out += ["", "Worst first:"] + [f"- {f['severity']}: {_title(f)}" for f in worst]
    return "\n".join(out)
