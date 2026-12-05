"""Running the Claude Code CLI headless, and reading what a run left behind.

Every model run in this repository goes through `run_print`: the pinned CLI
binary, `claude -p`, a clean HOME, no MCP servers but the ones passed in (the
agent's `ghosts` tool, when its run has a session grant), nothing saved, and an
environment that holds only what is passed in (so the model's process never
inherits a workflow's other variables or tokens).
  * work.py: full tools and `--permission-mode bypassPermissions`, in the
    target repository's checkout, with that repository's own project settings
    and CLAUDE.md.
  * schedule.py: read-only tools, in an empty directory, no settings.
  * review.py (the second reviewer): no tools at all.

Output. The CLI runs with `--output-format stream-json --verbose`: one JSON
message per line, the last of them the same `result` object that
`--output-format json` prints alone. A single JSON document (an object, or a
list of messages) is still read as before. Of the messages only the result
and the account's usage are kept (`rate_limit_event`, agentlib/usage.py):
the binding window's utilization and reset time come back as `usage`, and
for a run a limit cut short, when that limit lifts as `resets_at`.

Usage limits. When a subscription hits its limit the run ends early. What is
matched here was derived from how this CLI version reports other API errors
(`is_error: true`, the message in `result`, `api_error_status`); it is
UNPROVEN until a real limit is hit. See docs/accounts.md.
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
import urllib.request
from datetime import datetime, timezone

from . import cachelife
from . import egress as egress_mod
from . import machine as machine_mod
from . import usage as usage_mod

__all__ = ["ensure_cli", "run_print", "summarise", "usage_limited", "parse_output", "LIMIT_PATTERNS"]

NPM_URL = "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-{arch}/-/claude-code-linux-{arch}-{version}.tgz"
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SHA512 = re.compile(r"^[0-9a-f]{128}$")

# Text the CLI is known or expected to print when a subscription limit ends a
# run. Checked only against the final result of a run that ended in an error.
LIMIT_PATTERNS = (
    r"usage limit reached",
    r"hit your (?:[a-z0-9-]+ )?limit",
    r"(?:session|weekly|5-hour|five-hour|daily|opus|sonnet|fable) limit reached",
    r"limit reached.{0,40}resets",
    r"out of (?:extra )?usage",
    r"usage limit .{0,40}reset",
)
_LIMIT = re.compile("|".join(LIMIT_PATTERNS), re.I)


def ensure_cli(version: str, sha512: dict, dest: str, machine: str | None = None) -> str:
    """Download the pinned CLI for this machine's architecture from npm, check
    its SHA-512, return the binary. `sha512` is {arch: hex} (agentlib/pins.py);
    a machine with no pin stops before anything is downloaded.

    The platform package holds one native binary, so no Node and no install
    script are involved.
    """
    if not isinstance(sha512, dict):
        raise ValueError("the CLI's checksums are one per architecture ({arch: sha512})")
    arch = machine_mod.npm_arch(machine, sha512)
    if not _VERSION.match(version) or not _SHA512.match(sha512[arch]):
        raise ValueError("bad CLI version or checksum")
    sha512 = sha512[arch]
    binary = os.path.join(dest, "claude")
    if os.path.exists(binary):
        return binary
    os.makedirs(dest, exist_ok=True)
    archive = os.path.join(dest, "claude.tgz")
    digest = hashlib.sha512()
    with urllib.request.urlopen(NPM_URL.format(version=version, arch=arch), timeout=300) as response, open(archive, "wb") as out:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != sha512:
        os.remove(archive)
        raise RuntimeError(f"Claude Code {version} ({arch}): checksum mismatch, not running it")
    with tarfile.open(archive, "r:gz") as tar:
        member = tar.getmember("package/claude")
        if not member.isfile():
            raise RuntimeError("unexpected archive layout")
        with tar.extractfile(member) as source, open(binary, "wb") as out:
            while True:
                chunk = source.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
    os.chmod(binary, 0o755)
    os.remove(archive)
    return binary


def tools_env(home: str, extra_env: dict | None = None, egress_temp: str = "") -> dict:
    """The environment the CLI gives the model's tools: PATH, HOME, the
    lane egress proxy's settings with this run's grant, and the run's own
    additions (AGENT_OUT and the like). Never the account's token: the CLI
    keeps it out of its tools' environment, and the wheel's terminal
    (agentlib/wheel.py) starts from exactly this."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": home,
        "LANG": "C.UTF-8",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    env.update(egress_mod.proxy_env(os.environ, egress_temp))
    env.update(extra_env or {})
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    return env


