from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

from agentlib.coordination import parse

if TYPE_CHECKING:
    from lead import Job, Lead


def intake(lead: Lead, job: Job) -> dict | None:
    from lead import _open, read_secret

    if parse(job.text) is None:
        return None
    if job.provenance != "owner_verified" or job.channel != "brodec-dm":
        return lead._finish(job, "kept", "No coordination sent: this needs your verified private BRODEC message.")
    token = read_secret(lead.settings.sessions_token_file)
    if not lead.settings.sessions_url or not token:
        return lead._finish(job, "kept", "No coordination sent: the session store connection is not configured.")
    body = {"text": job.text, "ref": job.ref, "provenance": job.provenance, "channel": job.channel}
    request = urllib.request.Request(lead.settings.sessions_url + "/v1/coordinate", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with _open(request, timeout=4) as response:
            raw = response.read(128 * 1024 + 1)
            if response.status != 200 or len(raw) > 128 * 1024:
                return lead._finish(job, "kept", "Coordination delivery is unconfirmed. Check the session messages before sending another nudge.")
            receipt = json.loads(raw)
    except urllib.error.HTTPError as error:
        error.close()
        return lead._finish(job, "kept", f"No coordination confirmed: the store refused it (HTTP {error.code}). Check the company, session and owner binding.")
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed. Check the session messages before sending another nudge.")
    if (not isinstance(receipt, dict) or receipt.get("schema") != 1 or not isinstance(receipt.get("receipts"), list)
            or not isinstance(receipt.get("command_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", receipt["command_id"])):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned no receipt.")
    rows = receipt["receipts"]
    states = ("queued", "delivered", "read", "answered", "acknowledged", "held", "refused", "expired", "stale_pane", "declined", "withdrawn")
    if (len(rows) > 25 or any(not isinstance(row, dict) or type(row.get("http_status")) is not int
                             or not 200 <= row["http_status"] <= 599
                             or (row["http_status"] == 200 and row.get("state") not in states) for row in rows)):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned an invalid receipt.")
    queued = [r for r in rows if r.get("http_status") == 200 and r.get("state") in ("queued", "delivered", "read", "answered", "acknowledged")]
    if any(not isinstance(r.get("message_id"), str) or not r["message_id"] or not isinstance(r.get("delivery"), dict)
           or r["delivery"].get("when") not in ("now", "next_run", "ended") for r in queued):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned an invalid delivery receipt.")
    counts = receipt.get("counts")
    if (not isinstance(counts, dict) or set(counts) != {"active", "next_run", "ended", "refused", "inactive", "pending"}
            or any(type(n) is not int or n < 0 for n in counts.values()) or type(receipt.get("recipients")) is not int
            or sum(counts.values()) != receipt["recipients"]):
        return lead._finish(job, "kept", "Coordination delivery is unconfirmed: the store returned invalid counts.")
    line = (f"Coordination {receipt['command_id'][:12]} recorded: {counts['active']} active recipients (read unconfirmed), "
            f"{counts['next_run']} queued for their next run, {counts['pending']} awaiting delivery, {counts['ended']} ended, "
            f"{counts['refused']} held or refused, {counts['inactive']} no longer deliverable. No new run started.")
    if receipt["recipients"] == 0:
        line = f"Coordination {receipt['command_id'][:12]}: no matching open ghost sessions; no messages sent."
    return lead._finish(job, "coordinated", line, coordination=receipt)
