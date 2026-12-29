"""A ghost's coding run on GPT, through OpenAI's Codex CLI (docs/how-it-works.md,
"Which model writes"): the same prompt, clone, checks and rules as a run on
Claude Code, with the lab's model gateway as Codex's one provider.

The CLI is the pinned platform package from npm (agentlib/pins.py: version and
SHA-512, like Claude Code's), one native binary, no Node and no install
script. It speaks the Responses API to the gateway (`wire_api = "responses"`)
with the business's gateway key, which the account broker hands this job for
the ticket purpose `author-gpt`: never a person's ChatGPT sign-in, never an
API key of OpenAI's. The gateway serves the ChatGPT plan's model (business.yml
`work_gpt.model`).

`run_exec` answers in the shape `claude_cli.run_print` does ({ok, text,
turns, subtype, limited, error, usage, usage_windows, resets_at, sources,
stop_reason}), so everything after the model's step stays as it is. A 429
from the gateway (the plan's own limit) is `limited`, with the time it lifts
when the refusal names one (`limit_reset`): the planner pauses GPT starts
until then, or for a short guess; nothing here retries.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import tarfile
import urllib.request

from datetime import datetime, timezone

from . import cachelife, claude_cli, egress as egress_mod, labread, machine as machine_mod, progresswatch, usage as usage_mod, writerfallback

__all__ = ["ensure_cli", "write_config", "run_exec", "parse_events", "NPM_URL", "KEY_ENV"]

NPM_URL = "https://registry.npmjs.org/@openai/codex/-/codex-{version}-linux-{arch}.tgz"
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SHA512 = re.compile(r"^[0-9a-f]{128}$")
# The vendored build's folder in each architecture's package.
_VENDOR = {"x64": "package/vendor/x86_64-unknown-linux-musl/", "arm64": "package/vendor/aarch64-unknown-linux-musl/"}
# The files a headless run needs: the CLI, its code-mode host, and the
# ripgrep it searches with. Nothing else of the archive is unpacked.
_MEMBERS = {"bin/codex": "codex", "bin/codex-code-mode-host": "codex-code-mode-host", "codex-path/rg": "rg"}
KEY_ENV = "LAB_GATEWAY_KEY"
PROVIDER = "lab"
# Who called, for the gateway's counters: LiteLLM reads this header as the
# request's end user (its STANDARD_CUSTOMER_ID_HEADERS, no gateway setting),
# the `end_user` label of litellm_requests_metric_total, as the scheduled
# jobs' `user` field is ("lab-job", "scout"). A fixed name per writer
# (work.py `GATEWAY_CALLERS`), never a run id: one series per caller.
END_USER_HEADER = "x-litellm-end-user-id"
END_USER_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_LIMIT = re.compile(r"\b429\b|rate.?limit|usage limit|too many requests|quota", re.I)
# When a refusal says when to come back: "try again in 2 days 3 hours 5
# minutes", "Please try again in 1m30s", "resets in 600 seconds", "retry after
# 20 seconds", or a time: "Try again at 4:13 PM", "try again at Dec 18th, 2026
# 12:14 AM" (Codex's own usage-limit message, in the runner's zone, UTC).
_AGAIN_IN = re.compile(r"(?i)\b(?:try again|resets?|retry)\s+(?:in|after)\s+((?:[0-9]+(?:\.[0-9]+)?\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|ms)(?![A-Za-z])[\s,and]*)+)")
_AGAIN_AT = re.compile(r"(?i)\btry again at\s+([A-Za-z0-9 ,:]{3,40}?(?:[ap]\.?m\.?))")
_PART = re.compile(r"(?i)([0-9]+(?:\.[0-9]+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|ms)(?![A-Za-z])")
_UNIT = {"d": 86400, "h": 3600, "m": 60, "s": 1}
# A limit by the minute (the gateway's or the provider's tokens or requests
# per minute), not the plan's: it lifts within a minute or two.
_PER_MINUTE = re.compile(r"(?i)\bper[ -]min(?:ute)?\b|\b[TR]PM\b")
PER_MINUTE_REST = 120


def limit_reset(text: str, now: float) -> int | None:
    """When a refusal for a limit lifts, as unix seconds, from its own words
    (`_AGAIN_IN`, `_AGAIN_AT`), or a couple of minutes for a per-minute limit;
    None when it names nothing: the planner then guesses a short rest
    (markers.gpt_pause_until). Only a time after now and at most eight days
    ahead counts (usage.MAX_AHEAD)."""
    if not isinstance(text, str):
        return None
    found = None
    again = _AGAIN_IN.search(text)
    if again:
        seconds = 0.0
        for number, unit in _PART.findall(again.group(1)):
            unit = unit.lower()
            seconds += float(number) * (0.001 if unit == "ms" else _UNIT["m" if unit.startswith("min") or unit == "m" else unit[0]])
        found = now + max(1.0, seconds)
    else:
        at = _AGAIN_AT.search(text)
        if at:
            raw = re.sub(r"(?i)\b([0-9]{1,2})(?:st|nd|rd|th)\b", r"\1", at.group(1))
            raw = re.sub(r"\b20[0-9]{2}\b", "", raw).replace(",", " ")
            when = usage_mod.reset_from_text("resets " + " ".join(raw.split()), datetime.fromtimestamp(now, timezone.utc))
            found = when.timestamp() if when else None
        elif _PER_MINUTE.search(text):
            found = now + PER_MINUTE_REST
    if found is None or not now < found <= now + usage_mod.MAX_AHEAD.total_seconds():
        return None
    return int(found + 0.999)


def ensure_cli(version: str, sha512: dict, dest: str, machine: str | None = None) -> str:
    """Download the pinned CLI for this machine's architecture from npm, check
    its SHA-512, unpack the three files it needs; return the binary. A
    machine with no pin stops before anything is downloaded."""
    if not isinstance(sha512, dict):
        raise ValueError("the Codex CLI's checksums are one per architecture ({arch: sha512})")
    arch = machine_mod.npm_arch(machine, sha512)
    if not _VERSION.match(version) or not _SHA512.match(sha512[arch]) or arch not in _VENDOR:
        raise ValueError("bad Codex CLI version or checksum")
    sha512 = sha512[arch]
    binary = os.path.join(dest, "codex")
    if os.path.exists(binary):
        return binary
    os.makedirs(dest, exist_ok=True)
    archive = os.path.join(dest, "codex.tgz")
    digest = hashlib.sha512()
    with urllib.request.urlopen(NPM_URL.format(version=version, arch=arch), timeout=600) as response, open(archive, "wb") as out:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != sha512:
        os.remove(archive)
        raise RuntimeError(f"Codex CLI {version} ({arch}): checksum mismatch, not running it")
    with tarfile.open(archive, "r:gz") as tar:
        for inside, name in _MEMBERS.items():
            member = tar.getmember(_VENDOR[arch] + inside)
            if not member.isfile():
                raise RuntimeError("unexpected archive layout")
            with tar.extractfile(member) as source, open(os.path.join(dest, name), "wb") as out:
                while True:
                    chunk = source.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
            os.chmod(os.path.join(dest, name), 0o755)
    os.remove(archive)
    return binary


def _toml(value) -> str:
    return json.dumps(value)   # a JSON string is a valid TOML basic string


# How long one call of an MCP tool may take: the ghosts tool's `ask` waits up
# to 4 minutes for an answer (docs/how-it-works.md, "Questions wait"), and no
# call of ours holds the session past the prompt cache's lifetime
# (agentlib/cachelife.py).
MCP_TOOL_SECONDS = cachelife.TOOL_TIMEOUT_SECONDS


# A repository's own skills folder, which Codex loads whatever the project's
# trust (checked on 0.173: recursively, through symbolic links, at the
# checkout's root only), and the most files under it this module will look
# through to switch each skill off.
REPO_SKILLS = os.path.join(".agents", "skills")
MAX_SKILL_SCAN = 5000


class TooManySkillFiles(ValueError):
    """The repository's `.agents/skills` holds more than MAX_SKILL_SCAN files."""


