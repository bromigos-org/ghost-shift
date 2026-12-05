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
_CUT = "\n\n(Cut here: the digest was longer than the store keeps.)"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


KEPT_STUB = ("**Kept {days} days.** This job's digest is in the app for {days} days, then removed: open the job on the Schedules screen. "
             "Nothing of what it read or wrote is in this issue, which GitHub would keep.")


def stub(schedule_id: str, footer: list, owners: bool = True, keep_days: int = 0, requests: bool = False) -> str:
    """The issue's body: the stub (for owners only, kept only so long, or
    both), the line naming the job and its run, and the system's own marks
    (found, wrote, inputs), which hold no words of the digest. `requests`
    (a security job, docs/security-ghost.md): its tracker request block
    stays too, so the tick can file the items it asks for; the block holds
    only those items' own text, which the private tracker shows its members
    anyway, never the digest."""
    keep = [line for line in footer if line.startswith("<!-- agent-schedule-") or line.startswith(f"Schedule `{schedule_id}`")
            or (requests and line.startswith(f"<!-- agent-tracker-request schedule={schedule_id} "))]
    head = [STUB] if owners else []
    if keep_days:
        head.append(KEPT_STUB.format(days=int(keep_days)))
    return "\n\n".join(head) + "\n\n" + "\n".join(keep)


def pack(title: str, text: str, url) -> str:
    """The file job's output: the title (one line), the text (cut at
    MAX_CHARS, and said so) and the stub issue's address, compressed."""
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - len(_CUT)] + _CUT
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
