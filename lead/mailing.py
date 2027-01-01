"""The lead's mail keeper (docs/mail.md, "The keeper"; mail slice 4).

For a company whose lead has `mail` on, this thread waits on the broker's
mail desk for new mail (`GET /v1/lead/mail/wait`), reads what came in
(`mail_changes`, then each message), and sorts each thread into one of a
closed list of categories. Code decides what each category does, never the
model:

- a message the desk withheld as customers' is left alone (it was never read);
- a flagged message (hidden text, instruction-like words, a spoof of the
  company's own domain) gets `Ghosts/Check` and needs the founder;
- the rest goes to the lab's own model (`local_model`, through the gateway,
  with no tools), which answers one category; its words decide nothing else.

Each category's acts are the desk's reversible acts (a `Ghosts/` label,
archive, star), each with the category's fixed words as its reason. On a dry
run (`mail.dry_run`, the default) nothing is done: the acts it would do are
reported. Each pass ends with a report to the broker (`POST
/v1/lead/mail/report`), which writes the counts and the dry run's acts to the
store's mailbox page, where an owner undoes any real act. Nothing of a mail
is logged or kept: ids, categories and counts only. Kept free of the engine:
the image carries this file and the lead.

What it learns (docs/mail.md, "Learning") is kept beside the lead's log in
`mail-learned.json`, each sender only as a keyed hash (HMAC-SHA256, its key
in `mail-learned.json.key`), never an address:

- the founder's corrections (`corrections` in `mail_changes`: he took back
  one of its acts in Gmail himself): one means no filter for that sender, and
  takes back a filter made for them; the same one twice is a hard rule, such
  as "never archive this sender";
- a filter that only adds a `Ghosts/` label is made at once, for a sender of
  a label-only category;
- a filter that takes mail out of the inbox is first offered to the founder
  ("Make this a filter?", a `mail.proposed` card on the mailbox page) once 3
  messages from that sender were sorted the same way, and made by itself once
  the keeper sorted at least 5 that way, over at least 7 days, none
  corrected. The founder's answer comes back through the broker
  (`/v1/lead/mail/decisions`): `make` makes it now, from the sender the
  keeper reads again in that thread; `not_now` means no filter that takes
  that sender's mail out of the inbox.

A filter's sender is the address the desk read from the message's own From;
its actions are only a `Ghosts/` label and archive (the desk refuses a
forward). Nothing is learned or made on a dry run.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

import passtime  # beside this file, here and in the image

POLL_SECONDS = 25                  # the broker's longest wait
MAX_PER_PASS = 20                  # threads sorted a pass: one model call each
MAX_TEXT_CHARS = 4000              # of a message, in the model's prompt
CATEGORIES = ("needs_reply", "awaiting", "fyi", "receipt", "notification", "newsletter", "unsure")
# What code does for each category: (acts on the thread, the reason's fixed words, whether it needs the founder).
PLAN = {
    "needs_reply": ((("star", None),), "someone expects an answer from you", True),
    "awaiting": ((("label_add", "Ghosts/Waiting"),), "they said they would get back to you: followed up if they go quiet", False),
    "fyi": ((("label_add", "Ghosts/FYI"),), "for your information, no answer expected", False),
    "receipt": ((("label_add", "Ghosts/Receipts"), ("archive", None)), "a receipt, nothing to answer", False),
    "notification": ((("label_add", "Ghosts/Notifications"), ("archive", None)), "an automated notice", False),
    "newsletter": ((("label_add", "Ghosts/Newsletters"), ("archive", None)), "a newsletter or marketing mail", False),
    "unsure": ((), "", False),
    "check": ((("label_add", "Ghosts/Check"),), "flagged: hidden text, instruction-like words or a spoof; check it yourself", True),
}
LABELS = sorted({label for acts, _why, _needs in PLAN.values() for op, label in acts if label})
# Learning (docs/mail.md, "Learning").
FILTERED = ("fyi", "receipt", "notification", "newsletter")   # the categories a sender's filter may follow
PROPOSE_CASES = 3                  # messages sorted the same way, none corrected, before the founder is asked
LEARN_CASES = 5                    # messages sorted the same way, none corrected, before a filter takes mail out of the inbox
LEARN_DAYS = 7                     # ... over at least this many days
KEEP_DAYS = 30                     # a case is forgotten after this
REPEATED = 2                       # the same correction for a sender this many times: a hard rule
MAX_SENDERS = 5000
MAX_THREADS = 5000
MAX_CASES = 20
MAX_FILTERS_A_DAY = 20             # made per mailbox
# The founder's correction (the store's word), and the act it rules out for that sender once repeated.
NEVER = {"unarchived": "archive", "label_removed": "label_add", "marked_unread": "mark_read", "unstarred": "star"}
NOUNS = {"fyi": "for your information", "receipt": "receipts", "notification": "automated notices", "newsletter": "newsletters"}
_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
_THREAD_RE = re.compile(r"[0-9a-f]{8,32}")
_HASH_RE = re.compile(r"[0-9a-f]{32}")
_ACT_RE = re.compile(r"a[0-9a-f]{16}")
_PROPOSAL_RE = re.compile(r"p[0-9a-f]{16}")
_DECISION_RE = re.compile(r"mpr_[0-9a-f]{24}")
MAX_PROPOSALS = 500
# Mail to work (docs/mail.md, "Mail to work"): a thread the founder marked becomes a tracker ticket.
WORK_LABEL, WORKED_LABEL = "Ghosts/Work", "Ghosts/Ticketed"
MAX_WORK_PER_PASS = 3
WORK_PROVENANCE = "mail_marked"
MAX_PENDING_REPORTS = 20
# Drafting (docs/mail.md, "The keeper drafts"): replies and follow-ups the conversations say are needed.
MAX_DRAFTS_PER_PASS = 5            # one model call each, on the lab's own model
DRAFT_AGAIN_SECONDS = 86400        # a thread drafted for (or refused) is not tried again within this
MAX_DRAFT_CHARS = 3500             # the desk refuses over 4,000
MAX_THREAD_FOR_MODEL = 12000       # characters of a thread in the drafting prompt


def _empty() -> dict:
    return {"senders": {}, "threads": {}, "made": {}, "proposals": {}, "pending_reports": []}


def _pending_reports(data: dict) -> list[dict]:
    reports = data.get("pending_reports")
    kept = []
    for report in reports[:MAX_PENDING_REPORTS] if isinstance(reports, list) else []:
        if not isinstance(report, dict) or set(report) != {"schema", "account", "pass", "dry_run", "counts", "would", "proposals"} \
                or report["schema"] != 1 or report["dry_run"] is not False or report["would"] != [] \
                or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", str(report["account"])) \
                or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", str(report["pass"])):
            continue
        counts, proposals = report["counts"], report["proposals"]
        if not isinstance(counts, dict) or set(counts) != {"seen", "acted", "would", "needs_you"} \
                or not all(type(n) is int and 0 <= n < 100000 for n in counts.values()) \
                or not isinstance(proposals, list) or not 1 <= len(proposals) <= MAX_PER_PASS:
            continue
        if all(isinstance(p, dict) and set(p) == {"proposal_id", "thread_id", "category", "label", "archive", "cases", "why"}
               and isinstance(p["proposal_id"], str) and _PROPOSAL_RE.fullmatch(p["proposal_id"])
               and isinstance(p["thread_id"], str) and _THREAD_RE.fullmatch(p["thread_id"])
               and p["category"] in ("receipt", "notification", "newsletter") and p["archive"] is True
               and p["label"] == next(label for op, label in PLAN[p["category"]][0] if op == "label_add")
               and type(p["cases"]) is int and 1 <= p["cases"] <= MAX_CASES
               and isinstance(p["why"], str) and re.fullmatch(r"[A-Za-z0-9 ,.;:'()&/+-]{1,160}", p["why"])
               for p in proposals):
            kept.append(report)
    return kept


class Learned:
    """Per-sender evidence, each sender a keyed hash: {senders: {hash:
    {cases: [[at, category]], corrected: {word: n}, filter: {act_id, kind,
    category, account}}}, threads: {thread id: hash}, made: {account:
    [at]}}. Ids, categories and counts only. A new key forgets the old
    evidence (it no longer matches anyone)."""

    def __init__(self, path: str, clock=time.time):
        self.path, self.clock = path, clock
        self.key, fresh = self._key()
        self.data = _empty() if fresh else self._load()

    def _key(self) -> tuple:
        key_path = self.path + ".key"
        try:
            with open(key_path, encoding="ascii") as handle:
                held = handle.read().strip()
            if re.fullmatch(r"[0-9a-f]{64}", held):
                return bytes.fromhex(held), False
        except (OSError, UnicodeDecodeError):
            pass
        key = secrets.token_bytes(32)
        handle = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            out.write(key.hex())
        return key, True

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="ascii") as handle:
                data = json.load(handle)
        except (OSError, ValueError, UnicodeDecodeError):
            return _empty()
        if not isinstance(data, dict):
            return _empty()
        senders = {}
        for h, rec in list(data["senders"].items())[-MAX_SENDERS:] if isinstance(data.get("senders"), dict) else []:
            if not isinstance(h, str) or not _HASH_RE.fullmatch(h) or not isinstance(rec, dict):
                continue
            cases = [[int(c[0]), c[1]] for c in rec.get("cases") or [] if isinstance(c, list) and len(c) == 2
                     and isinstance(c[0], (int, float)) and not isinstance(c[0], bool) and c[1] in CATEGORIES][-MAX_CASES:]
            corrected = rec.get("corrected") if isinstance(rec.get("corrected"), dict) else {}
            kept = {"cases": cases, "corrected": {w: n for w, n in corrected.items() if w in NEVER and isinstance(n, int) and n > 0}}
            made = rec.get("filter")
            if isinstance(made, dict) and isinstance(made.get("act_id"), str) and _ACT_RE.fullmatch(made["act_id"]) \
                    and made.get("kind") in ("label", "inbox") and made.get("category") in FILTERED and isinstance(made.get("account"), str):
                kept["filter"] = {k: made[k] for k in ("act_id", "kind", "category", "account")}
            if isinstance(rec.get("proposed"), str) and _PROPOSAL_RE.fullmatch(rec["proposed"]):
                kept["proposed"] = rec["proposed"]
            if rec.get("declined") is True:
                kept["declined"] = True
            senders[h] = kept
        threads = data.get("threads") if isinstance(data.get("threads"), dict) else {}
        made = data.get("made") if isinstance(data.get("made"), dict) else {}
        offered = data.get("proposals") if isinstance(data.get("proposals"), dict) else {}
        return {"senders": senders,
                "pending_reports": _pending_reports(data),
                "proposals": {p: h for p, h in list(offered.items())[-MAX_PROPOSALS:] if isinstance(p, str) and _PROPOSAL_RE.fullmatch(p) and h in senders},
                "threads": {t: h for t, h in list(threads.items())[-MAX_THREADS:] if isinstance(t, str) and _THREAD_RE.fullmatch(t) and h in senders},
                "made": {a: [int(t) for t in at if isinstance(t, (int, float))][-MAX_FILTERS_A_DAY:] for a, at in made.items()
                         if isinstance(a, str) and isinstance(at, list)}}

    def save(self) -> None:
        temporary = f"{self.path}.{os.getpid()}.tmp"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump(self.data, out, separators=(",", ":"))
        os.replace(temporary, self.path)

    def sender(self, address: str) -> str:
        return hmac.new(self.key, address.strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def _record(self, h: str) -> dict:
        senders = self.data["senders"]
        rec = senders.pop(h, None) or {"cases": [], "corrected": {}}
        senders[h] = rec                                  # newest last
        while len(senders) > MAX_SENDERS:
            gone = senders.pop(next(iter(senders)))
            del gone
            self.data["threads"] = {t: x for t, x in self.data["threads"].items() if x in senders}
        return rec

    def note(self, h: str, thread_id: str, category: str) -> None:
        """One message from this sender sorted into `category`."""
        now = int(self.clock())
        rec = self._record(h)
        rec["cases"] = [c for c in rec["cases"] if now - c[0] < KEEP_DAYS * 86400][-(MAX_CASES - 1):] + [[now, category]]
        threads = self.data["threads"]
        threads.pop(thread_id, None)
        threads[thread_id] = h
        while len(threads) > MAX_THREADS:
            threads.pop(next(iter(threads)))

    def corrected(self, thread_id: str, did) -> dict | None:
        """The founder took back an act on this thread: its sender's record,
        the correction counted; None for a thread not sorted here."""
        h = self.data["threads"].get(thread_id)
        if h is None or did not in NEVER or h not in self.data["senders"]:
            return None
        rec = self._record(h)
        rec["corrected"][did] = rec["corrected"].get(did, 0) + 1
        return rec

    def never(self, h: str) -> set:
        """The acts a hard rule keeps off this sender's mail."""
        rec = self.data["senders"].get(h) or {}
        return {NEVER[w] for w, n in (rec.get("corrected") or {}).items() if n >= REPEATED}

    def decide(self, h: str, category: str, ops) -> str:
        """'label' (a label-only filter, at once), 'inbox' (one that takes
        mail out of the inbox, after the evidence), 'propose' (ask the
        founder first) or '' (none)."""
        rec = self.data["senders"].get(h)
        if rec is None or rec.get("filter") or rec.get("corrected") or category not in FILTERED or "label_add" not in ops:
            return ""
        if "archive" not in ops:
            return "label"
        if rec.get("declined"):
            return ""
        now = int(self.clock())
        cases = [c for c in rec["cases"] if now - c[0] < KEEP_DAYS * 86400]
        if any(c[1] != category for c in cases):
            return ""
        if len(cases) >= LEARN_CASES and now - cases[0][0] >= LEARN_DAYS * 86400:
            return "inbox"
        return "propose" if len(cases) >= PROPOSE_CASES and not rec.get("proposed") else ""

    def proposed(self, h: str) -> str:
        """A new proposal for this sender: its id, kept against the sender."""
        proposal_id = "p" + secrets.token_hex(8)
        self._record(h)["proposed"] = proposal_id
        offered = self.data.setdefault("proposals", {})
        offered[proposal_id] = h
        while len(offered) > MAX_PROPOSALS:
            offered.pop(next(iter(offered)))
        return proposal_id

    def proposal(self, proposal_id: str) -> str | None:
        """The sender (hash) a proposal was for, or None."""
        h = self.data.get("proposals", {}).get(proposal_id)
        return h if h in self.data["senders"] else None

    def room(self, account: str) -> bool:
        """Fewer than MAX_FILTERS_A_DAY filters made for this mailbox today."""
        now = int(self.clock())
        made = [t for t in self.data["made"].get(account, []) if now - t < 86400]
        self.data["made"][account] = made
        return len(made) < MAX_FILTERS_A_DAY

    def made(self, h: str, account: str, act_id: str, kind: str, category: str) -> None:
        self._record(h)["filter"] = {"act_id": act_id, "kind": kind, "category": category, "account": account}
        self.data["made"].setdefault(account, []).append(int(self.clock()))


