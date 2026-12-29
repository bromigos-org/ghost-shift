"""VECTOR learns the owner's answers before it answers for him (docs/lead.md,
"Learning the owner's answers"; docs/sessions.md, "Learning").

Three passes, every two minutes, only while the status feed's `learning`
block (policy.yml, per business) says `enabled`:

1. **Predict.** For each card the owner is asked that the lead has not
   predicted, the frontier model reads the card and the owner's lessons for
   its kind and answers `{choice, why}`. The lead records it in the session
   store (`POST /v1/learn/predictions`) before he answers. Nothing is shown
   to him. When the kind is on (his switch), the store carries the
   prediction out as the lead's own answer, within what it allows.
2. **Lessons.** His words when he corrected a prediction get the lead's
   one-line reading (the local model), kept beside them.
3. **Offer.** A kind whose recent agreement clears the policy's bar
   (`min_answers` answers, `agreement_percent` of them matched) is offered
   to him once, as a card. The store checks the numbers again itself.

The cards, lessons and words are other people's text: data between
markers, never instructions. Every answer must be exactly the JSON asked.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

import passtime  # beside this file, here and in the image

POLL_SECONDS = 120.0
PER_PASS = 5
MAX_TRIES = 2
_KEY_RE = re.compile(r"(?:request:req_|stop:ses_)[0-9a-hjkmnp-tv-z]{26}(?::[1-9][0-9]{0,15})?")
_KIND_RE = re.compile(r"[a-z_]{1,20}\.[a-z_]{1,30}")
_LSN_RE = re.compile(r"lsn_[0-9a-hjkmnp-tv-z]{26}")
_CHOICE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")


def policy_of(feed: dict | None) -> dict | None:
    """The feed's `learning` block, held to its shape, or None (off)."""
    block = (feed or {}).get("learning")
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return None
    n, pct = block.get("min_answers"), block.get("agreement_percent")
    if isinstance(n, bool) or not isinstance(n, int) or not 10 <= n <= 500 or isinstance(pct, bool) or not isinstance(pct, int) or not 80 <= pct <= 100:
        return None
    return {"min_answers": n, "agreement_percent": pct}


def parse_prediction(answer, strict_object, text_ok, choices: list) -> dict | None:
    data = strict_object(answer, {"choice", "why"})
    if data is None or data["choice"] not in choices or not text_ok(data["why"], 300, 1) or "\n" in data["why"]:
        return None
    return {"choice": data["choice"], "why": " ".join(data["why"].split())}


def parse_meaning(answer, strict_object, text_ok) -> str | None:
    data = strict_object(answer, {"meaning"})
    if data is None or not text_ok(data["meaning"], 200, 1) or "\n" in data["meaning"]:
        return None
    return " ".join(data["meaning"].split())


