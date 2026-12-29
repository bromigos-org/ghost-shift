#!/usr/bin/env python3
"""The company's sandbox snapshot in a work run (docs/caches.md, "The
company's sandbox snapshot"; agentlib/sandboxsnap.py).

    python3 scripts/sandbox_lookup.py           work.yml's ledgers job: the output `sandbox_snapshot`
    python3 scripts/sandbox_lookup.py rebuild   work.yml's finish job: build this week's snapshot once

The lookup works out the snapshot's keys from this checkout's sandbox.yml
(each architecture, this week and last), asks the account broker which are
kept (`POST /v1/cache/lookup`, ecosystem `sandbox`, with an identity token
GitHub signs for this job), and announces, one line of JSON, the business's
cache front, the archive to start from for each architecture (this week's,
else last week's) and this week's keys that are not kept. The model's job
starts from it (agentlib/sandboxsnap.py `start_from`).

The rebuild starts cache.yml (ecosystem `sandbox`) for each key the
announcement names missing, once a day per key: an `agent-cache-build` line
on the Runs ledger first, as the repositories' caches do
(scripts/repo_cache_rebuild.py). So a changed description, or a new week,
is built by the first run that misses it.

Neither ever fails its job: anything less is one line in the log, and the
sandbox starts as before. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, sandboxsnap  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_ANSWER_BYTES = 64 * 1024
CACHE_WORKFLOW = "cache.yml"
ONCE_IN = timedelta(hours=24)
_RUNNER_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")


class NotDone(Exception):
    """Why there is no announcement; for the run's log, never a token."""