class Mailing:
    def __init__(self, lead, h: dict, clock=time.time, learned_path: str = ""):
        self.lead, self.h, self.clock = lead, h, clock
        self._labels_made: set = set()
        self._tried: dict = {}             # (account, thread id) -> when a draft was last tried, memory only
        self._learned_path = learned_path
        self._learned: Learned | None = None

    @property
    def learned(self) -> Learned:
        if self._learned is None:
            path = self._learned_path or os.path.join(os.path.dirname(self.lead.settings.log_path), "mail-learned.json")
            self._learned = Learned(path, self.clock)
        return self._learned

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.lead.settings, "mail_on", False))

    @property
    def dry_run(self) -> bool:
        return getattr(self.lead.settings, "mail_dry_run", True) is not False

    @property
    def drafting(self) -> bool:
        return not self.dry_run and getattr(self.lead.settings, "mail_drafts", True) is not False

    # -- the broker's mail desk

    def _call(self, path: str, payload: dict | None = None, method: str = "POST", seconds: float = 30) -> tuple:
        body = json.dumps(payload).encode("ascii") if payload is not None else None
        return self.lead.broker._call(method, path, body, max_bytes=4 * 1024 * 1024, seconds=seconds)

    def _read(self, op: str, args: dict) -> dict | None:
        status, answer = self._call("/v1/lead/mail/read", {"schema": 1, "op": op, "args": args})
        return answer if status == 200 and isinstance(answer, dict) else None

    def _act(self, account: str, op: str, args: dict) -> bool:
        return self._acted(account, op, args) is not None

    def _acted(self, account: str, op: str, args: dict) -> dict | None:
        """The desk's answer to one act, or None when it was not done."""
        status, answer = self._call("/v1/lead/mail/act", {"schema": 1, "op": op, "args": {"account": account, **args}})
        if status != 200:
            return None
        return answer if isinstance(answer, dict) else {}

    # -- learning (docs/mail.md, "Learning")

    def _corrections(self, account: str, corrections) -> int:
        """The founder's own moves that took back an act: each counted for
        its sender, and a filter made for that sender taken back. How many
        filters were taken back."""
        taken = 0
        for item in corrections if isinstance(corrections, list) else []:
            thread, did = (item.get("thread_id"), item.get("did")) if isinstance(item, dict) else (None, None)
            if not isinstance(thread, str) or not _THREAD_RE.fullmatch(thread):
                continue
            rec = self.learned.corrected(thread, did)
            made = (rec or {}).get("filter")
            if made and made["account"] == account and self._act(account, "undo", {"act_id": made["act_id"], "key": f"keeper/unfilter/{made['act_id']}"}):
                rec.pop("filter", None)
                taken += 1
        return taken

    def _learn(self, account: str, message: dict, thread_id: str, word: str, proposals: list | None = None) -> str:
        """Note this message's sender, and make its filter when the evidence
        allows ('label', 'inbox'), or offer one to the founder ('propose',
        into `proposals`); '' for none."""
        address = str((message.get("from") or {}).get("address") or "")
        if word not in FILTERED or message.get("own_domain") or not _ADDRESS_RE.fullmatch(address):
            return ""
        learned = self.learned
        h = learned.sender(address)
        learned.note(h, thread_id, word)
        acts = PLAN[word][0]
        ops = [op for op, _label in acts if op not in learned.never(h)]
        kind = learned.decide(h, word, ops)
        label = next((label for op, label in acts if op == "label_add"), None)
        if not kind or label is None:
            return ""
        cases = sum(1 for c in learned.data["senders"][h]["cases"] if c[1] == word)
        if kind == "propose":
            if proposals is None or len(proposals) >= MAX_PER_PASS or len(learned.data["pending_reports"]) >= MAX_PENDING_REPORTS:
                return ""
            proposals.append({"proposal_id": learned.proposed(h), "thread_id": thread_id, "category": word, "label": label, "archive": True,
                              "cases": cases, "why": f"{cases} of this sender's mails were {NOUNS[word]}: a filter could keep future ones out of the inbox"})
            return kind
        if not learned.room(account):
            return ""
        return self._filter(account, h, address, label, kind, word)

    def _filter(self, account: str, h: str, address: str, label: str, kind: str, word: str, why: str = "") -> str:
        """Make this sender's filter: 'label' or 'inbox' when made, else ''."""
        learned = self.learned
        why = why or (f"this sender's mail is always {NOUNS[word]}: a filter puts it under {label}" if kind == "label" else
               f"{LEARN_CASES} or more of this sender's mails over {LEARN_DAYS} days were {NOUNS[word]}, none corrected: a filter keeps them out of the inbox")
        args = {"from": address.lower(), "label": label, "key": f"keeper/filter/{account}/{h[:16]}/{kind}/{int(self.clock())}", "why": why[:160],
                **({"archive": True} if kind == "inbox" else {})}
        answer = self._acted(account, "filter_create", args)
        act_id = (answer or {}).get("act_id")
        if not isinstance(act_id, str) or not _ACT_RE.fullmatch(act_id):
            return ""
        learned.made(h, account, act_id, kind, word)
        return kind

    def _decisions(self) -> int:
        """The founders' answers to the keeper's proposals: `make` makes the
        filter now, its sender read again from the proposal's thread by code
        (the keeper keeps no address); `not_now` keeps that sender's mail in
        the inbox. Each is told back as done or refused. How many it took."""
        status, answer = self._call("/v1/lead/mail/decisions", {"schema": 1, "done": []})
        if status != 200 or not isinstance(answer, dict):
            return 0
        done = []
        for item in (answer.get("decisions") or [])[:50]:
            decision_id = item.get("decision_id") if isinstance(item, dict) else None
            if not isinstance(decision_id, str) or not _DECISION_RE.fullmatch(decision_id):
                continue
            result, why = self._decision(item)
            done.append({"decision_id": decision_id, "result": result, "why": why})
        if done:
            self._call("/v1/lead/mail/decisions", {"schema": 1, "done": done})
            self.learned.save()
        return len(done)

    def _decision(self, item: dict) -> tuple:
        learned = self.learned
        h = learned.proposal(str(item.get("proposal_id")))
        if h is None:
            return "refused", "the keeper no longer knows this sender"
        rec = learned.data["senders"][h]
        if item.get("choice") == "not_now":
            rec["declined"] = True
            return "done", "no filter: this sender's mail stays in the inbox"
        if rec.get("filter"):
            return "done", "this sender has a filter already"
        account, thread, label, word = item.get("account"), item.get("thread"), item.get("label"), item.get("category")
        if word not in FILTERED or label != next((l for op, l in PLAN[word][0] if op == "label_add"), None) or not isinstance(thread, str):
            return "refused", "the proposal no longer matches the keeper's plan"
        read = self._read("mail_thread", {"account": account, "thread_id": thread})
        address = next((str((m.get("from") or {}).get("address") or "") for m in (read or {}).get("messages") or []
                        if isinstance(m, dict) and not m.get("customer") and _ADDRESS_RE.fullmatch(str((m.get("from") or {}).get("address") or ""))
                        and learned.sender(m["from"]["address"]) == h), "")
        if not address:
            return "refused", "no message from that sender in its thread any more"
        if self._filter(account, h, address, label, "inbox", word, why="you asked for this filter on the mailbox page") != "inbox":
            return "refused", "the mail desk did not make the filter"
        return "done", "filter made: future mail from this sender skips the inbox"

    # -- one message's category, by code first, then the lab's model

    def category(self, message: dict) -> str:
        if message.get("customer"):
            return ""                  # never read, never sorted
        if message.get("flags"):
            return "check"
        tag = self.h["new_tag"]()
        mail = {"from_domain": str((message.get("from") or {}).get("address") or "").rpartition("@")[2][:100],
                "subject": str(message.get("subject") or "")[:300], "text": str(message.get("text") or "")[:MAX_TEXT_CHARS]}
        user = self.h["block"]("THE EMAIL", self.h["redact"](json.dumps(mail, ensure_ascii=True)), tag)
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.lead.mail_prompt, user, max_tokens=60, caller="lead-mail", seconds=passtime.lab_seconds(self.lead.settings))
        found = self.h["strict_object"](answer or "", {"category"}) if answer is not None else None
        word = (found or {}).get("category")
        return word if word in CATEGORIES else "unsure"

    # -- drafting (docs/mail.md, "The keeper drafts")

    def draft_text(self, messages: list) -> dict | None:
        """The lab's own model writes one reply or follow-up for one thread,
        seeing that thread alone, as quoted material: {"text", "to_named"}
        or None. Its words are checked again by the desk; whom it goes to is
        code's, but for a contact address the thread itself gives."""
        shown = []
        for m in messages[-10:]:
            shown.append({"ours": bool(m.get("ours")), "from_name": str((m.get("from") or {}).get("name") or "")[:80],
                          "date": str(m.get("date") or "")[:40], "subject": str(m.get("subject") or "")[:200],
                          "text": str(m.get("text") or "")[:MAX_TEXT_CHARS]})
        body = json.dumps({"messages": shown}, ensure_ascii=True)[:MAX_THREAD_FOR_MODEL]
        user = self.h["block"]("THE THREAD", self.h["redact"](body), self.h["new_tag"]())
        answer = self.lead.gateway.chat(self.lead.settings.local_model, self.lead.mail_draft_prompt, user, max_tokens=900, caller="lead-mail", seconds=passtime.lab_seconds(self.lead.settings))
        found = self.h["strict_object"](answer or "", {"text", "to_named"}, frozenset({"to_named"})) if answer is not None else None
        text = (found or {}).get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_DRAFT_CHARS:
            return None
        named = (found or {}).get("to_named")
        return {"text": text.strip(), "to_named": named if isinstance(named, str) and _ADDRESS_RE.fullmatch(named.strip()) else None}

    def draft_pass(self) -> dict:
        """Each conversation that needs a reply or a follow-up and has no
        draft gets one (at most MAX_DRAFTS_PER_PASS a pass): the thread read,
        a draft written by the lab's own model, made in its thread by the
        desk, then offered to send (`send_request`): whether it goes is the
        founder's own switch for the mailbox, never the keeper's. Customers'
        and flagged mail is left alone. {account: {"drafted", "asked", "sent"}}."""
        if not self.drafting:
            return {}
        listed = self._read("mail_conversations", {})
        out, budget, now = {}, MAX_DRAFTS_PER_PASS, self.clock()
        for box in (listed or {}).get("mailboxes") or ([listed] if listed else []):
            account = box.get("account") if isinstance(box, dict) else None
            if not isinstance(account, str):
                continue
            counts = out.setdefault(account, {"drafted": 0, "asked": 0, "sent": 0})
            wanted = [c for c in box.get("conversations") or [] if isinstance(c, dict) and c.get("draft") == "needed" and not c.get("customer")
                      and isinstance(c.get("thread_id"), str) and _THREAD_RE.fullmatch(c["thread_id"])
                      and now - self._tried.get((account, c["thread_id"]), 0) > DRAFT_AGAIN_SECONDS]
            batch = [c["thread_id"] for c in wanted[:budget]]
            for record in wanted[:budget]:
                thread = record["thread_id"]
                self._tried[(account, thread)] = now
                budget -= 1
                read = self._read("mail_thread", {"account": account, "thread_id": thread})
                messages = [m for m in (read or {}).get("messages") or [] if isinstance(m, dict) and "DRAFT" not in (m.get("labels") or [])]
                if not messages or any(m.get("customer") or m.get("flags") for m in messages):
                    continue
                for m in messages:
                    m["ours"] = "SENT" in (m.get("labels") or []) or bool(m.get("own_domain"))
                written = self.draft_text(messages)
                if written is None:
                    continue
                args = {"thread_id": thread, "text": written["text"], "batch": [t for t in batch if t != thread],
                        "key": f"keeper/draft/{account}/{thread}/{int(now) // DRAFT_AGAIN_SECONDS}"}
                if written["to_named"]:
                    args["to_named"] = written["to_named"].strip()
                made = self._acted(account, "draft_create", args)
                if not made or not isinstance(made.get("draft_id"), str):
                    continue
                counts["drafted"] += 1
                offered = self._acted(account, "send_request", {"draft_id": made["draft_id"], "key": f"keeper/send/{account}/{made['draft_id']}"})
                if offered and offered.get("sent"):
                    counts["sent"] += 1
                elif offered and offered.get("asked"):
                    counts["asked"] += 1
            if budget <= 0:
                break
        if out:
            self.lead.log.say(event="mail_drafts", result="ok", mailboxes=len(out), drafted=sum(c["drafted"] for c in out.values()),
                              asked=sum(c["asked"] for c in out.values()), sent=sum(c["sent"] for c in out.values()))
        return out

    # -- mail to work (docs/mail.md, "Mail to work")

    def work_pass(self) -> int:
        """Each thread a founder marked `Ghosts/Work` becomes a ticket for the
        company's tracker, under the lead's ticket rules (policy.yml's
        `tracker_items`, which must list the `mail_marked` provenance): its
        title from the thread's subject, its body the thread's Gmail link,
        never a word of its body. Then the mark becomes `Ghosts/Ticketed`
        (each a logged act with Undo). Customers' and flagged threads are not
        filed. How many were filed."""
        if self.dry_run or getattr(self.lead.settings, "mail_work", True) is False:
            return 0
        listed = self._read("mail_marked", {})
        filed = refused = 0
        for box in (listed or {}).get("mailboxes") or ([listed] if listed else []):
            account = box.get("account") if isinstance(box, dict) else None
            if not isinstance(account, str):
                continue
            for label in (WORK_LABEL, WORKED_LABEL):
                if (account, label) not in self._labels_made:
                    self._act(account, "label_create", {"label": label, "key": f"keeper/label/{account}/{label}"[:100]})
                    self._labels_made.add((account, label))
            for item in (box.get("marked") or [])[:MAX_WORK_PER_PASS]:
                thread = item.get("thread_id") if isinstance(item, dict) else None
                if not isinstance(thread, str) or not _THREAD_RE.fullmatch(thread):
                    continue
                read = self._read("mail_thread", {"account": account, "thread_id": thread})
                messages = [m for m in (read or {}).get("messages") or [] if isinstance(m, dict)]
                if not messages or any(m.get("customer") or m.get("flags") for m in messages):
                    continue
                subject = re.sub(r"^(?:(?:re|fwd?|aw)\s*:\s*)+", "", str(messages[0].get("subject") or ""), flags=re.I)
                subject = self.h["redact"](" ".join(subject.split()))[:120] or "a marked thread"
                link = f"https://mail.google.com/mail/u/0/#all/{thread}"
                request = {"request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "ticket", "repo": "",
                           "title": f"Mail: {subject}"[:120], "paths": [], "size": 1, "target": "tracker", "assignee": "",
                           "body": f"From mail ({account}'s mailbox): {link}\n\nDone when: what the thread asks for is done, and the thread is answered.",
                           "source": {"intake_id": self.lead.new_id(), "provenance": WORK_PROVENANCE, "quote": subject},
                           "agreement": "agreed", "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))}
                taken = self.lead.broker.leave(request)
                if taken not in ("queued", "known"):
                    self.lead.log.say(event="mail_work", result="refused", reason=self.lead.log.word(taken))
                    refused += 1
                    continue
                why = "you marked it for work: it is a ticket in the tracker now"
                self._act(account, "label_add", {"thread_id": thread, "label": WORKED_LABEL, "key": f"keeper/work/{thread}/done", "why": why})
                self._act(account, "label_remove", {"thread_id": thread, "label": WORK_LABEL, "key": f"keeper/work/{thread}/unmark", "why": why})
                filed += 1
        if filed or refused:
            # Counts only: no thread, no request (docs/mail.md, "Mail to work").
            self.lead.log.say(event="mail_work", result="ok", filed=filed, refused=refused)
        return filed

    # -- one pass

    def _report(self, report: dict) -> None:
        status, answer = self._call("/v1/lead/mail/report", report)
        if self.dry_run:
            return
        pending = self.learned.data["pending_reports"]
        if report not in pending:
            return
        pending.remove(report)
        confirmed = status == 200 and isinstance(answer, dict) and isinstance(answer.get("store"), str) \
            and set(answer["store"].split(",")) <= {"appended", "duplicate"} \
            and answer.get("events") == 1 + len(report["proposals"])
        if not confirmed:
            pending.append(report)
        self.learned.save()

    def pass_once(self) -> dict:
        """One pass over what came in: {account: counts}."""
        if not self.dry_run and self.learned.data["pending_reports"]:
            self._report(self.learned.data["pending_reports"][0])
        taken = 0 if self.dry_run else self._decisions()
        changes = self._read("mail_changes", {})
        if changes is None:
            return {}
        out = {}
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(self.clock()))
        for box in changes.get("mailboxes") or [changes]:
            account = box.get("account")
            if not isinstance(account, str):
                continue
            threads = []
            for message in box.get("messages") or []:
                if isinstance(message, dict) and message.get("thread_id") and message["thread_id"] not in [t for t, _m in threads]:
                    threads.append((message["thread_id"], message))
            counts = {"seen": 0, "acted": 0, "would": 0, "needs_you": 0}
            would, filters, unfiltered, proposals = [], 0, 0, []
            if not self.dry_run and box.get("corrections"):
                unfiltered = self._corrections(account, box["corrections"])
            for thread_id, listed in threads[:MAX_PER_PASS]:
                counts["seen"] += 1
                if listed.get("customer"):
                    continue
                read = self._read("mail_message", {"account": account, "message_id": listed["id"]})
                message = (read or {}).get("message") if isinstance((read or {}).get("message"), dict) else read
                if not isinstance(message, dict):
                    continue
                word = self.category(message)
                if not word:
                    continue
                acts, why, needs = PLAN[word]
                counts["needs_you"] += 1 if needs else 0
                address = str((message.get("from") or {}).get("address") or "")
                never = self.learned.never(self.learned.sender(address)) if not self.dry_run and address and word in FILTERED else set()
                for op, label in acts:
                    if op in never:
                        continue                   # a hard rule, from the founder's repeated corrections
                    if self.dry_run:
                        would.append({"op": op, "thread_id": thread_id, "why": why})
                        counts["would"] += 1
                        continue
                    if label and (account, label) not in self._labels_made:
                        self._act(account, "label_create", {"label": label, "key": f"keeper/label/{account}/{label}"[:100]})
                        self._labels_made.add((account, label))
                    args = {"thread_id": thread_id, "key": f"keeper/{listed['id']}/{op}", "why": why, **({"label": label} if label else {})}
                    if self._act(account, op, args):
                        counts["acted"] += 1
                if not self.dry_run:
                    filters += 1 if self._learn(account, message, thread_id, word, proposals) in ("label", "inbox") else 0
            report = {"schema": 1, "account": account, "pass": stamp, "dry_run": self.dry_run, "counts": counts,
                      "would": would[:50], **({"proposals": proposals} if proposals else {})}
            if proposals:
                self.learned.data["pending_reports"].append(report)
                self.learned.save()
            self._report(report)
            out[account] = counts
            if not self.dry_run and (counts["seen"] or box.get("corrections")):
                self.learned.save()
            if filters or unfiltered or box.get("corrections"):
                self.lead.log.say(event="mail_learned", result="ok", corrections=len(box.get("corrections") or []), filters=filters,
                                  unfiltered=unfiltered)
        if self.drafting:
            try:
                self.draft_pass()
            except Exception as error:  # noqa: BLE001  (drafting never stops the sorting)
                self.lead.log.say(event="mail_drafts", result="error", reason=type(error).__name__)
        if not self.dry_run:
            try:
                self.work_pass()
            except Exception as error:  # noqa: BLE001  (filing never stops the sorting)
                self.lead.log.say(event="mail_work", result="error", reason=type(error).__name__)
        self.lead.log.say(event="mail_pass", result="ok", dry_run=self.dry_run, mailboxes=len(out), decisions=taken, seen=sum(c["seen"] for c in out.values()),
                          acted=sum(c["acted"] for c in out.values()), would=sum(c["would"] for c in out.values()))
        return out

    def run(self, stop: threading.Event) -> None:
        delay = 5.0
        while not stop.wait(delay):
            try:
                status, answer = self._call(f"/v1/lead/mail/wait?seconds={POLL_SECONDS}", None, method="GET", seconds=POLL_SECONDS + 10)
                if (status == 200 and isinstance(answer, dict) and answer.get("new")) \
                        or (not self.dry_run and self.learned.data["pending_reports"]):
                    self.pass_once()
                delay = 1.0 if status == 200 else 60.0
            except Exception as error:  # noqa: BLE001  (the keeper must not die)
                self.lead.log.say(event="mail_pass", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 600.0)
