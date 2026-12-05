"""One immutable narrowing record authorizes one existing-head review scope."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass

from . import effectivescope, markers, scopeanchor, unstick
from .config import Config
from .github import GitHub


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def decision_id(line: dict) -> str:
    return digest({key: line.get(key) for key in ("repo", "issue", "where", "pr", "request", "run", "move", "why", "done_when", "title", *unstick.TASK_FIELDS)}
                  | {"at": markers.iso(line["at"])})


@dataclass(frozen=True, slots=True)
class Receipt:
    target: scopeanchor.Target
    anchor: scopeanchor.Anchor
    card: str
    request: str
    task_at: str
    acceptance: str
    previous: str

    def payload(self) -> dict:
        return {"version": 1, "purpose": "review-existing-head", "target": asdict(self.target), "anchor": asdict(self.anchor),
                "card": self.card, "request": self.request, "task_at": self.task_at, "acceptance": self.acceptance, "previous": self.previous}

    @property
    def id(self) -> str:
        return digest(self.payload())

    def document(self) -> dict:
        return self.payload() | {"id": self.id}

    @classmethod
    def parse(cls, value: dict) -> Receipt:
        keys = {"version", "purpose", "target", "anchor", "card", "request", "task_at", "acceptance", "previous", "id"}
        if not isinstance(value, dict) or set(value) != keys or type(value["version"]) is not int or value["version"] != 1 or value["purpose"] != "review-existing-head":
            raise effectivescope.ScopeError("invalid review-only reconciliation member")
        for key, pattern in (("card", r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}"), ("request", r"[0-9a-f]{32}"),
                             ("task_at", r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
                             ("acceptance", r"[0-9a-f]{64}"), ("previous", r"none|[0-9a-f]{64}"), ("id", r"[0-9a-f]{64}")):
            if not isinstance(value[key], str) or not re.fullmatch(pattern, value[key]):
                raise effectivescope.ScopeError("invalid reconciliation identity")
        receipt = cls(scopeanchor.Target.parse(value["target"]), scopeanchor.Anchor.parse(value["anchor"]),
                      *(value[key] for key in ("card", "request", "task_at", "acceptance", "previous")))
        if receipt.id != value["id"]:
            raise effectivescope.ScopeError("the reconciliation identity does not match its contents")
        return receipt


def acceptance(fields: dict) -> str:
    return digest({key: fields[key] for key in ("why", "done_when", "title", *unstick.TASK_FIELDS)})


def make(gh: GitHub, cfg: Config, target: scopeanchor.Target, anchor: scopeanchor.Anchor,
         card: str, request: str, fields: dict) -> Receipt:
    """Only machine-derived anchors enter a receipt; model fields stay unchanged."""
    previous = effectivescope._decisions(gh, cfg, target.repo, target.issue)
    receipt = Receipt(target, anchor, card, request, fields["task_at"], acceptance(fields),
                      decision_id(previous[-1]) if previous else "none")
    return Receipt.parse(receipt.document())


def validate(target: GitHub, control: GitHub, cfg: Config, receipt: Receipt, fields: dict) -> None:
    """Recheck target and anchor independently at producer and consumer boundaries."""
    expected = receipt.target
    canonical = f"{expected.repo}#{expected.issue}"
    original = f"{expected.repo}#{expected.pr}"
    if (receipt.card not in (canonical, original) or fields.get("task_card") != canonical
            or fields.get("task_hash") != expected.task_hash or fields.get("task_at") != receipt.task_at
            or acceptance(fields) != receipt.acceptance):
        raise effectivescope.ScopeError("the reconciliation does not belong to this task snapshot and decision")
    scopeanchor.current(target, control, cfg, expected)
    scopeanchor.verify(control, cfg, expected, receipt.anchor, before=fields.get("at"))


def matching(lines: list, receipt: Receipt) -> bool:
    """Find the exact immutable delivery, refusing copied IDs and later rulings."""
    matched = []
    for line in lines:
        raw = line.get("reconcile")
        if line.get("request") == receipt.request or (isinstance(raw, dict) and raw.get("id") == receipt.id):
            if (raw != receipt.document() or line.get("move") != "narrow" or acceptance(line) != receipt.acceptance
                    or line.get("request") != receipt.request
                    or (line.get("repo"), line.get("issue"), line.get("where"), line.get("pr")) !=
                    (receipt.target.repo, receipt.target.issue, "issue", receipt.target.pr)):
                raise effectivescope.ScopeError("conflicting reconciliation delivery")
            matched.append(line)
    if not matched:
        previous = decision_id(lines[-1]) if lines else "none"
        if previous != receipt.previous:
            raise effectivescope.ScopeError("a newer lead decision superseded the planned reconciliation")
        return False
    first = lines.index(matched[0])
    previous = decision_id(lines[first - 1]) if first else "none"
    if previous != receipt.previous or any(line not in matched for line in lines[first:]):
        raise effectivescope.ScopeError("a newer lead decision superseded this reconciliation")
    return True


def resolve(target: GitHub, control: GitHub, cfg: Config, inputs: dict, head: str) -> effectivescope.Scope | None:
    """A receipt changes review acceptance, never writer publication authority."""
    lines = effectivescope._decisions(control, cfg, inputs["repo"], inputs["issue"])
    if not lines or "reconcile" not in lines[-1]:
        return None
    line = lines[-1]
    receipt = Receipt.parse(line["reconcile"])
    expected = receipt.target
    if (expected.repo, expected.issue, expected.task_hash, expected.epoch, expected.head) != (
            inputs.get("repo"), inputs.get("issue"), inputs.get("task_hash"), inputs.get("epoch"), head):
        raise effectivescope.ScopeError("the review is not for the reconciliation's original attempt and head")
    if inputs.get("pr") and int(inputs["pr"]) != receipt.target.pr:
        raise effectivescope.ScopeError("the review is for a different pull request")
    if not matching(lines, receipt):
        raise effectivescope.ScopeError("the reconciliation record is missing")
    first = next(value for value in lines if value.get("reconcile") == receipt.document())
    if unstick.task_cutoff(first, first["card"], first["at"]) is None:
        raise effectivescope.ScopeError("the reconciliation has no authenticated current task snapshot")
    validate(target, control, cfg, receipt, first)
    return effectivescope.Scope(receipt.id, line["why"], line["done_when"], receipt.id, markers.iso(first["at"]))
