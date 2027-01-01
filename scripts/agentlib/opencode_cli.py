"""A ghost's coding run through OpenCode, the twin of agentlib/codex_cli.py:
the same prompt, clone, checks and rules as a run on Claude Code or Codex,
with the lab's model gateway as OpenCode's one provider.

The CLI is the pinned release asset from GitHub (agentlib/pins.py: version
and SHA-256 from the release's SHA256SUMS), one native binary in a tarball
(`opencode-linux-<arch>.tar.gz`, the binary alone at its root). It speaks
either the Chat Completions or the Responses API to the gateway, through
OpenCode's own built-in OpenAI-compatible provider packages, with the
business's gateway key from the environment (`{env:LAB_GATEWAY_KEY}`): never a
person's sign-in, never a key in a file, never an npm package fetched at run
time.

OpenCode 2.4.3 (config v2): `providers`, `policies`, `permissions`, `mcp`
`{servers}`, `plugins`, `websearch`, `update`. Every other provider is denied
by policy, the models catalogue is not fetched, no project or Claude Code
config is read, and everything it keeps (its database, caches, state) lives
under the run's own HOME.

`run_exec` answers in the shape `codex_cli.run_exec` does ({ok, text, turns,
subtype, limited, error, usage, usage_windows, resets_at, sources}, plus
`stop_reason` and `tokens` on success), so work.py can switch harness with one
`if`. A run that prints nothing for `stall_seconds` is stopped (`stalled`);
a 429 or usage-limit wording from the gateway is `limited`; nothing here
retries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import tarfile
import threading
import time
import urllib.parse
import urllib.request

from . import claude_cli, egress as egress_mod, labread, machine as machine_mod, progresswatch

__all__ = ["ensure_cli", "write_config", "run_exec", "parse_events", "summary", "RELEASE_URL", "KEY_ENV", "PACKAGES"]

RELEASE_URL = "https://github.com/anomalyco/opencode/releases/download/v{version}/opencode-linux-{arch}.tar.gz"
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
# The archive holds the binary alone, at its root (packages/cli/script/pack.ts).
_MEMBER = "opencode"
KEY_ENV = "LAB_GATEWAY_KEY"
PROVIDER = "lab"
# Who called, for the gateway's counters (codex_cli.END_USER_HEADER): sent as
# the provider's own header on every request.
END_USER_HEADER = "x-litellm-end-user-id"
END_USER_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
# OpenCode's built-in provider packages (packages/core/src/provider.ts): the
# only package names the config ever names.
PACKAGES = {
    "chat": "@opencode/ai/providers/openai-compatible",
    "responses": "@opencode/ai/providers/openai-compatible/responses",
}
OUTPUT_TOKENS = 32_000
_LIMIT = re.compile(r"\b429\b|rate.?limit|usage limit|too many requests|quota", re.I)
_GRACE = 10   # seconds between SIGTERM and SIGKILL


def ensure_cli(version: str, sha256: dict, dest: str, machine: str | None = None) -> str:
    """Download the pinned OpenCode release for this machine's architecture
    from GitHub, check its SHA-256 before anything of it is unpacked, unpack
    the one binary; return it. A machine with no pin stops before anything
    is downloaded."""
    if not isinstance(sha256, dict):
        raise ValueError("OpenCode's checksums are one per architecture ({arch: sha256})")
    arch = machine_mod.npm_arch(machine, sha256)
    if not _VERSION.match(version) or not isinstance(sha256[arch], str) or not _SHA256.match(sha256[arch]):
        raise ValueError("bad OpenCode version or checksum")
    sha256 = sha256[arch]
    binary = os.path.join(dest, "opencode")
    if os.path.exists(binary):
        return binary
    os.makedirs(dest, exist_ok=True)
    archive = os.path.join(dest, "opencode.tar.gz")
    digest = hashlib.sha256()
    with urllib.request.urlopen(RELEASE_URL.format(version=version, arch=arch), timeout=600) as response, open(archive, "wb") as out:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != sha256:
        os.remove(archive)
        raise RuntimeError(f"OpenCode {version} ({arch}): checksum mismatch, not running it")
    try:
        with tarfile.open(archive, "r:gz") as tar:
            member = tar.getmember(_MEMBER)
            if not member.isfile():
                raise RuntimeError("unexpected archive layout")
            with tar.extractfile(member) as source, open(binary, "wb") as out:
                while True:
                    chunk = source.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
    except KeyError as error:
        raise RuntimeError("unexpected archive layout") from error
    finally:
        os.remove(archive)
    os.chmod(binary, 0o755)
    return binary


def _base_url(gateway_url: str) -> str:
    """The gateway's OpenAI-compatible root: the provider packages add
    `/chat/completions` or `/responses` to it, so it ends in /v1 (as
    codex_cli's `base_url` does)."""
    url = gateway_url.rstrip("/")
    return url if url.endswith("/v1") else url + "/v1"


def _mcp(name: str, server: dict) -> dict:
    """One server of the engine's Claude-style MCP config, as OpenCode's
    `mcp.servers.<name>`: `url` → remote, `command` → local. Code Mode is
    off, so the model sees the server's tools as tools."""
    if not isinstance(server, dict):
        raise ValueError(f"MCP server {name}: not an object")
    kind = server.get("type")
    if server.get("url") and kind in (None, "http", "sse", "remote", "streamable-http"):
        out = {"type": "remote", "url": str(server["url"]), "oauth": False, "codemode": False}
        if server.get("headers"):
            out["headers"] = {str(k): str(v) for k, v in server["headers"].items()}
        return out
    if server.get("command") and kind in (None, "stdio", "local"):
        command = server["command"]
        command = [str(part) for part in command] if isinstance(command, list) else [str(command)]
        out = {"type": "local", "command": command + [str(arg) for arg in server.get("args") or []], "codemode": False}
        env = server.get("env") or server.get("environment")
        if env:
            out["environment"] = {str(k): str(v) for k, v in env.items()}
        return out
    raise ValueError(f"MCP server {name}: neither a url nor a command")


def _plugin(path) -> str | dict:
    """A local plugin path, absolute (OpenCode loads an absolute target as a
    local plugin, packages/core/src/plugin/module.ts); a package name is
    refused, so nothing is ever installed from npm. `{"path", "options"}`
    is the same with the plugin's options: OpenCode's `{package, options}`
    entry, which it hands the plugin as `ctx.options`."""
    if isinstance(path, dict):
        options = path.get("options") or {}
        if set(path) - {"path", "options"} or not isinstance(options, dict):
            raise ValueError("a plugin with options is {path, options}")
        return {"package": _plugin(path.get("path")), "options": options}
    if not isinstance(path, str) or not path:
        raise ValueError("a plugin is a local path")
    if path.startswith("file://"):
        path = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
    if not (os.path.isabs(path) or path.startswith(("./", "../", "~/"))):
        raise ValueError(f"plugin {path!r}: only local plugin paths, never a package name")
    return os.path.abspath(os.path.expanduser(path))


# The agents a headless `opencode run` may act as: `build` (its default) and
# the `general` subagent it may hand work to. Each gets the turn limit, when
# the run has one (a quick ticket's own, agentlib/quicktrial.py); a writer's
# run otherwise has none and ends when it stops making progress
# (agentlib/progresswatch.py).
STEP_LIMIT_AGENTS = ("build", "general")


def write_config(config_dir: str, gateway_url: str, model: str, api: str, mcp_servers: dict | None = None,
                 context_tokens: int = 128_000, plugins: list | None = None, max_turns: int = 0, end_user: str = "") -> str:
    """OpenCode's config (`opencode.json`): the lab's gateway as its one
    provider and every other provider denied, the key from the environment,
    no web search, no update, every tool permitted (the job's machine is the
    sandbox, docs/security.md). `end_user`: the name the gateway counts
    this writer's calls under, as the provider's header `END_USER_HEADER`."""
    if api not in PACKAGES:
        raise ValueError(f"api is one of {sorted(PACKAGES)}")
    if not model or "#" in model:
        raise ValueError("bad model name")
    if end_user and not END_USER_RE.fullmatch(end_user):
        raise ValueError("end_user is a short lowercase name")
    context_tokens = int(context_tokens)
    if context_tokens <= 0:
        raise ValueError("context_tokens is a positive number")
    os.makedirs(config_dir, exist_ok=True)
    config = {
        "model": f"{PROVIDER}/{model}",
        "update": "disable",
        "share": "disabled",
        "websearch": False,
        # The `todowrite` tool, off unless asked for (OpenCode's config docs,
        # "Todos"). The layer's keep-going behaviour (harness/opencode-layer,
        # todoContinuation) reads the model's own todo list from it, so
        # without it that behaviour never fires.
        "experimental": {"todo": True},
        "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        "policies": [
            {"action": "provider.use", "resource": "*", "effect": "deny"},
            {"action": "provider.use", "resource": PROVIDER, "effect": "allow"},
        ],
        "providers": {
            PROVIDER: {
                "name": "the lab gateway",
                "settings": {"baseURL": _base_url(gateway_url), "apiKey": "{env:%s}" % KEY_ENV},
                **({"headers": {END_USER_HEADER: end_user}} if end_user else {}),
                "models": {
                    model: {
                        "name": model,
                        "package": PACKAGES[api],
                        "limit": {"context": context_tokens, "output": min(OUTPUT_TOKENS, max(1024, context_tokens // 4))},
                        "cost": {"input": 0, "output": 0, "cache": {"read": 0, "write": 0}},
                    },
                },
            },
        },
    }
    if max_turns:
        # The business's turn limit (business.yml `limits.max_turns`), as
        # OpenCode's own step limit on the agent `run` uses: after that many
        # steps its tools are disabled and the model must answer in text, so
        # the run ends with what it made (`STEP_LIMIT_AGENTS`).
        if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
            raise ValueError("max_turns is a positive whole number")
        config["agent"] = {name: {"steps": max_turns} for name in STEP_LIMIT_AGENTS}
    servers = {name: _mcp(name, server) for name, server in sorted((mcp_servers or {}).items())}
    if servers:
        config["mcp"] = {"servers": servers}
    if plugins:
        config["plugins"] = [_plugin(path) for path in plugins]
    path = os.path.join(config_dir, "opencode.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return path


def parse_events(stdout: bytes) -> list:
    """The CLI's JSON lines (`opencode run --format json`); a line that is
    not a JSON object is skipped."""
    out = []
    for line in stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            out.append(event)
    return out


def _part(event: dict) -> dict:
    return event.get("part") if isinstance(event.get("part"), dict) else {}


def _number(value) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


STEP_TOKEN_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write")


def step_usage(event) -> tuple[str, dict] | None:
    """(step id, its tokens) of a `step_finish` event, as `summary` counts them."""
    if not isinstance(event, dict) or event.get("type") != "step_finish":
        return None
    part = _part(event)
    tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    row = {"input": tokens.get("input"), "output": tokens.get("output"), "reasoning": tokens.get("reasoning"),
           "cache_read": cache.get("read"), "cache_write": cache.get("write")}
    return str(part.get("id") or ""), {name: n for name, value in row.items() if (n := claude_cli._count(value)) is not None}


def summary(events: list) -> dict:
    """{text, turns, error, usage, completed, stop_reason} from a run's
    events. The answer is the last assistant message's text: OpenCode prints
    a text part as it ends and, when the part grew after that, the rest of it
    again at the end of the run (noninteractive.ts `reconcile`), so the
    pieces of that last message are joined. A turn is one `step_finish`;
    usage is their tokens and cost summed; an `error` event is why the run
    did not finish."""
    texts: list = []        # (messageID, text) in order
    turns, error, last_error_at, last_text_at, stop_reason, retry = 0, "", -1, -1, "", ""
    usage = {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost": 0}
    for index, event in enumerate(events):
        kind = event.get("type")
        part = _part(event)
        if kind == "text" and isinstance(part.get("text"), str):
            texts.append((part.get("messageID") or "", part["text"]))
            last_text_at = index
        elif kind == "step_finish":
            turns += 1
            stop_reason = str(part.get("reason") or "")
            tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            usage["input_tokens"] += _number(tokens.get("input"))
            usage["output_tokens"] += _number(tokens.get("output"))
            usage["reasoning_tokens"] += _number(tokens.get("reasoning"))
            usage["cache_read_tokens"] += _number(cache.get("read"))
            usage["cache_write_tokens"] += _number(cache.get("write"))
            usage["cost"] += _number(part.get("cost"))
        elif kind == "error":
            said = event.get("error")
            error = str((said.get("message") if isinstance(said, dict) else said) or "error")
            last_error_at = index
        elif kind == "retry":
            said = event.get("error")
            retry = str((said.get("message") if isinstance(said, dict) else said) or "")
    text = ""
    if texts:
        last = texts[-1][0]
        text = "".join(piece for message, piece in texts if message == last) if last else texts[-1][1]
    # Finished: at least one step ended, and no error came after the answer.
    completed = turns > 0 and (last_error_at < 0 or last_error_at < last_text_at)
    return {"text": text, "turns": turns, "error": error, "usage": usage if turns else None, "completed": completed,
            "stop_reason": stop_reason, "retry_error": retry}


def _stop(process) -> None:
    """SIGTERM to the CLI's process group (OpenCode cancels its session on
    it), then SIGKILL after a grace period."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except OSError:
            try:
                process.send_signal(sig)
            except OSError:
                pass
        try:
            process.wait(timeout=_GRACE)
            return
        except subprocess.TimeoutExpired:
            continue


def _execute(args: list, stdin: bytes, cwd: str, env: dict, timeout: int, stall_seconds: float, on_message=None, on_start=None):
    """Run the CLI in its own process group, read its output line by line
    (each JSON line to `on_message`), and stop it on the wall-clock timeout
    or when no new line came for `stall_seconds`. Returns (code, stdout,
    why) with why "" | "timeout" | "stalled". Its stderr is dropped:
    nothing of a transcript belongs in a job log. claude_cli._execute has no
    stall timer, so this is its twin with one."""
    process = subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd, env=env, start_new_session=True,
    )
    if on_start is not None:
        try:
            on_start(process)
        except Exception:  # noqa: BLE001 - never changes the run
            pass
    chunks: list = []
    last_line = [time.monotonic()]

    def feed() -> None:
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except OSError:
            pass

    def read() -> None:
        for raw in iter(process.stdout.readline, b""):
            chunks.append(raw)
            last_line[0] = time.monotonic()
            if on_message is None:
                continue
            stripped = raw.strip()
            if not stripped.startswith(b"{"):
                continue
            try:
                message = json.loads(stripped)
            except (ValueError, RecursionError):
                continue
            try:
                on_message(message)
            except Exception:  # noqa: BLE001 - the transcript never changes the run
                pass

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=read, daemon=True)]
    for thread in threads:
        thread.start()
    started = time.monotonic()
    why = ""
    while True:
        try:
            process.wait(timeout=min(1.0, max(0.05, stall_seconds / 4)))
            break
        except subprocess.TimeoutExpired:
            now = time.monotonic()
            if now - started >= timeout:
                why = "timeout"
            elif now - last_line[0] >= stall_seconds:
                why = "stalled"
            if why:
                _stop(process)
                break
    threads[1].join(30)
    try:
        process.stdout.close()
    except OSError:
        pass
    return process.returncode, b"".join(chunks), why


_SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{26}")


def session_of(events: list) -> str:
    """This run's session id (the first event's `sessionID`), when it is
    shaped as OpenCode makes them; else ""."""
    for event in events:
        value = event.get("sessionID")
        if isinstance(value, str) and _SESSION_ID.fullmatch(value):
            return value
    return ""


def run_env(binary: str, *, key: str, gateway_url: str, model: str, api: str, home: str, context_tokens: int, extra_env: dict | None = None,
            egress_temp: str = "", mcp_servers: dict | None = None, plugins: list | None = None, max_turns: int = 0, end_user: str = "") -> dict:
    """OpenCode's environment for a run under `home` (its config written
    there): the run's own, and `export_session` / `import_session`'s."""
    os.makedirs(home, exist_ok=True)
    xdg = {"XDG_CONFIG_HOME": os.path.join(home, ".config"), "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
           "XDG_CACHE_HOME": os.path.join(home, ".cache"), "XDG_STATE_HOME": os.path.join(home, ".local", "state")}
    for path in xdg.values():
        os.makedirs(path, exist_ok=True)
    config = write_config(os.path.join(xdg["XDG_CONFIG_HOME"], "opencode"), gateway_url, model, api, mcp_servers, context_tokens, plugins, max_turns,
                          end_user=end_user)
    env = {
        "PATH": os.path.dirname(binary) + ":" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": home,
        "LANG": "C.UTF-8",
        **xdg,
        "OPENCODE_CONFIG": config,
        "OPENCODE_DB": os.path.join(xdg["XDG_DATA_HOME"], "opencode", "opencode.db"),
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_FREE_MODELS": "1",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        KEY_ENV: key,
    }
    # The image's Rust, found under the run's own HOME (claude_cli.toolchain_env).
    env.update(claude_cli.toolchain_env(os.environ))
    env.update(egress_mod.proxy_env(os.environ, egress_temp))
    # A lab ticket's run on the lab-read shell (agentlib/labread.py, P2-7): kubectl and Vault reads, past the proxy.
    env.update(labread.tools_env(os.environ))
    # The gateway is inside the lab: reached directly, but through the egress
    # proxy's run port when the run's gateway key is held there.
    egress_mod.route_gateway(env, os.environ, egress_temp, gateway_url)
    env.update(extra_env or {})
    return env


def export_session(binary: str, env: dict, workdir: str, session_id: str, timeout: int = 120) -> bytes | None:
    """The session `session_id` as OpenCode exports it (`opencode session
    export <id>`: one JSON document, its info and messages), for the next
    fix round (docs/how-it-works.md, "The writer's session"); None when it
    cannot be had, or names another session."""
    if not _SESSION_ID.fullmatch(session_id or ""):
        return None
    try:
        done = subprocess.run([binary, "session", "export", session_id, "--standalone"], cwd=workdir, env=env, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        document = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if done.returncode != 0 or not isinstance(document, dict) or (document.get("info") or {}).get("id") != session_id:
        return None
    return done.stdout


def import_session(binary: str, env: dict, workdir: str, path: str, session_id: str, timeout: int = 120) -> bool:
    """Put an exported session back (`opencode session import <file>`):
    True when OpenCode says it imported exactly that session."""
    try:
        done = subprocess.run([binary, "session", "import", path, "--standalone"], cwd=workdir, env=env, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and f"Imported session: {session_id}" in done.stdout.decode("utf-8", "replace")


def run_exec(binary: str, prompt: str, *, key: str, gateway_url: str, model: str, api: str, workdir: str, home: str, timeout: int,
             stall_seconds: float = 600, context_tokens: int, extra_env: dict | None = None, egress_temp: str = "",
             mcp_servers: dict | None = None, plugins: list | None = None, on_message=None, on_start=None, resume: str = "", max_turns: int = 0,
             token_limit: int = 0, cached_input_weight: float = 1.0, progress=None, no_progress: dict | None = None, end_user: str = "") -> dict:
    """One headless run of OpenCode in `workdir`, the prompt on stdin, its
    own private server (`--standalone`), every permission granted (`--auto`
    and the config's rules: the job's machine is the sandbox, as for Claude
    Code's `bypassPermissions`). With `resume`, a session already imported
    under `home` is forked and goes on (`--session <id> --fork`: a new id;
    an unknown id is refused, "Session not found", never made anew). The
    answer's `session_id` is this run's."""
    nothing = {"usage": None, "usage_windows": [], "resets_at": None, "sources": [], "session_id": ""}
    # The run's token limit, from each step's own tokens as it ends, never
    # told to the model (ticket 1571; claude_cli.TokenMeter). 0: none.
    # Cache reads weigh `cached_input_weight` (limits.cached_input_weight).
    # `progress`: the progress check, as for Claude Code.
    meter = (claude_cli.TokenMeter(token_limit, read=step_usage, fields=STEP_TOKEN_FIELDS, weights={"cache_read": cached_input_weight},
                                     progress=progress)
             if token_limit and token_limit > 0 else None)
    if meter is not None:
        on_message, on_start = meter.wrap(on_message, on_start)
    # `no_progress`: the no-progress check, as for Claude Code (agentlib/progresswatch.py).
    watch = progresswatch.make(no_progress, moved=progress)
    if watch is not None:
        on_message, on_start = watch.wrap(on_message, on_start)
    env = run_env(binary, key=key, gateway_url=gateway_url, model=model, api=api, home=home, context_tokens=context_tokens, extra_env=extra_env,
                  egress_temp=egress_temp, mcp_servers=mcp_servers, plugins=plugins, max_turns=max_turns, end_user=end_user)
    args = [binary, "run", "--standalone", "--format", "json", "--auto", "-m", f"{PROVIDER}/{model}", "--title", "ghost", "--archived"]
    if resume:
        args += ["--session", resume, "--fork"]
    try:
        code, stdout, why = _execute(args, prompt.encode(), workdir, env, timeout, stall_seconds, on_message=on_message, on_start=on_start)
    except OSError as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"could not start the CLI: {type(error).__name__}", **nothing}
    events = parse_events(stdout)
    found = summary(events)
    nothing["session_id"] = session_of(events)
    if meter is not None:
        # What the run counted against its limit, cache reads weighed: on every answer, for the spent line.
        nothing["counted"] = meter.total
    turns = found["turns"] or None
    if meter is not None and meter.hit:
        # Ended by the engine at the run's token limit: its own end, never a memory kill or a stall.
        return {"ok": False, "text": "", "turns": turns, "subtype": "token_limit", "limited": False,
                "error": f"{meter.ended()} (cached input weighed at {cached_input_weight:g})", "stalled": meter.stalled, **nothing, "tokens": found["usage"]}
    ended = progresswatch.stopped(watch, turns=turns, **nothing, tokens=found["usage"])
    if ended is not None:
        # Ended by the engine: the run had stopped making progress. Its own end, never a stall or a memory kill.
        return ended
    if why == "timeout":
        return {"ok": False, "text": "", "turns": turns, "subtype": "timeout", "limited": False, "error": f"timed out after {int(timeout) // 60} min", **nothing}
    if why == "stalled":
        return {"ok": False, "text": "", "turns": turns, "subtype": "stalled", "limited": False,
                "error": f"no output for {int(stall_seconds) // 60} min {int(stall_seconds) % 60} s: stopped", **nothing}
    if code != 0 or not found["completed"] or not found["text"].strip():
        said = found["error"] or found["retry_error"]
        why = found["error"] or (f"the CLI exited {code}" + (f" after retrying: {said}" if said else ""))
        limited = bool(_LIMIT.search(said or ""))
        # Killed by SIGKILL: in the sandbox's VM, the out-of-memory killer (this
        # function's own stop for a timeout or a stall returned above). As Claude Code's.
        killed = {"killed": True} if code in (-9, 137) else {}
        return {"ok": False, "text": "", "turns": found["turns"], "subtype": "limited" if limited else "error", "limited": limited,
                "error": ("the model gateway refused for the plan's limit: " if limited else "") + re.sub(r"\s+", " ", why)[:300], **nothing, **killed}
    # The step limit reached: OpenCode forced a text-only answer. The run
    # ends with what it made, as a Claude Code run out of turns does.
    out_of_turns = bool(max_turns) and isinstance(found["turns"], int) and found["turns"] >= max_turns
    return {"ok": True, "text": found["text"], "turns": found["turns"], "subtype": "error_max_turns" if out_of_turns else "success", "limited": False,
            "error": "", "stop_reason": found["stop_reason"], **nothing, "tokens": found["usage"]}
