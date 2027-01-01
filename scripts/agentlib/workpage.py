"""A ticket's finished work as one members' page.

Each finished piece of ghost work gets one page of the company's, for its
members: what was done (the pull request's title, its one-paragraph summary,
its link and when it merged) and its proof (agentlib/proof.py's object: the
before/after pairs, pictures, loops and demos the run stored). This module
builds the save and sends it; calling it after a merge is a separate step
(the post-merge wiring, not here).

    name(repo, number)               "work-agents-4133": the page's name, the same for the ticket every time
    body(ticket, pull, proof)        the save for the broker's page route (POST /v1/session/page)
    write(grant, body, send=None)    send it through the run's session grant: {written, status, page_id, version, why}

One page per ticket, however often it is sent. The session store keeps a
ghost's page by its run's session and the page's name (sessions/pages.py
`save`: `page_id(tenant, anchor_of(home, name))`), so the ticket's fixed name
in its own session is always the same page. The save's key is made from what
the page says, including a revision fingerprint of the full PR title,
summary and supplied proof. The same inputs are the same key and content,
which the store answers `duplicate` without a new version; new proof or a
changed pull request is a new key, a new version of that same page.

Members only, always: a ghost cannot make a page for owners, and nothing here
asks for one. No raw id goes on the page (docs/pages.md; CR-132): titles,
captions and summaries have id-shaped words taken out (pagefile.scrub), and
a stored file is shown by its file name, caption and checksum fingerprint,
never its storage key.
Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from agentlib import pagefile
from agentlib import proof as proof_mod

__all__ = ["WorkPageError", "name", "body", "write", "fingerprint", "ROUTE"]

ROUTE = "/v1/session/page"
PREFIX = "work"
# The store's limits (sessions/pages.py): a page's name (NAME_RE), a writer's save key
# (check_save), a title, a note's text, a written table's cells and columns.
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MAX_TITLE = 120
MAX_ABOUT = 200
MAX_SUMMARY = 1500
# A pull request's address, and nothing else: GitHub's host, its owner, its repository and its number, with no
# user, port, query or fragment, so it cannot carry a credential or break out of the note's Markdown link.
_URL = re.compile(r"https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})/pull/([1-9][0-9]{0,6})")
# A file's checksum on the page: all 256 bits as proquints (Wilkerson, "Proquints: identifiers that are readable,
# spellable, and pronounceable", arXiv:0901.4016; 16 bits a word, consonant-vowel-consonant-vowel-consonant), e.g.
# "lusab-babad-...", sixteen words. The whole checksum, so two different files never read the same, so a file replaced under the same name
# and caption always changes what the page says: the store keeps a save whose page reads the same as `unchanged`
# (sessions/pages.py `save`), whatever its key. No digits and no e: never id-shaped (pagefile.ID_SHAPED), never hex.
FINGERPRINT_BITS = 256
_CONSONANTS = "bdfghjklmnprstvz"
_VOWELS = "aiou"
_REF = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
KIND_WORDS = {"video": "Video", "loop": "Loop", "image": "Picture", "render": "Render", "screenshot": "Screenshot"}


class WorkPageError(ValueError):
    """The inputs cannot make a page: what is wrong, in words."""


def _number(raw, where: str) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool) or not 1 <= raw <= 10 ** 6:
        raise WorkPageError(f"{where}: a whole number from 1")
    return raw


def _repo(raw) -> str:
    if not isinstance(raw, str) or not _REPO.fullmatch(raw):
        raise WorkPageError("ticket.repo: the repository's name (agents)")
    # The name is the page's fallback title, its link's words and its table's cells: one that reads as an id (hex with a
    # digit, seven or more digits, a session's id) would put an id on the page (CR-132), so no page is made for it.
    if pagefile.id_shaped(raw):
        raise WorkPageError("ticket.repo: a name that reads as an id, never shown on a page")
    return raw


def _owner(raw) -> str:
    if not isinstance(raw, str) or not _OWNER.fullmatch(raw):
        raise WorkPageError("ticket.owner: the login of the repository's owner on GitHub")
    return raw


def fingerprint(sha256: str) -> str:
    """A file's checksum as people read it on the page: all 256 bits as sixteen proquints joined by -."""
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise WorkPageError("a proof file's sha256: 64 hex characters")
    words = []
    for at in range(0, FINGERPRINT_BITS // 4, 4):
        n = int(sha256[at:at + 4], 16)
        words.append(_CONSONANTS[n >> 12] + _VOWELS[(n >> 10) & 3] + _CONSONANTS[(n >> 6) & 15] + _VOWELS[(n >> 4) & 3] + _CONSONANTS[n & 15])
    return "-".join(words)


def _digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def _text(raw, most: int) -> str:
    """One line of plain words: ids taken out, cut to `most` at a word."""
    text = " ".join(pagefile.scrub(raw if isinstance(raw, str) else "").split())
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0] + "…"


