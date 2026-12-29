"""Who the owner's lane is for (docs/lead.md, "The owner's lane"; policy.yml
`owner_lane:`).

The owner's own words, 2026-11-30, after a Needs you of thirteen items of
which he could act on one: "a lot of things that either I can't address or
don't have enough context or need way more information, or it shouldn't be my
call. Maybe you should just do it." So an item reaches him only for a
reserved reason, and then as exact steps:

    money       money or a purchase
    secret      a secret or a sign-in only his own account can give
    legal       legal terms
    arming      arming live trading, or the kill switch
    send        sending something in his name
    login       an act that physically needs his own login (policy.yml
                `owner_lane.logins`: the accounts only he holds)

Everything else is someone else's, and code says whose:

    a failed scheduled run   the system's: run again once, the doctor finds
                             the cause; the coordinator's when it keeps failing
    "try this and tell us"   a proof: it runs as the sandbox tester, the
                             coordinator's to run
    a proposal               the lead's: it accepts or declines with a reason
                             (the coordinator's when it is lab or engine work)
    a tracker item           the ghosts' queue: grooming reads it like any
                             item (decided 2026-12-01)
    anything else            the coordinator's (a stopped ticket)

An item filed as the owner's must say why nobody else can do it (a "why
you" line); one whose line is missing, or names no reserved reason, is
re-laned, with that said on the item. The keeper applies this every tick to
everything already in his lane (agentlib/keepplan.py `keep_lane_rule`).

Standard library only. No model: words are matched, not understood, and only
ever toward the reserved reasons the owner listed.
"""

from __future__ import annotations

import re

__all__ = ["RESERVED", "WORDS", "why_lines", "reserved_reason", "kind_of", "decide", "has_steps", "lane_words", "owners_by_words", "private_space"]

# Each reserved reason and how its words are recognised in a "why you" line
# (or, for a kind the policy reserves, the kind itself).
RESERVED = {
    "money": re.compile(r"\$\s?[0-9]|\b(?:purchas\w*|buy(?:ing)? (?:a|an|the|new|more|another)\b|subscri(?:be|ption)\w*|invoices?|billing|"
                        r"refunds?|payments?|pay (?:for|the|an?|our)\b|spend(?:ing)? (?:money|our)|pricing|prices?|bank)\b", re.I),
    "secret": re.compile(r"\b(?:passwords?|recovery codes?|two-factor|2fa|passkeys?|(?:your|his) own (?:secret|key|credential)s?|"
                         r"only your account can (?:give|grant|issue|create))\b", re.I),
    "legal": re.compile(r"\b(?:legal|lawyers?|contracts?|signatures?|terms of (?:service|use)|trademarks?|licen[cs]e terms|tax(?:es)?)\b", re.I),
    "arming": re.compile(r"\b(?:arm(?:s|ing|ed)?\b(?! ?chair)|live trading|real money|kill switch)", re.I),
    "send": re.compile(r"\b(?:in your name|on your behalf|from your (?:own )?(?:account|address|e-?mail))", re.I),
}
WORDS = {"money": "money or a purchase", "secret": "a secret or a sign-in only your own account can give", "legal": "legal terms",
         "arming": "arming live trading or the kill switch", "send": "sending something in your name",
         "login": "an act only your own login can do", "private": "opening something of your own private space"}
# Kinds policy.yml files that are reserved by what they are.
RESERVED_KINDS = {"money": "money", "budget-change": "money", "secret": "secret", "sign-in": "secret", "live-arm": "arming", "kill-switch": "arming",
                  "message-out": "send", "outward-switch": "send", "legal": "legal"}

_WHY = re.compile(r"[^.!?\n]*\b(?:only (?:you|your|the owner|an? (?:organi[sz]ation |account |workspace )?owner)|yours (?:because|to)|filed as yours|"
                  r"nobody else|no one else|why you)\b[^.!?\n]*[.!?]?", re.I)
