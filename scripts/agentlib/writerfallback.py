"""One GPT writer's bounded model selection, shared by resume and continuation.

Only a pre-work server_overloaded may advance the configured list. A model
that has worked stays selected. The caller owns the CLI and its credentials;
this module owns the deadline, candidate budget and no-work proof. How many
fallback models a writer may try is routing.yml's `gpt_fallback`
(agentlib/routingrules.py).
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, TypedDict

from . import routingrules

MAX_FALLBACKS: Final = routingrules.RULES["gpt_fallback"]["max_fallbacks"]
MAX_FILES: Final = 2000
MAX_BYTES: Final = 16 * 1024 * 1024
_OVERLOADED: Final = "Selected model is at capacity. Please try a different model."


def error_code(error: dict) -> str:
    """Keep structured identity; only the captured capacity message is
    recognized when the CLI omits the rollout's codex_error_info field."""
    code = error.get("codex_error_info", error.get("code"))
    if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,80}", code):
        return code
    return "server_overloaded" if "codex_error_info" not in error and "code" not in error and error.get("message") == _OVERLOADED else ""


class Attempt(TypedDict):
    model: str
    error_code: str
    subtype: str


class Result(TypedDict, total=False):
    ok: bool
    text: str
    turns: int | None
    limited: bool
    subtype: str
    error: str
    error_code: str
    activity: bool
    retry_safe: bool
    killed: bool
    stopped: bool
    model: str
    model_attempts: list[Attempt]
    writer_unavailable: bool


def capacity(events: list[dict]) -> Result:
    quiet = all(event.get("type") in ("thread.started", "turn.started", "turn.failed", "error") for event in events)
    codes = []
    for event in events:
        if event.get("type") == "turn.failed":
            codes.append(error_code(event["error"] if isinstance(event.get("error"), dict) else {}))
        elif event.get("type") == "error":
            codes.append(error_code(event))
    return {"error_code": codes[-1] if codes else "", "activity": not quiet,
            "retry_safe": quiet and bool(codes) and all(code == "server_overloaded" for code in codes)}


class Call(Protocol):
    def __call__(self, model: str, timeout: int, /) -> Result: ...


@dataclass(frozen=True, slots=True)
class Budget:
    models: tuple[str, ...]
    deadline: float
    checkout: Path
    output: Path


def unchanged_state(budget: Budget, clock: Callable[[], float]) -> bytes | None:
    """Hash the commit, tracked diff, untracked files and handed-off outputs.
    Incomplete/oversized reads forbid fallback; no checkout command runs."""
    digest, size, count = hashlib.sha256(), 0, 0

    def git(*args: str) -> bytes:
        seconds = min(5.0, budget.deadline - clock())
        if seconds <= 0:
            raise TimeoutError("writer budget exhausted while checking its files")
        with tempfile.TemporaryFile() as output:
            subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=budget.checkout,
                           stdout=output, stderr=subprocess.DEVNULL, check=True, timeout=seconds)
            output.seek(0)
            value = output.read(MAX_BYTES + 1)
            if len(value) > MAX_BYTES:
                raise OSError("writer state exceeds read budget")
            return value

    try:
        if any(entry.startswith(b"160000 ") for entry in git("ls-files", "--stage", "-z").split(b"\0")):
            return None
        for value in (git("rev-parse", "HEAD"), git("diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD"),
                      git("diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary")):
            size += len(value)
            if size > MAX_BYTES:
                return None
            digest.update(value)
        untracked = git("ls-files", "--others", "-z").split(b"\0")
        if len(untracked) > MAX_FILES:
            return None
        paths = [budget.checkout / os.fsdecode(name) for name in untracked if name]
        for path in budget.output.rglob("*"):
            paths.append(path)
            if len(paths) > MAX_FILES:
                return None
        paths.sort()
        for path in paths:
            if clock() >= budget.deadline:
                return None
            count += 1
            if count > MAX_FILES:
                return None
            digest.update(os.fsencode(path))
            if path.is_symlink():
                return None
            elif path.is_file():
                with path.open("rb") as handle:
                    value = handle.read(MAX_BYTES - size + 1)
            elif path.is_dir() and path.is_relative_to(budget.output):
                value = b"directory"
            else:
                return None
            size += len(value)
            if size > MAX_BYTES:
                return None
            digest.update(value)
        return digest.digest()
    except (OSError, subprocess.SubprocessError):
        return None