def name(repo: str, number: int) -> str:
    """The ticket's page name: `work-<repo>-<number>`, as the store's names
    are (lower case, a-z, 0-9 and -, at most 60). The same ticket always
    gives the same name; the repository's part is cut before the number is."""
    number = _number(number, "ticket.number")
    slug = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]", "-", _repo(repo).lower())).strip("-") or "repo"
    tail = f"-{number}"
    made = f"{PREFIX}-{slug[:60 - len(PREFIX) - 1 - len(tail)].strip('-')}{tail}"
    assert _NAME.fullmatch(made), made
    return made


def _proof_rows(proof: dict | None) -> list:
    """The proof's files, one row each: what it is, what it shows, its file name and its checksum's fingerprint.
    proof.build keeps only files with a sha256; one without is refused here, not shown without it."""
    if proof_mod.empty(proof):
        return []
    rows = []

    def row(ref: dict, label: str) -> None:
        rows.append([label, _text(ref.get("caption"), pagefile.MAX_CELL) or None, _text(ref.get("name"), pagefile.MAX_CELL) or None,
                     fingerprint(ref.get("sha256"))])

    for n, pair in enumerate(proof.get("pairs") or [], 1):
        row(pair["before"], f"Before, pair {n}")
        row(pair["after"], f"After, pair {n}")
    for ref in proof.get("stills") or []:
        row(ref, KIND_WORDS.get(ref.get("kind"), "Picture"))
    for ref in (proof.get("loops") or [])[:1]:
        row(ref, "Loop")
    if proof.get("demo"):
        row(proof["demo"], "Narrated demo")
    if proof.get("vertical"):
        row(proof["vertical"], "Vertical cut")
    for ref in proof.get("videos") or []:
        row(ref, "Video")
    return rows[:pagefile.MAX_ROWS]


def _merged(raw) -> str | None:
    """When it merged, to the second, in UTC ("2026-12-18 at 10:04:00 UTC"; with a space alone the store reads the date and
    hour as a phone number), from an ISO time with its zone. None (GitHub's `merged_at` for a pull request not merged) is
    not merged; anything else that is not such a time is refused, never shown as not merged."""
    if raw is None:
        return None
    wrong = WorkPageError("pull.merged_at: an ISO time with its zone (2026-12-18T10:04:00Z), or null when not merged")
    if not isinstance(raw, str):
        raise wrong
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise wrong from None
    if when.tzinfo is None:
        raise wrong
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d at %H:%M:%S UTC")


