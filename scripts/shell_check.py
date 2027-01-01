#!/usr/bin/env python3
"""What a ghost's shell can really do: try each kind of work once and say
works, refused or missing, with the short reason
(docs/how-it-works.md, "What a ticket needs of its lane").

    python3 scripts/shell_check.py            -> a table
    python3 scripts/shell_check.py --json     -> the same rows as JSON
    python3 scripts/shell_check.py --timeout 5

It tries, each with a short time limit: five ordinary public pages; one small
package from npm, PyPI and crates.io; one small public GitHub release file;
whether docker or podman exists and can run a container; whether /dev/kvm and
/dev/dri exist; whether a GPU answers; the tools a ticket most often needs;
and the memory, processors and disk the shell has.

  * `works`: it did what was asked;
  * `refused`: it is there but said no (the egress proxy's 403, a container
    runtime that cannot start one, a tool that errs);
  * `missing`: it is not there at all (no such tool, no such device).

It never fails as a whole: a check that raises is a `refused` row with the
error's kind, and the script exits 0.

It prints no environment value, token or file content. A reason is always the
script's own words: an exit code, an HTTP status with its standard phrase, an
error's kind, a version number, and a category from the fixed lists below;
never a tool's output, a server's words or an error's message. As a second
guard every reason is scrubbed of environment values, short and reformatted
ones too (scrub, below).

It only ever asks the public addresses written below, and judges every
redirect hop the same way before it is asked: a host that names a local or
private network, an address that is a number, or anything but https is never
asked. urllib never follows a redirect by itself here (build_opener); fetch
follows at most MAX_REDIRECTS, one hop at a time.

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import errno
import http
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 10            # seconds, for each page, download and command
CONTAINER_TIMEOUT = 90  # a first container run may pull its image
REASON_CHARS = 100
MAX_BYTES = 2 * 1024 * 1024  # a download is read this far and no further
MAX_REDIRECTS = 5
SHORT_VALUE = 4  # environment values this long and longer are blanked (shorter: SHLVL=1, CI=yes)

WORKS, REFUSED, MISSING = "works", "refused", "missing"

PAGES = (
    ("page example.com", "https://example.com/"),
    ("page docs.github.com", "https://docs.github.com/en"),
    ("page developer.mozilla.org", "https://developer.mozilla.org/en-US/"),
    ("page kubernetes.io", "https://kubernetes.io/"),
    ("page en.wikipedia.org", "https://en.wikipedia.org/wiki/Main_Page"),
)

# One small file from each registry: the file a package manager itself would download.
DOWNLOADS = (
    ("npm package (left-pad)", "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"),
    ("PyPI package (six)", "https://files.pythonhosted.org/packages/source/s/six/six-1.16.0.tar.gz"),
    ("crates.io crate (itoa)", "https://static.crates.io/crates/itoa/itoa-1.0.11.crate"),
    ("GitHub release file (cli/cli)", "https://github.com/cli/cli/releases/download/v2.40.0/gh_2.40.0_checksums.txt"),
)

# name -> the command that prints its version (its first line is the reason).
TOOLS = (
    ("git", ["git", "--version"]),
    ("node", ["node", "--version"]),
    ("go", ["go", "version"]),
    ("cargo", ["cargo", "--version"]),
    ("flutter", ["flutter", "--version", "--suppress-analytics"]),
    ("java", ["java", "-version"]),
    ("gradle", ["gradle", "--version", "--quiet"]),
    ("blender", ["blender", "--version"]),
    ("ffmpeg", ["ffmpeg", "-version"]),
    ("helm", ["helm", "version", "--short"]),
    ("kubectl", ["kubectl", "version", "--client"]),
)

DEVICES = ("/dev/kvm", "/dev/dri")

PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localdomain", ".svc", ".cluster.local", ".arpa")


def public_host(url: str) -> bool:
    """True only for an https address whose host is a public name: never a
    number, never a name of a local or private network."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or "." not in host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return not host.endswith(PRIVATE_SUFFIXES) and host != "localhost"