def lookup(broker: str, repo: str, wanted: list, answer=brokerclient.answer) -> list:
    """The kept archives among `wanted` [(arch, week, key)]: [{arch, key, sha256}]."""
    ask = {"repo": repo, "ecosystem": sandboxsnap.ECOSYSTEM, "entries": [{"arch": arch, "key": key} for arch, _when, key in wanted]}
    try:
        token = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None
    request = urllib.request.Request(f"{broker}/v1/cache/lookup", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-sandbox-lookup"})
    try:
        status, body = answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=30)
    except OSError as error:
        raise NotDone(f"the account broker did not answer ({type(error).__name__})") from None
    if status in (400, 404, 405):
        raise NotDone(f"the account broker has no sandbox snapshots (it answered {status}: an older broker, or no sandbox cache)")
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("found"), list):
        raise NotDone({403: "the account broker refused this job's identity", 503: "the cache store is not there right now"}.get(
            status, f"the account broker answered {status}"))
    asked = {(arch, key) for arch, _when, key in wanted}
    return [{"arch": e["arch"], "key": e["key"], "sha256": e["sha256"]} for e in body["found"]
            if isinstance(e, dict) and (e.get("arch"), e.get("key")) in asked and isinstance(e.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", e["sha256"])]


def announce(environ=os.environ, cfg=None, root: str = os.path.dirname(HERE), now=None, **calls) -> str:
    """The output `sandbox_snapshot` (one line of JSON), or raise NotDone."""
    if cfg is None:
        with open(os.path.join(root, "business.yml"), encoding="utf-8") as handle:
            cfg = config.parse(handle.read(), need_timezone=False)
    try:
        description = sandboxsnap.read(os.path.join(root, sandboxsnap.FILE))
    except sandboxsnap.Refused as refused:
        raise NotDone(str(refused)) from None
    if description is None:
        raise NotDone(f"this repository has no {sandboxsnap.FILE}")
    if not cfg.cache_front:
        raise NotDone("business.yml names no cache front (`caches.front`)")
    if cfg.accounts_source != "broker":
        raise NotDone("accounts.source is not `broker`")
    broker = environ.get("AGENT_BROKER_URL", "").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port")
    here, expected = environ.get("GITHUB_REPOSITORY", ""), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    wanted = sandboxsnap.entries(description, now)
    found, missing = sandboxsnap.plan(lookup(broker, cfg.control_repo, wanted, **calls), wanted)
    return sandboxsnap.announcement(cfg.control_repo, cfg.cache_front, found, missing)


def to_build(data: dict, sent: set) -> list:
    """The announcement's missing keys not sent in the last day."""
    return [e for e in data["missing"] if e["key"] not in sent]


def rebuild(control, cfg, text: str, runner: str, ref: str, now, run: int) -> list:
    """Dispatch cache.yml (ecosystem sandbox) for each missing key; the entries sent."""
    from agentlib import ledgerwrite, markers, planner, runtime
    from agentlib.github import ACTIONS_BOT, GitHubError

    data = sandboxsnap.read_announcement(text)
    if data is None or not data["missing"]:
        return []
    if not _RUNNER_RE.fullmatch(runner or ""):
        print("The sandbox snapshot is not built: no lane runner label.")
        return []
    comments = runtime.ledger_comments(control, cfg, planner.RUNS_TITLE, since=now - ONCE_IN)
    sent = {line["key"] for line in markers.cache_build_entries(comments, ACTIONS_BOT)
            if line["ecosystem"] == sandboxsnap.ECOSYSTEM and line["at"] is not None and line["at"] >= now - ONCE_IN}
    wanted = to_build(data, sent)
    if not wanted:
        print("The sandbox snapshot: every missing key was sent in the last day.")
        return []
    done = []
    for entry in wanted:
        ledgerwrite.append(control, cfg, planner.RUNS_TITLE,
                           markers.cache_build_line(data["repo"], sandboxsnap.ECOSYSTEM, ".", entry["arch"], entry["key"], run))
        try:
            control.dispatch(cfg.org, cfg.control_repo, CACHE_WORKFLOW, ref,
                             {"repo": data["repo"], "ecosystem": sandboxsnap.ECOSYSTEM, "dir": ".", "arch": entry["arch"], "runner": runner})
        except GitHubError as error:
            print(f"::warning::cache.yml could not be started for the sandbox snapshot ({entry['arch']}, {error.status}); it is tried again after a day.")
            continue
        print(f"Started cache.yml: the company's sandbox snapshot for {entry['arch']} (key {entry['key'][:12]}).")
        done.append(entry)
    return done


def main(argv: list) -> int:
    if argv[1:] == ["rebuild"]:
        from agentlib import controlreads, ledgerread, runtime
        from agentlib.github import GitHubError

        text = os.environ.get("SANDBOX_SNAPSHOT", "")
        if not text:
            print("No sandbox snapshot was announced: nothing to build.")
            return 0
        ledgerread.remember(os.environ.get("LEDGERS_FILE", ""), runtime.run_id(), job="ledgers_publish", sha256=os.environ.get("LEDGERS_SHA256", ""))
        try:
            rebuild(controlreads.from_env(), config.load(), text, os.environ.get("CACHE_RUNNER", ""), os.environ.get("GITHUB_REF_NAME", "") or "main",
                    runtime.now(), runtime.run_id())
        except (GitHubError, OSError, ValueError, config.ConfigError) as error:
            print(f"::warning::The sandbox snapshot could not be built ({getattr(error, 'status', type(error).__name__)}); the next run asks again.")
        finally:
            ledgerread.forget()
        return 0
    try:
        line = announce()
    except NotDone as why:
        print(f"The sandbox snapshot is not announced: {why}. The sandbox starts as before.")
        return 0
    except (OSError, ValueError, config.ConfigError) as error:
        print(f"::warning::The sandbox snapshot could not be looked up ({type(error).__name__}); the sandbox starts as before.")
        return 0
    data = json.loads(line)
    print("The sandbox snapshot: " + (", ".join(f"{e['arch']} from {e['week']}" for e in data["found"]) or "none kept")
          + ("; to build: " + ", ".join(e["arch"] for e in data["missing"]) if data["missing"] else "") + ".")
    out = os.environ.get("GITHUB_OUTPUT", "")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"{sandboxsnap.OUTPUT}={line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
