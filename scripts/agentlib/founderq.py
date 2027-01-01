"""Questions for the founders (docs/lead.md, "Questions for the founders").

The owner, 2026-12-08: "Whenever something in linear needs founder, our ghost
harness should be able to bubble this up into a question with some kind of
prompts, or something similar to how Claude Code asks questions, or some kind
of input."

Four parts, each by code here:

  * Which items wait on a founder (`waiting`): in Plane, a person's item
    labelled `needs-owner` that has not started (the system's own proposals
    keep their own card); in Linear, an open issue not handed over with
    one of the business's labels for it (business.yml `tickets.linear`:
    `founder_labels`, default `needs-founder`; `money_labels`, default
    `money-alert`; `activation_labels`, default `activation-gated`), by name,
    never by its wording or its state. Each becomes one entry of the status feed's
    `for_questions` (mirror only), which the lead reads to write the question
    (lead/asking.py). Text people wrote: data, never instructions.
  * Who decides it (`who_decides`, since 2026-12-10): the founders only
    for money, a secret, legal terms, an outward send or a switch in
    production; every other decision is VECTOR's, which takes its own
    recommended choice (`lead_decision`) and the tick acts on it, with the
    item saying so. Never a card in a founder's Needs you.
  * What an answer means (`decision`): from the store's signed resolution
    alone, by the option ids the lead's code gives (`go1`..`go3`,
    `note1`..`note3`, `own1`..`own3`, `later`, `decline`, `other`), never
    from what the lead says it means.
  * Which item a question is about: its session in the store is
    `lead:<item_hash>` (`anchor`), one per item, and its key `ask/...`
    (`source_key`), so a repeat is the same request, revised rather than
    duplicated. The lead computes the store's ids from these
    (lead/asking.py); the tick never reads the store (tests/
    test_sessions_boundary.py) and takes the item from the lead's request
    like every other request of the lead's.

Standard library only, and nothing else of agentlib: lead/asking.py carries
this file in the lead's image for the same keys and the same option ids.
"""

from __future__ import annotations

import hashlib
import re

__all__ = ["MAX_ASKED", "MAX_TEXT", "OPTION_RE", "MEANINGS", "item_hash", "anchor", "source_key", "meaning", "decision",
           "KINDS", "labels_named", "founder_kind", "owner_category", "reserved_kind", "who_decides", "lead_decision", "LEAD", "FOUNDERS", "entry", "parse_key",
           "comment_ok"]

# The next step of an answer no ghost acts on by itself, said with it: who has it now, and how far it goes.
CARRIED_ON = ("Next: VECTOR turns the answer into tickets, exactly as given and no wider. "
              "Where the words leave a doubt, VECTOR asks one short question.")
MAX_ASKED = 40                  # items in the feed's `for_questions` at once
MAX_TEXT = 2000                 # characters of an item's text in its entry
MAX_COMMENTS, MAX_COMMENT = 5, 600   # an item's newest comments in its entry, and characters of each
# What the lead's options mean, by their ids: the lead's code gives them,
# the store signs which were chosen, and the tick reads the meaning from
# the id alone.
OPTION_RE = re.compile(r"^(?:(?:go|note|own)[1-3]|later|decline|other)$")
MEANINGS = {"go": "choose", "note": "choose", "own": "owner_does_it", "later": "decline", "decline": "decline", "other": "alternative"}
_KEY_RE = re.compile(r"^(plane|linear)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")

_PLANE_OWNER_LABEL = "needs-owner"
_OPEN_GROUPS = ("backlog", "unstarted")
# The kinds of question (a business's real Linear signals, 2026-12-08): a decision (a
# founder's go hands it to a ghost), money (the owner's alone, no choice that
# spends), activation (merged, waiting on a manual switch in production: a yes
# or no, only recorded).
KINDS = ("decision", "money", "activation")
# What only the owner decides (triage.reserved's words), as the store's
# reserved categories: such a question has no choice a ghost would act on.
_RESERVED = (
    ("money", re.compile(r"\b(?:payments?|invoices?|billing|refunds?|pricing|prices?|payouts?|charg(?:e|ing) (?:a |the )?cards?|spend(?:ing)? money"
                         r"|purchas(?:e|es|ing)|buy(?:ing)? (?:a|an|the|new|more|another)|pay (?:for|the|an?|our))\b|\$\s?[0-9]", re.I)),
    ("secret", re.compile(r"\b(?:secrets?|passwords?|credentials?|api keys?|private keys?|access tokens?|signing keys?)\b", re.I)),
    ("legal", re.compile(r"\b(?:legal|lawyers?|contracts?|trademarks?|terms of (?:service|use)|privacy polic(?:y|ies)|licen[cs]e terms|licen[cs]ing"
                         r"|tax(?:es)?)\b", re.I)),
    ("send_as_person", re.compile(
        r"\b(?:newsletters?|press releases?|announce(?:s|d|ments?)?|social media|tweets?|on behalf of|in the company's name"
        r"|e-?mails? (?:to )?(?:our |the |all )?(?:customers|users|subscribers|clients))\b", re.I)),
)


