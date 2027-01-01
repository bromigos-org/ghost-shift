"""The size check, in the lead (docs/how-it-works.md, "The size check";
the engine's side is scripts/agentlib/sizecheck.py).

The tick lists in the status feed (`size_check`) the tickets it holds before
their first start, and the ones the reviewer sent back for the last time.
The lead reads each once with the local model through the gateway: is this
one outcome a ghost can finish in one attempt, with one proof that it is
done? If not, which 2 to 4 smaller tickets, in the order they must land? Is
it the same outcome as one of the tickets the tick offered? After the
reviews: is there a narrower ticket that would pass?

With the plan-review trial on (settings `trial_review`), a
second model reads the plan of every split, and of every high-risk ticket
whatever the reading, and its verdict ({model, verdict, reason}) goes with
the answer as `trial`, for the tick to keep on the Split line and the retro
to measure. It never changes the reading or what the tick decides.

A ticket the check found big (verdict `big`, before its first start only)
comes back in the feed as kind `plan`: the frontier model (the
first of `frontier_models`) writes its plan and one-line definition of done,
the plan reviewer (`plan_review_model`, else the trial's model; never one of
the family that wrote it) reviews it, and both go to the broker as a request
of kind `plan`. While the plans are used up nothing is sent and the ticket
waits: a request that says "no plan" would hold it for a person. The tick holds the
ticket's first start for it, and puts the plan and its review on the ticket.

The same reading is the readiness check before a first start (2026-12-12,
after 147 of 1,067 attempts in a week ended with the ghost saying the ticket
cannot be done as written): besides whole, split, duplicate and big, the
model may answer `question` (one question must be answered first; the tick
holds the ticket for the lead, who answers by narrowing its text) or
`not_needed` (it should not start; the lead closes or narrows it). The local
model reads first; when it says it is not sure (`"sure": false`) or its
answer cannot be read, the frontier model (the lead's `frontier_models`)
reads it once more, and that reading is the one handed on (`"by":
"frontier"`).

It sends the model's one JSON object to the broker as a request of kind
`size`, as it read it; or `unknown` with why, when the answer could not be
read (the tick then starts the ticket as it is, or hands it to a person as
before). The tick decides everything by code; this only reads.

The lead holds no credential for GitHub or the tracker. Kept free of the
engine: the image carries this file, the lead and responses.py only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time

import families  # beside this file, here and in the image
import passtime  # beside this file, here and in the image
from agentlib import decisionnote
from triaging import _seconds, shorten  # beside this file too

POLL_SECONDS = 120.0
MAX_TOKENS = 3000                 # the parts take room
VERDICTS = ("whole", "split", "duplicate", "cannot", "big", "question", "not_needed")
# Before a first start only (kind "size"): the readiness check's own verdicts.
READINESS = ("big", "question", "not_needed")
KINDS = ("fix", "test", "docs", "chore", "research", "feature")
MAX_BODY = 7900                   # the broker takes a request's body up to 8000 characters
MAX_FORWARDED = 6                 # parts forwarded, with the count the model gave: the tick refuses more than policy allows
KEYS = {"verdict", "reason", "duplicate_of", "children", "sure"}
OPTIONAL = frozenset({"sure"})    # an answer in the shape from before 2026-12-12 is a sure one
CHILD_KEYS = {"title", "what", "why", "done", "size", "paths", "kind", "after"}
LIMITS = {"title": (8, 70), "what": (20, 400), "why": (20, 500), "done": (10, 400)}
_KEY_RE = re.compile(r"(?:size|narrow|large|plan)/[A-Za-z0-9._-]{1,100}/[0-9]{1,9}/[0-9]{8}T[0-9]{6}Z")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_PATH_RE = re.compile(r"[A-Za-z0-9._*?/+-]{1,200}")
FIELDS = ("kind", "repo", "issue", "title", "text", "depth", "max_children", "limits", "declared", "similar", "candidates", "findings", "high_risk")
TRIAL_KEYS = {"verdict", "reason"}
TRIAL_MAX_TOKENS = 600
# A ticket no plan could be written for is asked for again this much later, NO_PLAN_TIMES in all. Until 2026-12-23 once was
# for good: two tickets waited for a person because both plans happened to be used up when their plan was asked for.
# The log keeps the count (`times`), so a new Lead doesn't begin at one again: a plan is the dearest thing a paid model writes.
NO_PLAN_REST = 6 * 3600.0
NO_PLAN_TIMES = 4
PLAN_KEYS = {"plan", "done_when"}
PLAN_LIMITS = {"plan": (40, 4000), "done_when": (20, 400)}
# The done contract a plan carries: each criterion
# of the ticket with the one check that proves it and that check's pass
# observable, and the milestones in the order they are passed, each naming
# the criteria it must pass. Required when the settings' `done_contract` is
# on; the plan reviewer reads the same contract, and `milestone_gate` keeps
# a milestone shut while one before it has a check that has not passed.
CONTRACT_KEYS = {"criteria", "milestones"}
CRITERION_KEYS = {"criterion", "check", "pass"}
MILESTONE_KEYS = {"title", "criteria"}
CONTRACT_LIMITS = {"criterion": (10, 300), "check": (3, 300), "pass": (3, 200), "title": (5, 120)}
MAX_CRITERIA = 10
MAX_MILESTONES = 6
PASSED = "passed"
FAILED = ("failed", "error", "unrunnable")   # a check that ran and did not pass, or could not finish (scripts/agentlib/contract.py STATES)


def _path_ok(path) -> bool:
    if not isinstance(path, str) or not _PATH_RE.fullmatch(path):
        return False
    parts = path.split("/")
    return not path.startswith("/") and ".." not in parts and "" not in parts


def parse_answer(answer, strict_object, text_ok, entry: dict) -> tuple[dict | None, str]:
    """(the model's reading as the tick takes it, or None; why not). Strict:
    exactly {verdict, reason, duplicate_of, children}, each of its kind; each
    part exactly {title, what, why, done, size, paths, kind, after}. A
    duplicate only of a ticket the tick offered. More parts than may be
    forwarded are cut to MAX_FORWARDED, with the count kept: the tick
    refuses a split into more than policy allows, and says so."""
    data = strict_object(answer, KEYS, optional=OPTIONAL)
    if data is None:
        return None, "its answer was not the one JSON object asked for"
    if (data["verdict"] not in VERDICTS or (data["verdict"] == "cannot" and entry.get("kind") not in ("narrow", "large"))
            or (data["verdict"] in READINESS and entry.get("kind") != "size")):
        return None, "its answer named no verdict it may give"
    if not isinstance(data.get("sure", True), bool):
        return None, "its answer said neither sure nor unsure"
    # The reason of a `question` is the question itself, so it is never cut.
    reason = data["reason"] if data["verdict"] == "question" and text_ok(data["reason"], 300, 1) and "\n" not in data["reason"] else (
        None if data["verdict"] == "question" else shorten(data["reason"], text_ok))
    if reason is None:
        return None, "its reason was not one or two plain sentences"
    of, rows = data["duplicate_of"], data["children"]
    offered = {c.get("issue") for c in entry.get("candidates") or [] if isinstance(c, dict)}
    if isinstance(of, bool) or not isinstance(of, int) or (data["verdict"] == "duplicate") != bool(of) or (of and of not in offered):
        return None, "it named a duplicate the tick did not offer"
    if not isinstance(rows, list) or (data["verdict"] == "split") != bool(rows):
        return None, "its parts did not fit its verdict"
    children = []
    for row in rows[:MAX_FORWARDED]:
        if not isinstance(row, dict) or set(row) != CHILD_KEYS:
            return None, "a part was not of the shape asked for"
        if any(not text_ok(row[name], high, low) for name, (low, high) in LIMITS.items()) or "\n" in row["title"]:
            return None, "a part's words did not fit their limits"
        size, paths = row["size"], row["paths"]
        if (isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 100000 or not isinstance(paths, list) or len(paths) > 10
                or not all(_path_ok(p) for p in paths) or len(set(paths)) != len(paths) or row["kind"] not in KINDS or not isinstance(row["after"], bool)):
            return None, "a part's size, paths, kind or order was not of the shape asked for"
        children.append({**{name: " ".join(row[name].split()) for name in LIMITS}, "size": size, "paths": paths, "kind": row["kind"],
                         "after": row["after"]})
    return {"verdict": data["verdict"], "reason": " ".join(reason.split()), "duplicate_of": of, "children": children,
            "count": len(rows), "sure": data.get("sure", True)}, ""


class Sizing:
    """The lead's pass over the tickets in its feed's `size_check`."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `text_ok`,
        `one_line`, `redact`, `utc` and `max_title`, so the two speak alike."""
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.size_prompt
        self.passes = passtime.PassTime(lead.log, "size")
        self._decided: set = set()
        # Each big ticket no plan could be written for: how often, and when one is asked for again.
        self._no_plan: dict = {}
        # A plan that waits only for its reviewer, and the model that wrote it: it is not written (and paid) again.
        self._written: dict = {}
        # The plans are used up: no ticket's plan is asked for before this time (`plan`).
        self._plan_due = 0.0
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        """The keys read before (the log), so a restart does not read a
        ticket twice. The tick answers a key once anyway."""
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") in ("size", "plan") and isinstance(entry.get("key"), str):
                        times = entry.get("times")
                        if entry["event"] == "plan" and entry.get("decision") == "unknown" and not (type(times) is int and times >= NO_PLAN_TIMES):
                            # No plan came of it, so one is still asked for: once the rest is over, or now after a line from before `times`.
                            if type(times) is int and times > 0:
                                self._no_plan[entry["key"]] = (times, min(_seconds(entry.get("time")), self.clock()) + NO_PLAN_REST)
                            continue
                        self._decided.add(entry["key"])
        except (OSError, UnicodeDecodeError):
            return

    def waiting(self) -> list:
        """The tickets in the feed's `size_check` not read yet, each of its shape."""
        feed = self.lead.broker.feed() or {}
        out = []
        for entry in feed.get("size_check") or []:
            if (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"]) and entry["key"] not in self._decided
                    and self.clock() >= self._no_plan.get(entry["key"], (0, 0.0))[1]
                    and isinstance(entry.get("repo"), str) and _REPO_RE.fullmatch(entry["repo"]) and isinstance(entry.get("title"), str)
                    and entry.get("kind") in ("size", "narrow", "large", "plan") and entry["key"].startswith(entry["kind"] + "/")):
                out.append(entry)
        return out

    def read(self, entry: dict) -> tuple[dict | None, str]:
        """The reading: the local model's, or, when it was not sure or could
        not be read, the frontier model's once more (`by`: local or
        frontier). (the answer, '') or (None, why)."""
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS}, ensure_ascii=True)
        user = self.h["block"]("TICKET", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        said = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user, max_tokens=MAX_TOKENS, seconds=passtime.lab_seconds(self.lead.settings))
        answered = getattr(self.lead.gateway, "chat_answered", None)
        by = answered() if callable(answered) else ""
        answer, why = parse_answer(said, self.h["strict_object"], self.h["text_ok"], entry) if said is not None else (None, "the local model did not answer")
        if answer is not None and answer["sure"]:
            return {**answer, "by": "local"}, ""
        if not list(getattr(self.lead.settings, "frontier_models", None) or []):
            return ({**answer, "by": "local"}, "") if answer is not None else (None, why)
        # Unsure, or unreadable: the frontier model reads it once (never a
        # third reading). Its answer stands; if it has none, the local one does.
        second = self.lead.gateway.respond(self.prompt, user, purpose="size")
        if second is not None and not self.lead.gateway.second_reading(by):
            # The local model's family again (the plans used up): no second look, so the local answer stands as it would without one
            # (docs/lead.md, "One reading is not two").
            second = None
        again, again_why = parse_answer(second, self.h["strict_object"], self.h["text_ok"], entry) if second is not None else (None, "")
        self.lead.log.say(event="size_frontier", key=entry.get("key"), local=(answer or {}).get("verdict") or "none",
                          frontier=(again or {}).get("verdict") or "none")
        if again is not None:
            return {**again, "by": "frontier"}, ""
        if answer is not None:
            return {**answer, "by": "local"}, ""
        return None, why + ("; nor did the frontier model" if second is None else f"; the frontier model's answer: {again_why}")

    def beside(self, entry: dict, answer: dict | None) -> dict | None:
        """The answer once the ticket was laid beside what the owner decided (deciding.py), before its first start alone: it should not
        start when two families say it goes against that; less is a note behind the reason, and changes nothing."""
        found = self.lead.deciding.look(entry["title"], entry.get("text") or "", entry["key"]) if entry.get("kind") == "size" and answer is not None else None
        if found is None:
            return answer
        said = (decisionnote.against if found["both"] else decisionnote.note)(found["id"], found["date"])
        if found["both"]:
            return {**answer, "verdict": "not_needed", "reason": said, "duplicate_of": 0, "children": [], "count": 0}
        if answer["verdict"] == "question" and len(answer["reason"]) + len(said) > 299:
            return answer               # a question is never cut
        return {**answer, "reason": f"{self.h['one_line'](answer['reason'], 299 - len(said))} {said}"}

    def trial_due(self, entry: dict, answer: dict | None) -> bool:
        """Does the trial reviewer read this plan? Only while the trial runs
        (its `until` date, UTC, included), and only a split or a high-risk
        ticket's plan."""
        settings = self.lead.settings
        if not getattr(settings, "trial_model", "") or answer is None:
            return False
        if time.strftime("%Y-%m-%d", time.gmtime(self.clock())) > settings.trial_until:
            return False
        return answer["verdict"] == "split" or entry.get("high_risk") is True

    def review(self, entry: dict, answer: dict) -> dict | None:
        """The trial reviewer's verdict on the plan: {model, verdict, reason},
        or None when it did not answer in the shape asked for."""
        tag = secrets.token_hex(8)
        ticket = json.dumps({k: entry.get(k) for k in FIELDS if k not in ("similar", "candidates")}, ensure_ascii=True)
        plan = json.dumps({k: answer[k] for k in ("verdict", "reason", "duplicate_of", "children")}, ensure_ascii=True)
        user = (self.h["block"]("TICKET", self.h["redact"](ticket), tag) + "\n" + self.h["block"]("PLAN", self.h["redact"](plan), tag)
                + "\nNow answer with the one JSON object.\n")
        said = self.lead.gateway.respond_with(self.lead.settings.trial_model, self.lead.size_review_prompt, user)
        return self.verdict(self.lead.settings.trial_model, said)

    def verdict(self, model: str, said: str | None) -> dict | None:
        """A reviewer's answer as {model, verdict, reason}, or None when it is
        not one JSON object of exactly the two keys with a verdict and a
        reason. A long reason is cut at a word to 300 characters, as
        the tick would (sizecheck.trial_of), never a lost review: since
        ticket 3033 a big ticket without one is held for a person, and on
        2026-12-17 half of Gemini 4 Neon's reasons, and one in six of GPT-6.2
        Astra's, were over the limit nobody had told them."""
        data = self.h["strict_object"](said, TRIAL_KEYS) if said is not None else None
        if data is None or data["verdict"] not in ("agree", "disagree") or not isinstance(data["reason"], str):
            return None
        reason = shorten(data["reason"], self.h["text_ok"])
        return {"model": model, "verdict": data["verdict"], "reason": reason} if reason else None

    def write_plan(self, entry: dict) -> tuple[dict | None, str]:
        """A big ticket's plan by the frontier model: ({plan, done_when}, '')
        or (None, why). Strict: exactly those two keys, each within its
        limits; the definition of done one line. With a done contract
        (`contract`, `parse_contract`) it is kept as {plan, done_when,
        contract}; with the settings' `done_contract` on, a plan without a
        whole contract is no plan."""
        tag = secrets.token_hex(8)
        data = json.dumps({k: entry.get(k) for k in FIELDS if k not in ("similar", "candidates", "findings")}, ensure_ascii=True)
        user = self.h["block"]("TICKET", self.h["redact"](data), tag) + "\nNow answer with the one JSON object.\n"
        said = self.lead.gateway.respond(self.lead.ruled(self.lead.plan_prompt), user, purpose="plan")
        if said is None:
            return None, "the frontier model did not answer"
        found = self.h["strict_object"](said, PLAN_KEYS | {"contract"}, frozenset({"contract"}))
        if found is None:
            return None, "its answer was not the one JSON object asked for"
        contract = None
        if "contract" in found:
            contract, why = parse_contract(found["contract"], self.h["text_ok"])
            if contract is None:
                return None, f"its done contract {why}"
        elif getattr(self.lead.settings, "done_contract", False):
            return None, "it came without a done contract (each criterion with its check, in milestones), which planning requires"
        plan, done = found["plan"], found["done_when"]
        if not self.h["text_ok"](plan, PLAN_LIMITS["plan"][1], PLAN_LIMITS["plan"][0]):
            return None, "its plan did not fit its limits"
        if not self.h["text_ok"](done, PLAN_LIMITS["done_when"][1], PLAN_LIMITS["done_when"][0]) or "\n" in done:
            return None, "its definition of done was not one line within its limits"
        written = {"plan": plan.strip(), "done_when": " ".join(done.split())}
        if contract is not None and len(plan_text({**written, "contract": contract})) > PLAN_LIMITS["plan"][1]:
            # One budget for both: the tick takes the plan's text, contract included, up to PLAN_LIMITS["plan"].
            return None, f"its plan and done contract together are longer than the {PLAN_LIMITS['plan'][1]} characters a plan may have"
        return ({**written, "contract": contract} if contract is not None else written), ""

    def review_plan(self, entry: dict, plan: dict, writer: str) -> dict | None:
        """The plan reviewer's verdict: {model, verdict, reason}, or None
        when no reviewer is set or it did not answer in the shape asked for.
        It reads the plan as written, its done contract with it: the same
        contract the plan records and hands on, never one of its own."""
        models = self.plan_reviewers(writer)
        if not models:
            return None
        tag = secrets.token_hex(8)
        ticket = json.dumps({k: entry.get(k) for k in FIELDS if k not in ("similar", "candidates", "findings")}, ensure_ascii=True)
        user = (self.h["block"]("TICKET", self.h["redact"](ticket), tag) + "\n" + self.h["block"]("PLAN", self.h["redact"](json.dumps(plan)), tag)
                + "\nNow answer with the one JSON object.\n")
        for model in models:
            said = self.lead.gateway.respond_with(model, self.lead.plan_review_prompt, user)
            if said is not None:
                return self.verdict(model, said)      # a broken answer is the result: no other model is asked for a better one
        return None

    def plan_reviewers(self, writer: str) -> list:
        """Who may review the plan `writer` (the model the gateway's reply
        named) wrote, in the order they are asked: the set reviewer, then the
        lead's own chain, none of the writer's family (2026-12-23: with two
        plans used up Gemini writes, and the set reviewer is Gemini too).
        Nobody while no reviewer is set, or for a writer nobody knows."""
        settings = self.lead.settings
        first = getattr(settings, "plan_review_model", "") or getattr(settings, "trial_model", "")
        wrote = families.family(writer)
        if not first or wrote == "unknown":
            return []
        return [m for m in dict.fromkeys((first, *settings.frontier_models)) if families.family(m) not in ("unknown", wrote)]

    def plan(self, entry: dict) -> str:
        """A big ticket's plan, written and reviewed, as a request of kind
        `plan` (or `unknown` with why). What the broker said; `plan_wait`
        when it has no plan by a frontier model, or no review of it, because
        the plans are used up: nothing is sent, and it is asked for again
        when a plan may be back, half an hour later at most. '' until then.
        A model that can still be asked and broke off is no such wait: that
        try counts, so a plan that breaks off every time ends as `unknown`."""
        if self.clock() < self._plan_due:
            return ""
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        plan, writer = self._written.pop(entry["key"], (None, ""))
        why, wait = "", None
        if plan is None:
            plan, why = self.write_plan(entry)
            writer = self.lead.gateway.answered()[1]
            if not self.lead.gateway.second_reading():
                # Written by the lab's own model, or by nobody: with the plans used up that is no plan, and no reviewer is asked.
                wait = self.lead.gateway.plan_wait(purpose="plan")
                if wait is not None and self.lead.gateway.broke():
                    plan, why, wait = None, "the model asked for it broke off", None
        review = None
        if plan is not None and wait is None:
            review = self.review_plan(entry, plan, writer)
            settings = self.lead.settings
            reviewer = getattr(settings, "plan_review_model", "") or getattr(settings, "trial_model", "")
            if review is None and reviewer:
                wait = self.lead.gateway.plan_wait((reviewer,), purpose="plan")
                if wait is not None:
                    self._written[entry["key"]] = (plan, writer)
        if wait is not None:
            self._plan_due = self.clock() + wait
            self.lead.log.say(event="plan", result="plan_wait", key=entry["key"], why=self.lead.gateway.wait_why("plan"), again=utc(self._plan_due))
            return "plan_wait"
        if plan is not None and review is None and getattr(self.lead.settings, "done_contract", False):
            # The contract is handed on only after the plan reviewer read it.
            plan, why = None, "its plan and done contract came without a recorded review, which planning with a done contract requires"
        if plan is None:
            decision, body = "unknown", one_line(f"No plan could be written for this ticket: {why}.", 300)
        else:
            # The tick reads exactly {plan, done_when, review}: the contract
            # travels in the plan's text, so the ticket's plan receipt shows it.
            text = plan_text(plan)
            decision, body = "plan", json.dumps({"plan": text, "done_when": plan["done_when"], "review": review}, ensure_ascii=True, separators=(",", ":"))
            if len(body) > MAX_BODY or len(text) > PLAN_LIMITS["plan"][1]:
                decision, body = "unknown", "No plan could be written for this ticket: it was too long to hand on."
        title = one_line(redact(f"Plan: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "plan", "repo": entry["repo"], "title": title,
            "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_plan", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "plan", "key": entry["key"], "decision": decision,
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            times = self._no_plan.get(entry["key"], (0, 0.0))[0] + 1
            if decision == "unknown" and times < NO_PLAN_TIMES:
                self._no_plan[entry["key"]] = (times, self.clock() + NO_PLAN_REST)
            else:
                self._no_plan.pop(entry["key"], None)
                self._decided.add(entry["key"])
            self.lead.log.append(event="plan", time=utc(self.clock()), key=entry["key"], decision=decision, request_id=request["request_id"],
                                 review=(review or {}).get("verdict") or "",
                                 contract=contract_digest(plan["contract"]) if plan is not None and "contract" in plan else "",
                                 **({"times": times} if decision == "unknown" else {}))
        self.lead.log.say(event="plan", result=taken, key=entry["key"], decision=decision)
        return taken

    def decide(self, entry: dict) -> str:
        """One ticket: its reading, and the request to the broker. What the
        broker said (`queued`, `known`, or why not)."""
        if entry.get("kind") == "plan":
            return self.plan(entry)
        one_line, redact, utc, max_title = self.h["one_line"], self.h["redact"], self.h["utc"], self.h["max_title"]
        answer, why = self.read(entry)
        answer = self.beside(entry, answer)
        trial = None
        if self.trial_due(entry, answer):
            trial = self.review(entry, answer)
            self.lead.log.say(event="size_trial", key=entry["key"], verdict=(trial or {}).get("verdict") or "none")
            if trial is not None:
                answer = {**answer, "trial": trial}
        if answer is None:
            decision, body = "unknown", one_line(f"The size check could not read this ticket: {why}.", 300)
        else:
            # `sure` decided who read it; the tick takes the reading and who gave it (`by`).
            answer = {k: v for k, v in answer.items() if k != "sure"}
            decision, body = answer["verdict"], json.dumps(answer, ensure_ascii=True, separators=(",", ":"))
            if len(body) > MAX_BODY and "trial" in answer:
                # The trial never costs the reading: past the broker's size, it goes without its verdict.
                body = json.dumps({k: v for k, v in answer.items() if k != "trial"}, ensure_ascii=True, separators=(",", ":"))
            if len(body) > MAX_BODY:
                decision, body = "unknown", "The size check could not read this ticket: its answer was too long to hand on."
        title = one_line(redact(f"Size check: {entry['title']}"), max_title)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "size", "repo": entry["repo"], "title": title,
            "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_size", "quote": title[:500]},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "size", "key": entry["key"], "decision": decision,
        }
        taken = self.lead.broker.leave(request)
        if taken in ("queued", "known"):
            self._decided.add(entry["key"])
            self.lead.log.append(event="size", time=utc(self.clock()), key=entry["key"], decision=decision, request_id=request["request_id"],
                                 parts=len((answer or {}).get("children") or []), trial=(trial or {}).get("verdict") or "")
        self.lead.log.say(event="size", result=taken, key=entry["key"], decision=decision)
        return taken

    def pass_once(self) -> int:
        """As many tickets as fit in the pass (passtime.py); how many were read and handed on."""
        self.passes.each(self.waiting(), self.decide)
        return self.passes.moved

    def run(self, stop: threading.Event) -> None:
        delay = 20.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = self.passes.wait(POLL_SECONDS)
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="size", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)


