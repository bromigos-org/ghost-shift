"""A review's verdict from a run on the lab's forge, given to the session store
(docs/sessions.md, "A verdict from the lab forge").

At GitHub a review run writes one comment in the Reviews ledger, and a reader
looks the run up there. On the forge the store makes that line itself: which
repository, pull request, commit and ticket it is about comes from its own row
of what the account broker started this run for, never from the run. The run
says only what it found.

So that the two can't drift apart, what is sent is taken from the very comment
GitHub would get (`verdict.render_ledger_comment`): `said` reads its fields and
its words. The answer names the commit the store wrote it for, and `keep`
holds that to the commit this review read.
"""

from __future__ import annotations

import json
import os

from . import brokerclient, markers
from .github import GitHubError

ROUTE = "/v1/sessions/ledger/verdict/write"
PASS = "VERDICT_PASS_FILE"              # the run's pass of the kind `verdict`
# What the store and the broker take (sessions/verdicts.py MOST_WORDS, broker.py MAX_VERDICT_BYTES), with room for the fields.
MOST_WORDS, MOST_BYTES = 24000, 180 * 1024
PATIENCE = 600
CUT = "\n(cut here)"
# The store's own word for each of these; the review's is only held to it.
THE_STORES = ("repo", "issue", "subject", "sha", "run", "writer")
_WORDS = ("verdict", "risk", "model", "error", "by", "scope", "base")
_NUMBERS = ("round", "records", "inputs")


class NotKept(GitHubError):
    """The store has no verdict of this run: the step fails, and the run is tried again."""

    def __init__(self, why: str):
        super().__init__(0, "POST", ROUTE, why)

    def __str__(self) -> str:
        return f"the verdict was not kept: {self.message}"


def here() -> bool:
    """Whether this run's verdict goes to the store: on the forge always, for no comment of its counts."""
    return brokerclient.on_forge()


def _size(body: dict) -> int:
    return len(json.dumps(body).encode("utf-8"))


def said(comment: str, engine: str, gate: dict | None = None) -> dict:
    """The body of the ask, from the ledger comment of this verdict. `gate`: {"model", "own"} of the gate's own approval, on
    the line of a second reviewer in another room of the same run. ValueError for a line with a field nobody here knows."""
    first, _, rest = comment.partition("\n")
    fields = markers.parse_review_marker(first)
    if fields is None:
        raise ValueError("not a verdict's ledger line")
    body, coverage, tokens = {"schema": 1, "engine": engine, "model": ""}, {}, {}
    for name, value in fields.items():
        if name in _WORDS:
            body[name] = value
        elif name in _NUMBERS:
            body[name] = int(value)
        elif name in markers.COVERAGE_FIELDS:
            coverage[name] = value == "yes" if name == "complete" else int(value)
        elif name in markers.REVIEW_TOKEN_FIELDS:
            tokens[name] = int(value)
        elif name not in (*THE_STORES, "context", "gatemodel", "gateown"):          # these three are the line's words for `gate`
            raise ValueError(f"a verdict's line has a field the store isn't told: {name[:40]}")
    # The line names `gateown` when the approval was the gate's own, and says nothing when it was not.
    if fields.get("gatemodel") != (gate["model"] if gate else None) or (fields.get("gateown") == "yes") != bool(gate and gate["own"]):
        raise ValueError("the gate's own approval is not what the line says it is")
    body.update({name: value for name, value in (("coverage", coverage), ("tokens", tokens), ("gate", gate)) if value})
    words = rest.partition("\n")[2]             # the headline is the store's own
    body["words"] = words[:MOST_WORDS]
    if len(words) > MOST_WORDS or _size(body) > MOST_BYTES:
        low, high = 0, min(len(words), MOST_WORDS - len(CUT))
        while low < high:
            half = (low + high + 1) // 2
            body["words"] = words[:half] + CUT
            low, high = (half, high) if _size(body) <= MOST_BYTES else (low, half - 1)
        body["words"] = words[:low] + CUT
    return body


def keep(body: dict, repo: str, sha: str, pull: int = 0) -> dict:
    """The store's answer, once it has the verdict for this very commit, and of this pull request where the run is about one.
    NotKept otherwise."""
    broker = os.environ.get("AGENT_BROKER_URL", "").strip().rstrip("/")
    held = brokerclient.run_pass(PASS)
    if not held or not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotKept("this job was left no pass for it" if broker else "AGENT_BROKER_URL is not set")
    try:
        status, answer = brokerclient.post(broker, ROUTE, lambda: held, body, wait_for=PATIENCE)
    except brokerclient.NoToken as error:
        raise NotKept(str(error)) from None
    if status != 200 or answer.get("result") not in ("kept", "duplicate"):
        raise NotKept(f"the account broker answered {status} {str(answer.get('error') or answer.get('result') or '')[:40]}".rstrip())
    if answer.get("sha") != sha or (pull and answer.get("key") != f"forge:{repo}!{int(pull)}"):
        raise NotKept("the store has it for another commit or pull request than the one this review read")
    return answer