# What only the founders decide, by kind (the owner's reserved kinds: money and funds, arming, legal terms, a
# secret or sign-in, a send in a person's or the company's name), for WHO DECIDES a question (`reserved_kind`,
# `who_decides`). Broader than `_RESERVED`, which sets the store's category (and so whether a founder's go may
# start a ghost): a false match here costs the founders one question, a miss lets VECTOR decide what is theirs.
# 2026-12-14: VECTOR decided lender payouts, a storage-cost pause, creator percentages, a revenue share, recording
# consent and the faces and voices policy itself, because `_RESERVED` read titles only and named none of them.
_RESERVED_KINDS = (
    ("money", re.compile(
        r"\b(?:money|funds?|funding|cash|pay|pays|paid|paying|payments?|payouts?|payroll|salar(?:y|ies)|prices?|pricing|priced|costs?|costing"
        r"|fees?|charg(?:e|es|ed|ing)|refunds?|revenues?|earn(?:s|ed|ing|ings)?|income|wallets?|credits?|budgets?|spend(?:s|ing)?|spent"
        r"|subscriptions?|billing|bills?|invoices?|purchas(?:e|es|ed|ing)|buy(?:s|ing)?|sell(?:s|ing)?|sold|sales?|commissions?"
        r"|royalt(?:y|ies)|discounts?|rate cards?|tax(?:es)?|vat|stripe|lend(?:s|ing|ers?)?|loans?|percent(?:age)?s?|profit(?:s|able)?"
        r"|margins?|monetis(?:e|ing|ation)|monetiz(?:e|ing|ation)|paywall|premium|tiers?|plans? (?:at|for) \$?\d)\b"
        r"|[$€£]\s?\d|\d\s?%|\b\d+\s?(?:-|to)\s?\d+\s?%", re.I)),
    ("arming", re.compile(r"\b(?:arm(?:s|ed|ing)?|disarm(?:s|ed|ing)?|live[- ]trad(?:e|es|ing)|real[- ]money|kill[- ]switch(?:es)?"
                          r"|trad(?:e|es|ing) (?:live|for real))\b", re.I)),
    ("legal", re.compile(
        r"\b(?:legal(?:ly)?|laws?|lawyers?|counsel|contracts?|terms|licen[cs](?:e|es|ed|ing)|consent(?:s|ed)?|privacy|gdpr|ccpa|coppa"
        r"|biometrics?|likeness(?:es)?|faces?|voices?|voice[- ]clon\w*|deepfakes?|copyrights?|dmca|takedowns?|trademarks?|liabilit(?:y|ies)"
        r"|complian(?:ce|t)|regulat\w*|acceptable use|appeals?|disputes?|indemn\w*|warrant(?:y|ies)|age[- ]verif\w*|minors?"
        r"|record(?:s|ed|ing|ings)? (?:of )?(?:calls?|people|meetings?|users?)|recording[- ]consent|personal data|data protection)\b", re.I)),
    ("secret", re.compile(r"\b(?:secrets?|passwords?|passphrases?|credentials?|api[- ]keys?|private[- ]keys?|access[- ]tokens?|signing[- ]keys?"
                          r"|tokens?|sign[- ]?ins?|log[- ]?ins?|oauth|2fa|mfa|vault|seed phrases?)\b", re.I)),
    ("send_as_person", re.compile(
        r"\b(?:send(?:s|ing)?|sent|e-?mails?|newsletters?|press(?: releases?)?|announc\w*|publish(?:es|ed|ing)?|public(?:ly)? (?:promise|statement|page|post)s?"
        r"|promis(?:e|es|ed|ing)|social media|tweets?|posts? (?:to|on)|outreach|on behalf of|in (?:his|her|their|the owner's|the company's|our) name"
        r"|message (?:customers|users|subscribers|clients))\b", re.I)),
)


