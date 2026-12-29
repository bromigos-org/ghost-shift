"""VECTOR's seat labels, links, ranks and files tracker items through the company's
broker (docs/sessions.md, "The seat's tracker writes").

`POST /v1/t/{t}/seat/tracker` on the people's port, `{"schema": 1, "key",
"op", ...}`: VECTOR's seat in this company only (a member row with `seat:
vector` or `coordinator`); anyone else is told it is the seat's (403). The
store checks the item and holds the write in memory (seatqueue.SeatReads,
ids `stw_`), never in the database; the company's account broker takes it on
the writers' port as the relay writer (`GET /v1/seat/writes?wait=N`), makes
it through its own Plane or Linear client, keyed by the seat's key, and
posts how it went (`POST /v1/seat/writes/{id}/result`), which the seat's
request answers with.

The ops (the broker checks each again, by its own rules):

  label  {ref, label, reason?}            the tracker's label of that name (found, never made)
                                          put on the item, with a comment that says who and why
  link   {ref, url, reason?}              a GitHub issue or pull request linked to the item
                                          (Plane's link, Linear's attachment), with a comment
  priority {ref, priority, reason}        the item's own priority, never over one a person set (the
                                          broker reads whose it is, and the refusal says)
  file   {title, text, project?, labels?, accept?} a new item in the company's tracker, in the
                                          project named or the company's only one; `accept: true` is the
                                          seat's yes, given with the filing (`filing_gaps`)

An item (`ref`, `PROJECT-<n>`) is found in the store's tracker entries,
which say its tracker, project and the tracker's own id. Refused for an
owners-only item and one a founder question is open on: those stay the
founders'. `key` is the seat's 32-hex idempotency key: the broker writes
`seat/<key>`, so the same key again is the same write (`present`).

Every write is one line of the store's request log, `by: coordinator`, with the
op, the ref and the outcome: never a label, an address, a title or a word.
Standard library only.
"""

from __future__ import annotations

import re

from agentlib import guardwords

OPS = ("label", "link", "file", "priority")
PRIORITIES = ("urgent", "high", "medium", "low", "none")
FIELDS = {"label": {"ref", "label", "reason"}, "link": {"ref", "url", "reason"}, "file": {"title", "text", "project", "labels", "accept"},
          "priority": {"ref", "priority", "reason"}}
REQUIRED = {"label": {"ref", "label"}, "link": {"ref", "url"}, "file": {"title", "text"}, "priority": {"ref", "priority", "reason"}}
MAX_REASON = 300
MAX_TITLE = 200          # the broker's MAX_CREATE_TITLE_CHARS
MAX_TEXT = 8000          # agentlib/trackeritems.py MAX_TEXT_CHARS
MAX_LABELS = 5
WRITE_ID_PREFIX = "stw"
WRITE_ID_RE = re.compile(r"stw_[0-9a-f]{24}")
REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
PROJECT_RE = re.compile(r"[A-Z0-9]{1,12}")
# A tracker's label by name (the broker's _PLANE_LABEL_RE).
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,49}")
# A GitHub issue or pull request, and nothing else.
GITHUB_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})/(issues|pull)/([1-9][0-9]{0,8})")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
# A label that starts or holds work is the tick's and the founders' to put
# on (the broker's `start_label` and its triage lanes): never the seat's.
_RESERVED_LABEL_RE = re.compile(r"(?i).*ready|queued|needs-owner|needs-founder|for:(lead|coordinator)|moved|agent-filed|shipping:.*|kind:.*|this-first|not-now|suggested:.*")


def _line(value, low: int, high: int) -> bool:
    return isinstance(value, str) and low <= len(value.strip()) and len(value) <= high and "\n" not in value and "\r" not in value \
        and not _CONTROL_RE.search(value)


def reserved_label(name: str) -> bool:
    """A label the seat may not put on an item: one that starts a ghost, a
    triage lane, a founder's hand-off, or the system's own."""
    return bool(_RESERVED_LABEL_RE.fullmatch(name.strip()))


