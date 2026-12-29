"""Asking the lab forge, for a job the forge can't be reached from: through
the account broker (broker/forgereads.py `POST /v1/forge/read`), and what the
broker kept of who edited a ticket's or a comment's text (docs/sessions.md,
"Who edited a text on the lab forge"). For agentlib/homes.py, which gives
`Route.ask` and `Route.edits` to the forge's client.

Every request shows an identity token of its own: the broker takes each once.
The client may ask a few at a time (agentlib/forgetickets.py AT_ONCE).
A broker or a forge that is away costs the Plan little: a request is tried
TRIES times, and after DOWN_AFTER requests in a row without an answer the rest
of this job's fail at once, so the repositories on GitHub are planned as ever.

Standard library only.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request

from . import brokerclient

__all__ = ["Route", "Failed"]

READ_ROUTE, TEXTS_ROUTE, UNSEEN_ROUTE = "/v1/forge/read", "/v1/sessions/forge/texts", "/v1/sessions/forge/texts/unseen"
WORDS_ROUTE = "/v1/sessions/forge/texts/words"
ORIGINS_ROUTE = "/v1/sessions/forge/origins"       # /read, and for scripts/reopen.py /keep and /end
MAX_BYTES = 17 * 1024 * 1024        # the broker's own limit is 16 MiB of the forge's answer
SECONDS = 45                        # the broker gives the forge 30
TRIES, WAIT, DOWN_AFTER = 3, 4, 3
MOST_PAGES = 40


class Failed(OSError):
    """No answer that says anything: not that there is nothing."""


class Route:
    def __init__(self, broker: str, identity, answer=brokerclient.answer, sleep=time.sleep, clock=time.monotonic):
        if not brokerclient.BROKER_URL_RE.fullmatch(broker or ""):
            raise Failed("there is no account broker to ask the forge through (AGENT_BROKER_URL)")
        self._broker, self._answer, self._sleep, self._clock = broker, answer, sleep, clock
        self._identity = identity       # mints one: the script's own, since the library asks for none by itself
        self._silent = 0            # requests in a row that got no answer
        self.asked, self.seconds = 0, 0.0          # `seconds`: every request's added up, also of those asked side by side
        self._count = threading.Lock()

    def _post(self, route: str, body: dict) -> dict:
        if self._silent >= DOWN_AFTER:
            raise Failed(f"not asked: {DOWN_AFTER} requests in a row got no answer")
        why, began = "", self._clock()
        try:
            for turn in range(TRIES):
                if turn:
                    self._sleep(WAIT)
                with self._count:
                    self.asked += 1
                try:
                    request = urllib.request.Request(f"{self._broker}{route}", data=json.dumps(body).encode("utf-8"), method="POST", headers={
                        "Authorization": f"Bearer {self._identity()}", "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-plan"})
                    status, found = self._answer(request, max_bytes=MAX_BYTES, timeout=SECONDS)
                except (OSError, brokerclient.NoToken) as error:
                    why = type(error).__name__
                    continue
                if status == 200 and found.get("schema") == 1:
                    self._silent = 0
                    return found
                why = f"the broker answered {status}" + (" without a whole answer" if status == 200 else "")
                if status not in (200, *brokerclient.PASSING_STATUSES):
                    self._silent = 0
                    raise Failed(why)       # a refusal: asked again, it is the same
            with self._count:
                self._silent += 1
                silent = self._silent
            print(f"::warning::The lab forge gave no answer through the broker, {TRIES} times ({why})"
                  + ("; it is not asked again in this step, and what lives there waits." if silent >= DOWN_AFTER else "."), flush=True)
            raise Failed(why)
        finally:
            with self._count:
                self.seconds += self._clock() - began

    def ask(self, path: str, params: dict) -> tuple:
        """(status, headers, the body) of one GET of the forge, as forgeread.py takes it."""
        found = self._post(READ_ROUTE, {"schema": 1, "path": path, "params": params})
        status, total = found.get("status"), found.get("total")
        if type(status) is not int or not isinstance(total, str) or "answer" not in found:
            raise Failed("the broker's answer is not one of the forge's")
        return status, {"X-Total-Count": total} if total else {}, json.dumps(found["answer"]).encode("utf-8")

    def edits(self, repo: str, number: int) -> list[dict]:
        """What the broker kept of a ticket's texts, in the order it was told."""
        out, after = [], None
        for _ in range(MOST_PAGES):
            found = self._post(TEXTS_ROUTE, {"schema": 1, "repo": repo, "numbers": [int(number)], **({"after": after} if after else {})})
            rows, following = found.get("texts"), found.get("next")
            if not isinstance(rows, list) or not all(isinstance(row, dict) and row.get("number") == int(number) for row in rows) or "next" not in found:
                raise Failed("the store's answer is not one of that ticket's texts")
            out += rows
            if following is None:
                return out
            if type(following) is not int or following <= (after or 0):
                raise Failed("the store's pages do not go on")
            after = following
        raise Failed(f"more than {MOST_PAGES} pages")

    def words(self, repo: str, number: int, digest: str) -> str | None:
        """The ticket's own text of that digest, or None when the store doesn't keep it."""
        found = self._post(WORDS_ROUTE, {"schema": 1, "repo": repo, "number": int(number), "digest": digest})
        if "text" not in found or not (found["text"] is None or isinstance(found["text"], str)):
            raise Failed("the store's answer is not a text")
        return found["text"]

    def origins(self, repo: str) -> tuple[list, dict | None]:
        """(the rows kept of its tickets from before it moved, its last row or None while they are not all there)."""
        out, after = [], 0
        for _ in range(MOST_PAGES):
            found = self._post(f"{ORIGINS_ROUTE}/read", {"schema": 1, "repo": repo, **({"after": after} if after else {})})
            rows, following, end = found.get("rows"), found.get("next"), found.get("end")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or not {"next", "end"} <= set(found) or not isinstance(end, (dict, type(None))):
                raise Failed("the store's answer is not one of that repository's tickets")
            out += rows
            if following is None:
                return out, end
            if type(following) is not int or following <= after:
                raise Failed("the store's pages do not go on")
            after = following
        raise Failed(f"more than {MOST_PAGES} pages")

    def keep_origin(self, what: str, body: dict) -> str:
        """`what`: keep (one ticket's) or end (its last row). The store's own word: kept, same, differs or ended."""
        found = self._post(f"{ORIGINS_ROUTE}/{what}", {"schema": 1, **body}).get("result")
        if found not in ("kept", "same", "differs", "ended"):
            raise Failed("the store did not say whether it kept it")
        return found

    def unseen(self, repo: str, number: int, comment: int | None, now: str) -> bool:
        """Tells the store that a text is as `now` says (its digest) and nobody saw who made it so. False: not told."""
        try:
            return self._post(UNSEEN_ROUTE, {"schema": 1, "repo": repo, "number": int(number), "comment": comment or 0, "now": now}).get("result") in ("kept", "same")
        except Failed:
            return False