_WHO_CAN = re.compile(r"(?im)^\s*(?:who can start it|why (?:only )?you)\s*[:.-]\s*(.+)$")
_PROOF = re.compile(r"^\s*(?:try|test|check|confirm)\b.*\b(?:your|on your)\b|\btell us\b|\b(?:answer|reply to) (?:one|a) ghost\b"
                    r"|\btry (?:it|this|live \w+) on your (?:phone|watch|computer|desktop)\b", re.I)
_STEPS = re.compile(r"(?m)^\s*(?:[1-9][.)]|step [1-9]\b)")
COORDINATOR_LABELS = ("lab", "infra", "security", "engine")


# A quoted span: a screen's label or a phrase cited ("Only you", “Only you”),
# never the item's own reason. Up to 80 characters on one line.
_QUOTED = re.compile(r'"[^"\n]{1,80}"|\u201c[^\u201d\n]{1,80}\u201d')


def why_lines(text: str) -> list:
    """The sentences of an item that say why only the owner can do it: its
    "Who can start it" or "Why you" line, and any sentence with "only you",
    "only your", "only the owner", "an organisation owner", "yours because",
    "filed as yours", "nobody else". A quoted span is a label or a citation,
    not the item's reason (1 Dec 2026: a feature naming its
    screen's "Only you" section, with the words it would show, landed in the
    owner's lane), so it is left out first."""
    text = _QUOTED.sub(" ", str(text or ""))
    out = [m.group(1).strip() for m in _WHO_CAN.finditer(text)]
    out += [m.group(0).strip() for m in _WHY.finditer(text)]
    return list(dict.fromkeys(line for line in out if line))


# What is the owner's alone: their personal lane, their own mail, their own machines.
_SPACE = (r"(?:(?:personal|private)[ -]lane|business-personal|personal (?:mail(?:box)?|e-?mails?|inbox|calendar|files|messages|space)"
          r"|(?:the owner|the founder|your|their)(?:'s|\u2019s)? (?:own )?(?:computer|workstation|laptop|desktop|phone|mail(?:box)?|e-?mails?|inbox|calendar"
          r"|home (?:folder|directory)|private (?:files|messages|chats?)))")
_WHO = r"(?:ghosts?|agents?|vector|the lead|(?:lab(?:'s|\u2019s)? )?reader|sessions?|the system|the engine|others|anyone|everyone)"
_OPENS = re.compile(rf"\b(?:let|allow|give|grant|open|connect)(?:s|ing)?\b[^.\n]{{0,60}}\b{_WHO}\b[^.\n]{{0,80}}\b{_SPACE}\b|"
                    rf"\b(?:open|unlock|expose|share)(?:s|ing)?\b[^.\n]{{0,60}}\b{_SPACE}\b[^.\n]{{0,60}}\b(?:to|for|with) (?:the |a |any )?{_WHO}\b", re.I)


def private_space(text: str) -> bool:
    """Would this open a private space of the owner's to ghosts or others (docs/lead.md, "The owner's lane")? Read in what it
    asks for, a sentence that gives access, never a word that only names the space. On 2026-12-26 the lead said yes to
    "Let ghosts read the personal lane's state", which its own text called "not the owner's to decide"."""
    return bool(_OPENS.search(_QUOTED.sub(" ", str(text or ""))))


def reserved_reason(lines: list, logins=(), kind: str = "") -> str:
    """The reserved reason these lines give ('' for none): a kind reserved
    by what it is, else the first reason a "why you" line names. `login`
    only for an account policy.yml lists as the owner's alone."""
    if kind in RESERVED_KINDS:
        return RESERVED_KINDS[kind]
    joined = "\n".join(lines)
    for reason, pattern in RESERVED.items():
        if pattern.search(joined):
            return reason
    for name in logins or ():
        if name and re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", joined, re.I):
            return "login"
    return ""


