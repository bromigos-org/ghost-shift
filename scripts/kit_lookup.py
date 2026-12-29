#!/usr/bin/env python3
"""work.yml's ledgers job: the MCP kit's archives in the business's sandbox
cache (docs/caches.md, "The MCP kit in a run"), looked up for this run.

    python3 scripts/kit_lookup.py        -> the step's output `mcp_kit`

Works out the kit's key for each architecture and Python version the kit is
built for (agentlib/depcache.py `pip_key`: this checkout's
scripts/mcp-requirements.txt, mcp-pip.txt and media-requirements.txt), and asks the account broker
which of them are kept, and their archives' SHA-256 (`POST
/v1/cache/lookup`, with an identity token GitHub signs for this job, which
the broker pins to work.yml in the `agents` environment). The answer, with
the business's cache front (business.yml `caches.front`), is the output
`mcp_kit`, one line of JSON: the prepare job hands it to the model's job,
which fetches the one archive for its own machine from the front and uses it
only if its hash is this one (agentlib/mcpkit.py `from_cache`).

It never fails the run: no front, no broker, an older broker or no archive
yet is one line in the log and no output, and the model's job installs the
SDK from PyPI as before. It holds no GitHub token and reads nothing of a
target repository.

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, depcache, mcpkit  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_ANSWER_BYTES = 64 * 1024


class NotDone(Exception):
    """Why there is no announcement; for the run's log, never a token."""


def entries(files: dict) -> list:
    """(arch, python, key) for every archive the kit may have."""
    return [(arch, python, depcache.pip_key(files, python, arch)) for arch in depcache.ARCHES for python in depcache.PIP_PYTHONS]


def kit_files(scripts: str = HERE) -> dict:
    files = {}
    for name in depcache.LOCK_FILES["pip"]:
        try:
            with open(os.path.join(scripts, name), "rb") as handle:
                files[name] = handle.read(depcache.MAX_LOCK_BYTES + 1)
        except OSError:
            raise NotDone(f"this checkout has no scripts/{name}") from None
    try:
        depcache.check_lock("pip", files, [])
    except depcache.Refused as refused:
        raise NotDone(f"the kit's files are refused ({refused})") from None
    return files


def lookup(broker: str, repo: str, wanted: list, answer=brokerclient.answer) -> list:
    """The kept archives among `wanted`: [{arch, python, key, sha256}]."""
    ask = {"repo": repo, "ecosystem": "pip", "entries": [{"arch": arch, "key": key} for arch, _python, key in wanted]}
    try:
        # A fresh identity token (the broker takes each once).
        token = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None
    request = urllib.request.Request(f"{broker}/v1/cache/lookup", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-kit-lookup"})
    try:
        status, body = answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=30)
    except OSError as error:
        raise NotDone(f"the account broker did not answer ({type(error).__name__})") from None
    if status in (404, 405):
        raise NotDone(f"the account broker has no cache lookup, or no sandbox cache for this business (it answered {status})")
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("found"), list):
        raise NotDone({403: "the account broker refused this job's identity", 503: "the cache store is not there right now"}.get(
            status, f"the account broker answered {status}"))
    pythons = {(arch, key): python for arch, python, key in wanted}
    found = []
    for entry in body["found"]:
        if not isinstance(entry, dict):
            continue
        python = pythons.get((entry.get("arch"), entry.get("key")))
        sha = entry.get("sha256")
        if python and isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
            found.append({"arch": entry["arch"], "python": python, "key": entry["key"], "sha256": sha})
    return found


def announce(environ=os.environ, cfg=None, scripts: str = HERE, **calls) -> str:
    """The output `mcp_kit` (one line of JSON), or raise NotDone."""
    if cfg is None:
        with open(os.path.join(os.path.dirname(scripts), "business.yml"), encoding="utf-8") as handle:
            cfg = config.parse(handle.read(), need_timezone=False)
    if not cfg.cache_front:
        raise NotDone("business.yml names no cache front (`caches.front`)")
    if not mcpkit.kit_built():
        raise NotDone(mcpkit.NOT_BUILT)
    if cfg.accounts_source != "broker":
        raise NotDone("accounts.source is not `broker`")
    broker = environ.get("AGENT_BROKER_URL", "").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port")
    here, expected = environ.get("GITHUB_REPOSITORY", ""), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    found = lookup(broker, cfg.control_repo, entries(kit_files(scripts)), **calls)
    if not found:
        raise NotDone("no archive of the kit is kept yet (cache.yml, ecosystem pip)")
    return json.dumps({"repo": cfg.control_repo, "front": cfg.cache_front, "found": found}, separators=(",", ":"), sort_keys=True)


def main() -> int:
    try:
        line = announce()
    except NotDone as why:
        print(f"The MCP kit is not announced: {why}. The model's job installs the SDK from PyPI.")
        return 0
    except (OSError, ValueError, config.ConfigError) as error:
        print(f"::warning::The MCP kit could not be looked up ({type(error).__name__}); the model's job installs the SDK from PyPI.")
        return 0
    found = json.loads(line)["found"]
    print("The MCP kit is kept for " + ", ".join(f"{e['arch']} Python {e['python']}" for e in found) + ".")
    out = os.environ.get("GITHUB_OUTPUT", "")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"mcp_kit={line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
