#!/usr/bin/env python3
"""The loop guard's head-to-head bench (docs/bench.md): one
frozen case, run headless in the unmodified OpenCode with the harness's
plugins on the lab's model, in each arm (agentlib/benchcases.py ARMS): the
loop guard off (`baseline`), on as it ships (`guard`), and stopping at the
first confirmed loop (`stop_first`); each arm scored by the case's own checks.

    CONTROL_TOKEN=... GH_TOKEN=... python3 scripts/bench.py freeze --model <route> \
        --harness <owner>/<name>@<commit> [--started-by <login>] [--regression 20] [--capability 10]

Freezes the case list (agentlib/benchcases.py) from the replay suite's
cases of the last 30 days (scripts/replay.py cases): only those with the
commit their first attempt started from, of a
repository in projects.yml: first every case whose contract has a check the
system can judge by itself (agentlib/contract.py), then the newest others,
spread across repositories. By hand, once; the file is committed.

The rest are bench.yml's steps, one per job:

    pick      prepare job, first: who started it, which case (or the table)
    prepare   prepare job: the case's repository at its base commit (no files
              checked out: this job holds a token), the ticket's text, the
              harness at its pinned commit, Node and OpenCode at their pins,
              this repository's scripts; one archive, its hash announced
    run       bench job (the shell, the lab-only key, no GitHub credential):
              every arm one after the other, each on a fresh checkout; one row
              and one patch per arm
    score     score job (the shell, nothing at all): each arm's patch on a
              fresh checkout, the repository's test command and the case's
              checks, judged as the engine's tests job judges them
    table     table job: the case's rows (or, for `--batch`, every run of the
              batch) held to their shape; the table in the job's summary
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import lzma
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import benchcases, config, contract as contract_mod, gitremote, lanes as lanes_mod, projects, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT, api as github_api  # noqa: E402

# Pinned downloads, checked before anything of them is unpacked. Node runs the
# harness's bench script; OpenCode is the harness's own pin (its
# contract/hosts.json), the npm platform package the harness installs, laid
# out where its installHost finds it. To bump: the version, and the SHA-256
# from nodejs.org's SHASUMS256.txt, or `dist.integrity` from
# https://registry.npmjs.org/@opencode/cli-linux-x64/<version> in hex.
NODE_VERSION = "24.22.1"
NODE_SHA256 = "6c172a9ab6718f7b801fb5a7bd486af2ee5e32758086a04b84fcce2aa77095e6"
NODE_URL = "https://nodejs.org/dist/v{version}/node-v{version}-linux-x64.tar.xz"
OPENCODE_PACKAGE = "@opencode/cli-linux-x64"
OPENCODE_VERSION = "2.4.5"
OPENCODE_SHA512 = ("6393761bd08adcecb2340df6cb8908ff3b90cad2c078e240581241fc618956d4"
                   "b3edc675c361ccfa645dd462ae539d7ef2d414ae12c49aaf7ab9a09f245d2631")
OPENCODE_URL = "https://registry.npmjs.org/@opencode/cli-linux-x64/-/cli-linux-x64-{version}.tgz"

IN_TAR, OUT_TAR, SCORE_TAR = "bench-in.tar", "bench-out.tar", "score-out.tar"
MAX_PATCH = 20 * 1024 * 1024
MAX_ROWS_BYTES = 2 * 1024 * 1024
CHECK_MINUTES = 5
TABLE = "table"
WORKFLOW = "bench.yml"
ROWS_ARTIFACT = "bench-rows-"


def temp(*parts: str) -> str:
    return os.path.join(os.environ.get("RUNNER_TEMP") or "/tmp", *parts)


def git(args, cwd=None, token: str = "", check: bool = True) -> subprocess.CompletedProcess:
    """git with no hooks, prompts, user or system config; with a token, for this one command."""
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "credential.helper=", "-c", "protocol.file.allow=never"]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": temp("bench-git-home"), "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8"}
    if token:
        setting, shown = gitremote.sign_in(token)
        command += ["-c", "=".join(setting)]
        env.update(shown)
    os.makedirs(env["HOME"], exist_ok=True)
    done = subprocess.run(command + list(args), cwd=cwd, env=env, capture_output=True)
    out = subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
    if check and done.returncode != 0:
        runtime.fail(f"git {args[0]} failed: {out.stderr.strip()[-300:]}")
    return out


def load_cases() -> dict:
    try:
        return benchcases.load(config.repo_root())
    except benchcases.BenchError as error:
        runtime.fail(f"{benchcases.FILE}: {error}")


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)


def read_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def download(url: str, algorithm: str, digest: str) -> bytes:
    """The file at `url`, only if its hash is the pinned one."""
    with urllib.request.urlopen(url, timeout=600) as response:
        data = response.read(512 * 1024 * 1024)
    if hashlib.new(algorithm, data).hexdigest() != digest:
        runtime.fail(f"{url}: its {algorithm} is not the pinned one; not using it")
    return data


def pack(folder: str, out: str) -> str:
    with tarfile.open(out, "w") as tar:
        for name in sorted(os.listdir(folder)):
            tar.add(os.path.join(folder, name), arcname=name)
    with open(out, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


# ------------------------------------------------------------------ freeze

def freeze(args) -> int:
    """The case list from the replay suite, frozen to data/bench-cases.json."""
    from agentlib import contractsource, markers, planner, projects as projects_mod
    from agentlib.github import ACTIONS_BOT as BOT
    import replay

    cfg = config.load()
    control, reader, now = runtime.github_from_env("CONTROL_TOKEN"), runtime.github_from_env("GH_TOKEN"), runtime.now()
    found = replay.read_cases(cfg, control, now, args.days)
    contracts = markers.contracts(runtime.ledger_comments(control, cfg, planner.REVIEWS_TITLE, now), BOT)
    registry = projects_mod.load()
    eligible, why = {name: [] for name in benchcases.SETS}, {}
    for case in found:
        base = case.get("first_base") or ""
        if not base:
            why[case["id"]] = "no starting commit"
            continue
        if registry is None or registry.get(case["repo"]) is None:
            why[case["id"]] = "not in projects.yml"
            continue
        # The contract's `check:` rows, from its stored source; an older line
        # kept only its display text, which is read the same way here: the
        # bench runs them with no credential, on a machine that is thrown away.
        try:
            original, amended = markers.contract_for(contracts, case["repo"], case["issue"], case["task"], executable=True)
        except contractsource.SourceError:
            original, amended = markers.contract_for(contracts, case["repo"], case["issue"], case["task"])
        rows = [{"n": r["n"], "check": r["check"], "pass": r["pass"]} for r in contract_mod.parse(amended or original)["rows"] if r["check"].strip()]
        judged = any(contract_mod.observable(r["pass"])[0] != "other" for r in rows)
        eligible[case["set"]].append({**case, "base": base, "checks": rows[:benchcases.MAX_CHECKS], "judged": judged})
    wanted = {"regression": args.regression, "capability": args.capability}
    chosen = []
    for name in benchcases.SETS:
        # First every case whose checks the system can judge (they score a
        # pass); then the newest of the rest, spread across repositories: one
        # of each in turn.
        picked = [c for c in eligible[name] if c["judged"]][:wanted[name]]
        by_repo: dict = {}
        for case in eligible[name]:
            if case not in picked:
                by_repo.setdefault(case["repo"], []).append(case)
        while len(picked) < wanted[name] and any(by_repo.values()):
            for repo in sorted(by_repo, key=lambda r: (-len(by_repo[r]), r)):
                if by_repo[repo] and len(picked) < wanted[name]:
                    picked.append(by_repo[repo].pop(0))
        if len(picked) < wanted[name]:
            runtime.fail(f"only {len(picked)} {name} case(s) qualify, {wanted[name]} asked for")
        chosen += picked
    cases = []
    # The lab's own names and addresses stay out of the repository (a tracker
    # link in a ticket, say): the ticket reads the same without them.
    lab = re.compile(r"\b[a-z0-9-]+\.(?:lab-infra\.local|lan|internal)\b|\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
    for case in chosen:
        issue = reader.issue(cfg.org, case["repo"], case["issue"]) or {}
        cases.append({"id": case["id"], "repo": case["repo"], "issue": case["issue"], "set": case["set"], "base": case["base"], "task": case["task"],
                      "title": lab.sub("lab-host", issue.get("title") or "")[:300], "body": lab.sub("lab-host", issue.get("body") or "")[:benchcases.MAX_BODY],
                      "checks": case["checks"]})
    repository, _, commit = args.harness.partition("@")
    data = {"schema": 1, "frozen": now.strftime("%Y-%m-%d"), "model": args.model, "minutes": args.minutes, "steps": args.steps,
            "harness": {"repository": repository, "commit": commit}, "started_by": args.started_by, "cases": cases}
    benchcases.parse(json.dumps(data))
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    print(f"Froze {len(cases)} case(s) of {len(found)}: " + ", ".join(f"{sum(1 for c in cases if c['set'] == n)} {n}" for n in benchcases.SETS)
          + f". Left out: {len(why)} ({', '.join(sorted(set(why.values())))}).")
    return 0


# -------------------------------------------------------------------- pick

def bench_shell(cfg, repo: str, environ=None) -> str:
    """The shell set every arm and the score run on. Before 2026-12-07 every
    arm asked for AGENT_SHELL, the amd64 machine's set, by name: five bench
    arms took that machine while the arm64 machine's set sat empty, and CI
    waited Pending. The set is
    now chosen the way the planner chooses a work run's (lanes.pick_shell):
    of business.yml's `runners.shells`, the amd64 ones, the most runners
    first. Always amd64, whatever the case's repository allows: the bench
    packs x86_64 Node and OpenCode and its run refuses any other machine.
    On 2026-12-11 batch b2's five `arch: any` cases went to the arm64 set and
    stopped there with nothing run. Always the standard size, as before. ''
    without sets: the workflow's label as before (AGENT_SHELL, else the
    lane). `repo` and `environ` are kept for the callers."""
    return lanes_mod.pick_shell(cfg.shell_sets, "amd64", "", {})


def pick() -> int:
    """Who started this run, and what it asks for: one case, or the table."""
    cfg = config.load()
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    data = load_cases()
    actors = (runtime.env("GITHUB_ACTOR"), runtime.env("GITHUB_TRIGGERING_ACTOR"))
    if ACTIONS_BOT in actors:
        runtime.fail("the bench is started by a person, never by a workflow's own token.")
    if not benchcases.may_start(cfg.allowed_actors, data, actors, ACTIONS_BOT):
        runtime.fail(f"{actors[0] or 'an unknown account'} may not start the bench (allowed_actors in business.yml, `started_by` in {benchcases.FILE}).")
    asked = runtime.env("BENCH_CASE")
    batch = runtime.env("BENCH_BATCH")
    if not batch or len(batch) > 40 or not all(c.isalnum() or c in "-_." for c in batch):
        runtime.fail("input `batch` is 1 to 40 letters, digits, `-`, `_` or `.`: it names the runs one table counts.")
    runtime.set_output("suffix", secrets.token_hex(8))
    if asked == TABLE:
        runtime.set_output("mode", TABLE)
        runtime.summary(f"The bench's table for batch `{batch}`.")
        return 0
    try:
        case = benchcases.find(data, asked)
    except benchcases.BenchError as error:
        runtime.fail(str(error))
    runtime.set_output("mode", "case")
    runtime.set_output("repo", case["repo"])
    runtime.set_output("shell", bench_shell(cfg, case["repo"]))
    runtime.summary(f"The bench, batch `{batch}`: {case['id']} ({case['set']}), every arm on `{data['model']}`, "
                    f"at most {data['minutes']} minutes and {data['steps']} steps each.")
    return 0


# ----------------------------------------------------------------- prepare

def prepare() -> int:
    """The case's archive for the shell. No file of the target repository is
    checked out here: this job holds a token for it."""
    cfg = config.load()
    data = load_cases()
    case = benchcases.find(data, runtime.env("BENCH_CASE"))
    try:
        url = gitremote.url(cfg.org, case["repo"], projects.load_homes())
        token = gitremote.token_for(url)
    except ValueError as error:     # NoRemote, or projects.yml can't be read
        runtime.fail(str(error))
    area = temp("bench-in")
    shutil.rmtree(area, ignore_errors=True)
    os.makedirs(area)
    # The repository at the case's base commit, its objects only.
    repo = os.path.join(area, "repo")
    git(["init", "-q", repo])
    git(["remote", "add", "origin", url], cwd=repo)
    git(["fetch", "-q", "--no-tags", "--depth", "1", "origin", case["base"]], cwd=repo, token=token)
    if git(["rev-parse", "FETCH_HEAD^{commit}"], cwd=repo).stdout.strip() != case["base"]:
        runtime.fail("the fetched commit is not the case's base commit")
    git(["update-ref", "refs/heads/bench", case["base"]], cwd=repo)
    git(["symbolic-ref", "HEAD", "refs/heads/bench"], cwd=repo)
    git(["remote", "remove", "origin"], cwd=repo)
    with open(os.path.join(repo, ".git", "config"), encoding="utf-8") as handle:
        stored = handle.read()
    if token and token in stored or "extraheader" in stored.lower():
        runtime.fail("a credential ended up in the clone's git config")
    # The harness at its pinned commit: a public repository, fetched by the
    # commit's id, which names its content.
    harness, commit = data["harness"]["repository"], data["harness"]["commit"]
    source = temp("bench-harness-src")
    shutil.rmtree(source, ignore_errors=True)
    git(["init", "-q", source])
    git(["fetch", "-q", "--no-tags", "--depth", "1", f"https://github.com/{harness}.git", commit], cwd=source)
    if git(["rev-parse", "FETCH_HEAD^{commit}"], cwd=source).stdout.strip() != commit:
        runtime.fail("the fetched harness is not the pinned commit")
    # The harness in its folder `harness/` (ghost-shift's layout), or the whole
    # repository when the harness is a repository of its own.
    nested = bool(git(["ls-tree", "--name-only", commit, "harness"], cwd=source).stdout.strip())
    listing = [commit, "harness"] if nested else ["--prefix=harness/", commit]
    archive = subprocess.run(["git", "-C", source, "archive", "--format=tar", *listing], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(area, filter="data")
    shutil.rmtree(source, ignore_errors=True)
    hosts = read_json(os.path.join(area, "harness", "contract", "hosts.json")) or {}
    if hosts.get("pin") != OPENCODE_VERSION:
        runtime.fail(f"the harness pins OpenCode {hosts.get('pin')!r}; this script carries {OPENCODE_VERSION}'s checksum. Bump both together.")
    # Node, the binary alone.
    tools = os.path.join(area, "tools")
    os.makedirs(os.path.join(tools, "bin"))
    raw = download(NODE_URL.format(version=NODE_VERSION), "sha256", NODE_SHA256)
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(raw))) as tar:
        member = tar.getmember(f"node-v{NODE_VERSION}-linux-x64/bin/node")
        with tar.extractfile(member) as src, open(os.path.join(tools, "bin", "node"), "wb") as out:
            shutil.copyfileobj(src, out)
    os.chmod(os.path.join(tools, "bin", "node"), 0o755)
    # OpenCode where the harness's installHost looks: $XDG_CACHE_HOME/ghost-shift/hosts/<version>/node_modules/<package>.
    raw = download(OPENCODE_URL.format(version=OPENCODE_VERSION), "sha512", OPENCODE_SHA512)
    target = os.path.join(tools, "cache", "ghost-shift", "hosts", OPENCODE_VERSION, "node_modules", *OPENCODE_PACKAGE.split("/"))
    os.makedirs(target)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile() and member.name.startswith("package/"):
                member.name = member.name[len("package/"):]
                tar.extract(member, target, filter="data")
    os.chmod(os.path.join(target, "bin", "opencode"), 0o755)
    # This repository's scripts, at the commit the run was started on.
    control = os.path.join(area, "control")
    os.makedirs(control)
    listing = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=config.repo_root(), capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(listing)) as tar:
        tar.extractall(control, filter="data")
    from agentlib import projects as projects_mod
    registry = projects_mod.load()
    command, minutes = registry.test(case["repo"]) if registry is not None else ("", 0)
    index = [c["id"] for c in data["cases"]].index(case["id"])
    write_json(os.path.join(area, "case.json"), {
        "id": case["id"], "set": case["set"], "repo": case["repo"], "base": case["base"], "checks": case["checks"],
        "test": command, "test_minutes": minutes, "model": data["model"], "minutes": data["minutes"], "steps": data["steps"],
        "harness": data["harness"], "gateway_url": cfg.review_gateway_url,
        # Each arm goes first in a third of the cases, so none always meets a warm gateway.
        "order": benchcases.order_for(index),
    })
    with open(os.path.join(area, "task.md"), "w", encoding="utf-8") as handle:
        handle.write(benchcases.task_text(case, cfg.org))
    digest = pack(area, temp(IN_TAR))
    runtime.set_output("in_sha256", digest)
    print(f"Packed {case['id']} at {case['base'][:12]}: the harness at {commit[:12]}, Node {NODE_VERSION}, OpenCode {OPENCODE_VERSION}.")
    return 0


# --------------------------------------------------------------------- run

def checkout(area: str, dest: str) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(os.path.join(area, "repo"), dest, symlinks=True)
    git(["checkout", "-q", "-f", "bench"], cwd=dest)
    git(["config", "user.name", "bench"], cwd=dest)
    git(["config", "user.email", "bench@localhost"], cwd=dest)


def patch_of(work: str, base: str) -> bytes:
    """Everything the run changed, committed or not, as one binary patch from the base."""
    git(["add", "-A"], cwd=work, check=False)
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "diff", "--cached", "--binary", "--no-color", "--no-ext-diff", base],
                          cwd=work, capture_output=True, env={"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
    return done.stdout if done.returncode == 0 else b""


def run() -> int:
    """Every arm of the case, one after the other, on this shell."""
    key = os.environ.get("BENCH_GATEWAY_KEY", "")
    if not key:
        runtime.fail("no lab key: the bench's ticket gave no gateway key (the bench runs only with the account broker; docs/bench.md).")
    if platform.machine() not in ("x86_64", "AMD64"):
        runtime.fail(f"the bench's tools are packed for x86_64; this shell is {platform.machine()}.")
    area = temp("bench-area")
    case = read_json(os.path.join(area, "case.json"))
    out = temp("bench-out")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    tools = os.path.join(area, "tools")
    gateway = case["gateway_url"].rstrip("/")
    gateway = gateway if gateway.endswith("/v1") else gateway + "/v1"
    rows = []
    for arm in case["order"]:
        work = temp("bench-work", arm)
        checkout(area, work)
        home = temp("bench-home", arm)
        os.makedirs(home, exist_ok=True)
        env = {"PATH": os.path.join(tools, "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "LANG": "C.UTF-8",
               "XDG_CACHE_HOME": os.path.join(tools, "cache"), "GHOST_GATEWAY_URL": gateway, "GHOST_GATEWAY_KEY": key, "TMPDIR": "/tmp"}
        row_file = temp("bench-out", f"{arm}.row.json")
        command = [os.path.join(tools, "bin", "node"), os.path.join(area, "harness", "bench", "run.mjs"), "--dir", work,
                   "--task-file", os.path.join(area, "task.md"), "--model", case["model"], "--arm", arm, "--minutes", str(case["minutes"]),
                   "--steps", str(case["steps"]), "--out", row_file, "--tag", f"{case['id']}:{arm}"]
        started = time.time()
        print(f"::group::{case['id']}: {arm}")
        try:
            done = subprocess.run(command, cwd=area, env=env, timeout=(case["minutes"] + 10) * 60, check=False)
            code = done.returncode
        except subprocess.TimeoutExpired:
            code = None
        print("::endgroup::")
        row = read_json(row_file) if code == 0 else None
        if not isinstance(row, dict):
            row = {"arm": arm, "seconds": round(time.time() - started), "error": f"the bench script {'timed out' if code is None else f'exited {code}'}"}
        row.update({"case": case["id"], "set": case["set"]})
        rows.append(row)
        patch = patch_of(work, case["base"])
        with open(os.path.join(out, f"{arm}.patch"), "wb") as handle:
            handle.write(patch if len(patch) <= MAX_PATCH else b"")
        if len(patch) > MAX_PATCH:
            row["error"] = (row.get("error") or "") + " the change is too large to score"
        print(f"{case['id']} {arm}: {'stuck (' + ', '.join(row.get('stuck') or []) + ')' if row.get('stuck') else 'not stuck'}, "
              f"{row.get('steps', '-')} steps, {len(patch)} bytes changed" + (f"; {row['error']}" if row.get("error") else ""))
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
    write_json(os.path.join(out, "rows.json"), rows)
    pack(out, temp(OUT_TAR))
    return 0


# ------------------------------------------------------------------- score

def score() -> int:
    """Each arm's change on a fresh checkout, then the repository's test
    command (projects.yml) and the case's checks, as the engine's tests job
    runs them: no credential, the lane's proxy settings, a time limit each."""
    from agentlib import claude_cli, sanitizer

    area = temp("bench-area")
    case = read_json(os.path.join(area, "case.json"))
    got = temp("bench-got")
    shutil.rmtree(got, ignore_errors=True)
    os.makedirs(got)
    with tarfile.open(temp("out", OUT_TAR)) as tar:
        for name in ("rows.json", *(f"{arm}.patch" for arm in benchcases.ARMS)):
            try:
                member = tar.getmember(name)
            except KeyError:
                continue
            if member.isfile() and member.size <= MAX_PATCH:
                with tar.extractfile(member) as src, open(os.path.join(got, name), "wb") as dst:
                    shutil.copyfileobj(src, dst)
    raw = read_json(os.path.join(got, "rows.json"))
    rows = [benchcases.clean_row(r, {"id": case["id"], "set": case["set"]}) for r in (raw if isinstance(raw, list) else [])]
    rows = [r for r in rows if r is not None]
    out = temp("score-out")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)

    def execute(line: str, cwd: str, minutes: int, env: dict) -> tuple:
        try:
            done = subprocess.run(["bash", "-c", line], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=minutes * 60, check=False)
            code, output = done.returncode, done.stdout or b""
        except subprocess.TimeoutExpired as expired:
            code, output = None, (expired.stdout or b"") + f"\n(timed out after {minutes} minutes)".encode()
        return code, sanitizer.redact_secrets(sanitizer.strip_invisible_characters(output.decode("utf-8", "replace")[-4000:]))

    details = []
    for row in rows:
        arm = row["arm"]
        work = temp("bench-work", arm)
        checkout(area, work)
        patch = os.path.join(got, f"{arm}.patch")
        applied = True
        if os.path.isfile(patch) and os.path.getsize(patch):
            applied = git(["apply", "--binary", "--whitespace=nowarn", patch], cwd=work, check=False).returncode == 0
        # Committed, as the engine's tests job sees a writer's commits: a check may read HEAD.
        git(["add", "-A"], cwd=work, check=False)
        git(["commit", "-q", "--allow-empty", "--no-verify", "-m", f"bench: {arm}"], cwd=work, check=False)
        home = temp("bench-score-home", arm)
        os.makedirs(home, exist_ok=True)
        env = claude_cli.tools_env(home, {"CI": "true", "TERM": "dumb", "DEBIAN_FRONTEND": "noninteractive"}, os.environ.get("RUNNER_TEMP", ""))
        # The packed Node too, for a check that runs `node`.
        env["PATH"] = os.path.join(area, "tools", "bin") + os.pathsep + env["PATH"]
        found = {"arm": arm, "applied": applied, "tests": None, "checks": []}
        if not applied:
            row["pass"] = False
        else:
            ok = True
            if case.get("test"):
                code, tail = execute(case["test"], work, max(1, min(int(case.get("test_minutes") or 15), 60)), env)
                found["tests"] = {"exit": code, "tail": tail[-600:]}
                ok = code == 0
            for check in case["checks"]:
                code, output = execute(check["check"], work, CHECK_MINUTES, env)
                state = contract_mod.judge(check, code, output, work)
                found["checks"].append({"n": check["n"], "state": state, "exit": code, "tail": output[-400:]})
                ok = ok and state not in ("failed", "error")
            # A pass needs something the system judged: green tests, or a check it could judge.
            judged = bool(case.get("test")) or any(c["state"] in ("passed", "failed", "error") for c in found["checks"])
            row["pass"] = ok if judged else None
        details.append(found)
        print(f"{case['id']} {arm}: " + ("passed" if row["pass"] else "did not pass") + ("" if applied else " (its change did not apply)")
              + "; checks: " + ", ".join(f"{c['n']} {c['state']}" for c in found["checks"]))
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
    write_json(os.path.join(out, "rows.json"), rows)
    write_json(os.path.join(out, "details.json"), details)
    pack(out, temp(SCORE_TAR))
    return 0


