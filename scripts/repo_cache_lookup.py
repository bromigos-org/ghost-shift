#!/usr/bin/env python3
"""work.yml's cachelookup job: the repository's dependency caches in the
business's sandbox cache (docs/caches.md, "A repository's caches in a run"), looked up for this run.

    REPO_CACHE_ASK=<the prepare job's output> python3 scripts/repo_cache_lookup.py
                                         -> the step's output `repo_cache`

The prepare job worked out the keys of the repository's caches from its
clone at the run's base commit (agentlib/repocache.py `ask_from_clone`) and
hands them on as names and hashes only. This step asks the account broker
which of them are kept, and their archives' SHA-256 (`POST
/v1/cache/lookup`, one ecosystem per ask, with an identity token GitHub
signs for this job, which the broker pins to work.yml in the `agents`
environment). The answer, with the business's cache front (business.yml
`caches.front`), is the output `repo_cache`, one line of JSON: what is kept
(`found`) and what is not (`missing`).

It never fails the run: no front, no broker, an older broker or a refused
ask is one line in the log and no output, and the run downloads its
dependencies as before. It holds no GitHub token and nothing of the
repository but those names and hashes.

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, repocache  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_ANSWER_BYTES = 64 * 1024
NotDone = repocache.NotDone


def lookup(broker: str, repo: str, ecosystem: str, asked: list, answer=brokerclient.answer) -> list:
    """The kept archives among `asked` (one ecosystem's entries)."""
    ask = {"repo": repo, "ecosystem": ecosystem, "entries": [{"arch": e["arch"], "key": e["key"]} for e in asked]}
    try:
        # A fresh identity token for each ask (the broker takes each once).
        token = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None
    request = urllib.request.Request(f"{broker}/v1/cache/lookup", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-repo-cache-lookup"})
    try:
        status, body = answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=30)
    except OSError as error:
        raise NotDone(f"the account broker did not answer ({type(error).__name__})") from None
    if status in (404, 405):
        raise NotDone(f"the account broker has no cache lookup, or no sandbox cache for this business (it answered {status})")
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("found"), list):
        raise NotDone({403: "the account broker refused this job's identity", 503: "the cache store is not there right now"}.get(
            status, f"the account broker answered {status}"))
    return repocache.found_in(body, asked)


def announce(environ=os.environ, cfg=None, scripts: str = HERE, **calls) -> str:
    """The output `repo_cache` (one line of JSON), or raise NotDone."""
    if cfg is None:
        with open(os.path.join(os.path.dirname(scripts), "business.yml"), encoding="utf-8") as handle:
            cfg = config.parse(handle.read(), need_timezone=False)
    ask = repocache.checked_ask(environ.get("REPO_CACHE_ASK", ""))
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
    found = []
    for ecosystem in repocache.ECOSYSTEMS:
        asked = [e for e in ask["entries"] if e["ecosystem"] == ecosystem]
        if asked:
            found += lookup(broker, ask["repo"], ecosystem, asked, **calls)
    kept = {(e["ecosystem"], e["dir"], e["arch"]) for e in found}
    missing = [e for e in ask["entries"] if (e["ecosystem"], e["dir"], e["arch"]) not in kept]
    return repocache.announcement(ask["repo"], cfg.cache_front, ask["commit"], found, missing, ask["refused"])


def words(line: str) -> str:
    data = json.loads(line)
    said = [f"kept: {e['ecosystem']} in {e['dir']} for {e['arch']}" for e in data["found"]]
    said += [f"not kept: {e['ecosystem']} in {e['dir']} for {e['arch']} (key {e['key'][:12]})" for e in data["missing"]]
    said += [f"not cached: {e['ecosystem']} in {e['dir']} ({e['why']})" for e in data["refused"]]
    return f"The repository's caches ({data['repo']}): " + "; ".join(said) + "."


def main() -> int:
    try:
        line = announce()
    except NotDone as why:
        print(f"The repository's caches are not announced: {why}. The run downloads its dependencies as before.")
        return 0
    except (OSError, ValueError, KeyError, config.ConfigError) as error:
        print(f"::warning::The repository's caches could not be looked up ({type(error).__name__}); the run downloads its dependencies as before.")
        return 0
    print(words(line))
    out = os.environ.get("GITHUB_OUTPUT", "")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"{repocache.OUTPUT}={line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