def kind_of(card: dict) -> str:
    """`failed_run`, `proof`, `proposal`, `stopped` or `item`."""
    if card.get("kind") == "failed_run" or card.get("source") == "schedule":
        return "failed_run"
    if _PROOF.search(str(card.get("title") or "")):
        return "proof"
    if card.get("lane_now") == "proposed" or card.get("intake"):
        return "proposal"
    if card.get("lane_now") == "needs_you" and card.get("source") == "github":
        return "stopped"
    return "item"


def has_steps(text: str) -> bool:
    """Does it already say what to do, step by step (numbered lines)?"""
    return len(_STEPS.findall(str(text or ""))) >= 2


def decide(card: dict, logins=(), lead_decides: bool = True) -> dict:
    """{lane: owner | lead | coordinator, reason (a reserved reason, or ''),
    kind, why (plain words, for the item and the ledger)} for one card in
    the owner's lane. `card`: {title, text, kind (policy's), labels,
    lane_now, source, intake, why (optional lines extracted from the original
    description before it was flattened or shortened)}."""
    kind = kind_of(card)
    if kind == "failed_run":
        return {"lane": "coordinator", "reason": "", "kind": kind,
                "why": "a failed scheduled run is the system's: it runs again once and the doctor finds the cause; the coordinator gets it only "
                       "if it keeps failing"}
    if kind == "proof":
        return {"lane": "coordinator", "reason": "", "kind": kind,
                "why": "trying it and reporting back is a proof, and proofs run as the sandbox tester, not as a card for the owner"}
    lines = card["why"] if "why" in card else why_lines(card.get("text") or "")
    reason = reserved_reason(lines, logins, str(card.get("kind") or "")) or ("private" if private_space(f"{card.get('title') or ''}\n{card.get('text') or ''}") else "")
    if reason:
        return {"lane": "owner", "reason": reason, "kind": kind, "why": f"only the owner can do it: {WORDS[reason]}"}
    said = f"its reason ({_clip(lines[0])}) is not one only the owner can give" if lines else "it does not say why only the owner can do it"
    if kind == "item" and card.get("source", "plane") == "plane":
        # An ordinary tracker item is the ghosts' (decided 2026-12-01): it
        # leaves every lane and grooming reads it like any item, which puts
        # it on the coordinator's lane only by a `waits-on:` line, a closed
        # path or a public item's private subject.
        return {"lane": "queue", "reason": "", "kind": kind, "why": said}
    # Everything that is not the founders' goes to VECTOR to decide (the
    # coordinator, 2026-12-02), lab and engine proposals included; a stopped
    # ticket is VECTOR's through its own moves (agentlib/unstick.py), and only
    # with the lead off does anything land on the coordinator here.
    lane = "lead" if kind == "proposal" and lead_decides else "coordinator"
    return {"lane": lane, "reason": "", "kind": kind, "why": said}


def owners_by_words(text: str, logins=(), kind: str = "") -> str:
    """For triage and grooming (docs/lead.md, "The owner's lane"): the
    reserved reason that makes a new item the owner's, '' for none. Words
    anywhere in a description are not enough: a feature that draws a
    "money" column, names its "pages contract", or answers "through the
    person's own sign-in" is code a ghost writes. Only a reserved kind, or a
    "why you" line (`why_lines`) that names a reserved reason, makes it his."""
    return reserved_reason(why_lines(text), logins, kind) or ("private" if private_space(text) else "")


def lane_words(decision: dict) -> str:
    """The one line the item gets when it leaves the owner's lane."""
    whom = {"lead": "the lead, who accepts or declines it with a reason (the owner sees it in his daily digest and can override it)",
            "coordinator": "the coordinator, who decides and acts",
            "queue": "the ghosts' queue, where the lead's grooming takes it like any item"}[decision["lane"]]
    return f"Moved out of the owner's lane to {whom}: {decision['why']}."


def _clip(text: str, most: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"
