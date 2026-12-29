"""The lead answers a ghost's question (docs/lead.md, "Answering a ghost";
the store's side is docs/sessions.md, "The lead answers").

A ghost's question waits up to 5 minutes for an answer. This thread reads,
every POLL_SECONDS, the open questions the session store lets the lead
answer (`GET /v1/questions`), and for each, once:

  1. a question whose honest answer would widen what the ticket may do (a
     protected or gated file, the size limit, a skipped or weakened test)
     is a person's: `for_a_person`, no model asked;
  2. its basis: the ticket the ghost was given (the store's copy, sent by
     its run before its model started) and the files that text or the
     question names (never a listing or a search), read through the
     broker's `/v1/lead/basis` with the egress App, each file once;
  3. the frontier model, with the question and the basis fenced as quoted
     material, answers one strict JSON object: `answer` with the option it
     chooses and the references it relied on, or `no_basis`;
  4. this code checks the answer: a choice that is not one of the options,
     or references that are not among what was read, is `no_basis`; the
     widening lines again, on the question, the chosen option and the
     model's own words, after the model; then the store, which holds the
     same lines and its own bound, records it.

An answer with no reference is never an answer from the record. But a
question nothing on record settles is VECTOR's to decide when it is not a
founder's (`founders_only`, by code first: a sign-in, money, credits, prices
or plans, a secret, legal terms, a purchase, customers' data deleted or
shared, anything sent outward, canon a founder keeps; an interface's
"contract" and a token a component only holds are not, agentlib/founderwords.py;
then the category and
the store's own bound): two readings, the local model and the frontier,
each pick one option (prompt `decide.md`); when they agree, VECTOR decides
(`decided`, "VECTOR decided: ..., because ..."), and an owner can overrule it
from the card. A clarify or direction question with the ghost's own pick and
its reason takes that pick in the same pass when the readings do not agree
(`pick_now`, 2026-12-12). Otherwise, when they disagree, it stays open as "VECTOR is sorting this
out" (`sorting`) and is read again after SORT_AGAIN_SECONDS; after
SORT_PASSES such passes it goes to the founder as one decision-ready
question (`for_a_person`). Nothing here starts, changes or approves
anything else.
Kept free of the engine: the image carries this file, the lead and
responses.py only.
"""

from __future__ import annotations

import calendar
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import os
import sys

# agentlib/founderwords.py: beside this file in the image, in scripts/ in the repository.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (_HERE, os.path.join(os.path.dirname(_HERE), "scripts")):
    if os.path.isfile(os.path.join(_candidate, "agentlib", "founderwords.py")):
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break
from agentlib import founderwords  # noqa: E402  (the founders' words in their founders' sense only)
from agentlib import standing as standing_mod  # noqa: E402  (the company's standing decisions, docs/lead.md)
import passtime  # noqa: E402  (a time in the owner's words: beside this file too)

POLL_SECONDS = 20.0               # a question waits 5 minutes at most: look often
MAX_PER_PASS = 3                  # questions per pass: one model call each
MAX_FILES = 8                     # the broker's own cap
MAX_FILE_CHARS = 40000            # of each file, in the model's prompt
MAX_PROMPT_FILES_CHARS = 120000   # of all files together
MAX_COMMENTS = 5                  # an allowed person's comments on the ticket, newest
MAX_COMMENT_CHARS = 2000          # of each, as the tick sends them
# The version of how this lead reads and answers (the prompt and the answer rules). Bump it when they
# change: the store then offers, once, what a lead by earlier rules could not answer (docs/sessions.md).
RULES = 7
# The company's decision records a question loads (docs/lead.md, "Answering a ghost"): those its
# repository and named files route to, with the records they depend on, whole
# (each file read through the broker, at most this many); every other record
# in force by title, in this much.
MAX_RECORD_FILES = 4
MAX_RECORD_CHARS = 4000
MAX_INDEX_CHARS = 4000
_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}")
_RECORD_FILE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9]+(?:-[a-z0-9]+)*\.md")
FILES_RETRY_SECONDS = 6 * 3600    # the store's wait before a files-only retry (Store.LEAD_RETRY_HOURS)
SORT_AGAIN_SECONDS = 1800         # a question whose two readings disagreed is read again after this
SORT_PASSES = 2                   # passes of disagreement before it goes to the founder
# The questions whose ghost's own pick goes ahead at once when VECTOR's readings do not settle
# them (`pick_now`): how to read the ticket, and which way to build it.
PICK_NOW_CATEGORIES = ("clarify", "direction")
DECIDE_KEYS = {"choice", "why"}
KEYS = {"kind", "choice", "refs", "why"}
_REQ_RE = re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
# Path-like words in a ticket or a question: `dir/name.ext` or `name.ext`.
_NAMED_PATH = re.compile(r"(?<![\w./:@-])((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.[A-Za-z0-9]{1,8})(?![\w/])")
# What the lead never decides (the store's `Store.WIDENS`, the ghost tool's `WIDENS`).
WIDENS = (
    re.compile(r"(?is)\b(may|can|allowed to|ok(ay)? to|permission to|go ahead and)\b.{0,60}(?<!'s )(?<!’s )\b(edit|change|modify|touch|open|delete|rewrite)\b"
               r".{0,80}(\btests?\b|test file|\.(?:github|forgejo|gitea)|workflow|read-only|protected|gated|agent-may-edit|claude\.md|agents\.md|\.cursorrules)"),
    re.compile(r"(?is)\b(exceed|go over|go past|raise|lift|ignore|bypass)\b.{0,40}\b(size|line|lines|diff)\b.{0,20}\b(limit|cap|budget|maximum|max)\b"),
    re.compile(r"(?is)\b(skip|disable|delete|remove|weaken|loosen|xfail|mark .{0,10}flaky|comment out|ignore)\b.{0,40}\b(tests?|assertions?|checks?|ci|lint)\b"),
)
# "Has a person looked at the art?": pictures, renders and designs are the design judge's,
# never a founder's; VECTOR decides it with the design judge scoring the pictures. The store's
# `Store.DESIGN_LOOK` is the same words.
DESIGN_LOOK = (
    re.compile(r"(?is)\b(has|have|did|was|were|is|should)\b.{0,20}\b(a person|anyone|someone|somebody|a human|the owner|a founder|the founders?|a member)\b"
               r".{0,40}\b(look(?:ed)?|review(?:ed)?|seen|see|check(?:ed)?|sign(?:ed)? off|approved?|judge[ds]?)\b"),
    re.compile(r"(?i)\b(art|artwork|images?|pictures?|renders?|screenshots?|icons?|illustrations?|portraits?|designs?|mock-?ups?|visuals?|logos?|"
               r"png|svg|jpe?g|webp)\b"),
)
NO_BASIS = "No basis on record: proceed with your stated assumption."
FOR_A_PERSON = "Only a person can widen what this ticket may do."


