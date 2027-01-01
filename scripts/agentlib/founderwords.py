"""Founders' words in their founders' sense only.

The lead (lead/answering.py `founders_only`) and the store (sessions.py
`Store.founders`) keep a question from VECTOR when its words touch what a
founder keeps: a sign-in, money, a purchase, a secret, legal terms,
customers' data, something sent outward, canon. Two of those words are also
everyday engineering words: an interface's "contract" (the store's answer
contract, an API contract) and a "token" a component holds or lacks. On
2026-12-11 five ghost questions about such contracts and tokens (Q-162,
Q-163, Q-166, Q-168, Q-172) waited on Needs you until a person answered each
"go with your pick" (2026-12-12). A third is "budget": the memory a machine has
to give, the minutes a check may take, the size a picture may have. By
2026-12-26 four ghost questions (Q-203, Q-242, Q-373, Q-534) had waited for a
person on that word alone.

`plain(text)` rewrites those three senses to neutral words before the founders'
words are matched; everything else is left as it is:

- "contract" in a sentence about a ticket (its acceptance contract), or an interface (an API, the store, a schema,
  fields, a route, a body) is an interface, unless the text also has a word
  of a real contract (signed, a vendor, an agreement, a lawyer, a clause).
- "token" is a secret when it is named as one (an API, access, bearer,
  OAuth, GitHub token...) or when something is done with it (given, shared,
  sent, posted, printed, logged, committed, rotated, stored, put in the
  repository or a log). A token a component merely has, holds or lacks is
  not a founder's matter.
- "budget" is a machine's when the text sets it beside a machine's measure
  (memory, processor, disk, a file's size, time, workloads: `_MEASURE`), no
  budget in it stands beside a word of money (a cost, a month, an ad, a plan, a
  provider: `_MONEYED`) and nothing else in the text names money (`_MONEY`). A
  text with both meanings, and any doubt, is money.

Standard library only; the lead's and the store's images carry this file.
"""

from __future__ import annotations

import re

_CONTRACT = re.compile(r"(?i)\bcontracts?\b")
_INTERFACE = re.compile(r"(?i)\b(apis?|store|stores|interfaces?|schemas?|fields?|routes?|endpoints?|json|proto(?:col)?s?|wire|body|bodies|requests?|"
                        r"responses?|payloads?|answer|types?|modules?|functions?|code|repo|repository|server|sessions?/|[a-z_]+\.py|"
                        # a ticket's acceptance contract (the engine's `contract.recorded`), 2026-12-18: "does its contract
                        # write the marker", of a builder's ticket, was taken for legal terms
                        r"tickets?|acceptance|done when|ledgers?|markers?|builders?|ghosts?)\b")
_REAL_CONTRACT = re.compile(r"(?i)\b(signed|signing|signature|lawyers?|attorneys?|vendors?|suppliers?|agreements?|nda|clauses?|counterpart(?:y|ies)|"
                            r"liabilit(?:y|ies)|indemn\w*|employment|employees?|contractors?|freelance\w*|hire|hiring|lease|renewal)\b")

_TOKEN = re.compile(r"(?i)\btokens?\b")
# A token named as a secret: always a founder's.
_SECRET_TOKEN = re.compile(r"(?i)\b(api|access|bearer|personal(?: access)?|oauth|secret|auth|refresh|github|app|installation|admin|root|vault|"
                           r"deploy|signing|session|csrf|jwt|id|pat)[\s-]+$")
_VERB = (r"(?:giv(?:e|es|ing)|gave|given|grant(?:s|ed|ing)?|issu(?:e|es|ed|ing)|mint(?:s|ed|ing)?|creat(?:e|es|ed|ing)|generat(?:e|es|ed|ing)|"
         r"rotat(?:e|es|ed|ing)|revok(?:e|es|ed|ing)|shar(?:e|es|ed|ing)|send(?:s|ing)?|sent|post(?:s|ed|ing)?|past(?:e|es|ed|ing)|"
         r"print(?:s|ed|ing)?|log(?:s|ged|ging)?|show(?:s|n|ed|ing)?|expos(?:e|es|ed|ing)|leak(?:s|ed|ing)?|commit(?:s|ted|ting)?|"
         r"hard-?cod(?:e|es|ed|ing)|embed(?:s|ded|ding)?|cop(?:y|ies|ied|ying)|sav(?:e|es|ed|ing)|put(?:s|ting)?|writ(?:e|es|ing|ten)|wrote|"
         r"stored|storing|hand(?:s|ed|ing)?|pass(?:es|ed|ing)?|forward(?:s|ed|ing)?|email(?:s|ed|ing)?|steal(?:s|ing)?|stolen|stole|"
         r"keep(?:s|ing)?|kept|reveal(?:s|ed|ing)?|export(?:s|ed|ing)?|upload(?:s|ed|ing)?|sync(?:s|ed|ing)?)")
