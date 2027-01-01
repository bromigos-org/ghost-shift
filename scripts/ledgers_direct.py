#!/usr/bin/env python3
"""The tick's step "Write the ledgers to the lab" (docs/sessions.md, "Lines
the engine writes here itself"; architecture P3, control#2829):

    python3 scripts/ledgers_direct.py send

Every ledger line this tick's job wrote as a comment (Act, the Status step,
what Plan cost) was noted in the job's file (agentlib/ledgerdirect.py,
LEDGER_DIRECT_FILE under RUNNER_TEMP). This sends each ledger's notes to the
account broker's `POST /v1/sessions/ledger` as direct lines, at most
ledgerstore.MAX_LINES_PER_POST a post, and the broker stamps this tick's run
as their writer. A line kept already (sent again) is `duplicate`, never a
second line. Then it prints one line of counts, and removes the file.

The shadow: no reader takes a direct line yet, so whatever happens here
changes nothing the engine decides. The session store's run compares them
with the comments (scripts/session_tick.py).

It proves what it is the way the other broker steps do: an identity token
GitHub signs for this job, made out to the broker. It holds no GitHub token
of any kind. It never fails the tick: whatever goes wrong is one warning.
With `accounts.source: github-secrets` there is no broker and the step is
not in that form of tick.yml (scripts/account_source.py).

Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, ledgerdirect, ledgerstore, runtime  # noqa: E402

OLDER = (404, 405)
MAX_ANSWER_BYTES = 1024 * 1024


class NotSent(Exception):
    pass


def post(broker: str, body: dict) -> dict:
    """One POST of direct lines with a fresh identity token: the store's answer, or NotSent."""
    try:
        identity = brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotSent(str(error)) from None
    request = urllib.request.Request(f"{broker}/v1/sessions/ledger", data=json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii"),
                                     method="POST", headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json",
                                                             "Accept": "application/json", "User-Agent": "agent-ledgers-direct"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
    except OSError as error:
        raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status in OLDER or (status == 502 and "older" in str((answer or {}).get("error") or "")):
        raise NotSent("the account broker or the session store has no ledger route: one of them is older than this workflow")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise NotSent({403: "the account broker refused this job's identity",
                       400: "the store did not take the lines (an older store, before direct lines: sessions migration 087)",
                       503: "the session store, or its writer token, is not there right now"}.get(status, f"the account broker answered {status}"))
    return answer


def send(broker: str, entries: list, poster=post) -> dict:
    """Each ledger's notes as direct lines: {ledger: {result word: count}}
    and, for a post that failed, {ledger: {"not_sent": n, "why": ...}}."""
    out: dict = {}
    for ledger, lines in sorted(ledgerdirect.as_store_lines(entries).items()):
        counts = out.setdefault(ledger, {})
        for batch in ledgerstore.batches(lines):
            try:
                answer = poster(broker, {"schema": 1, "ledger": ledger, "lines": batch})
            except NotSent as error:
                counts["not_sent"] = counts.get("not_sent", 0) + len(batch)
                counts["why"] = str(error)
                continue
            for result in answer.get("results") or []:
                word = str(result.get("result") or "unknown")[:20] if isinstance(result, dict) else "unknown"
                if word == "refused":
                    word = f"refused_{str(result.get('why') or '')[:30]}"
                counts[word] = counts.get(word, 0) + 1
        # Over the store's limit: never sent (ledgerstore.batches), and said.
        over = len(ledgerstore.too_long(lines))
        if over:
            counts["too_long"] = over
    return out


def summary(results: dict) -> str:
    if not results:
        return "Direct ledger lines: none written this tick."
    parts = []
    for ledger, counts in sorted(results.items()):
        words = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()) if k != "why")
        parts.append(f"{ledger} {words}")
    return "Direct ledger lines (shadow, read by nobody yet): " + "; ".join(parts) + "."


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["send"]:
        print("usage: ledgers_direct.py send", file=sys.stderr)
        return 2
    path = ledgerdirect.out_path()
    try:
        cfg = config.load()
        broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
        if cfg.accounts_source != "broker" or not broker or not path:
            print("Direct ledger lines: nothing to do (no broker, or no LEDGER_DIRECT_FILE).")
            return 0
        if not brokerclient.BROKER_URL_RE.fullmatch(broker):
            print("::warning::Direct ledger lines: AGENT_BROKER_URL is not an address like http://host:port; nothing sent.")
            return 0
        results = send(broker, ledgerdirect.load(path))
    except Exception as error:  # noqa: BLE001 - the shadow never fails the tick
        print(f"::warning::Direct ledger lines: not sent ({type(error).__name__}: {str(error)[:200]})")
        return 0
    print(summary(results))
    failed = {ledger: counts for ledger, counts in results.items() if counts.get("not_sent") or any(k.startswith("refused_") for k in counts)}
    if failed:
        why = "; ".join(f"{ledger}: {counts.get('why') or 'refused by the store'}" for ledger, counts in sorted(failed.items()))
        print(f"::warning::Direct ledger lines: some were not kept ({why[:400]})")
    try:
        os.remove(path)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
