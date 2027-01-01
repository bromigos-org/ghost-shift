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
every file. Nothing is written unless both pass. Before that it scrubs
the engine's files of the two private names they cite as a matter of
course: tracker keys (a bracketed citation goes; `KEY-12` otherwise
becomes `ticket 12`) and the control repository's name (the public
business.yml's instead). The store's applied migrations whose comments
carry private words (SANITIZED_MIGRATIONS) are also published as sanitized
copies in `store_migrations/`: the same SQL, scrubbed comments, and the
originals here never edited or allowlisted.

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
import hashlib
import io
import json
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
    "THIRD_PARTY_NOTICES.md", ".gitignore", "ghosts/cast.json", "ghosts/legacy-callsigns.json", "ghost.lock.json",
)
# Never public, even where ALLOW matches: this business's own records, and
# this tool (it holds the rules for this business's private words).
DENY = (
    "tests/test_public_tree.py", "tests/test_public_template_assets.py", "docs/public-tree.md",
    "scripts/template_sync.py", "tests/test_template_sync.py",   # this business's check of its template (its Makefile isn't published)
    "scripts/agentlib/gptaloneorg.py",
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
    "desk.yml",                                       # its example desk, for test_desk
    "docs/first-session.md", "tests/test_first_session_guide.py",
                                                      # a pointer to the ghost harness's own guide, and its test
    "docs/loop-guard-benchmark.md",                   # the loop guard's benchmark protocol (its README links it)
    ".github/workflows/public-release.yml", "scripts/public_release.py", "tests/test_public_release.py",
                                                      # its release, on GitHub's runner: never the engine's
    ".engine-business",                               # lists its release as its own (build adds any line it lacks),
                                                      # so the engine's workflow tests hold it to no engine form
)
# The public repository's release (PUBLIC_OWN): the lines build makes sure its
# `.engine-business` has, so a copy taken from it never takes them.
PUBLIC_RELEASE = (".github/workflows/public-release.yml", "scripts/public_release.py", "tests/test_public_release.py")
# Made by build in the public tree, never written by hand: the binary files of
# BINARIES the tree holds, for its CI's privacy check (`scan --public --binaries`).
PUBLIC_BINARIES = ".github/public-binaries.txt"
# The session store's applied migrations whose comments carry private words.
# The store checks each applied file's sha256 (sessions/sessions.py `migrate`),
# so the originals here are never edited and never allowlisted: build makes a
# sanitized copy of each in STORE_MIGRATIONS, whose SQL is the original's, only
# its comments scrubbed, and refuses when the scrub would touch the SQL itself.
STORE_MIGRATIONS = "store_migrations"
STORE_MIGRATIONS_FROM = "sessions/migrations"
# The store's code: an export that has it is the engine with its store, so its
# migrations must all be there; only an export without the store at all (one
# narrowed to other folders) gets no copies.
STORE_CODE = "sessions/sessions.py"
SANITIZED_MIGRATIONS = (
    "001_init.sql", "035_page_tracker_link.sql", "041_schedule_audience.sql", "047_digest_keep_until.sql",
    "050_line_member.sql", "053_signed_orders.sql", "062_step_diff.sql",
)
STORE_MIGRATIONS_README = """# Store migrations, sanitized

Copies of the session store's migrations (`sessions/migrations/`) whose comments
named the engine's original business. Each holds the same SQL as the store's
file of the same name, byte for byte; only words inside its `--` and `/* */`
comments differ. Made by the engine's public build (`scripts/public_tree.py`),
never written by hand.
"""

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
    ("a Vault path", r"\b(?:secret|kv)/(?:data|metadata)/(?!fleet/)[\w.-]+|\bsecret/(?!fleet/|data/|metadata/)[\w-]+/[\w-]+/", False),
    ("a session link", r"claude\.ai/code/session_|\bsession_01[A-Za-z0-9]{16,}", False),
    ("a local path", r"/(?:home|Users)/(?!runner/|you/)[a-z][\w-]*/|/mnt/[A-Za-z]\w*/", False),
    # An address at an example domain, or a service's own (a bot's, a
    # calendar's id, the user part of a URL), names nobody.
    # Google's own service agents (`...@system.gserviceaccount.com`: Gmail's and
    # Meet's push senders) are the same for every project, so name nobody either.
    ("a person's e-mail address", r"(?<![A-Za-z0-9._%+-])(?![\w.-]*(?:noreply|billing)[\w.-]*@google\.com\b|noreply@stripe\.com\b|[\w.-]+@system\.gserviceaccount\.com\b)[A-Za-z0-9._%+-]+@(?![\w.-]*\.(?:json|js|tgz)\b)(?![\w.-]*\b(?i:example|invalid|test|localhost)\b)(?!(?:anthropic\.com|github\.com|users\.noreply\.github\.com|openai\.com|opencode\.ai|group\.calendar\.google\.com|[\w.-]*googleapis\.com|[\w.-]*linear\.app)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b", False),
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
BINARIES = "data/public-binaries.txt"   # binary files someone looked at (`SHA256  PATH`)
REPLACE = "data/public-replace.txt"   # this business's own replacements for the build's scrub (`PATTERN => TEXT`)