def _forms(value: str) -> set:
    """The ways a value can show up in a line: as it is, with its whitespace
    collapsed (as the line's is), URL-quoted, and base64-encoded."""
    forms = {value, " ".join(value.split())}
    forms |= {urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), urllib.parse.quote(value)}
    raw = value.encode("utf-8", "surrogateescape")
    for encoded in (base64.b64encode(raw), base64.urlsafe_b64encode(raw)):
        text = encoded.decode("ascii")
        forms |= {text, text.rstrip("=")}
    return {form for form in forms if len(form) >= SHORT_VALUE}


def scrub(text: str, environ=None) -> str:
    """One short line, with any environment value in it blanked, before the line
    is cut: in any case, whitespace-collapsed, URL-quoted or base64. A value of
    fewer than 8 characters is blanked only where it stands as a whole word, so
    that a short common value does not garble the words around it."""
    environ = os.environ if environ is None else environ
    line = " ".join(str(text).split())
    forms = set()
    for value in environ.values():
        if len(value.strip()) >= SHORT_VALUE:
            forms |= _forms(value)
    for form in sorted(forms, key=len, reverse=True):
        pattern = re.escape(form)
        if len(form) < 8:
            pattern = rf"(?<![0-9A-Za-z]){pattern}(?![0-9A-Za-z])"
        line = re.sub(pattern, "[env]", line, flags=re.IGNORECASE)
    return line if len(line) <= REASON_CHARS else line[:REASON_CHARS - 3] + "..."


def row(check: str, result: str, reason: str) -> dict:
    return {"check": check, "result": result, "reason": scrub(reason)}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows no redirect by itself: a 3xx comes back as an HTTPError
    (http_error_302 gets None, so HTTPDefaultErrorHandler raises it) and fetch
    judges the next hop before it asks it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def build_opener(*handlers):
    return urllib.request.build_opener(NoRedirect(), *handlers)


_OPENER = build_opener()


def _urlopen(request, timeout):
    return _OPENER.open(request, timeout=timeout)


REDIRECTS = (301, 302, 303, 307, 308)


def status_words(code: int) -> str:
    """An HTTP status with its standard phrase, never the server's own."""
    try:
        return f"HTTP {code} {http.HTTPStatus(code).phrase}"
    except ValueError:
        return f"HTTP {code}"


TUNNEL = re.compile(r"Tunnel connection failed: (\d{3})\b")


def _errno_words(error: OSError) -> str:
    name = errno.errorcode.get(error.errno) if isinstance(error.errno, int) else None
    return f"{type(error).__name__} ({name})" if name else type(error).__name__


def network_words(error) -> str:
    """What went wrong below HTTP, by kind: never the error's own message, which
    can hold an address, a path or a proxy's words."""
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "timed out"
    if isinstance(error, socket.gaierror):
        return "name does not resolve"
    if isinstance(error, ConnectionRefusedError):
        return "connection refused"
    if isinstance(error, ConnectionResetError):
        return "connection reset"
    if isinstance(error, ssl.SSLCertVerificationError):
        return "TLS certificate not trusted"
    if isinstance(error, ssl.SSLError):
        return "TLS error"
    if isinstance(error, OSError):
        # http.client's CONNECT: OSError("Tunnel connection failed: 403 Forbidden") (http/client.py, _tunnel).
        tunnel = TUNNEL.match(str(error))
        if tunnel:
            return f"proxy refused the tunnel: {status_words(int(tunnel.group(1)))}"
        return _errno_words(error)
    return type(error).__name__


def fetch(name: str, url: str, timeout: float, opener=_urlopen) -> dict:
    """GET one public address, following at most MAX_REDIRECTS, each hop judged
    by public_host before it is asked. urllib raises HTTPError for a status of
    300 and up here (no redirect is followed for it), and URLError for anything
    below HTTP: a refused connection, a name that does not resolve, or the
    proxy's own no at the CONNECT."""
    if not public_host(url):
        return row(name, REFUSED, "not asked: not a public https address")
    hops = 0
    while True:
        request = urllib.request.Request(url, headers={"User-Agent": "shell-check/1 (+agents)"})
        try:
            with opener(request, timeout) as answer:
                landed = answer.geturl() if hasattr(answer, "geturl") else url
                if landed != url and not public_host(landed):
                    return row(name, REFUSED, "ended on a non-public address")
                size = len(answer.read(MAX_BYTES))
                after = f" after {hops} redirect{'s' if hops != 1 else ''}" if hops else ""
                return row(name, WORKS, f"HTTP {answer.status}, {size} bytes{after}")
        except urllib.error.HTTPError as error:
            with error:
                if error.code not in REDIRECTS:
                    said = status_words(error.code)
                    if (error.headers.get("x-egress-decision") or "").strip().lower() == "deny":
                        said += ", egress proxy said deny"
                    return row(name, REFUSED, said)
                location = error.headers.get("location")
            if not location:
                return row(name, REFUSED, f"HTTP {error.code} without a location")
            if hops >= MAX_REDIRECTS:
                return row(name, REFUSED, f"more than {MAX_REDIRECTS} redirects")
            url = urllib.parse.urljoin(url, location.strip())
            if not public_host(url):
                return row(name, REFUSED, f"HTTP {error.code}, not followed: redirect to a non-public address")
            hops += 1
        except urllib.error.URLError as error:
            return row(name, REFUSED, network_words(error.reason))
        except OSError as error:
            return row(name, REFUSED, network_words(error))


