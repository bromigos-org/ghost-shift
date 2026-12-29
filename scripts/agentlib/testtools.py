"""The writer's toolchains in the tests job, and the contract lines only the
writer's machine can run (docs/how-it-works.md, "Tests before the gate"
and "The contract's checks").

The tests job is a fresh runner: the writer's tools are on another one. In
the week of 2 to 9 December 2026, 71 of the 167 test refusals were a tool or
a path the runner lacked: `flutter`, `rustc`, or a virtualenv the writer had
made under /tmp; a contract line naming such a venv looped 4 starts each.
This module gives the tests job what the writer's own run gives itself,
before any command runs, and only when a command needs it:

  * Rust: `cargo`, `rustc`, `rustup`, `rustfmt` or `clippy` in a command and
    none on the PATH: rustup's installer from static.rust-lang.org, checked
    against its published sha256, the channel the checkout pins
    (`rust-toolchain.toml` or `rust-toolchain`; else stable), minimal
    profile, under the job's own home;
  * a Rust line that runs cargo offline (`--offline`, `--frozen`, or
    CARGO_NET_OFFLINE): before any line runs, a check with no network
    (`no_network`) that the crates each Cargo.lock pins are staged in the CARGO_HOME the
    lines use (`cargo fetch --locked`, CARGO_NET_OFFLINE=true), naming each
    lock file whose crates are not; nothing is downloaded;
  * Flutter is set up by the workflow's own step for a Flutter checkout
    (control#2181), before this runs; when that step could not (an arm64
    runner, Flutter's manifest unreachable) `flutter` is still missing here,
    and a contract line that needs it is writer-only (`provide_flutter`);
  * a writer's virtualenv: a `check:` line that runs `/tmp/<name>/bin/python`
    (or pip, pytest and the like) where that folder is not on this runner,
    and its parent is: the job makes a virtualenv at exactly that path and
    installs the checkout's own Python requirements into it (its root
    `requirements*.txt`, else the project itself), so the line runs as the
    writer wrote it.

  * the session store's documented prerequisites (docs/sessions.md,
    "Tests"; sessions.yml), for a line that runs its database tests (it sets
    `SESSIONS_TEST_DSN`, names `sessions/tests` or a Postgres program). A
    throwaway Postgres cluster under the job's home, at the address, port,
    user and database of the line's own DSN (one the job chooses, exported,
    when the line names none), stopped and removed at the end; Postgres from
    the runner's apt when it has none. It listens on this machine's loopback
    only, with no Unix socket, and every login needs a password: the DSN's
    own, or one made for the job that libpq reads from PGPASSWORD. And the
    requirements of each folder such a line's Python names
    (`sessions/requirements.txt`: every file by its hash, wheels only, as
    sessions.yml installs them) in a virtualenv first on the PATH, so
    `python` and `python3` both resolve. Until 2026-12-16 such a line exited
    127 here (`python: command not found`) and passed on the writer's
    machine (control#931). The line itself is never changed.
  * `python`: a line that runs it where the PATH has only `python3` gets a
    `python` that is that `python3`.

What still cannot run here after that is a writer-only line: the QA step
marks it so (`contract.unrunnable` names why), and it is never held against
the run. Downloads go through the lane's proxy, as the writer's did; the
job holds no credential. Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import socket
import subprocess

__all__ = ["needed", "rust_channel", "writer_venvs", "python_installs", "provide_rust", "provide_flutter", "make_venv",
           "tools_folder", "Unavailable", "WRITER_ONLY", "COMMANDS", "postgres_wanted", "line_dsn", "provide_postgres",
           "stop_postgres", "folder_requirements", "provide_python", "DSN_NAME", "offline_cargo", "cargo_locks",
           "check_crates", "no_network"]

# How the QA step and the gate name a `check:` line only the writer's machine can run.
WRITER_ONLY = "writer-only"

RUSTUP_INIT = "https://static.rust-lang.org/rustup/dist/x86_64-unknown-linux-gnu/rustup-init"

_WORDS = {
    "rust": re.compile(r"(?<![\w./-])(?:cargo|rustc|rustup|rustfmt|cargo-clippy|clippy-driver)(?![\w.-])"),
    "flutter": re.compile(r"(?<![\w./-])(?:flutter|dart)(?![\w.-])"),
}
COMMANDS = {"rust": "cargo", "flutter": "flutter"}
_CHANNEL = re.compile(r"(?:stable|beta|nightly|[0-9]{1,2}\.[0-9]{1,3}(?:\.[0-9]{1,3})?)(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?")
_TOML_CHANNEL = re.compile(r"""(?m)^\s*channel\s*=\s*["']([^"'\n]{1,40})["']\s*$""")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# A program in a virtualenv's bin folder, at an absolute path under a temporary folder.
_VENV_PROGRAM = re.compile(r"(?<![\w./-])((?:/var)?/tmp/[A-Za-z0-9_.+-]{1,80}(?:/[A-Za-z0-9_.+-]{1,80}){0,3})/bin/"
                           r"(?:python3?(?:\.[0-9]{1,2})?|pip3?|pytest|py\.test|coverage|mypy|ruff|black|flake8|isort)(?![\w./-])")
_PYTEST = re.compile(r"(?<![\w.-])(?:pytest|py\.test)(?![\w.-])")
MAX_FILE = 64 * 1024


class Unavailable(RuntimeError):
    """A toolchain the job could not provide (fixed words and one value)."""


def needed(commands, env: dict) -> list:
    """The toolchains ("rust", "flutter") the commands run and the job's
    PATH does not have, in that order."""
    path = env.get("PATH", "")
    return [name for name, words in _WORDS.items()
            if any(isinstance(c, str) and words.search(c) for c in commands) and not shutil.which(COMMANDS[name], path=path)]


def _read(checkout: str, name: str) -> str:
    path = os.path.join(checkout, name)
    if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return ""


def rust_channel(checkout: str) -> str:
    """The Rust channel the checkout pins, or "stable"."""
    found = _TOML_CHANNEL.search(_read(checkout, "rust-toolchain.toml"))
    text = found.group(1).strip() if found else _read(checkout, "rust-toolchain").strip()
    return text if _CHANNEL.fullmatch(text) else "stable"


def writer_venvs(lines, checkout: str) -> list:
    """The virtualenvs the lines run from a temporary folder that this
    runner does not have, where its parent folder exists: the job may make
    each at exactly that path. Never inside the checkout."""
    root = os.path.normpath(checkout)
    out = []
    for line in lines:
        for found in _VENV_PROGRAM.finditer(str(line or "")):
            venv = os.path.normpath(found.group(1))
            if venv in out or venv == root or venv.startswith(root + os.sep) or root.startswith(venv + os.sep):
                continue
            if os.path.lexists(venv) or not os.path.isdir(os.path.dirname(venv)):
                continue
            out.append(venv)
    return out


def python_installs(checkout: str, lines) -> list:
    """pip's arguments, one install each, for the checkout's own Python
    requirements: every `requirements*.txt` at its root, else the project
    itself when it is one (`setup.py`, or a pyproject with a build system or
    a [project] table); then pytest when a line runs it."""
    names = sorted(n for n in os.listdir(checkout) if re.fullmatch(r"requirements[A-Za-z0-9_.-]{0,40}\.txt", n)
                   and os.path.isfile(os.path.join(checkout, n)) and not os.path.islink(os.path.join(checkout, n)))
    installs = [["-r", name] for name in names]
    if not installs:
        pyproject = _read(checkout, "pyproject.toml")
        if os.path.isfile(os.path.join(checkout, "setup.py")) or re.search(r"(?m)^\[(?:project|build-system)\]", pyproject):
            installs.append(["."])
    if any(_PYTEST.search(str(line or "")) for line in lines):
        installs.append(["pytest"])
    return installs


def _run(argv, env: dict, cwd: str, timeout: int) -> tuple:
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, type(error).__name__
    return done.returncode, done.stdout.decode("utf-8", "replace")[-600:]


def _fetch(url: str, dest: str, env: dict, run) -> None:
    code, tail = run(["curl", "-fsSL", "--retry", "2", "-o", dest, url], env, os.path.dirname(dest), 600)
    if code != 0:
        raise Unavailable(f"{url} could not be fetched (exit {code})")


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def provide_rust(checkout: str, tools: str, env: dict, run=_run) -> dict:
    """rustup's minimal profile at the checkout's channel under `tools`.
    The environment additions (PATH first, RUSTUP_HOME, CARGO_HOME).
    Raises Unavailable."""
    channel = rust_channel(checkout)
    downloads = os.path.join(tools, "downloads")
    os.makedirs(downloads, exist_ok=True)
    init, sums = os.path.join(downloads, "rustup-init"), os.path.join(downloads, "rustup-init.sha256")
    _fetch(RUSTUP_INIT, init, env, run)
    _fetch(RUSTUP_INIT + ".sha256", sums, env, run)
    with open(sums, encoding="utf-8", errors="replace") as handle:
        want = (handle.read(200).split() or [""])[0]
    if not _SHA256.fullmatch(want) or _sha256(init) != want:
        raise Unavailable("rustup-init does not match its published sha256")
    os.chmod(init, 0o755)
    extra = {"RUSTUP_HOME": os.path.join(tools, "rustup"), "CARGO_HOME": os.path.join(tools, "cargo")}
    code, tail = run([init, "-y", "-q", "--no-modify-path", "--profile", "minimal", "--default-toolchain", channel,
                      "--component", "clippy", "--component", "rustfmt"], {**env, **extra}, checkout, 900)
    if code != 0:
        raise Unavailable(f"rustup could not install the {channel} toolchain (exit {code})")
    return {**extra, "PATH": os.path.join(extra["CARGO_HOME"], "bin")}


# A line that runs cargo with the network off: cargo's own flags and
# variable (doc.rust-lang.org/cargo/commands/cargo.html, "Manifest Options";
# doc.rust-lang.org/cargo/reference/config.html, `net.offline`).
_CARGO = re.compile(r"(?<![\w./-])cargo(?![\w.-])")
_OFFLINE = re.compile(r"(?<![\w-])(?:--offline|--frozen|CARGO_NET_OFFLINE=[\"']?(?:true|1)[\"']?)(?![\w-])")
_SKIP_DIRS = {".git", "target", "node_modules"}
MAX_LOCKS = 8
LOCK_DEPTH = 3


def offline_cargo(lines) -> bool:
    """Whether a line runs cargo offline, so its crates must already be here."""
    return any(isinstance(line, str) and _CARGO.search(line) and _OFFLINE.search(line) for line in lines)


def cargo_locks(checkout: str) -> list:
    """The folders (relative, "." for the root) holding both a Cargo.lock and
    a Cargo.toml, as files and not links, at most LOCK_DEPTH folders down
    and MAX_LOCKS of them, sorted; never inside .git, target or
    node_modules, or a hidden folder."""
    root = os.path.normpath(checkout)
    found = []
    for folder, dirs, files in os.walk(root):
        rel = os.path.relpath(folder, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")
                         and not os.path.islink(os.path.join(folder, d)) and depth < LOCK_DEPTH)
        if all(n in files and os.path.isfile(os.path.join(folder, n)) and not os.path.islink(os.path.join(folder, n))
               for n in ("Cargo.lock", "Cargo.toml")):
            found.append(rel)
    return sorted(found)[:MAX_LOCKS]


# Empty is none to cargo, and wins over its configuration files (doc.rust-lang.org/cargo/reference/config.html, `build.rustc-wrapper`).
NO_WRAPPER = {"RUSTC_WRAPPER": "", "RUSTC_WORKSPACE_WRAPPER": "", "CARGO_BUILD_RUSTC_WRAPPER": "", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER": ""}


_CLANG = re.compile(r"^clang\+\+-([0-9]{1,3})$")


def cxx_env(env: dict) -> dict:
    """{CC, CXX} for a machine whose only C++ compiler has a version in its
    name (the lab's shell image: clang-21 and no `c++`, images/agent-shell),
    as a build there is told to set them; {} when either is already set, the
    PATH has `c++` or `clang++`, or there is no such pair. cc-rs and make
    read these, so a line that only needs a compiler runs as the writer ran it
    (brodec#1513, #1549 on 2026-12-25: `failed to find tool "c++"`)."""
    if env.get("CC") or env.get("CXX"):
        return {}
    path = env.get("PATH", "")
    if shutil.which("c++", path=path) or shutil.which("clang++", path=path):
        return {}
    versions = set()
    for folder in path.split(os.pathsep):
        try:
            names = os.listdir(folder) if folder else []
        except OSError:
            continue
        for name in names:
            found = _CLANG.match(name)
            if found and shutil.which(name, path=folder) and shutil.which(f"clang-{found.group(1)}", path=path):
                versions.add(int(found.group(1)))
    if not versions:
        return {}
    newest = max(versions)
    return {"CC": f"clang-{newest}", "CXX": f"clang++-{newest}"}


def _namespace_ok(unshare: str) -> bool:
    """Whether this runner lets us run a program in a network namespace of its own."""
    try:
        return subprocess.run([unshare, "-rn", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def no_network(argv: list, env: dict) -> tuple[list, dict]:
    """`argv` and `env` for a cargo that cannot reach the network: in a
    network namespace with no interface up (`unshare -rn`) where the runner
    allows one, and everywhere cargo's own switch, every proxy at a closed
    port, and rustup told to install nothing: the `cargo` on the PATH may be
    rustup's proxy, which would fetch the toolchain a checkout pins before
    cargo reads its switch (rust-lang.github.io/rustup/environment-variables.html).
    And no compiler wrapper (`NO_WRAPPER`): a fetch compiles nothing, but
    cargo asks the wrapped compiler its version first, and a shared cache's
    wrapper (the lab runners' sccache) fails without a network, which read as
    crates that are missing."""
    closed = {name: "http://127.0.0.1:9" for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
    env = {**env, **closed, "NO_PROXY": "", "no_proxy": "", "CARGO_NET_OFFLINE": "true", "RUSTUP_AUTO_INSTALL": "0", **NO_WRAPPER}
    unshare = shutil.which("unshare")
    return ([unshare, "-rn", *argv] if unshare and _namespace_ok(unshare) else list(argv)), env


def _cargo_error(tail: str) -> str:
    """Cargo's own first error in what it printed, one line, or ''."""
    found = re.search(r"(?m)^error(?:\[\w+\])?: (.+)$", tail or "")
    return ": " + " ".join(found.group(1).split())[:200] if found else ""


def check_crates(checkout: str, env: dict, run=_run) -> list:
    """Checks, with no network (`no_network`), that the crates each Cargo.lock in the
    checkout pins are already staged where the CARGO_HOME of `env` finds
    them (`cargo fetch --locked` with CARGO_NET_OFFLINE=true: the lock file
    as it is, never updated, and nothing downloaded, whatever sources the
    checkout's own cargo configuration names). The folders checked: the
    first MAX_LOCKS (`cargo_locks`), each whatever the one before it gave.
    Raises Unavailable naming each that failed with cargo's own error (a
    crate not staged, a lock file the manifest no longer matches), or
    when cargo is not on the PATH."""
    cargo = shutil.which("cargo", path=env.get("PATH", ""))
    if not cargo:
        raise Unavailable("cargo is not on the PATH")
    folders, failed = cargo_locks(checkout), []
    for rel in folders:
        manifest = os.path.join(os.path.normpath(checkout), rel, "Cargo.toml")
        argv, offline = no_network([cargo, "fetch", "--locked", "--manifest-path", os.path.normpath(manifest)], env)
        code, tail = run(argv, offline, checkout, 900)
        if code != 0:
            failed.append(f"{os.path.normpath(os.path.join(rel, 'Cargo.lock'))} (exit {code}{_cargo_error(tail)})")
    if failed:
        raise Unavailable("with the network off, the crates these lock files pin are not all staged: " + ", ".join(failed))
    return folders


def provide_flutter(checkout: str, tools: str, env: dict, run=None) -> dict:
    """Flutter is the workflow's own step (control#2181: the version the
    checkout pins, checked against Flutter's manifest), run before this. Here
    it is missing only when that step could not set it up, and nothing here
    would do better: always Unavailable, so the lines that need it are
    writer-only (or, for the repository's own command, exit 127)."""
    raise Unavailable("the workflow's Flutter step did not set it up on this runner (an arm64 runner, or Flutter's manifest unreachable)")


def make_venv(venv: str, checkout: str, lines, env: dict, run=_run) -> str:
    """A virtualenv at `venv` with the checkout's Python requirements:
    '' when made, else why not (fixed words, the exit code). A venv it
    could not finish is removed again, so the line says what it lacks."""
    python = shutil.which("python3", path=env.get("PATH", "")) or "python3"
    code, _tail = run([python, "-m", "venv", venv], env, checkout, 300)
    if code != 0:
        shutil.rmtree(venv, ignore_errors=True)
        return f"python3 -m venv exited {code}"
    for args in python_installs(checkout, lines):
        code, _tail = run([os.path.join(venv, "bin", "python"), "-m", "pip", "install", "-q", "--disable-pip-version-check", *args], env, checkout, 900)
        if code != 0:
            shutil.rmtree(venv, ignore_errors=True)
            return f"pip install {' '.join(args)} exited {code}"
    return ""


def tools_folder(home: str) -> str:
    """Where the job keeps the toolchains it provides (under its own home)."""
    folder = os.path.join(home, ".engine-toolchains")
    os.makedirs(folder, exist_ok=True)
    return folder


# The session store's database tests and what they need (docs/sessions.md,
# "Tests"; .github/workflows/sessions.yml): Python with the store's
# requirements, and a Postgres at SESSIONS_TEST_DSN.
DSN_NAME = "SESSIONS_TEST_DSN"
_PG_PROGRAMS = re.compile(r"(?<![\w./-])(?:psql|pg_isready|createdb|dropdb|initdb|pg_ctl|pg_dump|pg_restore)(?![\w.-])")
_SESSIONS_TESTS = re.compile(r"(?<![\w.-])sessions/tests(?![\w.-])")
_DSN_ASSIGN = re.compile(r"(?<![\w-])" + DSN_NAME + r"""=(?:"([^"\n]{0,400})"|'([^'\n]{0,400})'|([^\s;&|'"]{1,400}))""")
_DSN_PAIR = re.compile(r"""([a-z_]{1,40})\s*=\s*(?:'((?:[^'\\]|\\.){0,200})'|([^\s']{0,200}))""")
_DSN_URL = re.compile(r"postgres(?:ql)?://(?:([^:@/\s]{1,63})(?::([^@/\s]{0,200}))?@)?([^:/\s?]{0,253})(?::([0-9]{1,5}))?(?:/([^?\s]{0,63}))?(?:\?\S*)?")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
INITDB_MAKES = ("postgres", "template1")   # the databases a new cluster has and takes logins on
CREATECLUSTER = "/etc/postgresql-common/createcluster.conf"   # Debian's and Ubuntu's
_PYTHON = re.compile(r"(?<![\w./-])(?:python3?(?:\.[0-9]{1,2})?|pytest|py\.test)(?![\w.-])")
_BARE_PYTHON = re.compile(r"(?<![\w./-])python(?![\w.-])")
_FOLDER = re.compile(r"(?<![\w./-])([A-Za-z0-9_][A-Za-z0-9_.-]{0,80})/")


def postgres_wanted(lines) -> bool:
    """Whether a line runs the store's database tests or a Postgres program."""
    return any(isinstance(line, str) and (DSN_NAME in line or _SESSIONS_TESTS.search(line) or _PG_PROGRAMS.search(line))
               for line in lines)


def line_dsn(lines) -> dict | None:
    """The first SESSIONS_TEST_DSN a line sets, as libpq's keywords (host,
    port, user, password, dbname), the defaults filled in as libpq's own
    (port 5432, user and database `postgres`); None when no line sets one.
    Raises Unavailable for one the job cannot serve: a host that is not this
    machine's loopback (a socket folder a line chose is open to whatever else
    can reach that folder), or a value it cannot read."""
    for line in lines:
        found = _DSN_ASSIGN.search(str(line or ""))
        if not found:
            continue
        text = next(group for group in found.groups() if group is not None)
        url = _DSN_URL.fullmatch(text.strip())
        if url:
            user, password, host, port, dbname = url.groups()
            fields = {"user": user, "password": password, "host": host, "port": port, "dbname": dbname}
        else:
            fields = {}
            for pair in _DSN_PAIR.finditer(text):
                fields[pair.group(1)] = pair.group(2) if pair.group(2) is not None else pair.group(3)
        dsn = {"host": fields.get("host") or "127.0.0.1", "port": fields.get("port") or "5432", "user": fields.get("user") or "postgres",
               "password": fields.get("password") or "", "dbname": fields.get("dbname") or fields.get("user") or "postgres"}
        if not dsn["port"].isdigit() or not 1 <= int(dsn["port"]) <= 65535:
            raise Unavailable("the line's SESSIONS_TEST_DSN has a port the job cannot listen on")
        if not _NAME.fullmatch(dsn["user"]) or not _NAME.fullmatch(dsn["dbname"]):
            raise Unavailable("the line's SESSIONS_TEST_DSN names a user or database the job does not make")
        if dsn["host"] not in _LOCAL_HOSTS:
            raise Unavailable("the line's SESSIONS_TEST_DSN names a host that is not this machine's loopback (127.0.0.1)")
        return dsn
    return None


def dsn_text(dsn: dict) -> str:
    """libpq's keyword form of a DSN (values without spaces or quotes)."""
    return " ".join(f"{key}={dsn[key]}" for key in ("host", "port", "user", "password", "dbname") if dsn.get(key))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def postgres_bin(path: str = "") -> str:
    """The folder of the runner's Postgres server programs (initdb and
    pg_ctl): on the PATH, else the newest /usr/lib/postgresql/<n>/bin; ''."""
    found = shutil.which("initdb", path=path or None)
    if found and shutil.which("pg_ctl", path=os.path.dirname(found)):
        return os.path.dirname(found)
    root = "/usr/lib/postgresql"
    versions = sorted((n for n in (os.listdir(root) if os.path.isdir(root) else []) if n.isdigit()), key=int, reverse=True)
    for version in versions:
        folder = os.path.join(root, version, "bin")
        if os.path.isfile(os.path.join(folder, "initdb")) and os.path.isfile(os.path.join(folder, "pg_ctl")):
            return folder
    return ""


def _install_postgres(env: dict, run) -> None:
    """Postgres from the runner's apt, as the workflow's Go step installs
    build-essential (passwordless sudo on the lane's runners; the proxy by
    the environment, never on the command line). Debian's package makes and
    starts a cluster of its own on port 5432; its setting is turned off
    between the two installs, as the official Postgres image does, so only
    the job's own cluster ever runs. Raises Unavailable."""
    keep = ",".join(k for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY") if env.get(k))
    sudo = ["sudo", "-n"] + ([f"--preserve-env={keep}"] if keep else [])
    install = sudo + ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "-qq"]
    for what, argv in (("read its package lists", sudo + ["apt-get", "update", "-qq"]),
                       ("install postgresql-common", install + ["postgresql-common"]),
                       ("be told to start no cluster", sudo + ["sed", "-ri", r"s/^#?\s*create_main_cluster\b.*$/create_main_cluster = false/", CREATECLUSTER]),
                       ("install postgresql", install + ["postgresql"])):
        code, _tail = run(argv, env, "/", 900)
        if code != 0:
            raise Unavailable(f"apt-get could not {what} (exit {code})")


def provide_postgres(tools: str, env: dict, lines, run=_run, bindir: str = "") -> dict:
    """A throwaway Postgres cluster for the lines, under `tools`: at the
    address, port, user and database of the DSN a line sets, else at one the
    job chooses. {"PATH": the server's bin folder, "SESSIONS_TEST_DSN": its
    DSN, "PGPASSWORD": its login's password, "data": its folder}. The caller
    exports the DSN only when no line sets one, the password always, and
    stops the cluster with stop_postgres. Raises Unavailable."""
    dsn = line_dsn(lines) or {"host": "127.0.0.1", "port": str(_free_port()), "user": "postgres", "password": "", "dbname": "postgres"}
    bindir = bindir or postgres_bin(env.get("PATH", ""))
    if not bindir:
        _install_postgres(env, run)
        bindir = postgres_bin(env.get("PATH", ""))
        if not bindir:
            raise Unavailable("no initdb and pg_ctl after installing postgresql")
    folder = os.path.join(tools, "postgres")
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    data, log = os.path.join(folder, "data"), os.path.join(folder, "server.log")
    # Every login needs a password, the cluster's own programs' too. A DSN with none gets one made here: libpq takes it
    # from PGPASSWORD, so the line still runs as written.
    password = dsn["password"] or secrets.token_hex(12)
    env = dict(env, PGPASSWORD=password)
    pwfile = os.path.join(folder, "pwfile")
    with open(os.open(pwfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        handle.write(password + "\n")
    code, _tail = run([os.path.join(bindir, "initdb"), "-D", data, "-U", dsn["user"], f"--pwfile={pwfile}", "-E", "UTF8", "--no-locale",
                       "--auth=scram-sha-256", "--no-sync"], env, folder, 300)
    os.remove(pwfile)
    if code != 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise Unavailable(f"initdb exited {code}")
    # Loopback only, and no Unix socket at all (pg_ctl hands this to a shell; every value was checked by line_dsn).
    options = (f"-p {dsn['port']} -c listen_addresses='{dsn['host']}' -c unix_socket_directories='' "
               "-c fsync=off -c full_page_writes=off -c max_connections=200")
    code, _tail = run([os.path.join(bindir, "pg_ctl"), "-D", data, "-l", log, "-w", "-t", "60", "-o", options, "start"], env, folder, 120)
    if code != 0:
        # One that came up too late is stopped too.
        stop_postgres(data, bindir, env, run)
        raise Unavailable(f"pg_ctl could not start Postgres on port {dsn['port']} (exit {code})")
    if dsn["dbname"] not in INITDB_MAKES:
        code, _tail = run([os.path.join(bindir, "createdb"), "-h", dsn["host"], "-p", dsn["port"], "-U", dsn["user"],
                           "--maintenance-db=postgres", dsn["dbname"]], env, folder, 60)
        if code != 0:
            stop_postgres(data, bindir, env, run)
            raise Unavailable(f"createdb exited {code}")
    return {"PATH": bindir, DSN_NAME: dsn_text(dict(dsn, password=password)), "PGPASSWORD": password, "data": data}


def stop_postgres(data: str, bindir: str, env: dict, run=_run) -> bool:
    """Stops the cluster provide_postgres started and removes its files.
    False, with a warning and the files left where they are, when it is not
    known to have stopped: a running server's files are never deleted."""
    if not data:
        return True
    pidfile = os.path.join(data, "postmaster.pid")   # the server's own: there while it runs
    if os.path.isfile(pidfile):
        code, _tail = run([os.path.join(bindir, "pg_ctl"), "-D", data, "-m", "immediate", "-w", "-t", "50", "stop"], env, os.path.dirname(data), 60)
        if code != 0 and os.path.isfile(pidfile):
            print(f"::warning::The tests job could not stop its Postgres (pg_ctl stop exited {code}); its files are left in {data}.")
            return False
    shutil.rmtree(os.path.dirname(data), ignore_errors=True)
    return True


def folder_requirements(checkout: str, lines) -> list:
    """`<folder>/requirements.txt` of each top folder of the checkout that a
    Python line of the store's database tests names (`sessions/tests` names
    `sessions`), in order. Other lines' Python is as it was."""
    out = []
    for line in lines:
        if not (isinstance(line, str) and _PYTHON.search(line) and postgres_wanted([line])):
            continue
        for found in _FOLDER.finditer(line):
            name = os.path.join(found.group(1), "requirements.txt")
            path = os.path.join(checkout, name)
            if name not in out and ".." not in found.group(1) and os.path.isfile(path) and not os.path.islink(path):
                out.append(name)
    return out


def provide_python(checkout: str, tools: str, env: dict, lines, run=_run) -> dict:
    """What the Python lines need that the job's PATH lacks: the requirements
    of the folders they name in one virtualenv (its bin first on the PATH:
    `python`, `python3`, the packages), else a bare `python` when a line runs
    one and the PATH has only `python3`. {} when nothing is needed; else
    {"PATH": folder}. Raises Unavailable."""
    path = env.get("PATH", "")
    wanted = folder_requirements(checkout, lines)
    if not wanted:
        if not any(isinstance(line, str) and _BARE_PYTHON.search(line) for line in lines) or shutil.which("python", path=path):
            return {}
        python3 = shutil.which("python3", path=path)
        if not python3:
            raise Unavailable("the runner has no python3")
        shim = os.path.join(tools, "python-shim")
        shutil.rmtree(shim, ignore_errors=True)
        os.makedirs(shim)
        os.symlink(python3, os.path.join(shim, "python"))
        return {"PATH": shim}
    for name in wanted:
        # Never less than sessions.yml's own install, whatever the checkout says: no hashes, no install.
        if "--hash=" not in _read(checkout, name):
            raise Unavailable(f"{name} pins no hashes, and the job installs only files it can check")
    venv = os.path.join(tools, "python")
    shutil.rmtree(venv, ignore_errors=True)
    code, _tail = run([shutil.which("python3", path=path) or "python3", "-m", "venv", venv], env, checkout, 300)
    if code != 0:
        shutil.rmtree(venv, ignore_errors=True)
        raise Unavailable(f"python3 -m venv exited {code}")
    for name in wanted:
        code, _tail = run([os.path.join(venv, "bin", "python"), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                           "--require-hashes", "--only-binary=:all:", "-r", name], env, checkout, 900)
        if code != 0:
            shutil.rmtree(venv, ignore_errors=True)
            raise Unavailable(f"pip install -r {name} exited {code}")
    return {"PATH": os.path.join(venv, "bin")}
