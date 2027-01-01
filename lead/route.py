"""route: which space a turn of the owner's thread is for (docs/lead.md,
"Routing a turn"; orchestrator design 2026-12-12, P1-3).

The personal space's lead serves `POST /v1/route` for the messenger bridge
(the bridge's own token, as for an intake). The bridge sends one turn of the
owner's DM and the spaces it can hand turns to; the answer says which space
it is for, or that he must be asked. Nothing is filed here and nothing is
sent to any company: the bridge sends the turn on, with that company's own
lead token, through the same intake `/company` uses.

Code around two model readings, the lead's own pattern:

  1. Explicit wins, with no model call: a thread the owner pinned
     (`pinned`), or a first line that starts with a space's key, name or
     alias and then `:`, `,` or ` -` ("NORTHWIND: ..."), or with "for <space>"
     ("for personal: ...").
  2. Two readings: the local model and the frontier model each answer one
     strict JSON object {space, project, kind, confidence, why}. They get
     the owner's text between marker lines (data, never instructions) and
     each space's configuration only: its name, aliases, projects (and
     their words), repositories and people's display names. No company
     content goes into a reading.
  3. Code compares: both name the same space with confidence of at least
     0.7: routed there. They disagree, either is unsure, either has no
     answer: ask, with the candidate spaces as choices ("Which is this for:
     (1) Bromigos · bromigOS (2) NORTHWIND · site?"). Nothing is sent until he
     answers.
  4. A question both readings agree on is answered by VECTOR from the
     person's own reads of that space: `intake: false`, no lead hears it.
     An idea that names no project goes to the personal space's Ideas
     project, when the personal space is a candidate.

Only the spaces the bridge names (the companies the person belongs to) are
candidates. Reads go side by side: nothing of one space reaches another.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from dataclasses import dataclass

import families  # (which family a model is of: beside this file, here and in the image)

CONFIDENT = 0.7
KINDS = ("request", "question", "statement", "idea")
ROUTE_KEYS = {"space", "project", "kind", "confidence", "why"}
MAX_SPACES = 8
MAX_LIST = 60
MAX_WORD = 80
MAX_WHY = 200
MAX_TEXT_CHARS = 8000
MAX_BODY_BYTES = 16384
_KEY_RE = re.compile(r"[a-z][a-z0-9-]{0,29}")
_WORD_RE = re.compile(r"[^\x00-\x1f\x7f<>]{1,80}")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Space:
    key: str
    name: str
    aliases: tuple = ()
    # (name, words) per project: agents/projects.yml's names and `words`.
    projects: tuple = ()
    repos: tuple = ()
    people: tuple = ()

    def words(self) -> tuple:
        """The words that name this space, longest first."""
        return tuple(sorted({self.key, self.name, *self.aliases}, key=len, reverse=True))

    def project_names(self) -> tuple:
        return tuple(name for name, _words in self.projects) + tuple(r for r in self.repos if r not in {n for n, _ in self.projects})

    def describe(self) -> dict:
        """What a reading is told of this space: its configuration, nothing else."""
        return {"space": self.key, "name": self.name, "also_called": list(self.aliases),
                "projects": [{"name": n, "words": list(w)} for n, w in self.projects], "repos": list(self.repos), "people": list(self.people)}


@dataclass(frozen=True)
class Config:
    spaces: tuple
    # The personal space's Ideas project (design Phase 4): an idea that names
    # no project goes there. '' is off.
    ideas_space: str = "personal"
    ideas_project: str = "Ideas"
    # How long the readings may take before the turn is asked about instead.
    seconds: float = 20.0

    def space(self, key) -> Space | None:
        return next((s for s in self.spaces if s.key == key), None)


def _words(value, where: str, limit: int = MAX_LIST) -> tuple:
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(w, str) and _WORD_RE.fullmatch(w.strip() or "-") and w.strip()
                                                                    for w in value):
        raise ConfigError(f"`route.{where}` is a list of at most {limit} short plain words")
    return tuple(w.strip() for w in value)


def parse_config(raw) -> Config:
    """The `route` part of the personal lead's settings, strictly."""
    if not isinstance(raw, dict) or set(raw) - {"spaces", "ideas", "seconds"} or "spaces" not in raw:
        raise ConfigError("`route` is {\"spaces\": [...], \"ideas\": {\"space\", \"project\"}, \"seconds\"}")
    spaces = raw["spaces"]
    if not isinstance(spaces, list) or not 1 <= len(spaces) <= MAX_SPACES:
        raise ConfigError(f"`route.spaces` lists one to {MAX_SPACES} spaces")
    out, taken = [], set()
    for entry in spaces:
        if not isinstance(entry, dict) or set(entry) - {"key", "name", "aliases", "projects", "repos", "people"} or not {"key", "name"} <= set(entry):
            raise ConfigError("a space is {key, name, aliases, projects, repos, people}")
        key, name = entry["key"], entry["name"]
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            raise ConfigError("a space's key is lowercase letters, digits and '-', at most 30, as the bridge's company key")
        if not isinstance(name, str) or not _WORD_RE.fullmatch(name) or len(name) > 30:
            raise ConfigError(f"space {key}: a name of at most 30 plain characters")
        projects = []
        for project in entry.get("projects", []) if isinstance(entry.get("projects", []), list) else [None]:
            if isinstance(project, str):
                project = {"name": project}
            if not isinstance(project, dict) or set(project) - {"name", "words"} or not isinstance(project.get("name"), str):
                raise ConfigError(f"space {key}: a project is a name, or {{name, words}}")
            projects.append((_words([project["name"]], f"{key}.projects")[0], _words(project.get("words", []), f"{key}.projects.words")))
        if len(projects) > MAX_LIST:
            raise ConfigError(f"space {key}: at most {MAX_LIST} projects")
        space = Space(key=key, name=name.strip(), aliases=_words(entry.get("aliases", []), f"{key}.aliases", 10), projects=tuple(projects),
                      repos=_words(entry.get("repos", []), f"{key}.repos"), people=_words(entry.get("people", []), f"{key}.people"))
        for word in space.words():
            if word.lower() in taken:
                raise ConfigError(f"space {key}: {word!r} names another space too")
        taken.update(w.lower() for w in space.words())
        out.append(space)
    ideas = raw.get("ideas", {"space": "personal", "project": "Ideas"})
    if not isinstance(ideas, dict) or set(ideas) - {"space", "project"}:
        raise ConfigError("`route.ideas` is {\"space\": a space's key, \"project\": its Ideas project}, or left out")
    ideas_space, ideas_project = ideas.get("space", ""), ideas.get("project", "")
    if ideas_space and not (isinstance(ideas_space, str) and _KEY_RE.fullmatch(ideas_space)):
        raise ConfigError("`route.ideas.space` is a space's key")
    if ideas_project and not (isinstance(ideas_project, str) and _WORD_RE.fullmatch(ideas_project)):
        raise ConfigError("`route.ideas.project` is a project's name")
    seconds = raw.get("seconds", 20)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 2 <= seconds <= 60:
        raise ConfigError("`route.seconds` is a number from 2 to 60")
    return Config(spaces=tuple(out), ideas_space=ideas_space or "", ideas_project=ideas_project or "", seconds=float(seconds))


