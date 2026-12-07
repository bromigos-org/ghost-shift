#!/usr/bin/env python3
"""The engine's public template: regenerated from the engine, never copied
by hand, and refused when anything private would reach it
(docs/public-tree.md).

    public_tree.py scan DIR [--ref REF]       the privacy check alone, over any tree
    public_tree.py scan DIR --public [--words FILE] [--exclude GLOB ...]
                                              the same check as the public repository's
                                              own CI runs it: the fixed rules and FILE's
                                              lines, no business.yml (it has only examples)
    public_tree.py build --public DIR [--ref REF] [--check] [--no-verify]
                                              regenerate DIR (a checkout of the public
                                              repository) from the engine at REF

`build` takes the engine at a commit (`git archive`, so nothing uncommitted
or untracked here can reach the public tree) and keeps only the paths
ALLOW names and DENY does not. Over that it lays the public repository's
own files (PUBLIC_OWN: its README, INSTALL, licences, its example
business.yml, policy.yml and schedules, its docs/new-business.md), which
are written in the public repository and only checked here. A file in the
public checkout that is neither is removed, so the public tree never keeps
a file the engine dropped. It then proves the result loads (the workflows
put in the form its business.yml's `accounts.source` asks for, then
`scripts/plan.py --check` and `scripts/account_source.py`, as
`scripts/engine.py take` does in a copy) and runs the privacy check over
every file. Nothing is written unless both pass.

The privacy check refuses: this business's own private words
(`public_guard.terms` and `.patterns` in business.yml at REF), its people's
logins and tracker names, `<org>/agents`, issue references into the
control repository, ticket ids of the private trackers, private network
addresses and hosts, the lab's name, Vault paths, e-mail addresses that are
not examples, credential shapes, session links, local paths and binary
files. A credential is reported by where it is, never by its value.

Exit status: 0 clean (with --check: and already in sync); 1 a privacy
finding; 2 bad arguments; 3 with --check, the public tree differs from what
build would write; 4 the built tree does not load. Nothing is written
unless the status is 0. Standard library only.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from agentlib import miniyaml  # noqa: E402

# What of the engine the public tree carries: what a business's copy takes
# (scripts/engine.py ENGINE_DIRS and ENGINE_FILES). `*` stays in one
# directory, `**` crosses them.
ALLOW = (
    ".github/workflows/*.yml",
    "broker/**", "desk/**", "deskview/**", "harness/**", "lead/**", "prompts/**", "scripts/**",
    "sessions/**", "shell/**", "templates/**", "tests/**",
    "docs/*.md", "docs/decisions/README.md", "docs/diagrams/**",
    "THIRD_PARTY_NOTICES.md", ".gitignore", "ghosts/public-index.json",
)
# Never public, even where ALLOW matches: this business's own records, and
# this tool (it holds the rules for this business's private words).
DENY = (
    "tests/test_public_tree.py", "docs/public-tree.md",   # this tool's tests and how this business runs it
    "tests/test_this_business.py",                    # this business's own values (docs/new-business.md)
    "docs/coordination.md", "docs/coordinator-jobs.md",   # this business's own operations
    "docs/events-registry.md",                        # this business's event sources, company by company
    "docs/lab-secrets.md",                            # this business's commands for its lab's secret store
    "docs/diagrams/deploy-topology.*",                # this lab's machines
    "tests/fixtures/ladder/**", "tests/fixtures/meetings/**", "tests/fixtures/owner_lane_*",   # real records
    "tests/test_owner_lane.py",                       # reads the real records above at import
    "**/__pycache__/**", "**.pyc",
)
# The public repository's own files: written there, kept by build, checked
# like the rest. Each replaces the engine's file of the same path.
PUBLIC_OWN = (
    "README.md", "INSTALL.md", "CONTRIBUTING.md", "SECURITY.md", "LICENSE-MIT", "LICENSE-APACHE",
    "business.yml", "policy.yml", "schedules/*.md", "docs/new-business.md",
    ".github/public-words.txt",                       # the words its CI's privacy check takes (scan --public)
)

# --- the privacy check ------------------------------------------------------

# (label, pattern, secret): a secret's match is never printed. These name no
# business: each business's own words come from its business.yml and its
# WORDS file (rules_for).
RULES = (
    ("a private network address", r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])", False),
    ("a shared-address-space (tailnet) address", r"(?<![\d.])100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}(?![\d.])", False),
    # `<service>.<namespace>.svc.cluster.local` is every cluster's, not a network's;
    # `self.local` / `cls.local` is a Python attribute, not a host.
    ("a host of a private network", r"(?<![\w.-])(?!(?:self|cls)\.)(?:[a-z0-9-]+\.)+(?<!cluster\.)(?<!svc\.)(?:local|lan|internal|home\.arpa)\b(?![\w(.-])|\b[\w-]+\.ts\.net\b", False),
    ("a Vault path", r"\b(?:secret|kv)/(?:data|metadata)/[\w.-]+|\bsecret/[\w-]+/[\w-]+/", False),
    ("a session link", r"claude\.ai/code/session_|\bsession_01[A-Za-z0-9]{16,}", False),
    ("a local path", r"/(?:home|Users)/(?!runner/|you/)[a-z][\w-]*/|/mnt/[A-Za-z]\w*/", False),
    # An address at an example domain, or a service's own (a bot's, a
    # calendar's id, the user part of a URL), names nobody.
    ("a person's e-mail address", r"[A-Za-z0-9._%+-]+@(?![\w.-]*\b(?:example|invalid|test|localhost)\b)(?!(?:anthropic\.com|github\.com|users\.noreply\.github\.com|openai\.com|opencode\.ai|group\.calendar\.google\.com|[\w.-]*googleapis\.com|[\w.-]*linear\.app)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b", False),
    ("a person's GitHub no-reply address", r"\b\d+\+[\w-]+@users\.noreply\.github\.com\b", False),
    ("a private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", True),
    ("a token-like string (GitHub)", r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}", True),
    ("a token-like string (Anthropic)", r"\bsk-ant-[A-Za-z0-9_-]{20,}", True),
    ("a token-like string (API key)", r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}|\b(?:sk|rk)_live_[A-Za-z0-9]{16,}", True),
    ("a token-like string (Google)", r"\bAIza[0-9A-Za-z_-]{35}\b", True),
    # AWS's documented example key ends in EXAMPLE.
    ("a token-like string (AWS)", r"\b(?:AKIA|ASIA)(?![A-Z0-9]{9}EXAMPLE\b)[A-Z0-9]{16}\b", True),
    ("a token-like string (Slack)", r"\bxox[abpsr]-[A-Za-z0-9-]{10,}", True),
    ("a token-like string (npm)", r"\bnpm_[A-Za-z0-9]{36}\b", True),
    ("a token-like string (Vault)", r"\bhv[sbr]\.[A-Za-z0-9_-]{20,}", True),
    ("a token-like string (JWT)", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", True),
)

# A business's further private words, one regular expression a line (`#`
# starts a comment): the other companies, its lab and machines, local
# paths, other trackers' keys. A business's own file (data/ is never
# copied and never public).
WORDS = "data/public-words.txt"


def _term(term: str) -> re.Pattern:
    """A word or phrase, any case, from the start of a word: stricter than
    agentlib/publicguard.py, so `name` also finds `nameinc` and `name.ai`."""
    parts = [re.escape(part) for part in term.split()]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s_-]?".join(parts), re.IGNORECASE)


def _keys(block) -> list[str]:
    return [k for k in block if isinstance(k, str)] if isinstance(block, dict) else []


def rules_for(business_text: str, words_text: str = "", words_label: str = "") -> list[tuple[str, re.Pattern, bool]]:
    """The fixed rules, plus this business's own: its public guard's terms
    and patterns, its people's logins and tracker names, its control
    repository by name (`org/name`, `name#12`, "the name repository"), its
    trackers' item keys (`KEY-12`) from business.yml, and the lines of its
    WORDS file. Labels say where a rule came from, never its words."""
    out = [(label, re.compile(pattern), secret) for label, pattern, secret in RULES]
    data = miniyaml.loads(business_text) if business_text else {}
    guard = data.get("public_guard") or {}
    for number, term in enumerate(guard.get("terms") or []):
        out.append((f"a private term (business.yml public_guard.terms[{number}])", _term(str(term)), False))
    for number, pattern in enumerate(guard.get("patterns") or []):
        out.append((f"a private term (business.yml public_guard.patterns[{number}])", re.compile(str(pattern)), False))
    org, control = data.get("org"), data.get("control_repo")
    if isinstance(control, str) and control:
        name = re.escape(control)
        refs = [rf"(?<![\w.-]){name}#\d+\b", rf"\b{name} (?:repo|repository)\b", rf"\bcontrol_repo:\s*[\"']?{name}\b"]
        if isinstance(org, str) and org:
            refs.append(rf"(?<![\w.-]){re.escape(org)}/{name}(?![\w.-])")
        out.append(("the control repository's name (business.yml org / control_repo)", re.compile("(?i)" + "|".join(refs)), False))
    tickets = data.get("tickets") or {}
    keys = _keys((tickets.get("plane") or {}).get("projects")) + _keys((tickets.get("linear") or {}).get("teams"))
    hub = data.get("hub") or {}
    keys += [hub["project"]] if isinstance(hub.get("project"), str) else []
    if keys:
        out.append(("a tracker item's key (business.yml tickets)", re.compile(r"\b(?:" + "|".join(re.escape(k) for k in sorted(set(keys))) + r")-\d+\b"), False))
    people = set(data.get("allowed_actors") or [])
    for login, names in (data.get("people") or {}).items():
        people.add(login)
        if isinstance(names, dict):
            people.update(str(v) for v in names.values() if isinstance(v, str))
    for name in sorted(p for p in people if isinstance(p, str) and len(p) >= 3):
        out.append(("a person's login or name (business.yml allowed_actors / people)", _term(name), False))
    for number, line in enumerate(words_text.splitlines(), 1):
        pattern = re.sub(r"\s+#.*$", "", line).strip()
        if pattern and not pattern.startswith("#"):
            out.append((f"a private word ({words_label or WORDS} line {number})", re.compile(pattern), False))
    return out


def scan_text(path: str, text: str, rules) -> list[dict]:
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        for label, pattern, secret in rules:
            match = pattern.search(line)
            if match:
                found.append({"path": path, "line": number, "what": label, "match": "" if secret else match.group(0)[:80]})
    return found


def scan_files(files: dict, rules) -> list[dict]:
    """files: path -> bytes. A file that is not text is a finding of its
    own: nothing binary reaches the public tree unread."""
    found = []
    for path in sorted(files):
        data = files[path]
        if path.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".pyc", ".pdf")) or b"\0" in data[:8192]:
            found.append({"path": path, "line": 0, "what": "a binary file (not checked, never published)", "match": ""})
            continue
        found.extend(scan_text(path, data.decode("utf-8", errors="replace"), rules))
    return found


def read_tree(root: str) -> dict:
    files = {}
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in names:
            full = os.path.join(directory, name)
            if os.path.islink(full) or name == ".git":   # a worktree's pointer to its repository
                continue
            with open(full, "rb") as handle:
                files[os.path.relpath(full, root).replace(os.sep, "/")] = handle.read()
    return files


def render(found: list[dict]) -> str:
    return "\n".join(f"{f['path']}:{f['line']}: {f['what']}" + (f" ({f['match']})" if f["match"] else "") for f in found)


# --- the build --------------------------------------------------------------

def _glob(glob: str) -> re.Pattern:
    """`*` and `?` within one directory, `**` across directories."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"\Z")