def run_print(
    binary: str,
    prompt: str,
    *,
    token: str,
    workdir: str,
    home: str,
    max_turns: int,
    tools: str = "",
    allowed_tools: str = "",
    permission_mode: str = "",
    setting_sources: str = "",
    system_prompt: str = "",
    model: str = "",
    extra_env: dict | None = None,
    timeout: int = 600,
    subprocess_scrub: str | None = None,
    mcp_config: str = "",
    settings: str = "",
    egress_temp: str = "",
    on_message=None,
    on_start=None,
    persist_session: bool = False,
    resume: str = "",
) -> dict:
    """One headless run. Returns {ok, text, turns, subtype, limited, error,
    usage, resets_at}, plus `stop_reason` (why the model's last message
    ended) when it worked. `usage` is the account's binding window after
    the run (agentlib/usage.py `summary`), or None; `resets_at` (unix
    seconds) is when the limit that cut a limited run short lifts, when the
    run said so, else None.

    `tools` is the whole set of built-in tools the model has ("" = none,
    "default" = all). `allowed_tools` are the calls it may make without a
    prompt; there is nobody to prompt, so anything else is denied, unless
    `permission_mode` is `bypassPermissions` (agent runs only).
    `setting_sources` is "" (ignore every settings file) or "project" (the
    checked-out repository's own .claude settings and CLAUDE.md).

    `mcp_config` is the path of an MCP configuration file: its servers, and
    no others (`--strict-mcp-config` stays), are the model's. "" = none.

    On a shell pool, the lane egress proxy's settings from the job's own
    environment are handed on (agentlib/egress.py), so the CLI and its tools
    go through the proxy; `egress_temp` is where the token step left this
    run's egress grant ("" = none: the proxy's anonymous lane port).

    `settings` is the path of a settings file the run adds (`--settings`):
    the agent's run uses it for its notes hook (docs/sessions.md,
    "Messages"). "" = none.

    `persist_session`: keep the conversation as the CLI's session file under
    `home` (the author's run only, so a fix round can resume it: docs/how-it-
    works.md, "The writer's session"). Every other run keeps nothing.
    `resume`: a session id whose file is under `home` already; the run goes
    on from it as a fork (`--fork-session`: a new id, the restored file as it
    was). The answer's `session_id` is this run's own, when the CLI said it.

    `on_start` is called with the CLI's process once it runs (an owner's
    stop order ends it: agentlib/orders.py).

    `on_message` is called with each JSON message of the CLI's output as it
    comes (the agent's live transcript, agentlib/transcript.py), from a
    reader thread; whatever it does or raises changes nothing of the run.

    `subprocess_scrub` is CLAUDE_CODE_SUBPROCESS_ENV_SCRUB for the CLI, "1"
    or "0"; None takes the workflow step's own value of that variable when
    it is one of those two, and sets nothing otherwise. With "1" the CLI
    keeps credentials out of the environment of every process its tools
    start and runs them under bubblewrap, and it forces the permission mode
    to `default`; so the agent's run, which needs `bypassPermissions`, says
    "0" (docs/security.md, "What each job can reach").
    """
    os.makedirs(workdir, exist_ok=True)
    os.makedirs(home, exist_ok=True)
    args = [
        binary, "-p", "--output-format", "stream-json", "--verbose", "--max-turns", str(int(max_turns)),
        "--tools", tools, "--setting-sources", setting_sources, "--strict-mcp-config",
    ]
    if not persist_session:
        args.append("--no-session-persistence")
    if resume:
        args += ["--resume", resume, "--fork-session"]
    if permission_mode:
        args += ["--permission-mode", permission_mode]
    if allowed_tools:
        args += ["--allowedTools", allowed_tools]
    if system_prompt:
        args += ["--system-prompt", system_prompt]
    if model:
        args += ["--model", model]
    if settings:
        args += ["--settings", settings]
    if mcp_config:
        args += ["--mcp-config", mcp_config]
        # A ghost's question waits up to 4 minutes for its answer (scripts/ghosts_mcp.py `ask`);
        # no call of ours holds the session past the prompt cache's lifetime (agentlib/cachelife.py).
        env_extra_mcp = {"MCP_TOOL_TIMEOUT": str(cachelife.TOOL_TIMEOUT_SECONDS * 1000)}
    else:
        env_extra_mcp = {}
    env = {**tools_env(home, extra_env, egress_temp), **env_extra_mcp, "CLAUDE_CODE_OAUTH_TOKEN": token}
    if subprocess_scrub is None:
        subprocess_scrub = os.environ.get("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB")
    if subprocess_scrub in ("0", "1"):
        env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = subprocess_scrub
    nothing = {"usage": None, "usage_windows": [], "resets_at": None, "usage_before": [], "tokens": None, "session_id": ""}
    try:
        returncode, stdout = _execute(args, prompt.encode(), workdir, env, timeout, **({"on_message": on_message} if on_message else {}),
                                      **({"on_start": on_start} if on_start else {}))
    except subprocess.TimeoutExpired:
        return {"ok": False, "text": "", "turns": None, "subtype": "timeout", "limited": False, "error": f"timed out after {timeout // 60} min", **nothing}
    except OSError as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"could not start the CLI: {type(error).__name__}", **nothing}
    messages = parse_output(stdout)
    nothing["session_id"] = session_of(messages)
    # Killed by SIGKILL: inside a sandbox's VM, the kernel's out-of-memory
    # killer (a timeout ends the group with TimeoutExpired above).
    killed = {"killed": True} if returncode in (-9, 137) else {}
    if messages is None:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"the CLI exited {returncode} without JSON output", **nothing, **killed}
    now = datetime.now(timezone.utc)
    summary = summarise(messages)
    limited = usage_limited(messages)
    info = usage_mod.latest_info(messages)
    found = {"usage": usage_mod.summary(info, now), "usage_windows": usage_mod.every_window(info, now), "resets_at": None,
             # What the run consumed: the windows as it began, and
             # the tokens of the CLI's own usage report.
             "usage_before": usage_mod.every_window(usage_mod.first_info(messages), now), "tokens": _last_result(messages).get("usage"),
             "session_id": nothing["session_id"]}
    if summary["is_error"] or summary["subtype"] != "success" or not isinstance(summary["result"], str):
        why = f"subtype {summary['subtype'] or 'none'}, terminal reason {summary['terminal_reason'] or 'none'}"
        if summary["terminal_reason"] == "api_error" and isinstance(summary["result"], str) and summary["result"].strip():
            # The API's own words (a status and its message, e.g. "Prompt is
            # too long"): one line, cut, credential shapes out.
            said = re.sub(r"(sk-ant-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]+", "***", " ".join(summary["result"].split()))[:200]
            why += f" ({said})"
        if limited:
            why = "the account hit its usage limit"
            # When the limit lifts: from the event that refused the run,
            # else from the limit message.
            text_reset = usage_mod.reset_from_text(summary["result"], now)
            found["resets_at"] = usage_mod.rejected_reset(info, now) or (int(text_reset.timestamp()) if text_reset else None)
        return {"ok": False, "text": "", "turns": summary["turns"], "subtype": summary["subtype"], "limited": limited, "error": f"the CLI exited {returncode}: {why}", **found,
                **killed}
    return {"ok": True, "text": summary["result"], "turns": summary["turns"], "subtype": "success", "limited": False, "error": "", "stop_reason": summary["stop_reason"],
            "sources": sources_of(messages), **found}


