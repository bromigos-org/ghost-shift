"""How the lab is, for a stopped ticket (docs/lab-reads.md, "What the lead does
with it"; docs/lead.md, "Moving stopped work on"). Off without `lab_reads` in
the lead's settings.

Code asks, never a model: the namespaces of the settings' lists that stand in
the ticket's own words, at most NAMESPACES of them, through the broker
(`Broker.lab_read`), which decides again whether this ticket may. What comes
back as state goes to the deciding readings as short facts, a pod as "pod 1 of
`x`" and never by its name.

A log goes to one model of the lab's and nowhere else: a call of its own with
the log and nothing of the ticket, no fallback at the gateway, and an answer
that counts only when it came from that model. It picks one word of CAUSES and
up to three line numbers. The text of the log is kept nowhere and reaches no
other prompt, log line or ticket. Where the cause is not enough, the move
`look` starts a run that reads the lines itself (agentlib/unstick.py).
Standard library only.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass

CAUSES = ("out_of_memory", "image_pull", "config_refused", "dependency_unreachable", "permission_denied", "disk_full", "crash_in_code", "timeout", "nothing_found")
NOTHING = "nothing_found"
NAMESPACES = 2                      # a ticket's. With both, every question and the log's reading fit in LOOK_SECONDS however slow: apps, two of each and a log at 15 s, and 60 for the model
PODS_SAID, WARNINGS_SAID, APPS_SAID = 5, 6, 4
READER_SECONDS = 60.0
LAB_SECONDS = 60.0              # one question to the broker, from its first byte to its answer's last
LOOK_SECONDS = 150.0            # one ticket's questions and its log's reading, all of them: each ends sooner than its own time when this is near
TURN_SECONDS = 120.0            # how long one ticket waits for another's read to end
SILENT, REST_SECONDS = (0, 404, 503, 504), 600.0    # GitHub, the lab or the broker cannot answer now, or it is switched off: the pass does not wait for each of its tickets in turn
READER_TOKENS = 200
MAX_ANSWER_BYTES = 256 * 1024
_NAMESPACE_RE = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,120}")


class LabSettingsError(ValueError):
    """`lab_reads` of the lead's settings is not one: said at the start."""


@dataclass(frozen=True)
class LabSettings:
    model: str                      # the gateway's name of a model that runs in the lab alone and has no fallback there
    answers_as: tuple               # what such an answer's own `model` may say
    logs: tuple                     # the namespaces whose log may be read, and those whose state may
    state: tuple


def parse(data) -> LabSettings | None:
    """`lab_reads` of the lead's settings, strict; None when it is left out."""
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != {"model", "answers_as", "logs", "state"}:
        raise LabSettingsError("`lab_reads` has exactly model, answers_as, logs and state, or is left out")
    if not isinstance(data["model"], str) or not _MODEL_RE.fullmatch(data["model"]):
        raise LabSettingsError("`lab_reads.model` is a gateway model that runs in the lab alone")
    for key, shape, least in (("answers_as", _MODEL_RE, 1), ("logs", _NAMESPACE_RE, 0), ("state", _NAMESPACE_RE, 0)):
        if not isinstance(data[key], list) or not least <= len(data[key]) <= 60 or not all(isinstance(v, str) and shape.fullmatch(v) for v in data[key]):
            raise LabSettingsError(f"`lab_reads.{key}` is a list of names")
    return LabSettings(data["model"], tuple(data["answers_as"]), tuple(data["logs"]), tuple(data["state"]))


def names(text: str, target: str) -> bool:
    """Whether the text has the target's name as a whole word (as the broker asks it, broker/labreads.py)."""
    return re.search(rf"(?<![\w-]){re.escape(target)}(?![\w-])", text, re.IGNORECASE) is not None


def within(seconds: float, call):
    """What `call` returns or raises, or TimeoutError: a socket's timeout is
    for each read, so an answer that trickles, or its headers, never meets it.
    A thread left behind only reads, and ends with its socket."""
    out = []

    def run():
        try:
            out.append((call(), None))
        except Exception as error:  # noqa: BLE001  (raised again below, in the caller's thread)
            out.append((None, error))
    thread = threading.Thread(target=run, daemon=True, name="lab-read")
    thread.start()
    thread.join(seconds)
    if not out:
        raise TimeoutError("no whole answer in time")
    value, error = out[0]
    if error is not None:
        raise error
    return value