def _match(path: str, globs) -> bool:
    return any(_glob(glob).match(path) for glob in globs)


def engine_selected(path: str) -> bool:
    return _match(path, ALLOW) and not _match(path, DENY) and not _match(path, PUBLIC_OWN)


def _read(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def export(ref: str, into: str, repo: str = ROOT) -> None:
    """The engine at `ref`, as committed (never the working tree)."""
    data = subprocess.run(["git", "-C", repo, "archive", "--format=tar", ref], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        try:
            tar.extractall(into, filter="data")
        except TypeError:   # a Python without extraction filters; the archive is this repository's own
            tar.extractall(into)


def verify(tree: dict) -> tuple[dict, list[dict]]:
    """The tree written out, put in its business.yml's form and loaded, as
    `scripts/engine.py take` checks a copy: (the tree after the form, one
    entry per check that failed)."""
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        write(tmp, tree, {"add": sorted(tree), "change": [], "remove": []})
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_"))}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for name, argv in (("workflows in the form accounts.source asks for", ["scripts/account_source.py", "--write"]),
                           ("plan --check", ["scripts/plan.py", "--check"]),
                           ("workflows match accounts.source", ["scripts/account_source.py"])):
            try:
                done = subprocess.run([sys.executable, *argv], cwd=tmp, capture_output=True, text=True, timeout=300, env=env)
                ok, said = done.returncode == 0, (done.stdout + done.stderr).strip()[-600:]
            except (OSError, subprocess.TimeoutExpired) as error:
                ok, said = False, type(error).__name__
            if not ok:
                failed.append({"check": name, "said": said})
                break
        # The form rewrites files the tree has; nothing a check left behind is kept.
        return {path: data for path, data in read_tree(tmp).items() if path in tree}, failed


def build(ref: str, public: str, repo: str = ROOT, check_load: bool = True) -> dict:
    """What the public tree should hold, and why it may not be written:
    {"tree": path -> bytes, "found": privacy findings, "failed": checks that
    failed, "change": {"add", "change", "remove"} against `public` now}."""
    with tempfile.TemporaryDirectory() as tmp:
        export(ref, tmp, repo)
        business_text, words_text = (_read(os.path.join(tmp, name)) for name in ("business.yml", WORDS))
        tree = {path: data for path, data in read_tree(tmp).items() if engine_selected(path)}
    current = read_tree(public) if os.path.isdir(public) else {}
    for path, data in current.items():
        if _match(path, PUBLIC_OWN):
            tree[path] = data
    failed = []
    if check_load:
        tree, failed = verify(tree)
    found = scan_files(tree, rules_for(business_text, words_text))
    change = {
        "add": sorted(p for p in tree if p not in current),
        "change": sorted(p for p in tree if p in current and current[p] != tree[p]),
        "remove": sorted(p for p in current if p not in tree),
    }
    return {"tree": tree, "found": found, "failed": failed, "change": change}


def write(public: str, tree: dict, change: dict) -> None:
    for path in change["remove"]:
        os.remove(os.path.join(public, path))
    for path in change["add"] + change["change"]:
        full = os.path.join(public, path)
        os.makedirs(os.path.dirname(full) or public, exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(tree[path])
        if tree[path].startswith(b"#!"):
            os.chmod(full, 0o755)
    for directory, _dirs, _names in os.walk(public, topdown=False):
        if ".git" not in os.path.relpath(directory, public).split(os.sep) and directory != public and not os.listdir(directory):
            os.rmdir(directory)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate the engine's public template, and refuse anything private.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    scan = sub.add_parser("scan", help="the privacy check over a directory")
    scan.add_argument("dir")
    scan.add_argument("--ref", default="HEAD", help="the engine commit whose business.yml names the private words")
    scan.add_argument("--public", action="store_true",
                      help="as the public repository's CI: the fixed rules and --words only, not business.yml")
    scan.add_argument("--words", help="with --public: a file of further patterns, one regular expression per line")
    scan.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                      help="leave out paths matching GLOB (`**` across directories), e.g. a folder that moved out")
    make = sub.add_parser("build", help="regenerate the public tree from the engine")
    make.add_argument("--public", required=True, help="a checkout of the public repository (or an empty directory)")
    make.add_argument("--ref", default="origin/main")
    make.add_argument("--repo", default=ROOT, help=argparse.SUPPRESS)   # the engine checkout to export from (tests)
    make.add_argument("--check", action="store_true", help="change nothing; exit 3 when the public tree is not in sync")
    make.add_argument("--no-verify", action="store_true", help="skip loading the built tree (the privacy check still runs)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit:
        return 2 if exit.code else 0
    if args.cmd == "scan":
        if not os.path.isdir(args.dir):
            print(f"public_tree: {args.dir} is not a directory", file=sys.stderr)
            return 2
        if args.words and not args.public:
            print("public_tree: --words goes with --public", file=sys.stderr)
            return 2
        if args.public:
            business, words = "", ""
            if args.words:
                try:
                    with open(args.words, encoding="utf-8") as handle:
                        words = handle.read()
                except OSError as error:
                    print(f"public_tree: {args.words}: {error.strerror}", file=sys.stderr)
                    return 2
        else:
            business, words = (subprocess.run(["git", "-C", ROOT, "show", f"{args.ref}:{name}"], capture_output=True, text=True).stdout for name in ("business.yml", WORDS))
        tree = {path: data for path, data in read_tree(args.dir).items() if not _match(path, args.exclude)}
        found = scan_files(tree, rules_for(business, words, words_label=args.words if args.public else WORDS))
        if found:
            print(render(found))
            print(f"public_tree: {len(found)} finding(s); this tree may not be published", file=sys.stderr)
            return 1
        print("public_tree: nothing private found")
        return 0
    out = build(args.ref, args.public, repo=args.repo, check_load=not args.no_verify)
    tree, found, failed, change = out["tree"], out["found"], out["failed"], out["change"]
    if found:
        print(render(found))
        print(f"public_tree: {len(found)} finding(s) in {len({f['path'] for f in found})} file(s); nothing written", file=sys.stderr)
        return 1
    if failed:
        for fail in failed:
            print(f"{fail['check']}: failed\n{fail['said']}")
        print("public_tree: the built tree does not load; nothing written", file=sys.stderr)
        return 4
    for kind in ("add", "change", "remove"):
        for path in change[kind]:
            print(f"{kind:6} {path}")
    if args.check:
        if any(change.values()):
            print("public_tree: the public tree is not in sync with the engine", file=sys.stderr)
            return 3
        print("public_tree: in sync, nothing private found")
        return 0
    write(args.public, tree, change)
    print(f"public_tree: {len(tree)} files, {sum(len(v) for v in change.values())} changed; nothing private found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