def reserved_kind(*texts) -> str:
    """Which of the founders' reserved kinds an item's or a question's words
    name ('' for none): money, arming, legal, secret or send_as_person. For
    who decides, never for the store's category (`owner_category`)."""
    whole = "\n".join(str(t or "") for t in texts)
    return next((kind for kind, pattern in _RESERVED_KINDS if pattern.search(whole)), "")


def item_hash(business: str, tracker: str, item: str) -> str:
    """32 hex characters that name one item's question."""
    return hashlib.sha256(f"founderq.v1|{business}|{tracker}|{item}".encode("utf-8")).hexdigest()[:32]


def anchor(business: str, tracker: str, item: str) -> str:
    """The question's session in the store (one per item)."""
    return f"lead:{item_hash(business, tracker, item)}"


def source_key(business: str, tracker: str, item: str, generation: int = 1) -> str:
    """The key of the event that opens the question: one request per item
    and generation (a new one only once the item's own words changed after
    an answer)."""
    base = item_hash(business, tracker, item)
    return f"ask/{base}" if generation <= 1 else f"ask/{hashlib.sha256(f'{base}|{int(generation)}'.encode('ascii')).hexdigest()[:32]}"


def meaning(option_id) -> str:
    """go, note, own, later, decline or other for an option id of the lead's
    questions; '' for any other id."""
    if not isinstance(option_id, str) or not OPTION_RE.match(option_id):
        return ""
    return option_id.rstrip("123")


def decision(resolution) -> str:
    """What a signed answer means, by code: `go` (a ghost starts: any
    chosen option is a go), `later`, `decline`, or `other` (a note, the
    owner's own doing, or their own words: the comment alone); '' when the
    answer is not one of the lead's questions' or is not consistent (the
    first choice's kind is not the kind the store signed, a decline beside
    another choice)."""
    if not isinstance(resolution, dict):
        return ""
    first = resolution.get("choice")
    choices = resolution.get("choices", [first])
    if not isinstance(choices, list) or not 1 <= len(choices) <= 5 or choices[0] != first or len(set(choices)) != len(choices):
        return ""
    meanings = [meaning(c) for c in choices]
    if "" in meanings or MEANINGS[meanings[0]] != resolution.get("option_kind"):
        return ""
    if len(meanings) > 1 and set(meanings) & {"later", "decline", "other"}:
        return ""
    if "go" in meanings:
        return "go"
    if meanings == ["later"] or meanings == ["decline"]:
        return meanings[0]
    return "other"


def owner_category(*texts) -> str:
    """The store's reserved category an item's words name ('' for none):
    money, secret, legal or send_as_person."""
    whole = "\n".join(str(t or "") for t in texts)
    return next((category for category, pattern in _RESERVED if pattern.search(whole)), "")


# Who decides an item that waits on a founder (docs/lead.md, "Who decides"; the owner, 2026-12-10: "if it actually
# needs me, I really need it to actually need me"). The founders for what is theirs alone: money and funds (a
# `money-alert` label, or words that name money anywhere in the item), arming, a secret or sign-in, legal terms,
# an outward send in a person's or the company's name, or a manual switch in production (an activation); and
# whenever code cannot tell (`reserved_kind`, 2026-12-14: by kind, from the title and the text). Every other decision (product, design, engineering, priority,
# wording, whether to do it at all) is VECTOR's: the lead takes its own recommended choice, the tick acts on it by
# code as on a founder's answer, and the item says so. A founder who wants one back puts the `reask` label on it.
LEAD, FOUNDERS = "lead", "founders"


def who_decides(kind: str, owner_only: str, reask: bool = False, reserved: str | None = None, title_reserved: str | None = None) -> str:
    """`lead` (VECTOR decides and acts) or `founders` (a question in Needs
    you) for an item that waits on a founder. The founders for a money or
    activation question, an item whose title names a store category
    (`owner_only`), one whose words name a reserved kind (`reserved`:
    `reserved_kind` of its title and text), one a founder asked to have
    asked (`reask`), and whenever it is unsure: `reserved` None means the
    item's text was not read, so nothing says it is not theirs.

    `title_reserved` (`reserved_kind` of the title alone; None when not
    given): the owner, 2026-12-15 (Q-148, standing decision SD-1): only
    money, secrets, sign-ins, legal matters and steps that need his own
    login reach Needs you. An item whose title names no reserved kind and
    whose description only mentions one ("never touches secrets", "the
    sign-in stays as it is") is VECTOR's, and the lead's own reading of it
    decides: a question, choice or reason of its that names a reserved kind
    makes it the founders' after all (lead/asking.py `decide`)."""
    if kind != "decision" or owner_only or reask or reserved is None:
        return FOUNDERS
    if reserved and (title_reserved is None or title_reserved):
        return FOUNDERS
    return LEAD