def parse_output(stdout: bytes) -> list | None:
    """The CLI's messages, or None if there is no JSON in its output.

    One JSON document (an object, or a list of messages) is read whole.
    Otherwise every line is one message (`stream-json`); a line that is not a
    JSON object is skipped. Only the messages anything here reads are kept
    (the result and the usage events): an agent's run prints its whole
    transcript, which is not held on to."""
    text = stdout.decode("utf-8", "replace")
    try:
        whole = json.loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, (dict, list)):
        return whole if isinstance(whole, list) else [whole]
    kept = []
    seen = False
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(message, dict):
            continue
        seen = True
        if message.get("type") in ("result", "rate_limit_event"):
            kept.append(message)
        elif message.get("type") == "assistant":
            # The pages the model fetched (its WebFetch calls' addresses only):
            # what a scheduled job's citations are checked against.
            urls = fetched_urls(message)
            if urls:
                kept.append({"type": "fetched", "urls": urls})
    return kept if seen else None


def fetched_urls(message: dict) -> list:
    """The addresses of the WebFetch calls in one assistant message."""
    content = ((message.get("message") or {}).get("content")) if isinstance(message.get("message"), dict) else None
    out = []
    for part in content if isinstance(content, list) else []:
        if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == "WebFetch":
            url = (part.get("input") or {}).get("url") if isinstance(part.get("input"), dict) else None
            if isinstance(url, str) and url.startswith(("https://", "http://")) and len(url) <= 2000:
                out.append(url)
    return out


