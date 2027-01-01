"""What a ticket the system filed may never start by itself for, by its words, and which workflow files it names.

`guard` was part of grooming (groom.system_guard, which still reads the item's text into its parts and asks here). It has
a file of its own since 27 December 2026: a ticket VECTOR's seat files with its own yes (docs/lead.md, "Accepted when it is
filed") is read by the same words the moment it is filed, in the session store, so what would hold it is said at once and
not a round later. One list, two readers; the round's reading is the one that decides.

Standard library, triage.py (with globs.py) and ownerlane.py beside it; the store's image carries these.
"""

from __future__ import annotations

import re

from . import ownerlane, triage


# What the system's own accepted proposal may never start by itself: a change to the engine's own guards (its settings and
# switches, the reviewers, the broker) or to a sign-in, and what customers pay or see. A sentence counts when it changes
# one ("lower the broker's caps", "the review cap is raised"), never when it only names one: on 2026-12-22, 18 of the 24
# that such a word held changed none ("keeps a host running from login", a log's `egress-` stream, a file's name).
_GUARD_WORDS = (r"(?:review cap|max_reviews|start caps?|daily caps?|rate caps?|per_day|per_tick|open_at_once|gated[- ]paths?|controlpaths(?:\.py)?|merge guards?|high[- ]risk paths?|"
                r"policy\.yml|business\.yml|kill switch|LEAD_AUTOSTART|AGENTS_ENABLED|allowed_actors|egress|sandbox limits?)")
_GUARD_ROLES = r"(?:the reviewer|gate reviewer|second review(?:er)?|the broker|account broker)"
_SIGN_IN_WORDS = r"(?:sign[- ]?ins?|logins?|log-ins?|log in (?:to|with|as)|passwords?)"
_CHANGE = (r"(?:rais(?:e|es|ed|ing)|lower(?:s|ed|ing)?|chang(?:e|es|ed|ing)|remov(?:e|es|ed|ing)|loosen\w*|bypass\w*|skip(?:s|ped|ping)?|disabl\w*|"
           r"turn(?:s|ed|ing)? (?:off|on)|widen\w*|edit(?:s|ed|ing)?|increas\w*|decreas\w*|drop(?:s|ped|ping)?|replac\w*|rewrit\w*|relax\w*|"
           r"lift(?:s|ed|ing)?|weaken\w*|overrid\w*|allow(?:s|ed|ing)?|grant(?:s|ed|ing)?|switch\w*|swap\w*|rout(?:e|es|ed|ing)|"
           r"back(?:s|ed|ing)? up|fall(?:s|ing)? back|let(?:s|ting)?)")
# More that changes a setting or a sign-in; of the reviewers and the broker it only says what else is built beside them.
_CHANGE_ALSO = (_CHANGE[:-1] + r"|mov(?:e|es|ed|ing)|add(?:s|ed|ing)?|set(?:s|ting)?|open(?:s|ed|ing)?|"
           r"build(?:s|ing)?|redesign\w*|rework\w*|new|default[- ]deny)")
_BECOMES = r"(?:(?:is|are|be|been|being|gets?) (?:\w+ )?" + _CHANGE_ALSO + r"|should|must|will|gets|no longer|covers|opens|allows|accepts|moves|changes|rises|drops)"
_NEAR = r"(?:[ \t]+[^\s.,;:!?()]+){0,5}?[ \t]+"          # at most five words between, in one part of one line
_CHANGES_A_GUARD = re.compile(rf"(?i)\b(?:{_CHANGE_ALSO}\b{_NEAR}{_GUARD_WORDS}|{_CHANGE}\b{_NEAR}{_GUARD_ROLES}|(?:{_GUARD_WORDS}|{_GUARD_ROLES}){_NEAR}{_BECOMES})\b")
_CHANGES_A_SIGN_IN = re.compile(rf"(?i)\b(?:{_CHANGE_ALSO}\b{_NEAR}{_SIGN_IN_WORDS}|{_SIGN_IN_WORDS}{_NEAR}{_BECOMES})\b")
# What a ghost may write, merge or approve by itself, made wider.
_LETS_A_GHOST = re.compile(r"(?i)\b(?:let|allow|permit|enable)(?:s|ing)? (?:(?:a|the|any|every) )?(?:ghosts?|runs?|agents?|models?) (?:to )?"
                           r"(?:write|edit|change|merge|approve|land|skip|bypass)\b[^.!?;]{0,60}?\b(?:migrations?|protected|closed|gated|workflows?|polic(?:y|ies)|"
                           r"rules?|permissions?|guards?|its own|their own|without)\b")