def _term(term: str) -> re.Pattern:
    """A word or phrase, any case, from the start of a word: stricter than
    agentlib/publicguard.py, so `name` also finds `nameinc` and `name.ai`."""
    parts = [re.escape(part) for part in term.split()]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[\s_-]?".join(parts), re.IGNORECASE)


def _keys(block) -> list[str]:
    return [k for k in block if isinstance(k, str)] if isinstance(block, dict) else []


def tracker_keys(data: dict) -> list[str]:
    """The item keys of this business's trackers (`KEY` of `KEY-12`)."""
    tickets = data.get("tickets") or {}
    keys = _keys((tickets.get("plane") or {}).get("projects")) + _keys((tickets.get("linear") or {}).get("teams"))
    hub = data.get("hub") or {}
    keys += [hub["project"]] if isinstance(hub.get("project"), str) else []
    return sorted(set(keys))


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
    keys = tracker_keys(data)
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


def reviewed_binaries(text: str) -> set[tuple[str, str]]:
    """The lines of BINARIES: `SHA256  PATH`, a binary file someone looked at."""
    out = set()
    for line in text.splitlines():
        parts = re.sub(r"\s+#.*$", "", line).split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            out.add((parts[0], parts[1]))
    return out


def public_binaries(binaries_text: str, tree: dict) -> bytes:
    """PUBLIC_BINARIES: the lines of BINARIES (`SHA256  PATH  # what it is`)
    whose path the tree holds with those very bytes, so the public
    repository's own check knows what someone looked at. Nothing else of
    BINARIES is published."""
    lines = ["# Binary files someone looked at before they were published: `SHA256  PATH  # what it is`.",
             "# Made by the engine's public build (scripts/public_tree.py); its CI's privacy check takes it",
             "# (scan --public --binaries). A file whose bytes differ is refused."]
    for line in binaries_text.splitlines():
        parts = re.sub(r"\s+#.*$", "", line).split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]) and parts[1] in tree \
                and hashlib.sha256(tree[parts[1]]).hexdigest() == parts[0]:
            lines.append(line.strip())
    return ("\n".join(lines) + "\n").encode("utf-8")


def engine_business(current: bytes) -> bytes:
    """The public repository's `.engine-business`: its own lines as they are,
    and each of PUBLIC_RELEASE it lacks."""
    text = current.decode("utf-8", "replace")
    listed = {line.strip() for line in text.splitlines()}
    missing = [path for path in PUBLIC_RELEASE if path not in listed]
    if not missing:
        return current
    head = text if text else "# The public repository's own files inside the engine's directories (its release):\n# a copy taken from it never takes them (scripts/engine.py).\n"
    return (head + ("" if head.endswith("\n") else "\n") + "".join(path + "\n" for path in missing)).encode("utf-8")


def scan_files(files: dict, rules, reviewed: set = frozenset()) -> list[dict]:
    """files: path -> bytes. A file that is not text is a finding of its
    own, unless `reviewed` (BINARIES) names its path and these very bytes:
    nothing binary reaches the public tree unread."""
    found = []
    for path in sorted(files):
        data = files[path]
        if (hashlib.sha256(data).hexdigest(), path) in reviewed:
            continue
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
        # The public repository's own workflows (its release) are its own, as a
        # business's `.engine-business` lists them: not held to the engine's forms.
        own = [path for path in sorted(tree) if path.startswith(".github/workflows/") and _match(path, PUBLIC_OWN)]
        if own:
            listed = tree.get(".engine-business", b"").decode("utf-8", "replace")
            with open(os.path.join(tmp, ".engine-business"), "w", encoding="utf-8") as handle:
                handle.write(listed + ("\n" if listed and not listed.endswith("\n") else "") + "".join(path + "\n" for path in own))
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
        # The form rewrites files the tree has; nothing a check left behind is
        # kept, and the tree's own `.engine-business` is as it was.
        return {path: tree[path] if path == ".engine-business" else data for path, data in read_tree(tmp).items() if path in tree}, failed