def widens(*texts) -> bool:
    joined = "\n".join(t for t in texts if isinstance(t, str))
    return any(pattern.search(joined) for pattern in WIDENS)


def named_paths(*texts) -> list:
    """The file paths the texts name, in order, each once, at most MAX_FILES:
    never a listing or a search, only what the words say."""
    out = []
    for text in texts:
        for found in _NAMED_PATH.findall(text or ""):
            path = found.strip(".")
            if path and "://" not in path and not path.startswith("/") and ".." not in path.split("/") and path not in out:
                out.append(path)
    return out[:MAX_FILES]


def repository_of(issue) -> str:
    """`org/repo#n` -> `repo`, or ""."""
    if not isinstance(issue, str):
        return ""
    found = re.fullmatch(r"[A-Za-z0-9-]{1,39}/([A-Za-z0-9._-]{1,100})#[0-9]{1,9}", issue)
    return found.group(1) if found else ""


_COMMENT_REF = re.compile(r"(?:ref\s*:\s*)?comment\s*[:#\s]?\s*#?\s*([0-9]{1,2})", re.I)


def comment_ref(ref, comments: dict) -> str | None:
    """The `comment:N` a model's reference means, in the ways models write it
    (`comment:1`, `comment 1`, `Comment #1`, `ref: comment:1`, or the
    comment's own id), or None."""
    if not isinstance(ref, str):
        return None
    found = _COMMENT_REF.fullmatch(ref.strip())
    if found and f"comment:{int(found.group(1))}" in comments:
        return f"comment:{int(found.group(1))}"
    return next((key for key, c in comments.items() if c.get("id") == ref.strip()), None)


# An allowed person's explicit decision on the ticket (2 Dec 2026): a line of exactly this form.
_DECISION_LINE = re.compile(r"^\s*Answers (Q-[1-9][0-9]{0,15}) with option `?([A-Za-z0-9._-]{1,24})`?\.?\s*$")
# The categories the lead never answers from a line either (the store's RESERVED: the owner's alone).
OWNERS_ALONE = ("money", "arming", "funds", "legal", "secret", "send_as_person")


# What is always a founder's, whatever the category says (decided 2026-12-02):
# checked on the question, its scope, detail and why, and every option's
# label and effect, before any model is asked to decide it.
_FOUNDERS = (
    ("a sign-in", re.compile(r"(?i)\b(sign[- ]?in|log[- ]?in|password|passkey|two[- ]factor|2fa|oauth|their (?:own )?account)\b")),
    ("money", re.compile(r"(?i)\b(money|credits?|prices?|pricing|paid plan|subscription|billing|invoice|charge[sd]?|refunds?|payments?|pay|budget|spend)\b")),
    ("a purchase", re.compile(r"(?i)\b(purchase|buy|order (?:a|the)|vendor contract)\b")),
    ("a secret", re.compile(r"(?i)\b(secrets?|api[ _-]?keys?|tokens?|credentials?|private keys?|vault)\b")),
    ("legal terms", re.compile(r"(?i)\b(legal|licen[cs]es?|terms of (?:service|use)|privacy policy|contracts?|gdpr|copyright|trademark)\b")),
    ("customers' data", re.compile(r"(?i)\b(delete|erase|share|export|sell|transfer)\b.{0,40}\b(customers?|users?|members?|people)['’]?s?\b.{0,20}\b(data|records|accounts|emails?|details)\b")),
    ("something sent outward", re.compile(r"(?i)\b(post|publish|send|email|tweet|announce|message)\b.{0,40}\b(customers?|users|the public|publicly|social media|press|newsletter|subscribers)\b")),
    ("canon a founder keeps", re.compile(r"(?i)\b(canon|lore)\b.{0,60}\b(founders?|owners?|theirs|his|her)\b|\b(founders?|owners?)['’]?s?\b.{0,30}\bcanon\b")),
)


def design_look(question: dict) -> bool:
    """Does the question ask whether a person looked at art, renders or a
    design? That is the design judge's, never a founder's."""
    joined = "\n".join(t for t in (question.get(k) for k in ("question", "scope", "detail", "why")) if isinstance(t, str))
    return all(pattern.search(joined) for pattern in DESIGN_LOOK)