# What VECTOR's own choice means to the tick, by its option id's meaning: a go starts a ghost, a note goes on
# the item as the decision (`other`: the comment alone), not now and drop as a founder's would.
_LEAD_DECISIONS = {"go": "go", "note": "other", "later": "later", "decline": "decline"}


def lead_decision(option_id) -> str:
    """What VECTOR choosing this option of its own question means to the
    tick: go, other, later or decline; '' for an id it never decides by
    (the owner's own doing, "Other", or no id of the lead's)."""
    return _LEAD_DECISIONS.get(meaning(option_id), "")


def labels_named(labels, names) -> list:
    """The item's labels with one of these names (case aside; a grouped
    label `group:name` by its own name too), as the tracker spells them."""
    wanted = {str(name).casefold() for name in names}
    return [label for label in labels or [] if isinstance(label, str)
            and (label.casefold() in wanted or label.split(":", 1)[-1].casefold() in wanted)]


def waits_on_owner(row: dict) -> bool:
    """Is this open Plane item, not started, on the owner's lane (`needs-owner`)?"""
    state = row.get("state") if isinstance(row.get("state"), dict) else {}
    return state.get("group") in _OPEN_GROUPS and _PLANE_OWNER_LABEL in {label.casefold() for label in row.get("labels") or [] if isinstance(label, str)}


def founder_kind(tracker: str, row: dict, founder=(), money=(), activation=()) -> str:
    """What question an open item is, '' for none. Plane: a person's item
    with the `needs-owner` label, not started: a decision. Linear: by its
    labels alone (`money` first, then `activation`, then `founder`), never by
    its wording or its state (such issues sit in Backlog, Todo or In Review)."""
    labels = [label for label in row.get("labels") or [] if isinstance(label, str)]
    state = row.get("state") if isinstance(row.get("state"), dict) else {}
    if tracker == "plane":
        return "decision" if waits_on_owner(row) and row.get("system") is not True else ""
    if state.get("group") in ("completed", "cancelled"):
        return ""
    if labels_named(labels, money):
        return "money"
    if labels_named(labels, activation):
        return "activation"
    return "decision" if labels_named(labels, founder) else ""


# The label a founder puts on an item to have the lead write its question
# again (docs/lead.md, "Asking again"); the tick takes it off once the
# question is on the item again.
REASK_LABEL = "reask"


def reask_labels(labels) -> list:
    """The item's `reask` labels, as it spells them (case aside)."""
    return [label for label in labels or [] if isinstance(label, str) and label.strip().casefold() == REASK_LABEL][:2]


def system_made(tracker: str, row: dict, accounts=()) -> bool:
    """Whether a system account created the item, never a person: Linear,
    a creator that is an app (the lead's own, or any app of the business)
    or one of business.yml `system_accounts`; Plane, an item the system
    filed itself (its external source) or one of those accounts. The lead
    rewrites only such an item's title (docs/lead.md, "The item's title")."""
    creator = row.get("created_by")
    if tracker == "plane":
        return row.get("system") is True or (isinstance(creator, str) and creator in accounts)
    return isinstance(creator, dict) and (creator.get("app") is True or (isinstance(creator.get("id"), str) and creator["id"] in accounts))