def _run(argv, timeout):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


VERSION = re.compile(r"(?<![\d.])(\d+(?:\.\d+)+)")

# What a failing tool's output may be reduced to: a fixed category in the
# script's own words, matched on the lowercased output. Its text is never shown.
CATEGORIES = (
    ("cannot connect to the docker daemon", "no docker daemon"),
    ("is the docker daemon running", "no docker daemon"),
    ("pull access denied", "image not available"),
    ("manifest unknown", "image not available"),
    ("image not known", "image not available"),
    ("unauthorized", "registry refused"),
    ("permission denied", "permission denied"),
    ("operation not permitted", "operation not permitted"),
    ("no space left", "no space left on device"),
    ("newuidmap", "no user namespaces"),
    ("user namespace", "no user namespaces"),
    ("temporary failure in name resolution", "name does not resolve"),
    ("could not resolve", "name does not resolve"),
    ("connection refused", "connection refused"),
    ("timed out", "timed out"),
    ("timeout", "timed out"),
)


def version(done) -> str:
    """The first version number a tool printed, and nothing else of its output."""
    for text in (done.stdout or "", done.stderr or ""):
        found = VERSION.search(text)
        if found:
            return f"version {found.group(1)}"
    return "answered (exit 0)"


def category(done) -> str:
    text = f"{done.stdout or ''}\n{done.stderr or ''}".lower()
    for needle, words in CATEGORIES:
        if needle in text:
            return f" ({words})"
    return ""


def command(name: str, argv: list, timeout: float, which=shutil.which, run=_run, answered=version) -> dict:
    """A tool: missing when it is not on PATH (or what is there answers 127,
    "command not found"), works when its version command answers with 0 (the
    reason is what `answered` makes of its output: by default its version
    number alone), refused when it errs otherwise or takes too long."""
    if not which(argv[0]):
        return row(name, MISSING, "not on PATH")
    try:
        done = run(argv, timeout)
    except subprocess.TimeoutExpired:
        return row(name, REFUSED, f"no answer in {timeout:g}s")
    except OSError as error:
        return row(name, REFUSED, _errno_words(error))
    if done.returncode == 127:  # the shell's "command not found": a wrapper on PATH with nothing behind it
        return row(name, MISSING, "exit 127 (command not found)")
    if done.returncode != 0:
        return row(name, REFUSED, f"exit {done.returncode}{category(done)}")
    return row(name, WORKS, answered(done))


def containers(timeout: float, which=shutil.which, run=_run) -> list:
    """docker and podman: each one present is asked to run a container."""
    rows = []
    for tool in ("docker", "podman"):
        if not which(tool):
            rows.append(row(f"containers ({tool})", MISSING, "not on PATH"))
            continue
        probe = command(f"containers ({tool})", [tool, "run", "--rm", "docker.io/library/busybox:1.36", "true"],
                        max(timeout, CONTAINER_TIMEOUT), which, run)
        if probe["result"] == WORKS:
            probe["reason"] = "ran a busybox container"
        rows.append(probe)
    return rows


def devices(exists=os.path.exists) -> list:
    return [row(f"device {path}", WORKS if exists(path) else MISSING, "present" if exists(path) else "absent") for path in DEVICES]


GPU_LINE = re.compile(r"^GPU \d+:", re.MULTILINE)


