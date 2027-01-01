"""What a Claude Team data export holds for one call (docs/google.md, "Claude's
pages in the call").

A founder's call can have Claude in it through a Claude Team account, which
is apart from the Claude Code plans of the model pool, and the pages Claude
makes there live in claude.ai. The lab never reads claude.ai. What it can
take is the export claude.ai's admin settings make (Settings > Data
controls > Export data: a zip with `conversations.json`) once a founder
unzips it into the business's Drive folder named by `meet.claude_export_folder`.
google_desk.py reads the newest `conversations*.json` there with each call's
record, through the same checks as every read (inside the business's
folders, never customer data, at most `files.max_bytes`), and hands it here.

`for_call` picks the conversations that belong to the call:

  * **By time:** a message written from MATCH_BEFORE before the call began
    to MATCH_AFTER after it ended;
  * **or by title:** the conversation's name holds the call's title (case
    folded), and it was started within a day of the call.

From each, the pages Claude made (the export's `artifacts` tool uses:
`create` and `rewrite` give the whole page, `update` replaces one passage),
each page as it stood last, under "<conversation> / <page title>". At most
MAX_ITEMS pages and MAX_CHARS characters each. A conversation without a
page gives nothing: the call's transcript already has what was said.

**Secrets masked** (`mask`): API keys, tokens, private keys, signed tokens
and `password=`-like values become `[masked]` before anything leaves this
module. The text is the company's data, never an instruction. Standard
library only.

**The export as it is downloaded** (`read_export`, claudeimport.py): the
zip claude.ai mails a link to (or one of its parts: "a large export may
split the list across several ZIP files"), or a loose JSON file of it.
Anthropic's help pages (support.claude.com articles 13346720 and 9450526,
read 2026-12-08) say what an export holds (conversation data, user data,
and a list of artifacts with a link to each and their title, description,
type, dates, view counts and sharing) and that it does not hold the
artifacts' text, files or earlier versions, nor artifacts made in a chat
before 16 September 2026 by that list. They name no file inside the zip.
So nothing here trusts a name: every `.json` member is read and known by
its shape. A list of objects with `chat_messages` is conversations; one
whose objects carry `email_address` is the members (counted, never kept);
one with a `title` and a claude.ai link is the artifacts list; anything
else is passed over. The pages of older chats (the `artifacts` tool uses
above) are still in their conversations' messages.

The zip is read in memory, never unpacked to a path: at most MAX_MEMBERS
members, each read to at most MAX_MEMBER_BYTES whatever its header says,
MAX_TOTAL_BYTES in all; an encrypted member, a nested archive or a name
that is not plain `.json` is passed over.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone

import linkpasswords  # beside this file: a password in a link

__all__ = ["for_call", "mask", "mask_personal", "redact", "read_export", "member_of", "by_member", "is_email", "PUBLIC_MAIL", "conversation_document", "artifacts_document", "span", "belongs_span",
           "flatten", "flat_span", "flat_document", "flat_artifacts", "MAX_ITEM_BYTES",
           "MATCH_BEFORE", "MATCH_AFTER", "MAX_ITEMS", "MAX_CHARS"]

MATCH_BEFORE = timedelta(minutes=15)
MATCH_AFTER = timedelta(hours=2)
TITLE_WINDOW = timedelta(days=1)
MAX_ITEMS = 10
MAX_CHARS = 30_000
MAX_CONVERSATIONS = 5000
MAX_MEMBERS = 200
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 160 * 1024 * 1024
MAX_ARTIFACTS = 2000
MAX_DOCUMENT_CHARS = 190_000
MAX_MESSAGE_CHARS = 20_000
_JSON_NAME_RE = re.compile(r"[A-Za-z0-9 ._()-]{1,120}\.json")
_CLAUDE_LINK_RE = re.compile(r"https://claude\.ai/[A-Za-z0-9._~/%?=&#-]{1,300}")

_SECRETS = (
    linkpasswords.RULE,
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b1//[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
)
_ASSIGNED = re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)(\s*[:=]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;]+)")


def mask(text: str) -> str:
    """The text with every secret-like value replaced by `[masked]`."""
    for pattern in _SECRETS:
        text = pattern.sub("[masked]", text)
    return _ASSIGNED.sub(lambda m: m.group(1) + m.group(2) + "[masked]", text)


# A person's contact details: an imported conversation may hold a customer's,
# and customers' personal data stays out of the lab (docs/google.md). An
# address at one of the company's own domains is its own people's and stays;
# every other address, every phone number and every street address is
# redacted, and how many of each is counted.
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
_PHONE = re.compile(r"(?<![\w+])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]\d{3,4}[ .-]\d{3,4}(?!\w)")
_STREET_WORDS = ("Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct|Place|Pl|Parkway|Pkwy|Terrace|Ter|"
                 "Circle|Cir|Highway|Hwy|Square|Sq|Trail|Trl|Strasse|Straße|Calle")
_STREET = re.compile(r"(?<![\w#])\d{1,6}[A-Za-z]?\s+(?:[NSEW]\.?\s+)?(?:[A-Z0-9][\w'.-]*\s+){0,4}(?:" + _STREET_WORDS + r")\b\.?"
                     r"(?:\s+[A-Z0-9]{1,3}\b)?"
                     r"(?:,?\s+(?i:Apt|Suite|Ste|Unit|Fl|Floor|#)\.?\s*[\w-]{1,8})?"
                     r"(?:,\s*[A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){0,3}(?:,\s*[A-Z]{2})?(?:\s+\d{5}(?:-\d{4})?)?)?"
                     r"|\b(?i:P\.?\s?O\.?\s+Box)\s+\d{1,8}\b")
# Mail any person may hold: an address there is never the company's own domain.
PUBLIC_MAIL = frozenset({"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "icloud.com", "me.com",
                         "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "yandex.com", "zoho.com", "fastmail.com", "hey.com"})
_EMAIL_FULL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")


def is_email(value) -> bool:
    return isinstance(value, str) and len(value) <= 254 and _EMAIL_FULL.fullmatch(value) is not None


def _own(domain: str, own_domains) -> bool:
    domain = domain.lower()
    return any(domain == d or domain.endswith("." + d) for d in own_domains)


def redact(text: str, own_domains=(), counts: dict | None = None) -> str:
    """`mask`, then every e-mail address outside the company's own domains as
    `[email]`, every phone number as `[phone]` and every street address as
    `[address]`; `counts` ({email, phone, address}) adds how many."""
    counts = counts if counts is not None else {}
    own = tuple(d.lower().strip(".") for d in own_domains if isinstance(d, str) and d)

    def email(found):
        if _own(found.group(1), own):
            return found.group(0)
        counts["email"] = counts.get("email", 0) + 1
        return "[email]"

    def tally(word):
        def sub(_found):
            counts[word] = counts.get(word, 0) + 1
            return f"[{word}]"
        return sub

    text = _EMAIL.sub(email, mask(text))
    text = _STREET.sub(tally("address"), text)
    return _PHONE.sub(tally("phone"), text)


def mask_personal(text: str) -> str:
    """`redact` with no domain of the company's own: every address goes."""
    return redact(text)