# ------------------------------------------------------------------- table

def rows_from_tar(data: bytes) -> list:
    rows = []
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            member = tar.getmember("rows.json")
            if member.isfile() and member.size <= MAX_ROWS_BYTES:
                with tar.extractfile(member) as handle:
                    raw = json.loads(handle.read().decode("utf-8"))
                rows = [benchcases.clean_row(r) for r in (raw if isinstance(raw, list) else [])]
    except (KeyError, tarfile.TarError, ValueError, UnicodeDecodeError):
        return []
    return [r for r in rows if r is not None]


def batch_rows(batch: str) -> list:
    """Every case run of this batch, from this workflow's own runs: the rows
    artifact of each, read through the API with this job's read-only token,
    held to their shape and to the run's own case. A case run twice counts
    its latest finished run; a run whose jobs were re-run has a rows
    artifact per attempt, and its newest counts."""
    from agentlib.github import GitHub

    gh = GitHub(runtime.env("GH_TOKEN"), api=github_api())
    owner, _, name = runtime.env("GITHUB_REPOSITORY").partition("/")
    runs = gh.paginate(f"repos/{owner}/{name}/actions/workflows/{WORKFLOW}/runs", {"event": "workflow_dispatch"}, key="workflow_runs", max_pages=10)
    latest: dict = {}
    for found in sorted(runs, key=lambda r: r.get("id") or 0):
        title = str(found.get("display_title") or "").split()
        if (len(title) == 3 and title[0] == "bench" and title[2] == batch and title[1] != TABLE and found.get("status") == "completed"
                and str(found.get("path") or "").endswith(f"/{WORKFLOW}")):
            latest[title[1]] = found
    rows = []
    for case_id, found in sorted(latest.items()):
        named = sorted((a for a in gh.run_artifacts(owner, name, found["id"]) if str(a.get("name", "")).startswith(ROWS_ARTIFACT)),
                       key=lambda a: str(a.get("created_at") or ""), reverse=True)
        if not named:
            print(f"::warning::{case_id}: its run {found['id']} left no rows ({found.get('conclusion')}).")
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(gh.artifact_zip(owner, name, named[0]["id"], 4 * MAX_ROWS_BYTES))) as zipped:
                inner = zipped.read("rows.json") if "rows.json" in zipped.namelist() else b"[]"
            raw = json.loads(inner[:MAX_ROWS_BYTES].decode("utf-8"))
        except (zipfile.BadZipFile, ValueError, UnicodeDecodeError, KeyError) as error:
            print(f"::warning::{case_id}: its rows could not be read ({type(error).__name__}).")
            continue
        rows += [r for r in (benchcases.clean_row(x) for x in (raw if isinstance(raw, list) else [])) if r is not None and r["case"] == case_id]
    return rows