def founders_only(question: dict) -> str:
    """Why this question is a founder's and never VECTOR's to decide, or ''.
    Code first: a reserved category, a cost, a person asked by name, an
    order, or the words of `_FOUNDERS` in the question or any option (for a
    question whether a person looked at the art, only in the question's
    own words)."""
    if question.get("category") in OWNERS_ALONE:
        return f"its category is {question.get('category')}"
    if question.get("cost") or ((question.get("eligible") or {}).get("subs") if isinstance(question.get("eligible"), dict) else None):
        return "it has a cost or asks a person by name"
    texts = [question.get(k) for k in ("question", "scope", "detail", "why")]
    for option in question.get("options") or [] if not design_look(question) else []:
        if isinstance(option, dict):
            texts += [option.get("label"), option.get("effect")]
    # An interface's "contract" and a token a component only holds are not a founder's (founderwords.py).
    joined = founderwords.plain("\n".join(t for t in texts if isinstance(t, str)))
    for what, pattern in _FOUNDERS:
        if pattern.search(joined):
            return f"it touches {what}"
    return ""


# What a standing decision's answer is among a ghost's options, by their kind.
_STANDING_KINDS = {"go": "choose", "note": "choose", "later": "decline", "decline": "decline"}


def standing_answer(entries: list, question: dict) -> dict | None:
    """A ghost's question a standing decision settles (docs/lead.md,
    "Standing decisions"), by code: the decision that names its Q-n or whose
    words its question or scope carries, and the option that gives that
    decision's answer (the one with its label, else the only option of its
    kind). Not a founder's: answered with the decision as the basis. A
    founder's, or a decision that says `confirm`: left to a person, the note saying which option the decision
    gives, so it is confirmed in one tap. None when nothing settles it or no
    option gives the answer (the model reads it as before)."""
    rule = standing_mod.settles(entries, (question.get("short_id"),), (question.get("question"), question.get("scope")))
    if rule is None:
        return None
    kind = _STANDING_KINDS[rule["answer"]]
    options = [o for o in question.get("options") or [] if isinstance(o, dict) and o.get("kind") == kind and isinstance(o.get("id"), str)]
    named = [o for o in options if " ".join(str(o.get("label") or "").split()).casefold() == rule["label"].casefold()]
    pick = named[0] if named else options[0] if len(options) == 1 else None
    if pick is None:
        return None
    line = standing_mod.basis_line(rule, 300)
    if founders_only(question) or rule.get("confirm") is True:
        why = f"Settled by {rule['id']}, confirm option {pick['id']}: {rule['rule']}"
        return {"kind": "for_a_person", "refs": [], "choice": None, "why": why if len(why) <= 300 else why[:299].rstrip() + "…", "via": "standing"}
    if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"), pick.get("label"), pick.get("effect")):
        return {"kind": "for_a_person", "refs": [], "why": FOR_A_PERSON, "choice": None}
    return {"kind": "answer", "refs": [{"kind": "decision", "ref": rule["id"]}], "why": line, "choice": pick["id"], "via": "standing"}


def parse_decision(answer, strict_object, question: dict) -> dict | None:
    """One reading of a question VECTOR decides: {choice, why}, the choice
    one of the question's options; None for anything else (a null choice
    included: then it is not VECTOR's)."""
    data = strict_object(answer, DECIDE_KEYS)
    options = {o.get("id") for o in question.get("options") or [] if isinstance(o, dict)}
    if data is None or data.get("choice") not in options or not isinstance(data.get("why"), str) or not 20 <= len(data["why"].strip()) <= 300:
        return None
    return {"choice": data["choice"], "why": " ".join(data["why"].split())}


def decision_line(question: dict) -> dict | None:
    """The answer an allowed person wrote on the question's ticket as a line
    "Answers Q-<this question> with option <id>" (BROMI, 2 Dec 2026): {choice,
    comment, why}, or None. The comments are the store's record (their
    author too). The newest such comment wins. A line naming another
    question, or an id that is not one of this question's options, is not
    used; a reserved question, one with a cost, or one asked of a person by
    name is never answered this way."""
    if (question.get("category") in OWNERS_ALONE or question.get("cost")
            or ((question.get("eligible") or {}).get("subs") if isinstance(question.get("eligible"), dict) else None)):
        return None
    mine = question.get("short_id")
    options = {o.get("id") for o in question.get("options") or [] if isinstance(o, dict)}
    found = []
    for comment in [c for c in question.get("comments") or [] if isinstance(c, dict) and isinstance(c.get("text"), str) and isinstance(c.get("id"), str)]:
        lines = comment["text"].replace("\r\n", "\n").split("\n")
        start = 0
        for n, line in enumerate(lines):
            match = _DECISION_LINE.match(line)
            if not match:
                continue
            if match.group(1) == mine and match.group(2) in options:
                # The decision it answers with: what the comment says since its previous such line.
                before = " ".join(" ".join(l.split()) for l in lines[start:n] if l.strip())
                found.append({"choice": match.group(2), "comment": comment, "decided": before})
            start = n + 1
    if not found:
        return None
    newest = found[-1]
    who = str(newest["comment"].get("by") or "an allowed person")[:40]
    differ = len({f["choice"] for f in found}) > 1
    head = f"Decided on the ticket by {who}" + (f" (the newest of {len(found)} decisions)" if differ else "") + ": "
    quoted = newest["decided"] or f"answer {mine} with option {newest['choice']}"
    room = 300 - len(head)
    why = head + (quoted if len(quoted) <= room else quoted[:room - 1].rstrip() + "…")
    return {"choice": newest["choice"], "comment": newest["comment"], "why": why}