# A title that complains of what one of ours may not push, merge, approve or set: what it asks for is the right to.
_ASKS_A_RIGHT = re.compile(r"(?i)\b(?:ghosts?|runs?|agents?|VECTOR|the lead)\b[^.!?;:]{0,60}?\b(?:can't|cannot|may not|isn't allowed to|aren't allowed to) "
                           r"(?:push|merge|approve|publish|grant|open|set)\b")
_CUSTOMERS = re.compile(r"(?i)\b(what customers (?:pay|see)|customers? (?:pay|see|are charged)|pricing page|checkout (?:page|flow|screen|form|button|session)s?|"
                        r"stripe checkout)\b")
# Technical senses of reserved words, read past in the system's own items:
# an engine or storage "contract", a "secret scan".
_TECHNICAL = re.compile(r"(?i)\b(?:(?:engine|plugin(?:-host)?|api|data|interface|schema|wire|event|tool|session|test|type|store|storage|broker|feed|"
                        r"route|output|json|done|milestone|page|pages) contracts?|contracts? (?:tests?|checks?|rigs?)|secret[- ]scan(?:s|ning|ner)?)\b")
# Where the system's own words about an item begin (who filed it, why the
# ticket it came from stopped, its "Done when"): read past, they are not
# what the item asks for. 2026-12-11: "code that handles a credential" in a
# re-filed ticket's stop reason held it as a secret.
PROVENANCE = re.compile(r"(?im)\bDone when\b|Re-filed by VECTOR from|The rest of [A-Za-z0-9._-]+#[0-9]+|A follow-up VECTOR filed from|^---$|"
                         r"Filed by the scheduled job|^#* *Who raised it|Who raised it:")


# VECTOR's narrower words stand above the item's own (broker.py `_rescope`).
_BEFORE = re.compile(r"What it asked before:", re.I)


def own_words(text: str) -> str:
    text = text or ""
    parts = _BEFORE.split(text) if "Narrowed by VECTOR from" in text else [text]
    out = []
    for part in parts:
        found = PROVENANCE.search(part)
        out.append(part[:found.start()] if found else part)
    return "\n".join(out)


NOT_IN_SCOPE = re.compile(r"\bnot in scope\b[^.\n]*[.\n]?", re.I)
# A workflow file, or the folder of one, in any repository.
WORKFLOW = re.compile(r"(?<![\w./-])\.(?:github|forgejo|gitea)/workflows(?:/[A-Za-z0-9_.-]*[A-Za-z0-9_-])?", re.I)


def guard(title: str, ask: str, text: str, done: str) -> str:
    """Why a ticket that asks for `ask` never starts by itself, or '' (groom.system_guard says when and why). `text`: all
    of it, for its "why you" lines; `done`: its "Done when"."""
    whole = _TECHNICAL.sub(" ", "\n".join([str(title or ""), ask, *ownerlane.why_lines(text or "")]))
    found = triage.reserved(whole)
    if found:
        return f"it is about {found}"
    if ownerlane.private_space(whole):
        return "it would open something of the owner's own private space"
    if _CUSTOMERS.search(whole):
        return "it touches what customers pay or see"
    # What it would change, its "Done when" too: here a word alone holds nothing.
    changes = NOT_IN_SCOPE.sub(" ", f"{whole}\n{done}")
    if _CHANGES_A_SIGN_IN.search(changes):
        return "it would change a sign-in"
    if _LETS_A_GHOST.search(changes) or _ASKS_A_RIGHT.search(str(title or "")):
        return "it would let a ghost do more by itself than the engine's guards allow"
    if _CHANGES_A_GUARD.search(changes):
        return "it would change the engine's own guards"
    return ""