def repo_skills(workdir: str) -> list:
    """Every SKILL.md Codex would load from the checkout's `.agents/skills`
    (followed through symbolic links, as Codex does; each real folder once),
    as the path Codex names it by: under the checkout's real path. Raises
    TooManySkillFiles past MAX_SKILL_SCAN entries, so a run never starts with
    a skill it could not switch off."""
    root = os.path.join(os.path.realpath(workdir), REPO_SKILLS)
    if not os.path.isdir(root):
        return []
    found, seen, count = [], set(), 0
    for folder, dirs, files in os.walk(root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        count += len(dirs) + len(files)
        if count > MAX_SKILL_SCAN:
            raise TooManySkillFiles(f"more than {MAX_SKILL_SCAN} files under {REPO_SKILLS}")
        dirs.sort()
        found.extend(os.path.join(folder, name) for name in sorted(files) if name.lower() == "skill.md")
    return found


def write_config(codex_home: str, gateway_url: str, model: str, mcp_servers: dict | None = None, workdir: str = "", effort: str = "",
                 end_user: str = "") -> str:
    """Codex's config: the lab's gateway as its one provider, the key from the
    environment, nothing remembered between runs, no update check.

    The checkout (`workdir`) is the run's only project, and nothing in it
    configures the writer: it is marked untrusted, so Codex never
    loads the repository's `.codex/` (its config.toml can run commands,
    CVE-2025-61260; its agents and hooks), and every skill in its
    `.agents/skills`, which Codex loads even for an untrusted project, is
    switched off by path. The writer's skills come from the control
    repository's prompt alone. Those files are steering files too
    (sanitizer.STEERING_NAMES, STEERING_FOLDERS), so no ghost can change them
    for the next writer.

    `end_user`: the name the gateway counts this writer's calls under
    (`END_USER_HEADER`), sent with every request to the provider."""
    if end_user and not END_USER_RE.fullmatch(end_user):
        raise ValueError("end_user is a short lowercase name")
    os.makedirs(codex_home, exist_ok=True)
    lines = [
        f"model = {_toml(model)}",
        # The writer's reasoning effort, when its ticket named one (agentlib/writerpick.py).
        *([f"model_reasoning_effort = {_toml(effort)}"] if effort else []),
        f"model_provider = {_toml(PROVIDER)}",
        "check_for_update_on_startup = false",
        f"[model_providers.{PROVIDER}]",
        f"name = {_toml('the lab gateway')}",
        f"base_url = {_toml(gateway_url.rstrip('/') + '/v1')}",
        f"env_key = {_toml(KEY_ENV)}",
        f"wire_api = {_toml('responses')}",
        *([f"http_headers = {{ {_toml(END_USER_HEADER)} = {_toml(end_user)} }}"] if end_user else []),
    ]
    if workdir:
        lines += [f"[projects.{_toml(os.path.realpath(workdir))}]", f"trust_level = {_toml('untrusted')}"]
        for path in repo_skills(workdir):
            lines += ["[[skills.config]]", f"path = {_toml(path)}", "enabled = false"]
    for name, server in sorted((mcp_servers or {}).items()):
        # The ghosts' own tool (agentlib/ghosttool.py), as Claude Code gets it.
        lines += [f"[mcp_servers.{name}]", f"command = {_toml(server['command'])}", f"args = {json.dumps(list(server.get('args') or []))}",
                  # A ghost's question waits up to 4 minutes for its answer (scripts/ghosts_mcp.py `ask`); Codex's own default is 60 s.
                  f"tool_timeout_sec = {MCP_TOOL_SECONDS}"]
        if server.get("env"):
            lines.append(f"env = {{ {', '.join(f'{k} = {_toml(v)}' for k, v in sorted(server['env'].items()))} }}")
    path = os.path.join(codex_home, "config.toml")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


_THREAD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def thread_of(events: list) -> str:
    """This run's session (thread) id, from `thread.started`, when it is
    shaped as Codex makes them; else ""."""
    for event in events:
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str) and _THREAD_ID.fullmatch(event["thread_id"]):
            return event["thread_id"]
    return ""