# ------------------------------------------------------------ done contract


def parse_contract(raw, text_ok) -> tuple[dict | None, str]:
    """A plan's done contract, strict: ({criteria, milestones}, '') or (None,
    why). Criteria: 1 to MAX_CRITERIA objects of exactly {criterion, check,
    pass}, each one line within its limits, so every criterion has its check
    and the observable that says it passed. Milestones: 1 to MAX_MILESTONES
    objects of exactly {title, criteria}, in the order they are passed, each
    naming at least one criterion by its number (1 for the first); every
    criterion is in exactly one milestone."""
    if not isinstance(raw, dict) or set(raw) != CONTRACT_KEYS:
        return None, "is not an object of exactly criteria and milestones"
    criteria, milestones = raw["criteria"], raw["milestones"]
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= MAX_CRITERIA:
        return None, f"does not list 1 to {MAX_CRITERIA} criteria"
    kept = []
    for n, row in enumerate(criteria, 1):
        if not isinstance(row, dict) or set(row) != CRITERION_KEYS:
            return None, f"has a criterion {n} that is not exactly a criterion, its check and its pass"
        for name in ("criterion", "check", "pass"):
            low, high = CONTRACT_LIMITS[name]
            if not text_ok(row[name], high, low) or "\n" in row[name] or "\r" in row[name] or not row[name].strip():
                return None, f"has criterion {n} with no {name} of one line within its limits"
        # Kept as written: spaces inside a command or an expected output are part of it.
        kept.append({name: row[name] for name in ("criterion", "check", "pass")})
    if not isinstance(milestones, list) or not 1 <= len(milestones) <= MAX_MILESTONES:
        return None, f"does not list 1 to {MAX_MILESTONES} milestones"
    seen, steps = set(), []
    for m, row in enumerate(milestones, 1):
        if not isinstance(row, dict) or set(row) != MILESTONE_KEYS:
            return None, f"has a milestone {m} that is not exactly a title and its criteria"
        low, high = CONTRACT_LIMITS["title"]
        if not text_ok(row["title"], high, low) or "\n" in row["title"] or "\r" in row["title"] or not row["title"].strip():
            return None, f"has milestone {m} with no title of one line within its limits"
        names = row["criteria"]
        if (not isinstance(names, list) or not names
                or not all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(kept) for n in names)):
            return None, f"has milestone {m} that names no criteria, or one it does not list"
        if seen & set(names) or len(set(names)) != len(names):
            return None, f"has milestone {m} that names a criterion twice"
        seen.update(names)
        steps.append({"title": row["title"], "criteria": list(names)})
    if seen != set(range(1, len(kept) + 1)):
        return None, "leaves a criterion out of every milestone"
    return {"criteria": kept, "milestones": steps}, ""