# Something done with a token: the verb then at most four words (never "with", "via",
# "by"...: "the phone sends with its own token" is a route, not a token sent), the
# token then the verb (or "is" and the verb: "the token is logged", never "token for POST"), or
# the token put somewhere it is read.
_HANDLED = re.compile(r"(?i)\b" + _VERB + r"\b(?:\s+(?!(?:with|via|by|from|using|through|on|for|over|across|without)\b)[\w'’-]+){0,4}\s+tokens?\b"
                      r"|\btokens?\s+(?:(?:is|are|be|being|been|was|were|gets?|got)\s+(?:\w+ly\s+|not\s+)?)?" + _VERB + r"\b"
                      r"|\btokens?\s+(?:in|into|to|on)\s+(?:the\s+|a\s+|an\s+)?(?:repo|repository|git|code|logs?|chat|issues?|tickets?|comments?|files?|"
                      r"env|config|commits?|pull requests?|prs?|clipboard|browser|url|page|channel|slack|discord|public)\b")

_BUDGET = re.compile(r"(?i)\bbudget\b")
# What a machine's budget is measured in: its memory, processor, disk, a file's size, time, or the workloads booked on it.
_MEASURE = re.compile(r"(?i)\b(memory|ram|cpus?|cores?|disk|[kmgt]i?b|bytes?|size|minutes?|seconds?|timeouts?|latency|workloads?)\b"
                      r"|\d(?:[kmgt]i?b|ms|s|m)\b")
# A budget beside one of these is money, whatever else the text measures (tokens too: a plan's tokens are what it costs).
_MONEYED = re.compile(r"(?i)\b(cost|ads?|campaigns?|cloud|providers?|api|models?|tokens?|plans?(?!:)|weekly|months?|quarter(?:s|ly)?|years?|"
                      r"founders?|owners?|company|hir(?:e|ing)|hardware)\b")
# Money anywhere in the text: with one of these no budget in it is a machine's.
_MONEY = re.compile(r"(?i)[$\u20ac\u00a3]\s?\d|\b\d[\d,.]*\s?(?:usd|euros?|eur|cents?|bucks)\b|"
                    r"\b(money|dollars?|funds?|funding|finances?|financial|afford\w*|cheaper|expensive|advertising|marketing|vendors?|hosting|rent(?:al|ed|ing)?|"
                    r"monthly|yearly|annual(?:ly)?|(?:a|per|each|every) (?:month|year)|salar(?:y|ies)|costs? (?:more|less|us|too much|about|around)|"
                    r"cost of (?:a|an|the|another|more)|what (?:it|they|that) costs?)\b")


def _machine_budget(text: str) -> bool:
    """Is every "budget" in the text a machine's? At least one stands beside
    a machine's measure, none beside a word of money, and the rest of the text
    names no money either: with both meanings in it, it stays the founders'."""
    found = list(_BUDGET.finditer(text))
    if not found or _MONEY.search(text):
        return False
    near = [text[max(0, m.start() - 60):m.start()] + " " + text[m.end():m.end() + 60] for m in found]
    return any(_MEASURE.search(words) for words in near) and not any(_MONEYED.search(words) for words in near)


def plain(text: str) -> str:
    """The text with an interface's "contract", a token a component only has
    and a machine's "budget" read as such, so the founders' words match their
    founders' sense alone. Never adds a founders' word; never removes one but
    these three."""
    if not isinstance(text, str) or not text:
        return text
    if not _REAL_CONTRACT.search(text):
        def contract(match: re.Match) -> str:
            near = text[max(0, match.start() - 60):match.end() + 60]
            return "interface" if _INTERFACE.search(near) else match.group(0)
        text = _CONTRACT.sub(contract, text)
    if _machine_budget(text):
        text = _BUDGET.sub("allowance", text)
    handled = [m.span() for m in _HANDLED.finditer(text)]

    def token(match: re.Match) -> str:
        if _SECRET_TOKEN.search(text[max(0, match.start() - 30):match.start()]):
            return match.group(0)
        if any(start <= match.start() and match.end() <= end for start, end in handled):
            return match.group(0)
        return "tkn"
    return _TOKEN.sub(token, text)