MAX_PARENTS = 40           # a run forks its session for each time it is sent on, and a round goes on from the last one's


def parents_of(home: str, path: str) -> list[str] | None:
    """The session files (relative to `home`, nearest first) that the one at
    `path` goes on from and does not hold. Since Codex writes numbered
    lines, a fork's file has only its own: it names the session it left
    (`forked_from_id`) and the line it left at, and without that file
    `codex exec fork` ends at once with "missing source rollout" (measured
    2026-12-27: every kept session that was itself a fork). None when one of
    them is not there or the chain has no end: such a session can't be taken up."""
    found: list[str] = []
    while True:
        try:
            with open(os.path.join(home, *path.split("/")), "rb") as handle:
                first = json.loads(handle.readline(1 << 20))
            said = first["payload"] if first.get("type") == "session_meta" else {}
            parent = said.get("forked_from_id") if said.get("forked_from_ordinal_exclusive") is not None else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return found
        if parent is None:
            return found
        files = glob.glob(os.path.join(home, ".codex", "sessions", "*", "*", "*", f"rollout-*-{parent}.jsonl")) if _THREAD_ID.fullmatch(str(parent)) else []
        path = os.path.relpath(files[0], home).replace(os.sep, "/") if len(files) == 1 else ""
        if not path or path in found or len(found) == MAX_PARENTS:
            return None
        found.append(path)