def plan_text(plan: dict) -> str:
    """The plan's text as the tick receives it: the plan, then its done
    contract (`contract_words`) when it has one. Plan and contract share
    one budget, PLAN_LIMITS["plan"] (the tick's own limit for a plan)."""
    return plan["plan"] + ("\n\n" + contract_words(plan["contract"]) if "contract" in plan else "")


def contract_digest(contract: dict) -> str:
    """The contract's SHA-256 over its canonical JSON: the same digest for
    the contract the plan records and the one the reviewer reads."""
    return hashlib.sha256(json.dumps(contract, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def contract_words(contract: dict) -> str:
    """The contract as the plan's text carries it to the ticket: each
    milestone in order with its criteria, each criterion's check and pass."""
    lines = ["Done contract (each milestone opens only when every check before it has passed):"]
    for m, step in enumerate(contract["milestones"], 1):
        lines.append(f"Milestone {m}: {step['title']}")
        for n in step["criteria"]:
            row = contract["criteria"][n - 1]
            lines.append(f"  {n}. {row['criterion']}")
            lines.append(f"     check: {row['check']}")
            lines.append(f"     pass: {row['pass']}")
    return "\n".join(lines)


def milestone_gate(contract: dict, results) -> dict:
    """Which milestone is open, from each criterion's check result
    (`results`: criterion number to its state, as the contract's checks
    report it: `passed`, `failed`, `error`, ...). A result map with any key
    other than an integer ID listed in the contract counts as unchecked.
    The first milestone with a check that has yet to pass is open, and
    every later milestone is blocked. Returns {open: the open milestone's
    number or None when all passed, state: `done`, `failed` (a check of
    the open milestone failed, errored or could not run) or `open` (some
    checks are still pending), failing: the open milestone's criteria whose
    checks did not pass, blocked: the numbers of the milestones after it}."""
    if not isinstance(results, dict) or any(
        type(n) is not int or not 1 <= n <= len(contract["criteria"]) for n in results
    ):
        results = {}
    steps = contract["milestones"]
    for m, step in enumerate(steps, 1):
        failing = [n for n in step["criteria"] if results.get(n) != PASSED]
        if failing:
            failed = any(results.get(n) in FAILED for n in failing)
            return {"open": m, "state": "failed" if failed else "open", "failing": failing, "blocked": list(range(m + 1, len(steps) + 1))}
    return {"open": None, "state": "done", "failing": [], "blocked": []}


def may_start(contract: dict, results, milestone: int) -> bool:
    """May work on milestone `milestone` (1 for the first) start? Only when
    it is a milestone of the contract (an int from 1 to its count, never
    None or a bool) and it is the open one: every check of every milestone
    before it passed. Once every milestone passed, none may start."""
    if isinstance(milestone, bool) or not isinstance(milestone, int) or not 1 <= milestone <= len(contract["milestones"]):
        return False
    gate = milestone_gate(contract, results)
    return gate["open"] is not None and gate["open"] == milestone