def check_write(data) -> dict | None:
    """The write the seat asked for, held to its shape: {op, key, ...its
    fields}; None for any other shape. A label the seat may not put on is
    refused by `reserved_label` after this, with its reason."""
    if not isinstance(data, dict) or data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        return None
    op = data.get("op")
    if op not in OPS:
        return None
    fields = set(data) - {"schema", "key", "op"}
    if fields - FIELDS[op] or not REQUIRED[op] <= fields or not (isinstance(data.get("key"), str) and _KEY_RE.fullmatch(data["key"])):
        return None
    out = {"op": op, "key": data["key"]}
    if "ref" in fields:
        if not (isinstance(data["ref"], str) and REF_RE.fullmatch(data["ref"])):
            return None
        out["ref"] = data["ref"]
    if "reason" in fields:
        if not _line(data["reason"], 0, MAX_REASON):
            return None
        out["reason"] = " ".join(data["reason"].split())
    if op == "label":
        if not (isinstance(data["label"], str) and LABEL_RE.fullmatch(data["label"])):
            return None
        out["label"] = data["label"]
    if op == "priority":
        if data["priority"] not in PRIORITIES or not out["reason"]:
            return None
        out["priority"] = data["priority"]
    if op == "link":
        if not (isinstance(data["url"], str) and GITHUB_URL_RE.fullmatch(data["url"])):
            return None
        out["url"] = data["url"]
    if op == "file":
        if not _line(data["title"], 1, MAX_TITLE) or not isinstance(data["text"], str) or not data["text"].strip() \
                or len(data["text"]) > MAX_TEXT or _CONTROL_RE.search(data["text"]):
            return None
        out.update(title=" ".join(data["title"].split()), text=data["text"].strip())
        if "project" in fields:
            if not (isinstance(data["project"], str) and PROJECT_RE.fullmatch(data["project"])):
                return None
            out["project"] = data["project"]
        labels = data.get("labels", [])
        if (not isinstance(labels, list) or len(labels) > MAX_LABELS or len(set(map(str, labels))) != len(labels)
                or not all(isinstance(name, str) and LABEL_RE.fullmatch(name) for name in labels)):
            return None
        out["labels"] = list(labels)
        if "accept" in fields:
            if not isinstance(data["accept"], bool):
                return None
            out["accept"] = data["accept"]
    return out


# "Done when" with words after it, on its line or the next one that has any.
_DONE_RE = re.compile(r"(?i)\bdone when\b[\s:.*_#-]*(?P<done>\w[^\n]*(?:\n(?!\s*\n)[^\n]+)*)")


def filing_gaps(asked: dict, repos) -> list[str]:
    """What would keep a ticket the seat files now from starting, each in one sentence the filer can act on; [] for none.
    `repos`: the `repo:` labels the company's open and closed tickets wear. The tick decides each of these again by the
    item itself (agentlib/groom.py): this only says it an hour earlier, to the one who can mend it."""
    gaps, repos = [], sorted(repos)
    named = [name for name in asked.get("labels") or [] if name.casefold().startswith("repo:")]
    listed = ", ".join(repos[:40]) or "none is used yet"
    if len(named) != 1:
        gaps.append(f"It needs {'one' if not named else 'only one'} `repo:` label, which says where the work is ({listed}).")
    elif named[0] not in repos:
        gaps.append(f"No ticket here has the label `{named[0]}` yet; the ones in use: {listed}.")
    text = asked["text"]
    done = _DONE_RE.search(text)
    if done is None:
        gaps.append('It needs a "Done when": what someone can check once it is finished.')
    files = sorted(set(guardwords.WORKFLOW.findall(f"{asked['title']}\n{text}")))
    if files:
        gaps.append(f"It names a workflow file ({', '.join(files[:3])}), which no ghost may change without a permission of its own.")
    held = guardwords.guard(asked["title"], guardwords.own_words(text), text, done["done"] if done else "")
    if held:
        gaps.append(f"By its words {held}: no ticket the system filed starts by itself for that. If it isn't what is asked, say it in other words; "
                    "if it is, it is the founders' to decide.")
    return gaps


# An owner's word on when an item goes (docs/sessions.md, "This first, not
# now"; broker.py `ORDER_WORDS`): an op of its own, never the seat's.
ORDERS = ("this-first", "not-now", "clear", "urgent", "high", "medium", "low", "none")


def check_order(data) -> dict | None:
    """{key, order, reason?} of `POST /v1/t/{t}/tickets/{ref}/order`; None for any other shape."""
    if (not isinstance(data, dict) or set(data) - {"schema", "key", "order", "reason", "device"} or data.get("schema") != 1 or isinstance(data.get("schema"), bool)
            or data.get("order") not in ORDERS or not (isinstance(data.get("key"), str) and _KEY_RE.fullmatch(data["key"]))
            or not _line(data.get("reason", ""), 0, MAX_REASON)):
        return None
    return {"key": data["key"], "order": data["order"], "reason": " ".join(data.get("reason", "").split())}