def parse_events(stdout: bytes) -> list:
    """The CLI's JSONL events (`codex exec --json`); a line that is not a
    JSON object is skipped."""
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


def summary(events: list) -> dict:
    """{text, turns, error, usage, completed} from a run's events: the last
    agent message is the answer; `turn.failed` or an `error` event is why it
    did not finish."""
    text, turns, error, usage, completed = "", 0, "", None, False
    for event in events:
        kind = event.get("type")
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if kind == "item.completed" and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            text = item["text"]
        elif kind == "turn.completed":
            turns += 1
            completed = True
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else usage
        elif kind == "turn.failed":
            failure = event.get("error") if isinstance(event.get("error"), dict) else {}
            error = str(failure.get("message") or "the turn failed")
        elif kind == "error":
            error = str(event.get("message") or "error")
        elif kind == "item.completed" and item.get("type") in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
            turns += 0   # tool steps inside the one turn; counted as steps below
    steps = sum(1 for e in events if e.get("type") == "item.completed")
    return {"text": text, "turns": max(turns, steps), "error": error, "usage": usage, "completed": completed,
            **writerfallback.capacity(events)}


CODEX_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def turn_usage(message) -> tuple[str, dict] | None:
    """(key, tokens) of a `turn.completed` event's usage, which says a whole
    turn's tokens only when it ends. OpenAI's `input_tokens` includes the
    cached ones: here they are counted once, as cached."""
    if not isinstance(message, dict) or message.get("type") != "turn.completed" or not isinstance(message.get("usage"), dict):
        return None
    return "turn", _split(message["usage"])


def _split(usage: dict) -> dict:
    count = claude_cli._count
    total_in, cached, out = count(usage.get("input_tokens")) or 0, count(usage.get("cached_input_tokens")) or 0, count(usage.get("output_tokens")) or 0
    return {"input_tokens": max(0, total_in - cached), "cached_input_tokens": min(cached, total_in) if total_in else cached, "output_tokens": out}


# The first Codex seen writing a `token_usage_record` per response (2026-12-06).
RECORDS_SINCE = (0, 172)


def _version(text) -> tuple:
    found = re.match(r"(\d{1,4})\.(\d{1,4})", str(text or ""))
    return (int(found.group(1)), int(found.group(2))) if found else (0, 0)