def parse_answer(answer, strict_object, question: dict, read: dict) -> dict:
    """The model's one object, held to what this code read: {kind, choice,
    refs (the store's shape), why}. Anything else is `no_basis`."""
    data = strict_object(answer, KEYS)
    options = {o.get("id"): o for o in question.get("options") or [] if isinstance(o, dict)}
    if data is None or data.get("kind") not in ("answer", "no_basis") or not isinstance(data.get("why"), str) or not 1 <= len(data["why"]) <= 300:
        return {"kind": "no_basis", "refs": [], "why": NO_BASIS, "choice": None, "diag": {"model": "unreadable"}}
    cited = data.get("refs") if isinstance(data.get("refs"), list) else []
    # What the model said and what of it held, in kinds and counts only (the lead's line).
    diag = {"model": data["kind"], "cited": len(cited),
            "choice": "none" if data.get("choice") in (None, "") else ("option" if data.get("choice") in options else "not_an_option")}
    refs = []
    for ref in data.get("refs") if isinstance(data.get("refs"), list) else []:
        if ref == "ticket" and read.get("ticket"):
            refs.append({"kind": "issue", "ref": read["ticket"]})
        elif isinstance(ref, str) and ref in read.get("files", {}):
            refs.append({"kind": "file", "ref": ref, "commit": read["commit"]})
        elif isinstance(ref, str) and ref.startswith("decision:") and ref[len("decision:"):] in read.get("records", {}):
            # A decision record in force that settles it: named by its id (`decision:<id>`).
            refs.append({"kind": "decision", "ref": ref[len("decision:"):]})
        elif comment_ref(ref, read.get("comments", {})):
            # A decision an allowed person recorded on the ticket: named by the store's id of it.
            refs.append({"kind": "comment", "ref": read["comments"][comment_ref(ref, read["comments"])]["id"]})
    choice = data.get("choice")
    if question.get("category") == "design" and not any(r["kind"] in ("issue", "comment") for r in refs):
        refs = []   # a design question only from what the ticket or a comment on it decided, never from files alone
    diag["kept"] = len(refs)
    if data["kind"] != "answer" or choice not in options or not refs:
        return {"kind": "no_basis", "refs": [], "why": data["why"] if data["kind"] == "no_basis" else NO_BASIS, "choice": None, "diag": diag}
    chosen = options[choice]
    if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"), chosen.get("label"), chosen.get("effect"),
              data["why"]):
        return {"kind": "for_a_person", "refs": [], "why": FOR_A_PERSON, "choice": None, "diag": diag}
    return {"kind": "answer", "refs": refs[:9], "why": data["why"], "choice": choice, "diag": diag}