# --- the scrub ----------------------------------------------------------------

def replacements(text: str) -> list[tuple[re.Pattern, str]]:
    """The lines of REPLACE: `PATTERN => TEXT`, a regular expression and what
    it becomes, in order; `#` after a space starts a comment."""
    out = []
    for line in text.splitlines():
        line = re.sub(r"\s+#.*$", "", line).strip()
        if line and not line.startswith("#") and " => " in line:
            pattern, by = line.split(" => ", 1)
            out.append((re.compile(pattern.strip()), by.strip()))
    return out


def scrubber(business_text: str, public_business_text: str = "", replace_text: str = ""):
    """What build rewrites in the engine's files before it checks them: the
    two kinds of private name an engine file cites as a matter of course.

    - A tracker item's key (`KEY-12`, the keys of business.yml `tickets`):
      a citation of keys alone in brackets goes (` (KEY-12)`,
      ` (KEY-12, part)`, `; KEY-12)`); any other becomes `ticket 12`.
    - The control repository by name becomes the public business.yml's
      (`org/name`, `name#12`, "the name repository"; `your-org/control`
      when the public tree has none yet).

    First, this business's own replacements (REPLACE, `data/`: never
    published), such as its lab's secret-store prefix for the engine's
    neutral one.

    Returns text -> text; the identity when nothing is named."""
    data = miniyaml.loads(business_text) if business_text else {}
    public = miniyaml.loads(public_business_text) if public_business_text else {}
    subs = replacements(replace_text)
    keys = tracker_keys(data)
    if keys:
        key = r"(?:" + "|".join(re.escape(k) for k in keys) + r")-(\d+)"
        more = rf"(?:\s*[,;]\s*(?:{key}|part|slice\b[^()\n]*))*"
        subs += [(re.compile(rf" ?\({key}{more}\)"), ""),                       # " (KEY-12)", " (KEY-12, part)"
                 (re.compile(rf"\s*[;,]\s*{key}{more}(?=\))"), ""),             # "(docs/x.md; KEY-12)"
                 (re.compile(rf"\b{key}\b"), r"ticket \1")]
    org, control = data.get("org"), data.get("control_repo")
    if isinstance(control, str) and control:
        porg = public.get("org") if isinstance(public.get("org"), str) else "your-org"
        pcontrol = public.get("control_repo") if isinstance(public.get("control_repo"), str) else "control"
        name = re.escape(control)
        if isinstance(org, str) and org:
            subs.append((re.compile(rf"(?<![\w.-]){re.escape(org)}/{name}(?![\w.-])", re.I), f"{porg}/{pcontrol}"))
        subs += [(re.compile(rf"(?<![\w.-]){name}#(\d+)\b", re.I), pcontrol + r"#\1"),
                 (re.compile(rf"\b{name} (repo|repository)\b", re.I), pcontrol + r" \1")]

    def scrub(text: str) -> str:
        for pattern, by in subs:
            text = pattern.sub(by, text)
        return text
    return scrub


def scrub_tree(tree: dict, scrub) -> dict:
    """The engine's text files, scrubbed; binary files as they are."""
    out = {}
    for path, data in tree.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            out[path] = data
            continue
        out[path] = scrub(text).encode("utf-8")
    return out


# Postgres's lexer (src/backend/parser/scan.l): ident_cont is
# [A-Za-z\200-\377_0-9\$] and a dollar quote's tag is dolq_start
# [A-Za-z\200-\377_] then dolq_cont [A-Za-z\200-\377_0-9]; in a UTF-8 file
# every character past ASCII is made of bytes \200-\377.
# scan.l: a `--` comment runs over non_newline, [^\n\r].
_LINE_END = re.compile(r"[\n\r]")
_DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_\u0080-\U0010ffff]*)?\$")


def _sql_name_char(c: str) -> bool:
    """True when `c` may continue a name (ident_cont), so a quote or a `$`
    right after it is part of that name, not the start of a string."""
    return c == "_" or c == "$" or not c.isascii() or c.isalnum()