class SessionMeter:
    """Codex's tokens as the run goes. `codex exec --json` says a
    turn's usage only when the turn ends, and a writer's run is one long
    turn, so the stream alone cannot stop it in time. The session file Codex
    keeps (`$CODEX_HOME/sessions/**/rollout-*.jsonl`, written with
    `persist_session`) has a `token_count` event after each model request,
    whose `info.total_token_usage` is the session's tokens so far, and (Codex
    0.172 and later) a `token_usage_record` line per model response: its
    `usage`, `response_id` and `thread_id`. Read every few seconds. Each
    response counts once, by its id, and only the file's own thread's (its
    first `session_meta`), so a fork's copied history never counts. Without
    records, the run's share is the latest total less the last one from
    before the run began, by time stamp. Checked against the session files
    of real writer runs (2026-12-06, Codex 0.172.0): the records of a run
    sum to its last total exactly.
    When the file says nothing, each turn's end still counts."""

    def __init__(self, meter, codex_home: str, every: float = 3.0):
        self.meter, self.root, self.every = meter, os.path.join(codex_home, "sessions"), every
        self.began = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 1))
        self.offsets: dict = {}
        self.before: dict = {}
        self.threads: dict = {}
        self.records: set = set()
        self.seen_any = False
        self._reading = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "SessionMeter":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(10)
        self.read()

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            self.read()

    def read(self) -> None:
        with self._reading:
            self._read()

    def _read(self) -> None:
        try:
            files = [os.path.join(top, name) for top, _dirs, names in os.walk(self.root) for name in names
                     if name.startswith("rollout-") and name.endswith(".jsonl")]
        except OSError:
            return
        for path in files:
            try:
                with open(path, "rb") as handle:
                    handle.seek(self.offsets.get(path, 0))
                    chunk = handle.read(8 * 1024 * 1024)
            except OSError:
                continue
            whole = chunk[:chunk.rfind(b"\n") + 1]
            self.offsets[path] = self.offsets.get(path, 0) + len(whole)
            for raw in whole.splitlines():
                try:
                    line = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                payload = line.get("payload") if isinstance(line, dict) and isinstance(line.get("payload"), dict) else {}
                stamp = str(line.get("timestamp") or "")[:19]
                if line.get("type") == "session_meta" and path not in self.threads:
                    # The file's own thread: its first line (a fork's copied history follows it).
                    self.threads[path] = str(payload.get("id") or "")
                    if _version(payload.get("cli_version")) >= RECORDS_SINCE:
                        # A Codex that writes a record per response: only those count, never
                        # a total, which a fork's copied history would carry in.
                        self.records.add(path)
                    continue
                if line.get("type") == "token_usage_record":
                    usage, response = payload.get("usage"), payload.get("response_id")
                    if (not isinstance(usage, dict) or not isinstance(response, str) or not response or stamp < self.began
                            or (self.threads.get(path) and payload.get("thread_id") != self.threads[path])):
                        continue
                    if path not in self.records:
                        # This file says each response's own usage: its totals no longer count.
                        self.records.add(path)
                        self.meter.count(path, {})
                    self.seen_any = True
                    self.meter.count(f"response:{response}", _split(usage))
                    continue
                info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                total = info.get("total_token_usage")
                if payload.get("type") != "token_count" or not isinstance(total, dict) or path in self.records:
                    continue
                row = _split(total)
                if stamp < self.began:
                    self.before[path] = row
                    continue
                self.seen_any = True
                base = self.before.get(path, {})
                self.meter.count(path, {name: max(0, value - base.get(name, 0)) for name, value in row.items()})