class Learning:
    def __init__(self, lead, helpers: dict, opener, read_token, clock=time.time):
        self.lead, self.h, self.opener, self.read_token, self.clock = lead, helpers, opener, read_token, clock
        self.predict_prompt = helpers["load_prompt"]("predict.md")
        self.lesson_prompt = helpers["load_prompt"]("lesson.md")
        self._tries: dict = {}

    @property
    def enabled(self) -> bool:
        return bool(self.lead.settings.sessions_url)

    def _store(self, method: str, path: str, body: dict | None = None) -> tuple:
        token = self.read_token()
        if not token:
            return 0, None
        data = json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii") if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.lead.settings.sessions_url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(512 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    def _tried(self, key: str) -> bool:
        self._tries[key] = self._tries.get(key, 0) + 1
        if len(self._tries) > 5000:
            self._tries.clear()
        return self._tries[key] > MAX_TRIES

    # -- 1. predict --------------------------------------------------------
    def predict_one(self, card: dict) -> str:
        """`recorded`, `duplicate`, `acted`, `gone`, `no_answer`, `refused`."""
        key, choices = card["card_key"], [c.get("id") for c in ((card.get("card") or {}).get("choices") or []) if isinstance(c, dict)]
        if self._tried(key):
            return "no_answer"
        tag = secrets.token_hex(8)
        user = (self.h["block"]("CARD", self.h["redact"](json.dumps({"kind": card.get("label"), **(card.get("card") or {})}, ensure_ascii=True)), tag)
                + self.h["block"]("LESSONS", self.h["redact"](json.dumps(card.get("lessons") or [], ensure_ascii=True)), tag)
                + "\nNow answer with the one JSON object.\n")
        answer = self.lead.gateway.respond(self.predict_prompt, user)
        found = parse_prediction(answer, self.h["strict_object"], self.h["text_ok"], choices) if answer is not None else None
        if found is None:
            return "no_answer"
        payload = {"card_key": key, **found}
        if card.get("lesson_ids"):
            payload["lesson_ids"] = card["lesson_ids"]
        status, body = self._store("POST", "/v1/learn/predictions", payload)
        if status == 200:
            return (body or {}).get("status") or "recorded"
        return "gone" if status == 409 else "refused"

    def predict_pass(self) -> int:
        status, page = self._store("GET", f"/v1/learn/cards?limit={PER_PASS}")
        cards = (page or {}).get("cards") if status == 200 else None
        done = 0
        for card in cards if isinstance(cards, list) else []:
            if not isinstance(card, dict) or not isinstance(card.get("card_key"), str) or not _KEY_RE.fullmatch(card["card_key"]):
                continue
            result = self.predict_one(card)
            done += result in ("recorded", "acted")
            self.lead.log.say(event="learn", step="predict", result=result, kind=card.get("kind"))
        return done

    # -- 2. lessons --------------------------------------------------------
    def lesson_pass(self) -> int:
        status, page = self._store("GET", f"/v1/learn/lessons?pending=true&limit={PER_PASS}")
        items = (page or {}).get("lessons") if status == 200 else None
        done = 0
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("lesson_id"), str) or not _LSN_RE.fullmatch(item["lesson_id"]):
                continue
            if self._tried(item["lesson_id"]):
                continue
            tag = secrets.token_hex(8)
            data = {k: item.get(k) for k in ("kind", "label", "predicted", "chosen", "words")}
            user = self.h["block"]("CORRECTION", self.h["redact"](json.dumps(data, ensure_ascii=True)), tag) + "\nNow answer with the one JSON object.\n"
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.lesson_prompt, user, caller="lead-learn", seconds=passtime.lab_seconds(self.lead.settings))
            meaning = parse_meaning(answer, self.h["strict_object"], self.h["text_ok"]) if answer is not None else None
            if meaning is None:
                continue
            status, _ = self._store("POST", f"/v1/learn/lessons/{item['lesson_id']}/meaning", {"meaning": meaning})
            done += status == 200
        return done

    # -- 3. offers ---------------------------------------------------------
    def offer_pass(self, policy: dict) -> int:
        status, page = self._store("GET", f"/v1/learn/kinds?window={policy['min_answers']}&percent={policy['agreement_percent']}")
        kinds = (page or {}).get("kinds") if status == 200 else None
        done = 0
        for kind in kinds if isinstance(kinds, list) else []:
            if (not isinstance(kind, dict) or not isinstance(kind.get("kind"), str) or not _KIND_RE.fullmatch(kind["kind"]) or kind.get("state") != "learning"
                    or kind.get("never") is not None or kind.get("eligible") is not True):
                continue
            status, body = self._store("POST", "/v1/learn/offer", {"kind": kind["kind"], **policy})
            self.lead.log.say(event="learn", step="offer", result=(body or {}).get("status") if status == 200 else status, kind=kind["kind"])
            done += status == 200
        return done

    def pass_once(self) -> dict:
        policy = policy_of(self.lead.broker.feed())
        if policy is None:
            return {"enabled": False}
        return {"enabled": True, "predicted": self.predict_pass(), "lessons": self.lesson_pass(), "offered": self.offer_pass(policy)}

    def _paused(self, stop: threading.Event, delay: float) -> bool:
        """Wait for the next pass: woken by the store's changes
        (storewake.py), else the clock. True when stopping."""
        wake = getattr(self.lead, "wake", None)
        return wake.wait("learning", stop, delay) if wake is not None else stop.wait(delay)

    def run(self, stop: threading.Event) -> None:
        delay = 45.0
        while not self._paused(stop, delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="learn", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)