@dataclass(frozen=True)
class Looked:
    """What a ticket's lab reads gave: the facts for the readings, and where a run may read the log itself."""
    facts: tuple
    where: dict                     # {"look_namespace", "look_pod"}, or {} when no log of the ticket's may be read
    cause: str                      # one of CAUSES, or "" when no log was read


class LabReading:
    """The lab reads of the lead's pass over stopped tickets, one ticket at a
    time: the lead has few connections to the broker, and its other calls need them."""

    def __init__(self, lead, helpers: dict, settings: LabSettings, prompt: str, opener):
        self.lead, self.h, self.settings, self.prompt, self.opener = lead, helpers, settings, prompt, opener
        self._lock = threading.Lock()
        self._rest = 0.0                # no question before this: the broker, or the lab behind it, did not answer
        self._reader_rest = 0.0         # no log before this: the model that reads it did not answer

    def _named(self, entry: dict) -> list:
        said = "\n".join([*(str(entry.get(k) or "") for k in ("title", "text", "stop")), *map(str, entry.get("findings") or [])])
        return [ns for ns in (*self.settings.logs, *self.settings.state) if names(said, ns)][:NAMESPACES]

    def readable(self, entry: dict) -> bool:
        """Whether the ticket names a namespace whose log can be read, and the lab is asked now."""
        return self.lead.clock() >= self._rest and any(ns in self.settings.logs for ns in self._named(entry))

    def look(self, entry: dict) -> Looked | None:
        """What the lab says for this stopped ticket, or None when nothing was
        read (it names nothing of the lab's, or the broker said no)."""
        named = self._named(entry)
        if not named:
            return None
        if not self._lock.acquire(timeout=TURN_SECONDS):        # another ticket's read hangs: this one goes on without the lab
            return None
        try:
            if self.lead.clock() < self._rest:
                return None
            return self._look(str(entry.get("card") or ""), str(entry.get("key") or ""), named)
        finally:
            self._lock.release()

    def _look(self, card: str, key: str, named: list) -> Looked | None:
        facts, record, sick, answered, silent = [], {}, [], False, False
        until = self.lead.clock() + LOOK_SECONDS

        def ask(op: str, args: dict) -> dict | None:
            nonlocal answered, silent
            if silent:
                return None
            left = min(LAB_SECONDS, until - self.lead.clock())
            try:
                if left <= 0:
                    raise TimeoutError
                status, data = within(left, lambda: self.lead.broker.lab_read(card, op, args))
            except TimeoutError:
                status, data = 0, None
            why = str((data or {}).get("reason") or "")[:40] if status != 200 else ""
            record[f"{op} {args.get('namespace', '')}".strip()] = why or status
            if status in SILENT and why != "lab_not_found":         # (one pod that is gone says nothing of the others) not asked again for this ticket, nor for the next ones for a while
                silent, self._rest = True, self.lead.clock() + REST_SECONDS
            if status != 200 or not isinstance(data, dict):
                return None
            answered = True
            return data

        apps = ask("apps", {})
        for app in ((apps or {}).get("apps") or [])[:APPS_SAID]:
            facts.append(f"application `{app['name']}`: sync {app['sync'] or 'not said'}, health {app['health'] or 'not said'}, "
                         f"last operation {app['phase'] or 'not said'}{' at ' + app['since'] if app['since'] else ''}")
        for ns in named:
            pods, warnings = ask("pods", {"namespace": ns}), ask("events", {"namespace": ns})
            if pods is not None:
                found = pods.get("pods") or []
                facts.append(f"namespace `{ns}`: " + (f"{len(found)}{' or more' if pods.get('more') else ''} pods not ready or restarted in the last day"
                                                      if found else "every pod is ready and none restarted in the last day"))
                for number, pod in enumerate(found, 1):
                    worst = max(pod["containers"], key=lambda c: (c["restarts"], not c["ready"]), default=None)
                    if ns in self.settings.logs and worst is not None and pod["name"]:
                        sick.append((worst["restarts"], not worst["ready"], ns, number, pod["name"], worst))
                    if number <= PODS_SAID:
                        facts.append(f"pod {number} of `{ns}`: {pod['phase'] or 'phase not said'}" + "".join(
                            f"; a container {'ready' if c['ready'] else 'not ready'}, {c['restarts']} restarts"
                            f"{', ' + c['reason'] if c['reason'] else ''}{'' if c['exit_code'] is None else ', exit code ' + str(c['exit_code'])}"
                            for c in pod["containers"][:3]))
            for warning in ((warnings or {}).get("events") or [])[:WARNINGS_SAID]:
                facts.append(f"warning in `{ns}`: {warning['reason'] or 'other'} on a {warning['kind'] or 'thing'}, {warning['count']} times")
        if not answered:
            self._tell(key, record, "", {}, [])
            return None
        cause, where, lines = "", {}, []
        readable = [ns for ns in named if ns in self.settings.logs]
        if sick:
            restarts, _, ns, number, pod, worst = max(sick, key=lambda one: one[:2])
            args = {"namespace": ns, "pod": pod, **({"container": worst["name"]} if worst["name"] else {}),
                    "previous": restarts > 0 and not worst["ready"]}        # what a container said before it ended is in the log before
            resting = self.lead.clock() < self._reader_rest
            log = None if resting else ask("log", args)
            where, cause = {"look_namespace": ns, "look_pod": pod}, NOTHING
            if log is not None and log.get("lines"):
                cause, lines, why = self._cause([str(line) for line in log["lines"]], max(1.0, min(READER_SECONDS, until - self.lead.clock())))
                record["reader"] = why or "ok"
                if why == "no_answer" or why.startswith("gateway_5"):
                    self._reader_rest = self.lead.clock() + REST_SECONDS
            elif resting:
                record["reader"] = "resting"
            facts.append(f"the log of pod {number} of `{ns}` " + ("could not be read" if log is None else f"reads as `{cause}`"))
        elif readable:
            where = {"look_namespace": readable[0], "look_pod": ""}
        self._tell(key, record, cause, where, lines)
        return Looked(tuple(facts), where, cause)

    def _tell(self, key: str, record: dict, cause: str, where: dict, lines: list) -> None:
        """The record: what was asked and answered, never a word of a log."""
        self.lead.log.append(event="lab_look", time=self.h["utc"](self.lead.clock()), key=key, asked=record, cause=cause, lines=lines, **where)
        self.lead.log.say(event="lab_look", key=key, asked=record, cause=cause or None)

    # --- the log's one reader ---

    def _cause(self, lines: list, seconds: float = READER_SECONDS) -> tuple:
        """(cause, line numbers, why it is nothing_found): from the lab's own model, or nothing_found."""
        key = self.lead.gateway._key()
        if not key:
            return NOTHING, [], "no_key"
        numbered = "\n".join(f"{n}: {line}" for n, line in enumerate(lines, 1))
        user = self.h["block"]("LOG", numbered, secrets.token_hex(8)) + "\nNow answer with the one JSON object.\n"
        body = {"model": self.settings.model, "messages": [{"role": "system", "content": self.prompt}, {"role": "user", "content": user}],
                "temperature": 0, "max_tokens": READER_TOKENS, "stream": False, "user": "lead-lab", "disable_fallbacks": True}
        request = urllib.request.Request(f"{self.lead.settings.gateway_url}/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})

        def read() -> tuple:
            with self.opener(request, seconds) as response:
                return response.status, response.read(MAX_ANSWER_BYTES + 1)
        try:
            status, raw = within(seconds, read)
            if status != 200 or len(raw) > MAX_ANSWER_BYTES:
                return NOTHING, [], "no_answer"
            data = json.loads(raw.decode("utf-8"))
            answered = data.get("model")            # the gateway's word, not the model's
            if answered not in self.settings.answers_as:
                return NOTHING, [], "another_model" + (f":{answered}" if isinstance(answered, str) and _MODEL_RE.fullmatch(answered) else "")    # its name, for the setting to be put right
            answer = data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as error:
            error.close()
            return NOTHING, [], f"gateway_{error.code}"
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            return NOTHING, [], "no_answer"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return NOTHING, [], "unreadable"
        return read_cause(answer, len(lines), self.h["strict_object"])


def read_cause(answer, count: int, strict_object) -> tuple:
    """(cause, line numbers, why not) of the reader's answer: one word of the list and up to three lines, or nothing_found."""
    data = strict_object(answer, {"cause", "lines"})
    if data is None or data["cause"] not in CAUSES:
        return NOTHING, [], "not_a_cause"
    lines = data["lines"]
    if not isinstance(lines, list) or len(lines) > 3 or not all(type(n) is int and 1 <= n <= count for n in lines):
        return NOTHING, [], "not_its_lines"
    return data["cause"], lines, ""