def table(args) -> int:
    batch = runtime.env("BENCH_BATCH")
    if args.batch:
        rows = batch_rows(batch)
        title = f"The bench, batch {batch}: {len({r['case'] for r in rows})} case(s)"
    else:
        try:
            with open(temp("score", SCORE_TAR), "rb") as handle:
                rows = rows_from_tar(handle.read(64 * 1024 * 1024))
        except OSError:
            rows = []
        if not rows:
            try:
                with open(temp("out", OUT_TAR), "rb") as handle:
                    rows = rows_from_tar(handle.read(64 * 1024 * 1024))
            except OSError:
                rows = []
        title = f"The bench, batch {batch}: {runtime.env('BENCH_CASE')}"
    text = benchcases.table_markdown(rows, title) if rows else f"### {title}\n\nNo rows: the case's runs did not finish.\n"
    runtime.summary(text)
    print(text)
    out = temp("bench-rows")
    os.makedirs(out, exist_ok=True)
    write_json(os.path.join(out, "rows.json"), rows)
    write_json(os.path.join(out, "summary.json"), benchcases.summarize(rows))
    with open(os.path.join(out, "table.md"), "w", encoding="utf-8") as handle:
        handle.write(text)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="bench.py")
    sub = parser.add_subparsers(dest="command", required=True)
    freezing = sub.add_parser("freeze", help="freeze the case list from the replay suite")
    freezing.add_argument("--model", required=True)
    freezing.add_argument("--harness", required=True, help="<owner>/<name>@<commit>")
    freezing.add_argument("--started-by", action="append", default=[])
    freezing.add_argument("--regression", type=int, default=20)
    freezing.add_argument("--capability", type=int, default=10)
    freezing.add_argument("--days", type=int, default=30)
    freezing.add_argument("--minutes", type=int, default=30)
    freezing.add_argument("--steps", type=int, default=60)
    freezing.add_argument("--out", default=os.path.join(config.repo_root(), benchcases.FILE))
    for name in ("pick", "prepare", "run", "score"):
        sub.add_parser(name)
    tabling = sub.add_parser("table")
    tabling.add_argument("--batch", action="store_true", help="every run of the batch, not this run's case")
    args = parser.parse_args(argv)
    return {"freeze": lambda: freeze(args), "pick": pick, "prepare": prepare, "run": run, "score": score, "table": lambda: table(args)}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