def sql_code(text: str, backslash: bool = False) -> str:
    """The SQL of a migration without its comments: `--` to the end of a line
    and `/* */` (nested, as Postgres reads them) are dropped, and nothing
    inside a '...' string, a "..." identifier or a $tag$...$tag$ body is taken
    for one. In an E'...' escape string a backslash escapes the next
    character (\\' does not end it); with `backslash` a plain '...' string
    reads backslashes so too, as Postgres does with standard_conforming_strings
    off. Postgres's lexer (src/backend/parser/scan.l) is the reference: a
    `--` comment ends at a line feed or a carriage return; a `/* */` comment
    separates tokens as a space does, so it is kept as one (`a/**/b` is two
    names, never `ab`); a name, and a $tag$'s tag, may hold any character
    past ASCII. Two files with the same code run the same statements."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("--", i):
            end = _LINE_END.search(text, i)
            i = n if end is None else end.start()
        elif text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            out.append(" ")
        elif c in "'\"":
            escapes = c == "'" and (backslash or (i and text[i - 1] in "Ee"
                                                  and not (i > 1 and _sql_name_char(text[i - 2]))))
            end = i + 1
            while end < n:
                if escapes and text[end] == "\\":
                    end += 2
                    continue
                if text[end] == c:
                    if text.startswith(c * 2, end):
                        end += 2
                        continue
                    break
                end += 1
            out.append(text[i:end + 1])
            i = end + 1
        elif c == "$" and (tag := _DOLLAR_TAG.match(text, i)) and not (i and _sql_name_char(text[i - 1])):
            close = text.find(tag.group(0), i + len(tag.group(0)))
            end = n if close < 0 else close + len(tag.group(0))
            out.append(text[i:end])
            i = end
        else:
            out.append(c)
            i += 1
    return "".join(out)


def same_sql(before: str, after: str) -> bool:
    """True when `after` runs the same statements as `before`: their sql_code
    is equal whether plain strings read backslashes or not, so a change that
    is code under either reading of the server's settings counts."""
    return all(sql_code(before, way) == sql_code(after, way) for way in (False, True))


def store_migrations(original: dict, scrubbed: dict) -> tuple[dict, list[dict]]:
    """STORE_MIGRATIONS for the public tree: each of SANITIZED_MIGRATIONS as
    the scrub left it, with a README; (path -> bytes, one entry per check that
    failed). A copy whose SQL is not the original's (sql_code), or a named
    migration missing from a tree that has the store's migrations, is a
    failure: nothing is written. So is a tree that has the store's code
    (STORE_CODE) but none of its migrations. Only a tree with neither (an
    export narrowed to other folders) gets no copies."""
    if STORE_CODE not in original and not any(path.startswith(STORE_MIGRATIONS_FROM + "/") for path in original):
        return {}, []
    out, failed = {f"{STORE_MIGRATIONS}/README.md": STORE_MIGRATIONS_README.encode("utf-8")}, []
    for name in SANITIZED_MIGRATIONS:
        path = f"{STORE_MIGRATIONS_FROM}/{name}"
        if path not in original or path not in scrubbed:
            failed.append({"check": f"store migration {name}", "said": f"{path} is not in the engine"})
            continue
        before, after = original[path].decode("utf-8"), scrubbed[path].decode("utf-8")
        if not same_sql(before, after):
            failed.append({"check": f"store migration {name}",
                           "said": "the scrub changed its SQL, not only its comments; change the scrub's rules, never the applied file"})
            continue
        out[f"{STORE_MIGRATIONS}/{name}"] = scrubbed[path]
    return out, failed


def _pin(files: dict, data: dict) -> str:
    """A vendored copy's pin (VENDORED.json `content_sha256`): each file's
    path below the copied folder and its sha256, one line each, sorted,
    hashed."""
    base = os.path.commonpath(list(files)) + "/" if len(files) > 1 else ""
    lines = "".join(f"{path[len(base):]} {hashlib.sha256(data[local]).hexdigest()}\n" for path, local in sorted(files.items()))
    return hashlib.sha256(lines.encode()).hexdigest()


