"""A share a day of a model that is paid for by the answer (docs/lead.md,
"A share a day").

The settings' `day_share` names, for such a model, how many dollars a day it
may cost for some purposes. The share fills up through the day, holds one
day's worth at most and starts full, so a backlog cannot use up in an hour
what should last until the plans are back (2026-12-23: 98 waiting cards
took $11 of a $30 budget in three hours). Past it that work waits; nothing is
decided because of it. What a person asks (`reading`) is never held by it.

The dollars are counted from each answer's own token counts at the prices in
the settings, and kept in a small file beside the log, so a restart does not
fill the share. The gateway's budget of the route stays the hard stop.
Standard library only.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time

__all__ = ["DayShare", "START_ROOM", "TYPICAL", "THINKING", "checked"]

DAY = 86400
# A request may start once this much of the share is free, in dollars: about what one card cost on
# 2026-12-23 (105 cards, $12.33 less two plans). One request may still take a little more than is left.
START_ROOM = 0.10
# What an answer counts as when its reply gave no token counts (it broke off).
TYPICAL = 0.08
THINKING = ("low", "medium", "high")


def _number(value, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high


def checked(data, models, purposes) -> dict:
    """The settings' `day_share` as {model: {dollars, for, prices, thinking}},
    or ValueError. `purposes`: what a share may hold back."""
    if not isinstance(data, dict):
        raise ValueError("an object")
    out = {}
    for model, said in data.items():
        if model not in models or not isinstance(said, dict) or not {"dollars", "for", "prices"} <= set(said) <= {"dollars", "for", "prices", "thinking"}:
            raise ValueError("{a model of `frontier_models`: {dollars, for, prices, thinking}}")
        if not _number(said["dollars"], 2 * START_ROOM, 100):
            raise ValueError(f"`dollars`, a day's share, from {2 * START_ROOM} to 100")
        if not isinstance(said["for"], list) or not said["for"] or not all(isinstance(p, str) and p in purposes for p in said["for"]):
            raise ValueError(f"`for`, a list of {', '.join(purposes)}")
        if not isinstance(said["prices"], list) or len(said["prices"]) != 3 or not all(_number(p, 0, 1000) for p in said["prices"]):
            raise ValueError("`prices`, dollars per million tokens: input, cached input, output")
        thinking = said.get("thinking", {})
        if not isinstance(thinking, dict) or not all(p in said["for"] and isinstance(t, str) and t in THINKING for p, t in thinking.items()):
            raise ValueError(f"`thinking`, {{a purpose of `for`: {', '.join(THINKING)}}}")
        out[model] = {"dollars": float(said["dollars"]), "for": tuple(said["for"]), "prices": tuple(float(p) for p in said["prices"]), "thinking": dict(thinking)}
    return out


class DayShare:
    """What is left of each model's share, and when the next request may go."""

    def __init__(self, shares, path: str = "", clock=time.time):
        self.shares, self.path, self.clock = shares or {}, path, clock
        self._lock = threading.Lock()
        self._left: dict = {}           # {model: (dollars left, as of when)}
        if self.shares and path:
            try:
                with open(path, encoding="utf-8") as handle:
                    kept = json.load(handle)
            except (OSError, ValueError):
                kept = {}
            for model in self.shares:
                found = kept.get(model) if isinstance(kept, dict) else None
                if isinstance(found, list) and len(found) == 2 and _number(found[0], -1000, 1000) and _number(found[1], 0, 1e11):
                    self._left[model] = (float(found[0]), min(float(found[1]), self.clock()))

    def _now(self, model: str) -> float:
        """Dollars left now: what was left, plus what the time since has filled up, one day's share at most."""
        share = self.shares[model]["dollars"]
        left, at = self._left.get(model, (share, self.clock()))
        return min(share, left + max(0.0, self.clock() - at) * share / DAY)

    def left(self, model: str) -> float | None:
        with self._lock:
            return round(self._now(model), 4) if model in self.shares else None

    def held_until(self, model: str, purpose: str | None) -> float | None:
        """When a request for this purpose may start (unix seconds), while the share holds it back; else None."""
        share = self.shares.get(model)
        if share is None or purpose not in share["for"]:
            return None
        with self._lock:
            missing = START_ROOM - self._now(model)
        # A hair above, so the time named is one at which it really may start.
        return None if missing <= 1e-9 else self.clock() + missing * DAY / share["dollars"] + 1

    def thinking(self, model: str, purpose: str) -> str:
        """How much the model is asked to think for this purpose; '' leaves it to the model."""
        return self.shares[model]["thinking"].get(purpose, "") if model in self.shares else ""

    def charge(self, model: str, purpose: str, usage: dict | None) -> float | None:
        """Count one answer: its dollars, or None for a model without a share
        or a request that began no answer (`usage` None). Only the purposes
        the share is for are taken from it."""
        share = self.shares.get(model)
        if share is None or usage is None:
            return None
        dollars = TYPICAL
        if "input" in usage and "output" in usage:
            fresh, cached = max(0, usage["input"] - usage.get("cached", 0)), usage.get("cached", 0)
            dollars = sum(tokens * price for tokens, price in zip((fresh, cached, usage["output"]), share["prices"])) / 1e6
        if purpose in share["for"]:
            with self._lock:
                self._left[model] = (self._now(model) - dollars, self.clock())
                self._save()
        return round(dollars, 4)

    def _save(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump({model: list(left) for model, left in self._left.items()}, handle)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass
