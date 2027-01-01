"""The account broker's list of the chains on the lab's forge, by the broker's own code (broker/runchain.py `show`), over a store in memory that gives
them as the session store does (sessions/chainrows.py `_show`): newest first, only those after `before`, `most` at a time, and whether there are more."""
from __future__ import annotations

import json
import os
import sys

sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
import runchain  # noqa: E402


def shows(*chains, turned=None):
    """An answer to `/v1/chain/show` for a body. `turned(ask, chains)`, where given, changes the list before each reading: others start and end runs meanwhile."""
    held = [{"kind": "work", "steps": [], **chain} for chain in chains]

    def store(_business, _do, *, home, kind, hours, before, most):
        if turned:
            turned(before, held)
        rows = sorted((c for c in held if kind is None or c["kind"] == kind), key=lambda c: (c["created_at"], c["start"]), reverse=True)
        if before:
            last = next((c for c in held if c["start"] == before), None)
            if last is None:
                return {"refused": "unknown_start"}
            rows = [c for c in rows if (c["created_at"], c["start"]) < (last["created_at"], last["start"])]
        return {"chains": rows[:most], "more": len(rows) > most}
    broker = object.__new__(runchain.RunChain)
    broker.ask_store = store

    def answer(body):
        status, said = broker.show("example", "example/control", json.loads(json.dumps(body)))[:2]
        return status, json.loads(json.dumps(said))
    return answer