def sources_of(messages) -> list:
    """Every page the run fetched, in order, each once."""
    out = []
    for message in messages if isinstance(messages, list) else []:
        if isinstance(message, dict) and message.get("type") == "fetched":
            out.extend(u for u in message.get("urls") or [] if u not in out)
    return out[:20000]


def _execute(args: list, stdin: bytes, cwd: str, env: dict, timeout: int, on_message=None, on_start=None) -> tuple[int, bytes]:
    """Run the CLI in its own process group; on timeout, kill the whole group
    (the model's tools start processes of their own). Its stderr is dropped:
    nothing of a transcript belongs in a job log. With `on_message`, its
    output is read line by line as it comes and each JSON message is handed
    on (the live transcript); the output is kept whole either way."""
    process = subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=cwd, env=env, start_new_session=True,
    )
    if on_start is not None:
        try:
            on_start(process)
        except Exception:  # noqa: BLE001 - never changes the run
            pass
    if on_message is None:
        try:
            stdout, _ = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(process)
            try:
                process.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            raise
        return process.returncode, stdout
    chunks: list = []

    def feed() -> None:
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except OSError:
            pass

    def read() -> None:
        for raw in iter(process.stdout.readline, b""):
            chunks.append(raw)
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
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(process)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        threads[1].join(30)
        process.stdout.close()
        raise
    threads[1].join(30)
    process.stdout.close()
    return process.returncode, b"".join(chunks)


def _kill(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        process.kill()


_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def session_of(messages) -> str:
    """This run's session id (the result's, else the first message that
    names one), when it is shaped as the CLI makes them; else ""."""
    if isinstance(messages, dict):
        messages = [messages]
    ordered = [_last_result(messages)] + [m for m in messages or [] if isinstance(m, dict)]
    for message in ordered:
        value = message.get("session_id") if isinstance(message, dict) else None
        if isinstance(value, str) and _SESSION_ID.fullmatch(value):
            return value
    return ""


def _last_result(messages) -> dict:
    if isinstance(messages, dict):
        messages = [messages]
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("type") == "result":
            return message
    return {}


def summarise(messages) -> dict:
    """The facts of a run from the CLI's JSON output (one result object, or a
    list of messages that ends with one)."""
    result = _last_result(messages)
    return {
        "found": bool(result),
        "turns": result.get("num_turns"),
        "subtype": result.get("subtype") or "",
        "is_error": bool(result.get("is_error")),
        "terminal_reason": result.get("terminal_reason") or "",
        "stop_reason": result.get("stop_reason") or "",
        "result": result.get("result"),
    }


def usage_limited(messages) -> bool:
    """Did this run end because the account hit its subscription limit?

    True only when the run's final result is an error AND one of:
      * its `api_error_status` is 429;
      * its text matches LIMIT_PATTERNS;
      * the transcript holds a `rate_limit_event` whose status is `rejected`.
    A run that finished normally is never "limited", whatever its text says.
    """
    if isinstance(messages, dict):
        messages = [messages]
    result = _last_result(messages)
    if not result:
        return False
    failed = bool(result.get("is_error")) or (result.get("subtype") or "success") != "success"
    if not failed:
        return False
    if result.get("api_error_status") == 429:
        return True
    text = result.get("result")
    if isinstance(text, str) and _LIMIT.search(text):
        return True
    for message in messages or []:
        if isinstance(message, dict) and message.get("type") == "rate_limit_event":
            info = message.get("rate_limit_info") or {}
            if info.get("status") == "rejected":
                return True
    return False