# "Take these first" in an owner's own words (docs/sessions.md, "Said in a channel"). A sentence is an order only when the
# whole of it is one, in one of these forms: what is said beside it ("not ACME-8", "and hold ACME-9", "if it is ready")
# makes it no order, and the lead's models read it. Better not read than read wrong.
_CARD = r"(?!GS-)[A-Z][A-Z0-9]{1,11}-[1-9][0-9]{0,8}(?![A-Za-z0-9-])"
_CARDS = rf"(?P<cards>{_CARD}(?: ?\([^()]{{1,200}}\))?(?:(?:, and|,| and| &) {_CARD}(?: ?\([^()]{{1,200}}\))?)*)"
_THESE = r"(?P<these>them|these|those|both|all of them|(?:these|those|the|all) (?:two|three|four|five|tickets)|it|this|that)"
_WHAT = rf"(?:{_CARDS}|{_THESE})"
_PLEASE = r"(?P<please>(?:please|can you|could you|would you|will you|ok|okay|vector)[,:]? )*"
_DO = r"(?:take|do|put|start|work on|pick|pick up|handle|move|bring|run|finish|tackle|bump|push)"
_FIRST = rf"(?:first|next|to the (?:front|top)|(?:before|ahead of) (?:the (?:rest|others?)|anything else|everything else|{_CARD}))"
# What may follow in the same sentence: courtesy, a time, a reason, and when the reader next has room. Never what must happen first.
# The reason comes once and last, outside the repeated part: "because" may hold anything, so repeated it could be split in endless ways.
_AFTER = (r"(?P<after>(?:,? (?:please|now|today|tonight|thanks|thank you"
          r"|when you (?:next )?(?:choose|pick|start)(?: (?:from the (?:backlog|list|pile)|what comes next|the next (?:one|ticket)|work|again))?|when you (?:next )?(?:can|have (?:room|time))"
          r"|once (?:github(?:['\u2019]s)?|the) (?:allowance|limit|quota) (?:is back|resets?|has reset|comes back|returns)(?: (?:at|around) [0-9:]+(?: ?[ap]m)?(?: pacific)?)?"
          r"))*(?:,? (?:because|since)\b[^?]*)?)")
_ORDER_FORMS = tuple((word, re.compile(rf"(?:{form}{_AFTER})(?P<asks>\?)?", re.I)) for word, form in (
    ("this-first", rf"{_PLEASE}{_DO} {_WHAT} {_FIRST}"),
    ("this-first", rf"{_PLEASE}prioriti[sz]e {_WHAT}"),
    ("this-first", rf"{_WHAT}(?::| goes?| go| should go| should be| comes?| must go)? (?:this )?first"),
    ("not-now", rf"{_PLEASE}(?:put|place) {_WHAT} on hold"),
    ("not-now", rf"{_PLEASE}(?:hold|park) {_WHAT}"),
    ("not-now", rf"{_PLEASE}leave {_WHAT} for later"),
    ("not-now", rf"{_WHAT}(?::| should wait,?)? not now"),
))
# Sentences: a line break alone ends none ("Don't" on the line above still counts), a blank line does.
_SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n\s*\n")
# In what follows the order, or beside a ticket's name in brackets, these change what is asked: then it is not read here.
_CHANGES = re.compile(rf"(?i)\b(?:and|but|also|then|except|only|not|don['\u2019]t|unless|if|until|after|approv\w*|agree\w*)\b|\b{_CARD}")
_CONDITION = re.compile(r"(?i)\b(?:only|unless|if|until|once|when|after|except|without|skip|leave|instead|other than|not)\b|n['\u2019]t\b")
# Anywhere else in the message, these may take the order back. After it, so may any sentence that speaks of "that", "it" or "them", but for "if one can't, say why".
_TAKEN_BACK = re.compile(r"(?i)\b(?:cancel\w*|never ?mind|scratch|actually|instead|ignore|forget|undo|second thoughts?|wait|hold|stop (?:it|them|that)|rather|mistake|wrong|back|do not|leave (?:it|them|that))\b"
                         r"|\bdon['\u2019]t\b|^no\b")
_OF_IT = re.compile(r"(?i)\b(?:that|this|it|they|them|these|those|order|plans?)\b")
_IF_ONE = re.compile(r"(?i)if (?:one|any|either|they|some)\b.*\b(?:say|tell)\b[^,]*")
_HOW_MANY = {"both": 2, "two": 2, "three": 3, "four": 4, "five": 5}
# A sentence beside the order that only tells: how it starts. Anything else may ask, and is read as a message of its own.
_TELLS = re.compile(r"(?i:(?:the|a|an|each|every|these|those|they|this|that|it|its|their|there|one|two|three|four|five|all|both|some|because|since|thanks|thank you)\b"
                    r"|if (?:one|any|either|they|some)\b.*\b(?:say|tell)\b)")