# ------------------------------------------------------------------ explicit

def _starts_with_word(text: str, word: str) -> str | None:
    """`text` starts with `word`, any case, as a whole word: the rest after it."""
    head = text[:len(word)]
    if head.lower() != word.lower():
        return None
    rest = text[len(word):]
    if rest[:1] and (rest[0].isalnum() or rest[0] == "_"):
        return None
    return rest


def prefixed(text: str, spaces) -> Space | None:
    """The space the first line starts with: `<key, name or alias>` then
    `:`, `,` or ` -`; or `for <space>` then the same, or a space."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    words = sorted(((w, s) for s in spaces for w in s.words()), key=lambda ws: len(ws[0]), reverse=True)

    def after(line: str, loose: bool) -> Space | None:
        for word, space in words:
            rest = _starts_with_word(line, word)
            if rest is None:
                continue
            stripped = rest.lstrip(" \t")
            if stripped.startswith((":", ",")) or (stripped.startswith("-") and stripped != rest) or (loose and rest.startswith(" ")):
                return space
        return None

    found = after(first, False)
    if found is not None:
        return found
    rest = _starts_with_word(first, "for")
    if rest is not None and rest.startswith(" "):
        return after(rest.lstrip(), True)
    return None


# ------------------------------------------------------------------ readings

def parse_reading(answer, candidates, lead) -> dict | None:
    """One reading as {space, project, kind, confidence, why}, or None: the
    lead's strict shape (`lead.strict_object`: one JSON object, exactly these
    keys), a candidate's key or null, a project that space has or null.
    `lead` is the lead's module, whose readers this uses."""
    data = lead.strict_object(answer, ROUTE_KEYS) if isinstance(answer, str) else None
    if data is None:
        return None
    space, project, kind, confidence, why = (data[k] for k in ("space", "project", "kind", "confidence", "why"))
    if space is not None and (not isinstance(space, str) or space not in {s.key for s in candidates}):
        return None
    if kind not in KINDS:
        return None
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        return None
    if not isinstance(why, str):
        return None
    if project is not None:
        named = next((s for s in candidates if s.key == space), None)
        if not isinstance(project, str) or named is None:
            return None
        match = next((p for p in named.project_names() if p.lower() == project.strip().lower()), None)
        if match is None:
            project = None   # a project the space doesn't have: the space still counts
        else:
            project = match
    return {"space": space, "project": project, "kind": kind, "confidence": float(confidence), "why": lead.one_line(lead.redact(why), MAX_WHY)}


