"""What VECTOR asked this Lead to look at now (docs/sessions.md, "VECTOR's
rounds"; docs/lead.md, "What VECTOR asks for").

The tick puts what VECTOR asked for first in the lists the Lead reads anyway
(`for_lead`, `for_unstick`), with the ask's id on the entry (`ask`). Here,
before a pass takes one first, the session store is asked with the Lead's own
key whether that ask is still open: VECTOR switched off, or an ask withdrawn,
counts from that moment and not from the next tick. The Lead then judges the
entry as it judges any, and says what came of it. An answer the store did not
take is kept and said on the next pass.
"""

from __future__ import annotations

import re

ID_RE = re.compile(r"vra_[0-9a-f]{24}")
MAX_LINE = 300                     # the store's own limit (sessions/rounds.py)
NOT_TAKEN = "The Lead looked at it, but its answer wasn't taken this time. It comes up again by itself."


class Asks:
    def __init__(self, store, log, redact):
        """`store(method, path, body=None)` -> (status, document or None), with the Lead's own key."""
        self.store, self.log, self.redact = store, log, redact
        self._late: dict = {}

    def first(self, entries: list) -> list:
        """The entries VECTOR's open asks are for first, in the feed's order;
        an entry whose ask is not open any more is one like the others."""
        late, self._late = self._late, {}
        for ask, (result, line) in late.items():
            self.answer(ask, result, line)
        if not any(entry.get("ask") for entry in entries):
            return entries
        status, page = self.store("GET", "/v1/vector/asks")
        rows = (page or {}).get("asks") if status == 200 else None
        still = {row.get("id") for row in rows if isinstance(row, dict)} if isinstance(rows, list) else set()
        out = [entry if not entry.get("ask") or entry["ask"] in still and entry["ask"] not in self._late else {k: v for k, v in entry.items() if k != "ask"}
               for entry in entries]
        return sorted(out, key=lambda entry: not entry.get("ask"))

    def answer(self, ask, result: str, line: str) -> None:
        if not isinstance(ask, str) or not ID_RE.fullmatch(ask):
            return
        said = " ".join(self.redact(line).split())
        said = said if len(said) <= MAX_LINE else said[:MAX_LINE - 1].rsplit(" ", 1)[0] + "…"
        status, _answer = self.store("POST", f"/v1/vector/asks/{ask}/done", {"schema": 1, "result": result, "line": said})
        if status not in (200, 400, 404):
            self._late[ask] = (result, line)
        self.log.say(event="vector_ask", result=result if status == 200 else "not_told", ask=ask, status=status)