def run_exec(binary: str, prompt: str, *, key: str, gateway_url: str, model: str, workdir: str, home: str, timeout: int,
             extra_env: dict | None = None, egress_temp: str = "", mcp_servers: dict | None = None, on_message=None, on_start=None,
             persist_session: bool = False, resume: str = "", token_limit: int = 0, cached_input_weight: float = 1.0, progress=None,
             no_progress: dict | None = None, effort: str = "", end_user: str = "") -> dict:
    """One headless run of Codex in `workdir`, the prompt on stdin. Its own
    sandbox is off: the job's machine is the sandbox (docs/security.md),
    as for Claude Code's `bypassPermissions`.

    `persist_session`: keep the conversation as Codex's session file
    (`$CODEX_HOME/sessions/.../rollout-<time>-<id>.jsonl`) for the next fix
    round (docs/how-it-works.md, "The writer's session"); otherwise
    `--ephemeral`, as before. `resume`: a session id whose file is under
    `home` already; the run forks it (`codex exec fork <id>`: a new id, the
    restored file as it was). The answer's `session_id` is this run's.

    `token_limit`: the most tokens the run may process, counted by the engine
    (SessionMeter, then each turn's end) and never told to the model; past
    it the process group is ended and the answer is `subtype: token_limit`.
    0: no limit. `cached_input_weight`: what a cached input
    token counts for against it (`limits.cached_input_weight`). `progress`:
    as for Claude Code (claude_cli.run_print). `no_progress`:
    the no-progress check, as for Claude Code (agentlib/progresswatch.py)."""
    nothing = {"usage": None, "usage_windows": [], "resets_at": None, "sources": [], "session_id": "",
               "error_code": "", "activity": False, "retry_safe": False}
    codex_home = os.path.join(home, ".codex")
    try:
        write_config(codex_home, gateway_url, model, mcp_servers, workdir, effort=effort, end_user=end_user)
    except TooManySkillFiles as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"not started: {error}", **nothing}
    env = {
        "PATH": os.path.dirname(binary) + ":" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": home,
        "CODEX_HOME": codex_home,
        "LANG": "C.UTF-8",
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
    last = os.path.join(home, "codex-last-message.txt")
    if os.path.exists(last):
        os.remove(last)
    if resume:
        # `fork` has no -C or --color: the process runs in `workdir`, and the output is JSON.
        args = [binary, "exec", "fork", resume, "--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-o", last, "-m", model, "-"]
    else:
        args = [binary, "exec", "--json", "--dangerously-bypass-approvals-and-sandbox", *([] if persist_session else ["--ephemeral"]),
                "--skip-git-repo-check", "--color", "never", "-C", workdir, "-o", last, "-m", model, "-"]
    meter = (claude_cli.TokenMeter(token_limit, read=lambda message: None, fields=CODEX_TOKEN_FIELDS, weights={"cached_input_tokens": cached_input_weight},
                                     progress=progress)
             if token_limit and token_limit > 0 else None)
    session = None
    if meter is not None:
        on_message, on_start = meter.wrap(on_message, on_start)
        session = SessionMeter(meter, codex_home).start()
        watched = on_message

        turns = [0]

        def on_message(message, watched=watched):
            # A turn's own usage when the session file said nothing of it.
            found = turn_usage(message)
            if found is not None:
                session.read()
            if found is not None and not session.seen_any:
                turns[0] += 1
                meter.count(f"turn-{turns[0]}", found[1])
            watched(message)
    watch = progresswatch.make(no_progress, moved=progress)
    if watch is not None:
        on_message, on_start = watch.wrap(on_message, on_start)
    try:
        try:
            code, stdout = claude_cli._execute(args, prompt.encode(), workdir, env, timeout,
                                               **({"on_message": on_message} if on_message else {}), **({"on_start": on_start} if on_start else {}))
        finally:
            if session is not None:
                session.stop()
            if meter is not None:
                # What the run counted against its limit, cached input weighed: on every answer, for the spent line.
                nothing["counted"] = meter.total
    except subprocess.TimeoutExpired:
        return {"ok": False, "text": "", "turns": None, "subtype": "timeout", "limited": False, "error": f"timed out after {timeout // 60} min", **nothing}
    except OSError as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"could not start the CLI: {type(error).__name__}", **nothing}
    events = parse_events(stdout)
    found = summary(events)
    nothing["session_id"] = thread_of(events)
    if meter is not None and meter.hit:
        # Ended by the engine at the run's token limit: its own end, never a memory kill.
        return {"ok": False, "text": "", "turns": found["turns"], "subtype": "token_limit", "limited": False,
                "error": f"{meter.ended()} (cached input weighed at {cached_input_weight:g})", "stalled": meter.stalled, **nothing, "tokens": meter.tokens()}
    ended = progresswatch.stopped(watch, turns=found["turns"], **nothing, tokens=found["usage"])
    if ended is not None:
        # Ended by the engine: the run had stopped making progress. Its own end, never a memory kill.
        return ended
    if not found["text"] and os.path.exists(last):
        with open(last, encoding="utf-8", errors="replace") as handle:
            found["text"] = handle.read()
    nothing.update(error_code=found["error_code"], activity=found["activity"] or bool(found["text"]),
                   retry_safe=found["retry_safe"] and not found["text"] and len(events) == len(stdout.splitlines()))
    if code != 0 or not found["completed"] or not found["text"].strip():
        why = found["error"] or f"the CLI exited {code}"
        limited = found["error_code"] != "server_overloaded" and bool(_LIMIT.search(why))
        # Killed by SIGKILL: in the sandbox's VM, the out-of-memory killer
        # (a timeout ends the group through TimeoutExpired above). As Claude Code's.
        killed = {"killed": True} if code in (-9, 137) else {}
        if limited:
            # The plan's own word on when it lifts, when the refusal gives one (else the planner's short guess).
            nothing["resets_at"] = limit_reset(why, time.time())
        return {"ok": False, "text": "", "turns": found["turns"], "subtype": "limited" if limited else "capacity" if found["error_code"] == "server_overloaded" else "error", "limited": limited,
                "error": ("the model gateway refused for the plan's limit: " if limited else "") + re.sub(r"\s+", " ", why)[:300], **nothing, **killed}
    return {"ok": True, "text": found["text"], "turns": found["turns"], "subtype": "success", "limited": False, "error": "", "stop_reason": "",
            **nothing, "tokens": found["usage"]}