def refused(result: Result) -> bool:
    """Codex did not take the session it was to go on from: it ended before
    it began one of its own (`session_id`), so no model was asked. An
    account or a model that refuses says so inside a session."""
    return (result["subtype"] == "error" and not result.get("ok") and not result.get("limited") and not result.get("killed")
            and not any(result.get(key) for key in ("session_id", "turns", "activity", "text", "error_code")))


class Writer:
    """Mutable only for this attempt's selected model and spent candidates."""

    def __init__(self, budget: Budget, stopped: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
        self.budget, self.stopped, self.clock = budget, stopped, clock
        self.index = 0
        self.started = False
        self.attempts: list[Attempt] = []
        self.terminal: Result | None = None

    def run(self, call: Call, timeout: int | None = None, resumed: bool = False) -> Result:
        """`resumed`: the call goes on from a kept session. When the CLI does
        not take that one, nothing was tried of the model yet: it is no
        attempt, and the cold start that follows is this writer's first."""
        if self.terminal is not None:
            return self.terminal
        deadline = min(self.budget.deadline, self.clock() + timeout) if timeout is not None else self.budget.deadline
        before = unchanged_state(self.budget, self.clock) if not self.started else None
        while True:
            if self.terminal is not None:
                return self.terminal
            seconds = int(deadline - self.clock())
            if self.stopped() or seconds <= 0:
                stopped = self.stopped()
                result: Result = {"ok": False, "text": "", "turns": 0, "limited": False, "subtype": "stopped" if stopped else "timeout",
                                  "stopped": stopped, "error": "writer stopped" if stopped else "writer deadline reached"}
                return self.receipt(result)
            model = self.budget.models[self.index]
            result = call(model, seconds)
            if resumed and not self.started and refused(result):
                return {**result, "model": model, "model_attempts": list(self.attempts), "writer_unavailable": False, "refused": True}
            if not self.started:
                self.attempts.append({"model": model, "error_code": result.get("error_code", ""), "subtype": result["subtype"]})
            safe = (not self.started and not result.get("ok") and result.get("retry_safe") is True
                    and result.get("error_code") == "server_overloaded" and not result.get("limited")
                    and not result.get("killed") and not result.get("stopped") and not result.get("turns")
                    and not result.get("activity") and not result.get("text"))
            self.started = self.started or bool(result.get("ok") or result.get("activity") or result.get("turns"))
            clean = (safe and before is not None and not self.stopped() and self.clock() < deadline
                     and unchanged_state(self.budget, self.clock) == before and not self.stopped() and self.clock() < deadline)
            if clean and self.index + 1 < len(self.budget.models):
                self.index += 1
                continue
            result = {**result, "writer_unavailable": clean and self.index + 1 == len(self.budget.models)}
            answer = self.receipt(result)
            if not self.started:
                self.terminal = answer
            return answer

    def receipt(self, result: Result) -> Result:
        model = self.attempts[-1]["model"] if self.attempts else self.budget.models[self.index]
        return {**result, "model": model, "model_attempts": list(self.attempts)}


def checked_unavailable(said: dict, models: tuple[str, ...], harness: str) -> bool:
    from .verdict import model_family

    return (harness == "codex" and 1 <= len(models) <= MAX_FALLBACKS + 1 and len(set(models)) == len(models)
            and all(model_family(model) == "gpt" for model in models)
            and said.get("family") == "gpt" and said.get("harness") == "codex"
            and said.get("writer_unavailable") is True and said.get("activity") is False
            and said.get("outcome") == "failure" and said.get("turns") == "0"
            and said.get("limited") is False and said.get("killed") is False
            and said.get("subtype") == "capacity" and said.get("error_code") == "server_overloaded"
            and said.get("model") == models[-1]
            and said.get("model_attempts") == [{"model": model, "error_code": "server_overloaded", "subtype": "capacity"} for model in models])