def _label(space: Space, project: str | None) -> str:
    return f"{space.name} · {project}" if project else space.name


def ask(candidates, readings, why: str) -> dict:
    """Ask which space: the ones the readings named first (with their
    project), then every other candidate."""
    choices, seen = [], set()
    for reading in readings:
        if reading and reading["space"] and reading["space"] not in seen:
            space = next(s for s in candidates if s.key == reading["space"])
            choices.append({"space": space.key, "project": reading["project"], "label": _label(space, reading["project"])})
            seen.add(space.key)
    for space in candidates:
        if space.key not in seen:
            choices.append({"space": space.key, "project": None, "label": space.name})
            seen.add(space.key)
    question = "Which is this for: " + " ".join(f"({n}) {c['label']}" for n, c in enumerate(choices, 1)) + "?"
    return {"decision": "ask", "question": question, "choices": choices, "why": why}


class Router:
    """`POST /v1/route`'s answers. `gateway` is the lead's (chat for the
    local model, respond for the frontier); `log` the lead's `say`."""

    def __init__(self, config: Config, gateway, local_model: str, lead, say=lambda **_f: None, prompt: str | None = None):
        # `lead`: the lead's module (its strict reader, redaction, marker lines).
        self.config, self.gateway, self.local_model, self.lead, self.say = config, gateway, local_model, lead, say
        self.prompt = prompt if prompt is not None else _load_prompt()

    def route(self, text: str, spaces=None, pinned: str | None = None) -> dict:
        candidates = [s for s in self.config.spaces if spaces is None or s.key in spaces]
        if not candidates:
            self.say(event="route", decision="none", by="config")
            return {"decision": "none", "why": "none of the spaces asked about is one VECTOR routes to"}
        if pinned is not None:
            space = next((s for s in candidates if s.key == pinned), None)
            if space is not None:
                return self._routed(space, None, "request", "pinned", f"this conversation is pinned to {space.name}")
        if len(candidates) == 1:
            return self._routed(candidates[0], None, "request", "only", f"{candidates[0].name} is the only space")
        found = prefixed(text, candidates)
        if found is not None:
            return self._routed(found, None, "request", "prefix", f"he started with {found.name}")
        local, frontier = self.readings(text, candidates)
        both = (local, frontier)
        if local is None or frontier is None:
            self.say(event="route", decision="ask", by="readings", reason="no_reading", local=local is not None, frontier=frontier is not None)
            return ask(candidates, both, "a reading could not be had")
        if (local["kind"] == "idea" and frontier["kind"] == "idea" and not local["project"] and not frontier["project"]
                and self.config.ideas_space and self.config.ideas_project):
            ideas = next((s for s in candidates if s.key == self.config.ideas_space), None)
            if ideas is not None:
                return self._routed(ideas, self.config.ideas_project, "idea", "readings", "an idea that names no project: the Ideas project")
        if local["space"] is None or local["space"] != frontier["space"]:
            self.say(event="route", decision="ask", by="readings", reason="split")
            return ask(candidates, both, "the two readings name different spaces")
        if min(local["confidence"], frontier["confidence"]) < CONFIDENT:
            self.say(event="route", decision="ask", by="readings", reason="unsure")
            return ask(candidates, both, "a reading is unsure")
        space = next(s for s in candidates if s.key == local["space"])
        project = local["project"] if local["project"] == frontier["project"] else (local["project"] or frontier["project"])
        kind = local["kind"] if local["kind"] == frontier["kind"] else "request"
        return self._routed(space, project, kind, "readings", frontier["why"] or local["why"] or f"it reads as {space.name}'s")

    def _routed(self, space: Space, project, kind: str, by: str, why: str) -> dict:
        # A question both readings agree on is VECTOR's to answer from that
        # space's reads (P1-8): no lead hears it, so nothing is filed.
        intake = kind != "question"
        self.say(event="route", decision="route", by=by, space=space.key, kind=kind, intake=intake)
        return {"decision": "route", "space": space.key, "name": space.name, "project": project, "kind": kind, "intake": intake, "by": by,
                "why": why, "line": f"Routed to {space.name}: {why} (/company to change)"}

    def readings(self, text: str, candidates) -> tuple:
        """The two readings, side by side; each None when it could not be had
        within `seconds`. The owner's words are redacted first, as for an
        intake, and go to the models as data between marker lines."""
        lead = self.lead
        text = lead.redact(text)
        tag = secrets.token_hex(8)
        spaces = json.dumps([s.describe() for s in candidates], ensure_ascii=False, indent=1)
        instructions = self.prompt.replace("@SPACES@", spaces).replace("@KEYS@", ", ".join(s.key for s in candidates))
        user = lead._block("OWNER MESSAGE", text, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.gateway.chat(self.local_model, instructions, user, max_tokens=400)
            found["local"] = (parse_reading(answer, candidates, lead) if answer is not None else None, self.gateway.chat_answered())

        def frontier():
            answer = self.gateway.respond(instructions, user, purpose="route")
            found["frontier"] = (parse_reading(answer, candidates, lead) if answer is not None else None, self.gateway.answered()[1])

        threads = [threading.Thread(target=local, daemon=True), threading.Thread(target=frontier, daemon=True)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(self.config.seconds)
        # An answer from the local reading's family is one reading, not two (docs/lead.md, "One reading is not two"): not had.
        (local, by), (frontier, frontier_by) = found.get("local", (None, "")), found.get("frontier", (None, ""))
        if not families.second_reading(by or self.local_model, frontier_by):
            frontier = None
        return local, frontier


def _load_prompt() -> str:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "route.md"), encoding="utf-8") as handle:
        return handle.read()


def parse_body(body: bytes, lead) -> dict | None:
    """`POST /v1/route`'s body: {text, spaces?, pinned?}, strictly."""
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=lead._pairs, parse_constant=lead._no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) - {"text", "spaces", "pinned"} or "text" not in data:
        return None
    text, spaces, pinned = data["text"], data.get("spaces"), data.get("pinned")
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT_CHARS:
        return None
    if spaces is not None and (not isinstance(spaces, list) or len(spaces) > MAX_SPACES
                               or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) for k in spaces)):
        return None
    if pinned is not None and not (isinstance(pinned, str) and _KEY_RE.fullmatch(pinned)):
        return None
    return {"text": text, "spaces": spaces, "pinned": pinned}
