"""An owners-only job's digest (docs/schedules.md, "Owners only").

Its issue in the control repository, which members may read, holds a stub
and the system's own marks; its text goes from the file job to the `keep`
job (`owners_digest`, compressed), and from there through the account broker
to the session store, where only the company's owners read it. Standard
library only.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import zlib

__all__ = ["STUB", "MAX_CHARS", "stub", "pack", "unpack"]

STUB = ("**For owners only.** This job's digest is kept in the app, where only the company's owners see it: open the job on the "
        "Schedules screen. Nothing of what it read or wrote is in this issue.")
# What the store keeps of one digest (sessions/migrations/041_schedule_audience.sql).
MAX_CHARS = 65536
# The most of a citation line `pack` keeps past its cut.
CITE_CHARS = 2000
_CUT = "\n\n(Cut here: the digest was longer than the store keeps.)"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# The run link at the end of a run line, kept alone when the line will not do.
_RUN_LINK = re.compile(r"\[Run\]\(https://[^()\s<>`]{1,500}\)$")
# What could open a raw HTML block or a code block on the citation's own line.
_UNSAFE = re.compile(r"[<>\x00-\x1f\x7f]|```|~~~")


KEPT_STUB = ("**Kept {days} days.** This job's digest is in the app for {days} days, then removed: open the job on the Schedules screen. "
             "Nothing of what it read or wrote is in this issue, which GitHub would keep.")


def stub(schedule_id: str, footer: list, owners: bool = True, keep_days: int = 0, requests: bool = False) -> str:
    """The issue's body: the stub (for owners only, kept only so long, or
    both), the line naming the job and its run, and the system's own marks
    (found, wrote, inputs), which hold no words of the digest. `requests`
    (a security job, docs/security-ghost.md): its tracker request block
    stays too, and its updates', so the tick can file the items it asks for
    and close those it found to be no problem; a block holds
    only those items' own text, which the private tracker shows its members
    anyway, never the digest."""
    keep = [line for line in footer if line.startswith("<!-- agent-schedule-") or line.startswith(f"Schedule `{schedule_id}`")
            or (requests and line.startswith((f"<!-- agent-tracker-request schedule={schedule_id} ", f"<!-- agent-tracker-update schedule={schedule_id} ")))]
    head = [STUB] if owners else []
    if keep_days:
        head.append(KEPT_STUB.format(days=int(keep_days)))
    return "\n\n".join(head) + "\n\n" + "\n".join(keep)


def _citation(cite: str) -> str:
    """The citation `pack` puts first: the run line itself when it is one
    plain line of at most CITE_CHARS, else the line's own trailing run
    link (`[Run](https://...)`) alone, else nothing."""
    cite = (cite or "").strip()
    if cite and len(cite) <= CITE_CHARS and not _UNSAFE.search(cite):
        return cite
    found = _RUN_LINK.search(cite)
    return found.group(0) if found else ""


def pack(title: str, text: str, url, cite: str = "") -> str:
    """The file job's output: the title (one line), the text (cut at
    MAX_CHARS, and said so) and the stub issue's address, compressed.
    `cite` is the digest's own line naming the run (or page) it came from
   . A cut drops the text's end, where that line sits, so a cut
    text starts with the citation instead, as its own paragraph: the start
    of a text is never inside a code block, an HTML comment or raw HTML,
    wherever the cut lands, so the link always renders as a link."""
    if len(text) > MAX_CHARS:
        cited = _citation(cite)
        head = cited + "\n\n" if cited else ""
        text = head + text[:MAX_CHARS - len(_CUT) - len(head)] + _CUT
    title = " ".join(_CONTROL.sub(" ", title or "").split())[:200] or "Digest"
    data = {"title": title, "body": text, "digest_url": url if isinstance(url, str) and url.startswith("https://") else None}
    return base64.b64encode(zlib.compress(json.dumps(data, ensure_ascii=True).encode("ascii"), 9)).decode("ascii")


def unpack(packed: str) -> dict | None:
    """{title, body, digest_url}, or None for anything else."""
    try:
        data = json.loads(zlib.decompress(base64.b64decode(packed or "", validate=True), bufsize=1 << 20).decode("ascii"))
    except (ValueError, binascii.Error, zlib.error, UnicodeDecodeError):
        return None
    if (not isinstance(data, dict) or set(data) != {"title", "body", "digest_url"} or not isinstance(data["body"], str) or not data["body"]
            or not isinstance(data["title"], str) or not data["title"] or (data["digest_url"] is not None and not isinstance(data["digest_url"], str))):
        return None
    return data