def body(ticket: dict, pull: dict, proof: dict | None = None) -> dict:
    """The save for the ticket's page. `ticket`: {owner, repo, number, title, ref?}
    (`ref` its tracker key); `pull`: {number, title, url, merged_at?,
    summary?} (`url` this pull request's own GitHub address in the ticket's repository, `merged_at` an ISO time with its zone
    or None when not merged, `summary` the receipt's
    plain words); `proof`: proof.build's object, or None for none.
    Raises WorkPageError when the ticket or pull request cannot be named, or its merge time is not one."""
    if not isinstance(ticket, dict) or not isinstance(pull, dict):
        raise WorkPageError("a ticket and a pull request, each an object")
    owner, repo, number = _owner(ticket.get("owner")), _repo(ticket.get("repo")), _number(ticket.get("number"), "ticket.number")
    page_name = name(repo, number)
    pr_number = _number(pull.get("number"), "pull.number")
    url = pull.get("url")
    found = _URL.fullmatch(url) if isinstance(url, str) else None
    # The whole repository (owner and name; GitHub reads neither by case) and the number: another owner's repository of the
    # same name is another pull request.
    if (found is None or found.group(1).lower() != owner.lower() or found.group(2).lower() != repo.lower()
            or int(found.group(3)) != pr_number):
        raise WorkPageError(f"pull.url: this pull request's own address, https://github.com/{owner}/{repo}/pull/<number>")
    url_owner = found.group(1)
    if pagefile.id_shaped(url_owner):
        # Encode this path segment after validation so the destination stays the same.
        encoded_owner = "".join(f"%{ord(char):02X}" for char in url_owner)
        url = url[:found.start(1)] + encoded_owner + url[found.end(1):]
    ref = ticket.get("ref") if isinstance(ticket.get("ref"), str) and _REF.fullmatch(ticket["ref"]) else None
    full_title, full_summary = (pull.get(field) if isinstance(pull.get(field), str) else "" for field in ("title", "summary"))
    title = _text(ticket.get("title"), MAX_TITLE) or _text(full_title, MAX_TITLE) or f"{repo}#{number}"
    pr_title = _text(full_title, 200) or title
    merged = _merged(pull.get("merged_at"))
    summary = _text(full_summary, MAX_SUMMARY)
    # The store compares rendered declarations as well as save keys.
    revision = fingerprint(_digest([full_title, full_summary, proof or None]))

    words = [f"**{pr_title}**", ""]
    if summary:
        words += [summary, ""]
    words.append(f"[{repo}#{pr_number}]({url})" + (f", merged {merged[:10]}." if merged else ", not merged yet."))
    facts = [["Ticket", f"{repo}#{number}" + (f" ({ref})" if ref else "")],
             ["Pull request", f"{repo}#{pr_number}: {pr_title}"[:pagefile.MAX_CELL]],
             ["Merged", merged or "Not yet"],
             ["Proof", proof_mod.summary(proof) or "None stored"],
             ["Proof and PR text revision", revision]]
    widgets = [
        {"id": "done", "kind": "note", "title": "What was done", "hint": "The pull request's title and summary, and its link",
         "size": "wide", "options": {"text": "\n".join(words)}},
        {"id": "facts", "kind": "table", "title": "The work", "hint": "The ticket, its pull request and when it merged",
         "options": {"columns": ["What", "Which"], "rows": facts}},
    ]
    rows = _proof_rows(proof)
    if rows:
        widgets.append({"id": "proof", "kind": "table", "title": "Proof", "size": "wide",
                        "hint": "The pictures and clips the work stored to show itself, with what each shows",
                        "options": {"columns": ["Kind", "What it shows", "File", "Checksum"], "rows": rows}})
    else:
        widgets.append({"id": "proof", "kind": "note", "title": "Proof", "hint": "The pictures and clips the work stored to show itself",
                        "options": {"text": "This work stored no pictures or clips."}})
    about = _text(f"The finished work of {repo}#{number}" + (f" ({ref})" if ref else "") + ": what was done and its proof", MAX_ABOUT)
    out = {"schema": 1, "name": page_name, "title": title, "about": about, "audience": "members", "pinned": False,
           "why": "this ticket's finished work and its proof", "state": "final", "widgets": widgets, "topics": ["work"],
           # One page per ticket on purpose, made even beside pages like it (docs/pages.md, "Close pages").
           "because": "one page for each ticket's finished work"}
    digest = _digest(out)
    out["key"] = f"{page_name[:46]}-{digest[:16]}"
    assert _KEY.fullmatch(out["key"]), out["key"]
    return out


def write(grant: dict, save: dict, send=None) -> dict:
    """Send the page through the run's session grant (the broker names the
    writer a ghost and the store keeps it in the run's own session). `send`
    is ghosts_mcp.with_retries unless given. A failure to reach the broker
    is raised, not hidden; an answer that is not 200 comes back as
    `{written: False, status, why}`."""
    if send is None:
        import ghosts_mcp

        send = ghosts_mcp.with_retries
    status, answer = send(grant, "POST", ROUTE, save)
    answer = answer if isinstance(answer, dict) else {}
    if status != 200:
        reason = answer.get("reason") or answer.get("error")
        if isinstance(reason, dict):
            reason = reason.get("message") or reason.get("code")
        return {"written": False, "status": status, "why": f"the broker answered {status}" + (f": {str(reason)[:160]}" if reason else "")}
    version = answer.get("version")
    return {"written": True, "status": answer.get("status"), "page_id": answer.get("page_id"),
            "version": version if isinstance(version, int) and not isinstance(version, bool) else None,
            "why": f"page {save['name']}: version {version} ({answer.get('status')})"}