def repin(before: dict, after: dict) -> dict:
    """A vendored copy the scrub changed gets its pin made again, so its own
    check holds in the public tree. Only where this pin reproduces the one
    it holds from the bytes as vendored: any other is left as it is."""
    out = dict(after)
    for path, raw in before.items():
        if not path.endswith("/VENDORED.json"):
            continue
        folder = path[: -len("VENDORED.json")]
        try:
            doc = json.loads(after[path])
            files = {remote: folder + local for remote, local in doc["files"].items()}
            if _pin(files, before) != json.loads(raw)["content_sha256"] or all(before[f] == after[f] for f in files.values()):
                continue
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        doc["content_sha256"] = _pin(files, after)
        out[path] = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return out


def build(ref: str, public: str, repo: str = ROOT, check_load: bool = True) -> dict:
    """What the public tree should hold, and why it may not be written:
    {"tree": path -> bytes, "found": privacy findings, "failed": checks that
    failed (a store migration copy whose SQL the scrub changed among them),
    "unpublished": reviewed binaries omitted from the public manifest,
    "change": {"add", "change", "remove"} against `public` now}."""
    with tempfile.TemporaryDirectory() as tmp:
        export(ref, tmp, repo)
        business_text, words_text, replace_text, binaries_text = (_read(os.path.join(tmp, name)) for name in ("business.yml", WORDS, REPLACE, BINARIES))
        tree = {path: data for path, data in read_tree(tmp).items() if engine_selected(path)}
    current = read_tree(public) if os.path.isdir(public) else {}
    original = tree
    tree = repin(tree, scrub_tree(tree, scrubber(business_text, current.get("business.yml", b"").decode("utf-8", "replace"), replace_text)))
    copies, failed = store_migrations(original, tree)
    tree.update(copies)
    for path, data in current.items():
        if _match(path, PUBLIC_OWN):
            tree[path] = data
    if any(path in tree for path in PUBLIC_RELEASE):
        tree[".engine-business"] = engine_business(tree.get(".engine-business", b""))
    tree[PUBLIC_BINARIES] = public_binaries(binaries_text, tree)
    reviewed = reviewed_binaries(binaries_text)
    listed = reviewed_binaries(tree[PUBLIC_BINARIES].decode("utf-8"))
    unpublished = {path: "digest changed" if path in tree else "missing from public tree"
                   for _, path in reviewed - listed}
    if check_load and not failed:
        tree, failed = verify(tree)
    found = scan_files(tree, rules_for(business_text, words_text), reviewed)
    change = {
        "add": sorted(p for p in tree if p not in current),
        "change": sorted(p for p in tree if p in current and current[p] != tree[p]),
        "remove": sorted(p for p in current if p not in tree),
    }
    return {"tree": tree, "found": found, "failed": failed, "change": change, "unpublished": unpublished}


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
    scan.add_argument("--binaries", help="with --public: binary files someone looked at (`SHA256  PATH`, the build's "
                      + PUBLIC_BINARIES + ")")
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
        if (args.words or args.binaries) and not args.public:
            print("public_tree: --words and --binaries go with --public", file=sys.stderr)
            return 2
        binaries = ""
        if args.public:
            business, words = "", ""
            for name in ("words", "binaries"):
                if getattr(args, name):
                    try:
                        with open(getattr(args, name), encoding="utf-8") as handle:
                            text = handle.read()
                    except OSError as error:
                        print(f"public_tree: {getattr(args, name)}: {error.strerror}", file=sys.stderr)
                        return 2
                    if name == "words":
                        words = text
                    else:
                        binaries = text
        else:
            business, words, binaries = (subprocess.run(["git", "-C", ROOT, "show", f"{args.ref}:{name}"], capture_output=True, text=True).stdout for name in ("business.yml", WORDS, BINARIES))
        tree = {path: data for path, data in read_tree(args.dir).items() if not _match(path, args.exclude)}
        found = scan_files(tree, rules_for(business, words, words_label=args.words if args.public else WORDS), reviewed_binaries(binaries))
        if found:
            print(render(found))
            print(f"public_tree: {len(found)} finding(s); this tree may not be published", file=sys.stderr)
            return 1
        print("public_tree: nothing private found")
        return 0
    out = build(args.ref, args.public, repo=args.repo, check_load=not args.no_verify)
    tree, found, failed, change = out["tree"], out["found"], out["failed"], out["change"]
    for path, reason in sorted(out["unpublished"].items()):
        print(f"public_tree: reviewed binary {reason}: {path}", file=sys.stderr)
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