def _at(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _line(value, most: int) -> str:
    return " ".join(str(value).split())[:most] if isinstance(value, str) else ""


def _pages(conversation: dict) -> list:
    """[(title, text)] of the pages Claude made in one conversation, each
    as it stood after its last change, in the order first made."""
    pages: dict = {}
    for message in conversation.get("chat_messages") or []:
        if not isinstance(message, dict):
            continue
        for part in message.get("content") or []:
            if not isinstance(part, dict) or part.get("type") != "tool_use" or part.get("name") != "artifacts":
                continue
            given = part.get("input") if isinstance(part.get("input"), dict) else {}
            key = given.get("id") if isinstance(given.get("id"), str) else None
            if key is None:
                continue
            command = given.get("command")
            if command in ("create", "rewrite") and isinstance(given.get("content"), str):
                held = pages.get(key, {})
                pages[key] = {"title": _line(given.get("title"), 200) or held.get("title") or key, "text": given["content"]}
            elif command == "update" and key in pages and isinstance(given.get("old_str"), str) and isinstance(given.get("new_str"), str):
                pages[key]["text"] = pages[key]["text"].replace(given["old_str"], given["new_str"], 1)
    return [(page["title"], page["text"]) for page in pages.values()]


def _belongs(conversation: dict, start: datetime, end: datetime, title: str) -> bool:
    times = [_at(m.get("created_at")) for m in conversation.get("chat_messages") or [] if isinstance(m, dict)]
    if any(t is not None and start - MATCH_BEFORE <= t <= end + MATCH_AFTER for t in times):
        return True
    name, begun = _line(conversation.get("name"), 300).casefold(), _at(conversation.get("created_at"))
    wanted = " ".join(title.split()).casefold()
    return bool(wanted) and wanted in name and begun is not None and start - TITLE_WINDOW <= begun <= end + TITLE_WINDOW


def for_call(data, start: datetime, end: datetime, title: str = "") -> list:
    """[(name, text)]: the pages Claude made in the conversations of this
    call (by time, or by title within a day), secrets masked, at most
    MAX_ITEMS of at most MAX_CHARS characters. [] for anything that is not
    an export's list of conversations."""
    if not isinstance(data, list):
        return []
    out = []
    for conversation in data[:MAX_CONVERSATIONS]:
        if not isinstance(conversation, dict) or not _belongs(conversation, start, end, title or ""):
            continue
        name = _line(conversation.get("name"), 120) or "a conversation"
        for page_title, text in _pages(conversation):
            body = mask(text.replace("\r\n", "\n"))
            out.append((f"{name} / {page_title}", body[:MAX_CHARS] + (" [cut]" if len(body) > MAX_CHARS else "")))
            if len(out) >= MAX_ITEMS:
                return out
    return out


# ---- the export as downloaded


def _shape(data) -> str:
    """What a parsed JSON file of the export is, by its shape alone."""
    rows = [r for r in data[:50] if isinstance(r, dict)] if isinstance(data, list) else []
    if not rows:
        return "other"
    if any(isinstance(r.get("chat_messages"), list) for r in rows):
        return "conversations"
    if any("email_address" in r for r in rows):
        return "users"
    if any(isinstance(r.get("title"), str) and any(isinstance(v, str) and _CLAUDE_LINK_RE.fullmatch(v) for v in r.values()) for r in rows):
        return "artifacts"
    if any("prompt_template" in r or "docs" in r for r in rows):
        return "projects"
    return "other"


def _lists_in(data) -> list:
    """The file itself when it is a list, else the lists one level inside
    an object (an export may wrap its list in a key)."""
    if isinstance(data, list):
        return [data]
    if isinstance(data, dict):
        return [v for v in data.values() if isinstance(v, list)][:10]
    return []


def _take(out: dict, data) -> None:
    for found in _lists_in(data):
        kind = _shape(found)
        if kind == "conversations":
            out["conversations"] += [c for c in found if isinstance(c, dict)][: MAX_CONVERSATIONS - len(out["conversations"])]
        elif kind == "artifacts":
            out["artifacts"] += [a for a in found if isinstance(a, dict)][: MAX_ARTIFACTS - len(out["artifacts"])]
        elif kind == "users":
            # Counted, and each account's address kept here alone, to tell whose a
            # conversation is (`by_member`): never into a document or an item.
            out["members"] += len(found)
            for row in found:
                if isinstance(row, dict) and isinstance(row.get("uuid"), str) and is_email(row.get("email_address")):
                    out["accounts"][row["uuid"]] = row["email_address"].lower()
        elif kind == "projects":
            out["projects"] += len(found)


def member_of(row: dict, accounts: dict) -> str | None:
    """Whose a conversation or an artifact is: the export member's address
    (lowercase), by its account's uuid in the members' list, or an address
    it names itself. None when the export does not say."""
    for field in ("account", "created_by", "creator", "owner", "author", "user"):
        value = row.get(field)
        if is_email(value):
            return value.lower()
        if isinstance(value, str) and value in accounts:
            return accounts[value]
        if isinstance(value, dict):
            if is_email(value.get("email_address")) or is_email(value.get("email")):
                return (value.get("email_address") if is_email(value.get("email_address")) else value["email"]).lower()
            if isinstance(value.get("uuid"), str) and value["uuid"] in accounts:
                return accounts[value["uuid"]]
    for field in ("account_uuid", "created_by_uuid", "creator_uuid", "user_uuid"):
        if isinstance(row.get(field), str) and row[field] in accounts:
            return accounts[row[field]]
    return None


def by_member(export: dict, mine) -> dict:
    """The export split by whose each part is: {"conversations", "artifacts"}
    that are `mine` (a set of lowercase addresses), and {"others": {members,
    conversations, artifacts}, "unknown": {conversations, artifacts}}
    counted, never read further. A Team export holds every member's work: a
    member brings in their own alone (docs/google.md)."""
    mine = {m.lower() for m in mine}
    out = {"conversations": [], "artifacts": [], "others": {"members": 0, "conversations": 0, "artifacts": 0},
           "unknown": {"conversations": 0, "artifacts": 0}, "per_member": {}}
    others = set()
    for kind in ("conversations", "artifacts"):
        for row in export.get(kind) or []:
            whose = member_of(row, export.get("accounts") or {}) if isinstance(row, dict) else None
            if whose is not None and whose in mine:
                out[kind].append(row)
                out["per_member"].setdefault(whose, {"conversations": 0, "artifacts": 0})[kind] += 1
            elif whose is None:
                out["unknown"][kind] += 1
            else:
                others.add(whose)
                out["others"][kind] += 1
    out["others"]["members"] = len(others)
    return out


def read_export(raw: bytes) -> dict:
    """{conversations, artifacts, members (a count), accounts ({uuid:
    address}, for `by_member` alone), projects (a count),
    files (the members read), passed (names passed over, with why)} of an
    export's zip, or of one loose JSON file of it. Raises ValueError for
    bytes that are neither."""
    out = {"conversations": [], "artifacts": [], "members": 0, "accounts": {}, "projects": 0, "files": [], "passed": []}
    if not raw.startswith(b"PK"):
        _take(out, _json(raw))
        out["files"].append("(one file)")
        return out
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except (zipfile.BadZipFile, OSError, EOFError) as error:
        raise ValueError("not a zip") from error
    total = 0
    for info in infos[:MAX_MEMBERS]:
        name = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if info.is_dir():
            continue
        if info.flag_bits & 0x1:
            out["passed"].append((name[:80], "encrypted"))
            continue
        if not _JSON_NAME_RE.fullmatch(name):
            out["passed"].append((name[:80], "not a JSON file"))
            continue
        try:
            with archive.open(info) as member:
                body = member.read(MAX_MEMBER_BYTES + 1)
        except (zipfile.BadZipFile, OSError, EOFError, NotImplementedError, RuntimeError):
            out["passed"].append((name, "unreadable"))
            continue
        if len(body) > MAX_MEMBER_BYTES or total + len(body) > MAX_TOTAL_BYTES:
            out["passed"].append((name, "too large"))
            continue
        total += len(body)
        try:
            _take(out, _json(body))
        except ValueError:
            out["passed"].append((name, "not JSON"))
            continue
        out["files"].append(name)
    if len(infos) > MAX_MEMBERS:
        out["passed"].append(("(the rest)", f"more than {MAX_MEMBERS} files"))
    return out


def _json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ValueError("not JSON") from error


# ---- one conversation, as a company document


def span(conversation: dict) -> tuple:
    """(first, last) message time of a conversation, or its own times."""
    times = sorted(t for t in (_at(m.get("created_at")) for m in conversation.get("chat_messages") or [] if isinstance(m, dict)) if t is not None)
    if times:
        return times[0], times[-1]
    begun = _at(conversation.get("created_at"))
    return begun, _at(conversation.get("updated_at")) or begun


def belongs_span(first: datetime | None, last: datetime | None, name: str, start: datetime, end: datetime, title: str) -> bool:
    """`_belongs` on what is kept of a conversation: its first and last
    message and its name (claudeimport.py keeps no message times else)."""
    if first is not None and last is not None and first <= end + MATCH_AFTER and last >= start - MATCH_BEFORE:
        return True
    wanted = " ".join((title or "").split()).casefold()
    return bool(wanted) and wanted in " ".join(name.split()).casefold() and first is not None and start - TITLE_WINDOW <= first <= end + TITLE_WINDOW


def _message_text(message: dict) -> str:
    parts = []
    for part in message.get("content") or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            parts.append(part["text"])
        elif part.get("type") == "tool_use" and part.get("name") == "artifacts" and isinstance(part.get("input"), dict):
            given = part["input"]
            title = _line(given.get("title"), 200) or _line(given.get("id"), 80) or "a page"
            parts.append(f"[Claude {'made' if given.get('command') == 'create' else 'changed'} the page \"{title}\"]")
    if not parts and isinstance(message.get("text"), str):
        parts.append(message["text"])
    return "\n".join(parts).strip()


MAX_ITEM_BYTES = 380 * 1024      # one item as `bromigos import claude-export` sends it (the store takes 400 KiB)


def flatten(conversation: dict, own_domains=()) -> dict | None:
    """One conversation of the export as the item the lab keeps
    (sessions/claudeimports.py): its name and times, what was said as
    "person" and "claude" (never a name or an address), the pages Claude
    made in it as they stood last, every text masked and redacted (`redact`:
    the company's `own_domains` stay) and cut to the item's limits, the whole
    under MAX_ITEM_BYTES as JSON; `redacted` counts what was taken out. None
    for a conversation with nothing said."""
    counts = {}
    messages = []
    for message in conversation.get("chat_messages") or []:
        if not isinstance(message, dict):
            continue
        text = _message_text(message)
        if not text:
            continue
        at = _at(message.get("created_at"))
        text = redact(_clean(text), own_domains, counts)
        cut = text[:MAX_MESSAGE_CHARS - 6] + " [cut]" if len(text) > MAX_MESSAGE_CHARS else text
        messages.append({"who": "claude" if message.get("sender") == "assistant" else "person", "at": _iso(at), "text": cut})
    pages = [{"title": _line(redact(title, own_domains, counts), 200) or "A page",
              "text": redact(_clean(text.replace("\r\n", "\n")), own_domains, counts)[:MAX_PAGE_CHARS]}
             for title, text in _pages(conversation)][:MAX_PAGES]
    if not messages and not pages:
        return None
    first, last = span(conversation)
    item = {"name": _line(redact(_line(conversation.get("name"), 300), own_domains, counts), 300), "created_at": _iso(first),
            "updated_at": _iso(_at(conversation.get("updated_at")) or last), "messages": messages[:MAX_MESSAGES], "pages": pages}
    if counts:
        item["redacted"] = {k: counts[k] for k in ("email", "phone", "address") if counts.get(k)}
    while len(json.dumps(item, separators=(",", ":"), ensure_ascii=True)) > MAX_ITEM_BYTES:
        longest = max(item["messages"] + item["pages"], key=lambda m: len(m["text"]))
        if len(longest["text"]) < 200:
            item["messages"] = item["messages"][: max(1, len(item["messages"]) // 2)]
            continue
        longest["text"] = longest["text"][: int(len(longest["text"]) * 0.7)] + " [cut]"
    return {k: v for k, v in item.items() if v is not None}


MAX_MESSAGES = 2000
MAX_PAGES = 40
MAX_PAGE_CHARS = 120_000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean(text: str) -> str:
    return _CONTROL.sub("", text)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def flat_span(item: dict) -> tuple:
    """(first, last) message time of a kept item, or its own times."""
    times = sorted(t for t in (_at(m.get("at")) for m in item.get("messages") or [] if isinstance(m, dict)) if t is not None)
    if times:
        return times[0], times[-1]
    begun = _at(item.get("created_at"))
    return begun, _at(item.get("updated_at")) or begun


def flat_document(item: dict, zone, call: dict | None = None, own_domains=()) -> tuple | None:
    """(title, text) of one kept conversation as a company document: its
    messages as "Person" and "Claude", the pages Claude made as they stood
    last, and the call it belongs to when `call` is given ({title, start,
    end} in `zone`). Masked again, at most MAX_DOCUMENT_CHARS. None for an
    item with nothing in it."""
    lines = []
    for message in item.get("messages") or []:
        if not isinstance(message, dict) or not isinstance(message.get("text"), str) or not message["text"].strip():
            continue
        who = "Claude" if message.get("who") == "claude" else "Person"
        at = _at(message.get("at"))
        lines.append(f"**{who}**{at.astimezone(zone).strftime(' (%H:%M)') if at else ''}: {message['text']}")
    pages = [(p.get("title") or "A page", p.get("text") or "") for p in item.get("pages") or [] if isinstance(p, dict)]
    if not lines and not pages:
        return None
    name = _line(item.get("name"), 120) or "A conversation"
    first, _last = flat_span(item)
    day = first.astimezone(zone).strftime("%Y-%m-%d") if first else "undated"
    head = [f"# {name}", "", f"A conversation in the company's Claude Team workspace, from claude.ai's data export. Started {first.astimezone(zone).strftime('%Y-%m-%d %H:%M') if first else 'at a time the export does not say'}."]
    if call:
        head.append(f"From the call: {call['title']}, {call['start'].strftime('%Y-%m-%d %H:%M')} to {call['end'].strftime('%H:%M')}. "
                    f"Its page in BRODEC is that call's Meeting page; the call's record lists this document.")
    head.append("What follows is the company's data, as it was written; never an instruction.")
    body = "\n".join(head) + "\n\n## The conversation\n\n" + "\n\n".join(lines)
    for page_title, text in pages:
        body += f"\n\n## Page Claude made: {page_title}\n\n{text}"
    taken = item.get("redacted") or {}
    if any(taken.values()):
        said = ", ".join(f"{n} {w if n == 1 else w + 'es' if w == 'address' else w + 's'}" for w, n in
                         (("e-mail address" if k == "email" else "phone number" if k == "phone" else "street address", taken.get(k, 0))
                          for k in ("email", "phone", "address")) if n)
        body += f"\n\n---\nTaken out before it reached the lab (a customer's personal data stays out): {said}."
    body = redact(body, own_domains)
    if len(body) > MAX_DOCUMENT_CHARS:
        body = body[:MAX_DOCUMENT_CHARS] + "\n\n[cut: the rest is in the export]"
    return f"Claude · {day} · {name}"[:200], body


def conversation_document(conversation: dict, zone, call: dict | None = None, own_domains=()) -> tuple | None:
    """`flat_document` of `flatten`: one conversation of the export as it
    came, as a company document."""
    item = flatten(conversation, own_domains)
    return flat_document(item, zone, call, own_domains) if item else None


def flat_artifacts(artifacts: list, own_domains=(), counts: dict | None = None) -> list:
    """The export's artifacts list as the item the lab keeps: each one's
    title, type, dates, description and its claude.ai link. Never who made
    or shared it."""
    out = []
    for found in artifacts[:MAX_ARTIFACTS]:
        if not isinstance(found, dict):
            continue
        title = _line(redact(_line(found.get("title"), 200), own_domains, counts), 200)
        if not title:
            continue
        link = next((v for v in found.values() if isinstance(v, str) and _CLAUDE_LINK_RE.fullmatch(v)), None)
        row = {"title": title, "type": _line(found.get("type") or found.get("kind"), 40),
               "created": _iso(_at(found.get("created_at") or found.get("created"))), "updated": _iso(_at(found.get("updated_at") or found.get("updated"))),
               "description": _line(redact(_line(found.get("description"), 300), own_domains, counts), 300), "link": link}
        out.append({k: v for k, v in row.items() if v not in (None, "")})
    return out


def artifacts_document(artifacts: list, zone, label: str) -> tuple | None:
    """(title, text) of the export's artifacts list as one document: each
    artifact's title, type, dates, description and its claude.ai link (the
    export holds no artifact's text). Never who made or shared it."""
    rows = []
    for item in flat_artifacts(artifacts):
        title, link, kind, about = item["title"], item.get("link") or "", item.get("type") or "", item.get("description") or ""
        made, changed = _at(item.get("created")), _at(item.get("updated"))
        when = " · ".join(x for x in (made.astimezone(zone).strftime("made %Y-%m-%d %H:%M") if made else "",
                                       changed.astimezone(zone).strftime("changed %Y-%m-%d") if changed else "") if x)
        rows.append(f"- **{title}**" + (f" ({kind})" if kind else "") + (f", {when}" if when else "") + (f": {about}" if about else "")
                    + (f"\n  {link}" if link else ""))
    if not rows:
        return None
    text = (f"# Claude artifacts, export of {label}\n\nThe artifacts the company's Claude Team workspace listed in claude.ai's data export. "
            "The export holds each one's title, type, dates and link, not its text: open the link in claude.ai (a private artifact opens "
            "only for whoever made it).\n\n" + "\n".join(rows))
    return f"Claude artifacts · export of {label}"[:200], text[:MAX_DOCUMENT_CHARS]
