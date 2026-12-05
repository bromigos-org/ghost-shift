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
from the gateway (the plan's own limit) is `limited`: the planner pauses
GPT starts for the window; nothing here retries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tarfile
import urllib.parse
import urllib.request

from . import cachelife, claude_cli, egress as egress_mod, machine as machine_mod, writerfallback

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
_LIMIT = re.compile(r"\b429\b|rate.?limit|usage limit|too many requests|quota", re.I)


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


def write_config(codex_home: str, gateway_url: str, model: str, mcp_servers: dict | None = None, workdir: str = "") -> str:
    """Codex's config: the lab's gateway as its one provider, the key from the
    environment, nothing remembered between runs, no update check.

    The checkout (`workdir`) is the run's only project, and nothing in it
    configures the writer (the related change): it is marked untrusted, so Codex never
    loads the repository's `.codex/` (its config.toml can run commands,
    CVE-2025-61260; its agents and hooks), and every skill in its
    `.agents/skills`, which Codex loads even for an untrusted project, is
    switched off by path. The writer's skills come from the control
    repository's prompt alone. Those files are steering files too
    (sanitizer.STEERING_NAMES, STEERING_FOLDERS), so no ghost can change them
    for the next writer."""
    os.makedirs(codex_home, exist_ok=True)
    lines = [
        f"model = {_toml(model)}",
        f"model_provider = {_toml(PROVIDER)}",
        "check_for_update_on_startup = false",
        f"[model_providers.{PROVIDER}]",
        f"name = {_toml('the lab gateway')}",
        f"base_url = {_toml(gateway_url.rstrip('/') + '/v1')}",
        f"env_key = {_toml(KEY_ENV)}",
        f"wire_api = {_toml('responses')}",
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


def run_exec(binary: str, prompt: str, *, key: str, gateway_url: str, model: str, workdir: str, home: str, timeout: int,
             extra_env: dict | None = None, egress_temp: str = "", mcp_servers: dict | None = None, on_message=None, on_start=None,
             persist_session: bool = False, resume: str = "") -> dict:
    """One headless run of Codex in `workdir`, the prompt on stdin. Its own
    sandbox is off: the job's machine is the sandbox (docs/security.md),
    as for Claude Code's `bypassPermissions`.

    `persist_session`: keep the conversation as Codex's session file
    (`$CODEX_HOME/sessions/.../rollout-<time>-<id>.jsonl`) for the next fix
    round (docs/how-it-works.md, "The writer's session"); otherwise
    `--ephemeral`, as before. `resume`: a session id whose file is under
    `home` already; the run forks it (`codex exec fork <id>`: a new id, the
    restored file as it was). The answer's `session_id` is this run's."""
    nothing = {"usage": None, "usage_windows": [], "resets_at": None, "sources": [], "session_id": "",
               "error_code": "", "activity": False, "retry_safe": False}
    codex_home = os.path.join(home, ".codex")
    try:
        write_config(codex_home, gateway_url, model, mcp_servers, workdir)
    except TooManySkillFiles as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"not started: {error}", **nothing}
    gateway_host = urllib.parse.urlsplit(gateway_url).hostname or ""
    env = {
        "PATH": os.path.dirname(binary) + ":" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": home,
        "CODEX_HOME": codex_home,
        "LANG": "C.UTF-8",
        KEY_ENV: key,
    }
    env.update(egress_mod.proxy_env(os.environ, egress_temp))
    if gateway_host:
        # The gateway is inside the lab: never through the egress proxy.
        for name in ("NO_PROXY", "no_proxy"):
            env[name] = ",".join(part for part in (env.get(name, ""), gateway_host) if part)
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
    try:
        code, stdout = claude_cli._execute(args, prompt.encode(), workdir, env, timeout,
                                           **({"on_message": on_message} if on_message else {}), **({"on_start": on_start} if on_start else {}))
    except subprocess.TimeoutExpired:
        return {"ok": False, "text": "", "turns": None, "subtype": "timeout", "limited": False, "error": f"timed out after {timeout // 60} min", **nothing}
    except OSError as error:
        return {"ok": False, "text": "", "turns": None, "subtype": "", "limited": False, "error": f"could not start the CLI: {type(error).__name__}", **nothing}
    events = parse_events(stdout)
    found = summary(events)
    nothing["session_id"] = thread_of(events)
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
        return {"ok": False, "text": "", "turns": found["turns"], "subtype": "limited" if limited else "capacity" if found["error_code"] == "server_overloaded" else "error", "limited": limited,
                "error": ("the model gateway refused for the plan's limit: " if limited else "") + re.sub(r"\s+", " ", why)[:300], **nothing, **killed}
    return {"ok": True, "text": found["text"], "turns": found["turns"], "subtype": "success", "limited": False, "error": "", "stop_reason": "",
            **nothing, "tokens": found["usage"]}
