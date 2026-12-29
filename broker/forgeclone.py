"""A home step's clone of a repository that lives on the forge
(docs/security.md, "A home step's clone").

The jobs of the control repository that prepare, check and finish a ghost's
work (STEPS) need the ticket's repository with its history. On
GitHub they get an App's token that reads it. Here the broker makes them a
token on the forge that is no more than that:

  * it reads (`read:repository`), and the forge itself holds it to the one
    repository (its `repositories`; forgetokens.py `mint` hands out none that
    does not say so). It also opens that repository's pull requests and
    checks over the API: the forge knows no right for git alone;
  * the repository is the one the run's chain was started for, never one the
    request names (broker.py `forge_clone`);
  * it ends with the step: `ended`, which the chain calls when the step is
    over, replaced or given up, revokes it. A forge that doesn't answer then
    is asked again every SWEEP_SECONDS (`sweep`). MAX_SECONDS is the outer
    limit: Forgejo's tokens have no end of their own, so each carries it in
    its name, and the same sweep takes back what is past it, also what a
    restart forgot (forgetokens.py `reap`).

Kept in memory only: the token's name and which step has it, never the token.

Standard library only.
"""

from __future__ import annotations

import threading

import forgetokens  # beside this file

__all__ = ["Clones", "CLONE_ROUTE", "MAX_SECONDS", "STEPS"]

CLONE_ROUTE = "/v1/forge/clone"
MAX_SECONDS = 1800
# The steps that clone, by the workflow file that is one.
STEPS = {"work.yml": "prepare", "work-verify.yml": "verify", "work-finish.yml": "finish"}
KEPT_SECONDS = MAX_SECONDS + 300        # how long an ended step is remembered: longer than a mint could still come
MAX_KEPT = 5000
SWEEP_SECONDS = 60
MAX_AWAY = 3                            # so many without an answer, and the rest waits for the next sweep


def _in_background(work) -> None:
    threading.Thread(target=work, name="forge-clone", daemon=True).start()


class Clones:
    """The clone tokens out now, by step. `forge`: the business's tokens (forgetokens.ForgeTokens)."""

    def __init__(self, forge, clock, start=_in_background, say=lambda **_line: None):
        self.forge, self.clock, self.start, self.say = forge, clock, start, say
        self._lock = threading.Lock()
        self._names: dict = {}      # (business, run, step) -> the names of its tokens
        self._ended: dict = {}      # the same -> when it ended
        self._paying = threading.Lock()
        self._owed: dict = {}       # (business, a token's name) -> (run, step): to be taken back, and not yet

    def give(self, business: str, run: str, step: str, repository: str) -> tuple:
        """(token, when it ends, why): one that clones `repository` for this
        step of this run (in its first attempt, the only one that counts); ('', 0, why) when there is none."""
        now, key = self.clock(), (business, run, step)
        with self._lock:
            self._forget(now)
            if key in self._ended:
                return "", 0, "ended"
            if key not in self._names and len(self._names) >= MAX_KEPT:
                return "", 0, "busy"
        ends_at = int(now) + MAX_SECONDS
        token, name, why = self.forge.mint(business, forgetokens.REVIEWER, ends_at, f"{run}.1", only=repository, scopes=forgetokens.READ_SCOPES)
        if not token:
            return "", 0, why
        with self._lock:
            over = key in self._ended
            before = [] if over else self._names.get(key, [])
            if not over:
                self._names[key] = [name]
        # The step ended while the forge made it: this one is nobody's. One asked for twice leaves one.
        self._take_back(business, run, step, [name] if over else before)
        return ("", 0, "ended") if over else (token, ends_at, "minted")

    def ended(self, business: str, run: str, step: str) -> None:
        """The step is over, replaced or given up: its token goes, and none
        is made for it again. Returns at once; may be said more than once."""
        now, key = self.clock(), (business, run, step)
        with self._lock:
            self._forget(now)
            self._ended.setdefault(key, now)
            names = self._names.pop(key, [])
        if names:
            self._take_back(business, run, step, names)

    def _take_back(self, business: str, run: str, step: str, names: list) -> None:
        if not names:
            return
        with self._lock:
            self._owed.update({(business, name): (run, step) for name in names})
        self.start(self._pay)

    def _pay(self) -> None:
        """Take back what is owed, one at a time and never two of these at
        once. What the forge didn't answer for stays owed, behind the rest."""
        if not self._paying.acquire(blocking=False):
            return                      # the one under way takes this one too, or the next sweep
        try:
            seen, away = set(), 0
            while away < MAX_AWAY:
                with self._lock:
                    owed = next((o for o in self._owed.items() if o[0] not in seen), None)
                if owed is None:
                    return
                key, (run, step) = owed
                seen.add(key)
                why = self.forge.revoke(key[0], forgetokens.REVIEWER, key[1])
                self.say(event="forge_clone_end", decision=why, business=key[0], run_id=run, step=step)
                with self._lock:
                    self._owed.pop(key, None)
                    if why not in ("revoked", "gone"):
                        self._owed[key] = (run, step)
                away += why == "away"
        finally:
            self._paying.release()

    def sweep(self, businesses) -> None:
        """What is owed, and every token past the end in its name, whoever made it."""
        self._pay()
        for business in businesses:
            self.forge.reap(business, forgetokens.REVIEWER, MAX_AWAY)

    def watch(self, stop: threading.Event, businesses) -> None:
        def run():
            while True:
                try:
                    self.sweep(businesses)
                except Exception as error:  # noqa: BLE001 - one bad answer never ends the watch
                    self.say(event="forge_clone_end", decision="failed", reason=type(error).__name__)
                if stop.wait(SWEEP_SECONDS):
                    return
        threading.Thread(target=run, name="forge-clones", daemon=True).start()

    def _forget(self, now: float) -> None:
        """Drop what no token can be behind any more. Under the lock."""
        for key in [k for k, at in self._ended.items() if now - at > KEPT_SECONDS]:
            del self._ended[key]
        for key in [k for k, names in self._names.items() if all(int(forgetokens.NAME_RE.fullmatch(n).group(1)) <= now for n in names)]:
            del self._names[key]