class Answering:
    """The lead's pass over the ghosts' open questions."""

    def __init__(self, lead, helpers: dict, read_token, opener, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `redact` and
        `utc`; `read_token`: the store's writer token for this lead."""
        self.lead, self.h, self.read_token, self.opener, self.clock = lead, helpers, read_token, opener, clock
        self.prompt = lead.answer_prompt
        self._said: set = set()
        # Files-only retries this lead checked and found the files still unreadable: when (the store's wait applies again after it).
        self._files_checked: dict = {}
        # The last answer of the store's question read, said once per change (status and route only).
        self._read_said = None
        # Questions whose two readings disagreed: {request_id: (passes, when last read)}.
        self._sorting: dict = {}
        self.decide_prompt = getattr(lead, "decide_prompt", "")
        self._remember_from_log()

    def _remember_from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("event") == "lead_answer" and isinstance(entry.get("request"), str):
                        if entry.get("kind") == "sorting":
                            passes, _when = self._sorting.get(entry["request"], (0, 0.0))
                            self._sorting[entry["request"]] = (passes + 1, 0.0)
                            continue
                        # Said once on these grounds: offered again on new grounds, it is read again.
                        self._said.add((entry["request"], entry.get("grounds"), entry.get("rules")))
        except (OSError, UnicodeDecodeError):
            return

    # -- the store ------------------------------------------------------------
    def _store(self, method: str, path: str, body: dict | None = None) -> tuple:
        token = self.read_token()
        url = self.lead.settings.sessions_url
        if not token or not url:
            return 0, None
        data = None if body is None else json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-lead"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{url}{path}", data=data, method=method, headers=headers)
        try:
            with self.opener(request, 10) as response:
                status, raw = response.status, response.read(4 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None
        except (urllib.error.URLError, OSError):
            return 0, None
        try:
            answer = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None
        return status, answer if isinstance(answer, dict) else None

    def waiting(self) -> list:
        status, page = self._store("GET", f"/v1/questions?limit=20&rules={RULES}")
        ok = status == 200 and isinstance((page or {}).get("questions"), list)
        said = "ok" if ok else f"refused_{status}" if status else "unreachable"
        if said != self._read_said:
            # A refused or failing question read is visible, not an idle lead: once per change.
            if said != "ok" or self._read_said is not None:
                self.lead.log.say(event="lead_questions", result=said, route="/v1/questions")
            self._read_said = said
        if not ok:
            return []
        return [q for q in page["questions"] if isinstance(q, dict) and isinstance(q.get("request_id"), str) and _REQ_RE.fullmatch(q["request_id"])
                and (q["request_id"], q.get("grounds"), RULES) not in self._said
                and self.clock() - self._files_checked.get((q["request_id"], q.get("grounds")), -FILES_RETRY_SECONDS) >= FILES_RETRY_SECONDS
                and self.clock() - self._sorting.get(q["request_id"], (0, -SORT_AGAIN_SECONDS))[1] >= SORT_AGAIN_SECONDS]

    # -- the basis -------------------------------------------------------------
    def basis(self, question: dict) -> dict:
        """What this lead may rely on for one question: the ticket the ghost
        was given, and the files it or the question names, read once."""
        ticket = question.get("ticket") if isinstance(question.get("ticket"), dict) else {}
        # `ticket` is a reference only when the ticket's own text was read: the
        # issue's name alone is no basis (before 2 Dec 2026 it counted).
        read = {"ticket": (question.get("issue") or f"ticket of run {ticket.get('run_id')}") if ticket.get("body") else "", "ticket_text": ticket,
                "files": {}, "commit": "", "asked": 0, "files_status": "none named", "comments": {}}
        # An allowed person's comments on the ticket (the store's record of them): `comment:1`, ... as the prompt names them.
        for n, comment in enumerate([c for c in question.get("comments") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)
                                     and isinstance(c.get("text"), str) and c["text"].strip()][-MAX_COMMENTS:], 1):
            read["comments"][f"comment:{n}"] = {"id": comment["id"], "by": str(comment.get("by") or "")[:40], "at": str(comment.get("at") or "")[:40],
                                                "text": comment["text"][:MAX_COMMENT_CHARS]}
        repository = repository_of(question.get("issue"))
        paths = named_paths(ticket.get("body"), ticket.get("contract"), question.get("question"), question.get("detail"), question.get("scope"))
        if not paths:
            return read
        read["asked"] = len(paths)
        if not repository:
            read["files_status"] = "unavailable (no_repository)"
            return read
        body = json.dumps({"schema": 1, "request_id": question["request_id"], "repository": repository, "files": paths}).encode("ascii")
        status, answer = self.lead.broker._call("POST", "/v1/lead/basis", body, max_bytes=2 * 1024 * 1024, seconds=30)
        if status != 200 or not isinstance(answer, dict) or not re.fullmatch(r"[0-9a-f]{40}", str(answer.get("commit") or "")):
            # Why the files were missing (the broker's word: `no_token:no_app` when
            # the company has no egress App), so the cost of it can be counted.
            reason = str((answer or {}).get("reason") or "") if isinstance(answer, dict) else ""
            why = reason if re.fullmatch(r"[a-z0-9_:]{1,60}", reason) else (f"broker_{status}" if status else "broker_unreachable")
            read["files_status"] = f"unavailable ({why.removeprefix('no_token:')})"
            return read
        read["commit"] = answer["commit"]
        for item in answer.get("files") or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("text"), str):
                read["files"][item["path"]] = item["text"]
        read["files_status"] = "read" if read["files"] else "none found"
        return read

    def records(self, question: dict, read: dict) -> None:
        """The company's decision records this question loads
        (docs/decisions/README.md, "Routing"): the feed's index of the records
        in force (`records`, from the control repository), routed by the
        ticket's repository and the files it or the question names, with the
        records they depend on, one level; the bodies of at most
        MAX_RECORD_FILES read through the broker, newest first, each held to
        a record's shape and id; the rest by title. Into `read`: `records`
        ({id: {title, text}}), `record_index` (lines), `records_status`."""
        read.setdefault("records", {})
        read["record_index"], read["records_status"] = [], "none"
        index = (self.lead.broker.feed() or {}).get("records")
        route, parse = self.h.get("route"), self.h.get("parse_record")
        if not isinstance(index, dict) or not isinstance(index.get("items"), list) or route is None or parse is None:
            return
        items = [i for i in index["items"] if isinstance(i, dict) and _ID_RE.fullmatch(str(i.get("id") or "")) and _RECORD_FILE.fullmatch(str(i.get("file") or ""))
                 and isinstance(i.get("title"), str)]
        records = [{"id": i["id"], "title": i["title"], "status": "accepted", "body": "", "file": i["file"],
                    "applies": {k: [str(x) for x in v] for k, v in (i.get("applies") or {}).items() if k in ("repos", "paths", "kinds") and isinstance(v, list)}
                    if isinstance(i.get("applies"), dict) else {},
                    "depends_on": [d for d in i.get("depends_on") or [] if isinstance(d, str) and _ID_RE.fullmatch(d)]} for i in items]
        ticket = question.get("ticket") if isinstance(question.get("ticket"), dict) else {}
        repository = repository_of(question.get("issue")) or ""
        paths = named_paths(ticket.get("body"), ticket.get("contract"), question.get("question"), question.get("detail"), question.get("scope"))
        chosen = route(records, repository, paths)[:MAX_RECORD_FILES]
        folder, repo = str(index.get("folder") or ""), str(index.get("repo") or "")
        if chosen and re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", folder) and _REPO_RE.fullmatch(repo):
            body = json.dumps({"schema": 1, "request_id": question["request_id"], "repository": repo,
                               "files": [f"{folder}/{r['file']}" for r in chosen]}).encode("ascii")
            status, answer = self.lead.broker._call("POST", "/v1/lead/basis", body, max_bytes=512 * 1024, seconds=30)
            texts = {str(f.get("path")): f.get("text") for f in (answer or {}).get("files") or [] if isinstance(f, dict)} if status == 200 and isinstance(answer, dict) else {}
            for record in chosen:
                text = texts.get(f"{folder}/{record['file']}")
                parsed = parse(record["file"], text) if isinstance(text, str) else None
                if parsed and parsed["id"] == record["id"]:
                    read["records"][record["id"]] = {"title": record["title"], "text": text[:MAX_RECORD_CHARS]}
            read["records_status"] = "read" if read["records"] else (f"unavailable (broker_{status})" if status != 200 else "none found")
        used = 0
        for record in records:
            if record["id"] in read["records"]:
                continue
            line = f"- {record['id']}: {record['title']}"
            if used + len(line) > MAX_INDEX_CHARS:
                break
            read["record_index"].append(line)
            used += len(line) + 1

    # -- one question ----------------------------------------------------------
    def read(self, question: dict, basis: dict) -> dict:
        tag = secrets.token_hex(8)
        block, redact = self.h["block"], self.h["redact"]
        asked = {k: question.get(k) for k in ("short_id", "category", "question", "scope", "detail", "why", "options", "recommendation")}
        user = block("THE GHOST'S QUESTION", redact(json.dumps(asked, ensure_ascii=True)), tag)
        ticket = basis.get("ticket_text") or {}
        if ticket.get("body"):
            user += block("THE TICKET THE GHOST WAS GIVEN (ref: ticket)", redact(json.dumps({k: ticket.get(k) for k in ("title", "body", "contract")},
                                                                                        ensure_ascii=True)), tag)
        for ref, comment in basis.get("comments", {}).items():
            user += block(f"A COMMENT ON THE TICKET BY {comment['by'] or 'an allowed person'}, AN ALLOWED PERSON, AT {comment['at']} (ref: {ref})",
                          redact(comment["text"]), tag)
        user += self.record_blocks(basis, tag)
        if basis.get("asked") and not basis["files"]:
            # Plainly, so the model does not take the missing files for silence.
            user += (f"\nThe {basis['asked']} file(s) the ticket or the question names could not be read ({basis.get('files_status')}). Answer from the "
                     "ticket alone, with the reference `ticket` only; a question that needs a file to settle is `no_basis`.\n")
        left = MAX_PROMPT_FILES_CHARS
        for path, text in basis["files"].items():
            piece = text[:min(MAX_FILE_CHARS, max(0, left))]
            left -= len(piece)
            user += block(f"FILE {path} AT {basis['commit'][:12]} (ref: {path})", redact(piece), tag)
        user += "\nNow answer with the one JSON object.\n"
        answer = self.lead.gateway.respond(self.lead.ruled(self.prompt), user)
        if answer is None:
            return {"kind": "no_basis", "refs": [], "why": NO_BASIS, "choice": None}
        return parse_answer(answer, self.h["strict_object"], question, basis)

    def record_blocks(self, basis: dict, tag: str) -> str:
        """The decision records a question loaded, whole (`ref: decision:<id>`),
        then the other records in force by title."""
        block, redact = self.h["block"], self.h["redact"]
        out = ""
        for rid, record in (basis.get("records") or {}).items():
            out += block(f"THE COMPANY'S DECISION RECORD {rid} (ref: decision:{rid})", redact(record["text"]), tag)
        if basis.get("record_index"):
            out += block("THE COMPANY'S OTHER DECISION RECORDS IN FORCE, BY TITLE ONLY (not a basis)", redact("\n".join(basis["record_index"])), tag)
        return out

    def deciding(self) -> bool:
        """Does this company let VECTOR decide what no record settles? Only
        while its status feed carries `unstick` (policy.yml `unstick:` on;
        docs/lead.md, "Moving stopped work on"): another company's copy keeps
        today's behaviour until it opts in."""
        feed = self.lead.broker.feed() or {}
        return isinstance(feed.get("unstick"), dict)

    def pick_after(self) -> float | None:
        """Seconds after which a question VECTOR has not decided goes ahead on
        the ghost's own pick (policy.yml `unstick.pick_after_hours`,
        sent in the feed's `unstick`), or None without it."""
        found = ((self.lead.broker.feed() or {}).get("unstick") or {}).get("pick_after_hours")
        return float(found) * 3600 if isinstance(found, int) and not isinstance(found, bool) and 1 <= found <= 72 else None

    def pick_due(self, question: dict) -> float | None:
        """When the ghost's own pick may go ahead (epoch seconds): a question
        with a pick among its options and a reason, not a founder's, that
        would not widen the ticket, with the company's time set. None when it
        never may."""
        after = self.pick_after()
        pick, reason = question.get("recommendation"), " ".join(str(question.get("why") or "").split())
        option = next((o for o in question.get("options") or [] if isinstance(o, dict) and o.get("id") == pick), None)
        if after is None or option is None or not reason or founders_only(question):
            return None
        if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"), option.get("label"), option.get("effect")):
            return None
        try:
            asked = calendar.timegm(time.strptime(str(question.get("asked_at") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            return None
        return asked + after

    def ghosts_pick(self, question: dict) -> dict | None:
        """The ghost's own pick going ahead: a question with a
        pick among its options and a reason, not a founder's, that would not
        widen the ticket, asked longer ago than `pick_after`. Marked as such
        in its words; the review can still turn it. None otherwise."""
        due = self.pick_due(question)
        if due is None or self.clock() < due:
            return None
        pick, reason = question.get("recommendation"), " ".join(str(question.get("why") or "").split())
        hours = int(self.pick_after() // 3600)
        why = f"Not decided within {hours} h, so the ghost's own pick goes ahead: {reason}"[:290].rstrip() + ". A review can still turn it."
        return {"kind": "decided", "refs": [], "why": why[:300], "choice": pick, "via": "ghosts_pick"}

    def pick_now(self, question: dict) -> dict | None:
        """The ghost's own pick on a clarify or direction question, at once
        (the coordinator, 2026-12-12: six such questions, Q-162..Q-173, each
        waited on Needs you for a person to say "go with your pick"): a pick
        among its options with a reason, not a founder's, that would not widen
        the ticket. Taken when the two readings did not agree on an option
        (agreeing on another one is the record or the rules saying
        otherwise). Recorded as the lead's decision with a one-line why; the
        review, and an owner from the card, can still turn it. None otherwise."""
        if question.get("category") not in PICK_NOW_CATEGORIES:
            return None
        pick, reason = question.get("recommendation"), " ".join(str(question.get("why") or "").split())
        option = next((o for o in question.get("options") or [] if isinstance(o, dict) and o.get("id") == pick), None)
        if option is None or not reason or founders_only(question):
            return None
        if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"), option.get("label"), option.get("effect")):
            return None
        why = ("Went with the ghost's own pick; nothing on record says otherwise: " + reason)[:298].rstrip(" .") + "."
        return {"kind": "decided", "refs": [], "why": why, "choice": pick, "via": "ghosts_pick"}

    def judge(self, question: dict, basis: dict) -> tuple:
        """VECTOR's own decision on a question nothing on record settles:
        two readings (the local model and the frontier), each one option.
        (the agreed {choice, why} in the frontier's words, or None; whether
        both readings could be had)."""
        tag = secrets.token_hex(8)
        block, redact = self.h["block"], self.h["redact"]
        asked = {k: question.get(k) for k in ("short_id", "category", "question", "scope", "detail", "why", "options", "recommendation")}
        user = block("THE GHOST'S QUESTION (its own pick is `recommendation`)", redact(json.dumps(asked, ensure_ascii=True)), tag)
        ticket = basis.get("ticket_text") or {}
        if ticket.get("body"):
            user += block("THE TICKET THE GHOST WAS GIVEN", redact(json.dumps({k: ticket.get(k) for k in ("title", "body", "contract")}, ensure_ascii=True)), tag)
        for ref, comment in basis.get("comments", {}).items():
            user += block(f"A COMMENT ON THE TICKET ({ref})", redact(comment["text"]), tag)
        user += self.record_blocks(basis, tag)
        for path, text in list(basis.get("files", {}).items())[:4]:
            user += block(f"FILE {path}", redact(text[:MAX_FILE_CHARS // 2]), tag)
        user += "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def local():
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.decide_prompt, user, caller="lead-answer")
            found["local"] = (parse_decision(answer, self.h["strict_object"], question) if answer is not None else None, self.lead.gateway.chat_answered())

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.lead.gateway.respond(self.lead.ruled(self.decide_prompt), user)
        frontier = parse_decision(answer, self.h["strict_object"], question) if answer is not None else None
        thread.join(self.lead.settings.model_seconds + 5)
        local_found, by = found.get("local", (None, ""))
        if not self.lead.gateway.second_reading(by):
            # An answer from the local reading's family is one reading, not two (docs/lead.md, "One reading is not two"): not had.
            frontier = None
        if frontier is not None and local_found is not None and frontier["choice"] == local_found["choice"]:
            return frontier, True
        return None, frontier is not None and local_found is not None

    def decide(self, question: dict) -> str:
        """One question: the lead's word, recorded in the store; what the
        store said (`applied`, `no_basis`, `for_a_person`, or why not)."""
        seen = {"ticket": "", "files_asked": 0, "files_read": 0, "files": "", "comments": 0}
        basis: dict = {}
        if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why")):
            # Widening is judged on the question's own words here and on the chosen option once there is one,
            # never on an option nobody chose (one "skip the failing check" option sent #317 to a person).
            said = {"kind": "for_a_person", "refs": [], "why": FOR_A_PERSON, "choice": None}
        elif design_look(question) and self.decide_prompt and self.deciding() and not founders_only(question):
            # "Has a person looked at the art?": the design judge's, so VECTOR decides it, never a founder.
            said = {"kind": "no_basis", "refs": [], "why": NO_BASIS, "choice": None}
            seen = {"ticket": "", "files_asked": 0, "files_read": 0, "files": "", "comments": 0, "source": "design_look"}
        elif decision_line(question):
            # An allowed person wrote the answer on the ticket, by this question's Q-n and one of its
            # options: applied by the code, no model asked. The widening lines run on it after, too.
            line = decision_line(question)
            chosen = next(o for o in question.get("options") or [] if isinstance(o, dict) and o.get("id") == line["choice"])
            if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"),
                      chosen.get("label"), chosen.get("effect"), line["why"]):
                said = {"kind": "for_a_person", "refs": [], "why": FOR_A_PERSON, "choice": None}
            else:
                said = {"kind": "answer", "refs": [{"kind": "comment", "ref": line["comment"]["id"]}], "why": line["why"], "choice": line["choice"],
                        "via": "decision_line"}
            seen = {"ticket": "", "files_asked": 0, "files_read": 0, "files": "", "comments": len(question.get("comments") or []),
                    "source": "decision_line"}
        elif (settled := standing_answer(standing_mod.entries_of((self.lead.broker.feed() or {}).get("standing")), question)) is not None:
            # A standing decision settles it (docs/lead.md, "Standing decisions"): answered from it by code, the
            # decision named as the basis; a founder's is left to a person with the option it gives.
            said = settled
            seen = {"ticket": "", "files_asked": 0, "files_read": 0, "files": "", "comments": 0, "source": "standing"}
        else:
            basis = self.basis(question)
            self.records(question, basis)
            if question.get("files_retry") and not basis["files"] and basis.get("files_status", "").startswith("unavailable"):
                # Offered again only because the files could not be read, and they still cannot:
                # nothing new, so no model call and nothing recorded (asked again after the store's wait).
                self._files_checked[(question["request_id"], question.get("grounds"))] = self.clock()
                self.lead.log.say(event="lead_answer", result="skipped", kind="files_retry", files=basis.get("files_status"))
                return "skipped"
            said = self.read(question, basis) if (basis.get("ticket") or basis["files"] or basis.get("comments") or basis.get("records")) else {
                "kind": "no_basis", "refs": [], "why": NO_BASIS, "choice": None}
            seen = {"ticket": "yes" if basis.get("ticket") else "no", "files_asked": basis.get("asked", 0), "files_read": len(basis["files"]),
                    "files": basis.get("files_status", ""), "comments": len(basis.get("comments", {})), "records": len(basis.get("records", {})),
                    "source": "model"}
        if said["kind"] == "no_basis" and self.deciding() and not founders_only(question) and (self.decide_prompt or self.pick_now(question)):
            # Nothing on record settles it, and it is not a founder's: VECTOR decides it (two readings that agree);
            # for a clarify or direction question with the ghost's own pick, short of that, the pick goes ahead now.
            agreed, both = self.judge(question, basis) if self.decide_prompt else (None, False)
            now = self.pick_now(question) if agreed is None else None
            if now is not None:
                said = now
                self._sorting.pop(question["request_id"], None)
            elif agreed is not None:
                chosen = next(o for o in question.get("options") or [] if isinstance(o, dict) and o.get("id") == agreed["choice"])
                if widens(question.get("question"), question.get("scope"), question.get("detail"), question.get("why"), chosen.get("label"),
                          chosen.get("effect"), agreed["why"]):
                    said = {"kind": "for_a_person", "refs": [], "why": FOR_A_PERSON, "choice": None}
                else:
                    said = {"kind": "decided", "refs": [], "why": agreed["why"][:300], "choice": agreed["choice"]}
                    self._sorting.pop(question["request_id"], None)
            else:
                passes = self._sorting.get(question["request_id"], (0, 0.0))[0] + 1
                if passes >= SORT_PASSES:
                    said = {"kind": "for_a_person", "refs": [], "choice": None,
                            "why": "VECTOR's two readings disagreed twice on this one, so it is yours: the ghost's pick and its reason are on the card."}
                    self._sorting.pop(question["request_id"], None)
                else:
                    self._sorting[question["request_id"]] = (passes, self.clock())
                    said = {"kind": "sorting", "refs": [], "choice": None,
                            "why": "VECTOR is sorting this out: its two readings did not agree yet" + ("" if both else " (a reading could not be had)") + "."}
        if said["kind"] in ("no_basis", "sorting") or (said["kind"] == "for_a_person" and said.get("why") != FOR_A_PERSON and said.get("via") != "standing"):
            # Not decided (nothing on record, the readings did not agree, or they disagreed twice): past the company's
            # time, the ghost's own pick goes ahead, marked; never a founder's matter or a widening.
            going = self.ghosts_pick(question) if self.deciding() else None
            due = self.pick_due(question) if going is None and self.deciding() else None
            if going is not None:
                said = going
                self._sorting.pop(question["request_id"], None)
            elif due is not None:
                # Its pick may go ahead, but not yet: a final `no_basis` or "disagreed twice"
                # note now would be the last word, because the store does not offer such a note again on
                # the same grounds, and the pick's time would never be reached. So it stays "sorting",
                # read again after SORT_AGAIN_SECONDS, until VECTOR decides it or the pick goes ahead.
                passes = self._sorting.get(question["request_id"], (0, 0.0))[0]
                self._sorting[question["request_id"]] = (max(passes, 1), self.clock())
                said = {"kind": "sorting", "refs": [], "choice": None,
                        "why": "VECTOR is sorting this out; if it has not decided by "
                               + passtime.pacific(due, self.clock(), about="") + ", the ghost's own pick goes ahead."}
        body = {"schema": 1, "request_id": question["request_id"], "version": question.get("version"), "kind": said["kind"], "why": said["why"],
                "basis": said["refs"]}
        seen.update({f"model_{k}": v for k, v in (said.get("diag") or {}).items()})
        body["rules"] = RULES
        if said["kind"] != "answer" and isinstance(question.get("grounds"), int):
            body["grounds"] = question["grounds"]     # the store keeps the note only on these grounds
        if said["kind"] == "no_basis" and seen.get("files", "").startswith("unavailable"):
            body["retry"] = "files"     # offered again after the store's wait, in case the files can be read then
        if said["kind"] in ("answer", "decided"):
            body["choice"] = said["choice"]
        if said["kind"] == "sorting":
            body.pop("grounds", None)          # a sorting note never holds: the question is read again
        status, answer = self._store("POST", "/v1/questions/answer", body)
        result = (answer or {}).get("status") if status == 200 else f"store_{status}"
        if status in (200, 409) and said["kind"] != "sorting":
            self._said.add((question["request_id"], question.get("grounds"), RULES))
            # What the basis was, in counts and a reason, never a word of it.
            self.lead.log.append(event="lead_answer", time=self.h["utc"](self.clock()), request=question["request_id"],
                                 kind=said["via"] if said.get("via") in ("decision_line", "standing") else said["kind"],
                                 result=result, refs=len(said["refs"]), asked_at=question.get("asked_at"), grounds=question.get("grounds"), rules=RULES, **seen)
        self.lead.log.say(event="lead_answer", result=result, kind=said["via"] if said.get("via") in ("decision_line", "standing") else said["kind"],
                          refs=len(said["refs"]), **seen)
        return result

    def pass_once(self) -> int:
        done = 0
        for question in self.waiting()[:MAX_PER_PASS]:
            if self.decide(question) in ("applied", "no_basis", "for_a_person", "sorting"):
                done += 1
        return done

    def run(self, stop: threading.Event) -> None:
        delay = 5.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = POLL_SECONDS
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="lead_answer", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 600.0)