_WANTS = re.compile(rf"(?i:\b(?:need(?:s)? to|should|must|please|want|wants)\b|\?\s*$|\bneeds? (?!their\b|its\b|the results?\b|them\b|it\b))|:(?! {_CARD})")
_IS = re.compile(rf"{_CARD}(?:(?:, and|,| and) {_CARD})* (?:is|are|has|have|was|were)\b[^,:]*")
MAX_ORDER_TEXT = 4000     # characters; a longer message is not read for an order, the lead's models read it
MAX_SAID = 10            # tickets one message may order


def _pointed_at(word: str, named: list) -> list:
    """The tickets "them", "both" or "it" points back at: those of the nearest sentence before that names any, when as many as the word says
    and that sentence says them as one list ("7 and 8, excluding 9" is none), leaves none out and sets no condition."""
    listed = re.search(_CARDS, named[-1][0]) if named else None
    if listed is None or _CONDITION.search(named[-1][0]) or set(re.findall(_CARD, re.sub(r"\([^()]*\)", "", listed["cards"]))) != set(named[-1][1]):
        return []
    refs, word = named[-1][1], word.casefold()
    count = next((n for name, n in _HOW_MANY.items() if name in word.split()), None)
    fits = len(refs) == 1 if word in ("it", "this", "that") else len(refs) == count if count else len(refs) > 1
    return refs if fits else []


def said_order(text) -> dict | None:
    """{order, refs, rest, told} of a message whose words say that tickets it names go first (`this-first`) or wait (`not-now`), else None.
    `rest`: what else it may ask, as written, '' for nothing; `told`: the rest only tells. At most one order a message."""
    if not isinstance(text, str) or len(text) > MAX_ORDER_TEXT:
        return None
    parts = [" ".join(part.split()) for part in _SENTENCES.split(text) if part.strip()]
    named, found = [], None
    for at, part in enumerate(parts):
        for word, form in _ORDER_FORMS:
            said = form.fullmatch(part.rstrip(".!;"))
            if (said is None or said["asks"] and not said.groupdict().get("please") or _CHANGES.search(said["after"])
                    or any(_CONDITION.search(aside) for aside in re.findall(r"\(([^()]*)\)", part))):
                continue
            if found is not None:
                return None                      # two orders: a reader's to tell apart
            refs = re.findall(_CARD, re.sub(r"\([^()]*\)", "", said["cards"])) if said["cards"] else _pointed_at(said["these"], named)
            if refs and all(ref == ref.upper() for ref in refs):
                found = (at, word, list(dict.fromkeys(refs)))
            break
        here = list(dict.fromkeys(re.findall(rf"(?<![A-Za-z0-9-]){_CARD}", part)))
        if here:
            named.append((part, here))
    if found is None:
        return None
    def tells(part):
        ours = set(re.findall(_CARD, part)) <= set(found[2])
        return ours and not _WANTS.search(part) and bool(_TELLS.match(part) or _IS.fullmatch(part))

    at, _word, refs = found
    before, after = parts[:at], parts[at + 1:]
    if (any(_TAKEN_BACK.search(part) for part in before + after) or any(ref in part for part in after for ref in refs)
            or any(_OF_IT.search(part) and not _IF_ONE.fullmatch(part.rstrip(".!")) for part in after)):
        return None
    rest = before + after
    more = not all(tells(part) for part in rest)
    return {"order": found[1], "refs": found[2], "rest": "\n".join(rest) if more else "", "told": bool(rest) and not more}


def labels_of(asked: dict) -> list:
    """Every label the write would put on an item."""
    return [asked["label"]] if asked["op"] == "label" else list(asked.get("labels") or [])


def github_ref(url: str) -> str:
    """`org/repo#12` for a GitHub issue's or pull request's address."""
    match = GITHUB_URL_RE.fullmatch(url)
    return f"{match.group(1)}/{match.group(2)}#{match.group(4)}" if match else url


def check_result(data) -> dict | None:
    """The broker's answer to one write: {status: ok, data} or {status: refused | failed, why}."""
    if not isinstance(data, dict) or data.get("status") not in ("ok", "refused", "failed"):
        return None
    if data["status"] == "ok":
        result = data.get("data")
        if set(data) != {"status", "data"} or not isinstance(result, dict) or len(result) > 12:
            return None
        if not all(isinstance(k, str) and len(k) <= 40 and (v is None or isinstance(v, (bool, int)) or (isinstance(v, str) and len(v) <= 500))
                   for k, v in result.items()):
            return None
        return {"status": "ok", "data": dict(result)}
    why = data.get("why")
    if set(data) - {"status", "why"} or not isinstance(why, str) or not why.strip() or len(why) > 200:
        return None
    return {"status": data["status"], "why": " ".join(why.split())}


MAX_RESULT_BYTES = 16 * 1024