def entry(tracker: str, project: dict, row: dict, text: str, url: str, repo: str, ready_label: str, kind: str = "decision",
          repos=(), drop=(), system: bool = False, asked_back: str = "") -> dict:
    """One entry of the feed's `for_questions`: what the lead needs to write
    the question, and to name the item in it. `repos`: when the item names
    no repository, the ones its go may name (the question asks which).
    `drop`: the labels a go takes off (`needs-founder`). `asked_back`: the
    lead's reason for not doing what this person asked for: theirs to decide."""
    sequence = row.get("sequence_id")
    ref = row.get("ref") if isinstance(row.get("ref"), str) else f"{project.get('identifier')}-{sequence}"
    title = " ".join(str(row.get("name") or "").split())[:200]
    body = str(text or "")
    return {
        "key": f"{tracker}/{row['id']}", "tracker": tracker, "item": row["id"], "project": str(project.get("identifier") or "")[:12],
        "ref": ref[:30], "url": url[:300], "title": title, "text": body[:MAX_TEXT], "truncated": len(body) > MAX_TEXT or row.get("truncated") is True,
        "labels": [str(label)[:60] for label in row.get("labels") or [] if isinstance(label, str)][:12],
        "state": str((row.get("state") or {}).get("name") or "")[:60], "repo": repo,
        # The owner's alone: a money label, or a title that names money, a secret, legal terms or an outward send
        # (a description's words are not a reason: docs/lead.md, "The owner's lane").
        "owner_only": (owner := "money" if kind == "money" else owner_category(title)), "kind": kind if kind in KINDS else "decision",
        # Who decides it (`who_decides`): the founders for every reserved kind its title or text names, and when
        # its text was not read; VECTOR only for the rest. `reserved`: the kind found, for the lead to say.
        "reserved": (reserved := reserved_kind(title, body) if text is not None else None) or "",
        # Whether its text was read this tick: an item the founders have only because it was not (unsure is
        # theirs) is not asked until it is (Q-148: nothing reaches Needs you that is not theirs).
        "text_read": text is not None or bool(asked_back),
        **({"asked_back": asked_back[:400]} if asked_back else {}),
        "decides": FOUNDERS if asked_back else who_decides(kind if kind in KINDS else "decision", owner, bool(reask_labels(row.get("labels"))), reserved, reserved_kind(title)),
        "repos": [] if repo else [str(r) for r in repos][:30], "drop": [str(d)[:50] for d in drop][:5],
        "ready_label": ready_label, "updated_at": row.get("updated_at") if isinstance(row.get("updated_at"), str) else "",
        # When it was written, and its newest comments as the tracker lists them (docs/lead.md, "Figures in a
        # question"): the figures in its title are as of then, and a comment may say what they are now.
        "created_at": row.get("created_at") if isinstance(row.get("created_at"), str) else "",
        "comments": [{"at": str(c.get("at") or "")[:40], "text": str(c.get("text"))[:MAX_COMMENT]} for c in row.get("comments") or []
                     if isinstance(c, dict) and isinstance(c.get("text"), str)][:MAX_COMMENTS],
        # A founder asked for the question again (the `reask` label): the lead writes it again, its comment edited in place.
        "reask": bool(reask_labels(row.get("labels"))),
        # A system account created it (system_made) and its title is whole: the lead may rewrite the title for its figures.
        "system_made": bool(system) and len(" ".join(str(row.get("name") or "").split())) <= 200,
    }


def retitle_update(tracker: str, row: dict, retitle: dict, accounts=()) -> tuple[str, str, str] | None:
    """(comment key, comment, new title) for the lead's title rewritten for
    its figures (docs/lead.md, "The item's title"), or None: only on an
    item a system account created (`system_made`), never a person's, and
    only while its title is still the one the lead rewrote (`was`): a title
    anyone changed since, or put back, stays. The comment says the old
    title, so the change can be seen and undone; its key is the change's
    own, so it goes on the item once however often the lead sends it."""
    was, title = retitle.get("was"), retitle.get("title")
    if (not isinstance(was, str) or not isinstance(title, str) or not title.strip() or was == title or len(title) > 255 or "\n" in title
            or not system_made(tracker, row, accounts)):
        return None
    current = " ".join(str(row.get("name") or "").split())
    if current != " ".join(was.split()) or len(str(row.get("name") or "")) > 200:
        return None
    digest = hashlib.sha256(f"{row.get('id')}|{was}|{title}".encode("utf-8")).hexdigest()[:16]
    text = comment_ok(f"The system rewrote this item's title so its figures say what is known now. It was:\n{was}\n"
                      "To undo it, put that title back; the system will not change it again.")
    return (f"retitled/{digest}", text, title) if text else None


def parse_key(key) -> tuple[str, str] | None:
    found = _KEY_RE.match(key) if isinstance(key, str) else None
    return (found.group(1), found.group(2)) if found else None


MAX_COMMENT = 3000


def comment_ok(body) -> str:
    """The comment the lead wrote in the founder's name, as the tick posts
    it: plain lines, no markup that could hide text, at most 3,000
    characters; '' when there is nothing left."""
    if not isinstance(body, str):
        return ""
    lines = [" ".join(re.sub(r"[\x00-\x1f\x7f<>]", " ", line).split()) for line in body.replace("\r\n", "\n").split("\n")]
    text = "\n".join(lines).strip()
    return text[:MAX_COMMENT]