def _gpus(done) -> str:
    """How many GPUs nvidia-smi -L listed; its lines themselves carry each GPU's UUID."""
    count = len(GPU_LINE.findall(done.stdout or ""))
    return f"answered, {count} GPU{'s' if count != 1 else ''}" if count else "answered (exit 0)"


def gpu(timeout: float, which=shutil.which, run=_run) -> dict:
    """The first GPU tool on PATH is asked to list its GPUs."""
    for argv in (["nvidia-smi", "-L"], ["rocm-smi", "--showproductname"], ["vulkaninfo", "--summary"]):
        if which(argv[0]):
            found = command("GPU", argv, timeout, which, run,
                            answered=_gpus if argv[0] == "nvidia-smi" else lambda done: "answered (exit 0)")
            found["reason"] = f"{argv[0]}: {found['reason']}"
            return found
    return row("GPU", MISSING, "no nvidia-smi, rocm-smi or vulkaninfo on PATH")


def _meminfo() -> str:
    with open("/proc/meminfo", encoding="ascii") as handle:
        return handle.read()


def resources(meminfo=_meminfo, cpus=None, disk=shutil.disk_usage, where=".") -> list:
    rows = []
    try:
        fields = {}
        for line in meminfo().splitlines():
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
        kib = int(fields["MemAvailable"].split()[0])
        total = int(fields["MemTotal"].split()[0])
        rows.append(row("memory", WORKS, f"{kib / 1048576:.1f} GiB free of {total / 1048576:.1f} GiB"))
    except (OSError, KeyError, ValueError, IndexError) as error:
        rows.append(row("memory", MISSING, f"unreadable ({type(error).__name__})"))
    try:
        count = cpus() if cpus else len(os.sched_getaffinity(0))
        rows.append(row("processors", WORKS, f"{count} usable"))
    except (OSError, AttributeError) as error:
        rows.append(row("processors", MISSING, f"unreadable ({type(error).__name__})"))
    try:
        usage = disk(where)
        rows.append(row("disk (here)", WORKS, f"{usage.free / 1073741824:.1f} GiB free of {usage.total / 1073741824:.1f} GiB"))
    except OSError as error:
        rows.append(row("disk (here)", MISSING, f"unreadable ({type(error).__name__})"))
    return rows


def guarded(name: str, check) -> list:
    """One check's rows; a check that raises is one refused row, never the end."""
    try:
        found = check()
        return found if isinstance(found, list) else [found]
    except Exception as error:  # noqa: BLE001 -- a broken check is a result, the rest still run
        return [row(name, REFUSED, f"the check itself failed: {type(error).__name__}")]


def run_all(timeout: float = TIMEOUT, opener=_urlopen, which=shutil.which, run=_run, exists=os.path.exists,
            meminfo=_meminfo, cpus=None, disk=shutil.disk_usage) -> list:
    rows = []
    for name, url in PAGES + DOWNLOADS:
        rows += guarded(name, lambda name=name, url=url: fetch(name, url, timeout, opener))
    rows += guarded("containers", lambda: containers(timeout, which, run))
    rows += guarded("devices", lambda: devices(exists))
    rows += guarded("GPU", lambda: gpu(timeout, which, run))
    for name, argv in TOOLS:
        rows += guarded(name, lambda name=name, argv=argv: command(name, argv, timeout, which, run))
    rows += guarded("resources", lambda: resources(meminfo, cpus, disk))
    return rows


def table(rows: list) -> str:
    width = max([len("check")] + [len(r["check"]) for r in rows])
    lines = [f"{'check':<{width}}  {'result':<7}  reason", f"{'-' * width}  {'-' * 7}  {'-' * 6}"]
    lines += [f"{r['check']:<{width}}  {r['result']:<7}  {r['reason']}" for r in rows]
    counts = {kind: sum(r["result"] == kind for r in rows) for kind in (WORKS, REFUSED, MISSING)}
    lines.append(f"\n{counts[WORKS]} works, {counts[REFUSED]} refused, {counts[MISSING]} missing")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="What this shell can really do: works, refused or missing.")
    parser.add_argument("--json", action="store_true", help="print the rows as JSON")
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help=f"seconds for each try (default {TIMEOUT})")
    args = parser.parse_args(argv)
    rows = run_all(timeout=args.timeout)
    print(json.dumps(rows, indent=2) if args.json else table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
