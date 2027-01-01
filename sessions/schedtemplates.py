"""The Schedules screen's templates (docs/sessions.md, "The Schedules screen",
"Templates"): ready jobs a company can add, each with what it does, its
usual schedule and model, and its track record where a job made from it runs
in a company the person belongs to ("found something in 4 of 10 runs").

The templates are files in the engine's repository (`templates/schedules/`,
the schedule file's shape), carried in the store's image. The store reads
their front matter only and never serves a template's prompt: adding a job
from one is the tick's (it copies the file). Part of the session store's
image; standard library only, and nothing of sessions.py.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta

import overview  # beside this file
import schedact  # beside this file
import schedboard  # beside this file
from agentlib import whenwords  # carried in the image

__all__ = ["load", "listing", "front_matter", "TRACK_DAYS"]

TRACK_DAYS = 28
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")
_HERE = os.path.dirname(os.path.abspath(__file__))
# In the image beside this file; in the repository at its root.
PLACES = (os.path.join(_HERE, "templates", "schedules"), os.path.join(os.path.dirname(_HERE), "templates", "schedules"))
KEYS = ("name", "purpose", "category", "when", "tools", "may_file", "model", "auto_start", "file_to")


def front_matter(text: str) -> dict:
    """The few keys a card shows, from a template's front matter. Comments
    and every other key are left out; the prompt is never read."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        found = re.match(r"^([a-z_]+):\s*(.*?)\s*$", line)
        if not found or found.group(1) not in KEYS:
            continue
        key, value = found.group(1), found.group(2)
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = value[1:-1]
        if key == "tools":
            value = [t.strip() for t in value.strip("[]").split(",") if t.strip()]
        elif key == "may_file":
            value = overview.MAY_FILE_ALL if value == "all" else int(value) if value.isdigit() else 0
        elif key == "auto_start":
            value = value == "true"
        out[key] = value
    return out


def load(places=PLACES) -> dict:
    """{id: front matter} of every template, from the first place that has
    them."""
    for place in places:
        if os.path.isdir(place):
            out = {}
            for name in sorted(os.listdir(place)):
                if name.endswith(".md") and _ID.fullmatch(name[:-3]):
                    with open(os.path.join(place, name), encoding="utf-8") as handle:
                        meta = front_matter(handle.read(16384))
                    if meta.get("name") and whenwords.parse_file(meta.get("when")):
                        out[name[:-3]] = meta
            return out
    return {}


_TIERS = {"local": "local", "gateway": "frontier", "frontier": "subscription"}


def _track(pool, tenants: list, template_id: str, now) -> dict | None:
    """Where a job made from the template runs (its record's `template`, or
    the job of the same id), its finished runs of the last four weeks and
    how many found something."""
    runs, found, where = 0, 0, []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            jobs = [r[0] for r in overview._schedule_rows(conn, tenant, role=role) if r[0] == template_id or (r[2] or {}).get("template") == template_id]
            if not jobs:
                continue
            where.append(tenant.slug)
            for result, words, tickets in conn.execute(
                    "SELECT result, words, tickets FROM schedule_run WHERE tenant_id = %s AND schedule_id = ANY(%s) AND at >= %s",
                    (tenant.id, jobs, now - timedelta(days=TRACK_DAYS))).fetchall():
                outcome = schedboard.outcome_of(result, words, tickets)
                if outcome in ("found", "nothing", "skipped"):
                    runs += 1
                    found += outcome == "found"
    if not where:
        return None
    words = f"found something in {found} of {runs} runs" if runs else "no finished runs in the last four weeks"
    return {"runs": runs, "found": found, "rate": round(found / runs, 3) if runs else None, "words": words, "companies": where, "days": TRACK_DAYS}


def listing(pool, tenants: list, now, viewer_tz: str | None, templates: dict | None = None) -> dict:
    """GET /v1/schedule-templates."""
    out = []
    for template_id, meta in sorted((templates if templates is not None else load()).items()):
        parsed = whenwords.parse_file(meta["when"])
        tier = _TIERS.get(meta.get("model") or "", "subscription")
        model = schedboard.model_of({"model_tier": tier, "model": None})
        out.append({
            "id": template_id, "name": meta["name"], "purpose": meta.get("purpose"), "category": meta.get("category") or "brief",
            "when": {"file": meta["when"], "words": whenwords.words(parsed, viewer_tz, viewer_tz, now), "structured": whenwords.structured(parsed)},
            "model": {"path": model["path"], "label": model["label"], "cost_words": model["cost_words"], "paid": model["paid"]},
            "reads": schedboard.reads_of(meta), "may_file": meta.get("may_file") or 0,
            "may_file_words": schedboard.may_file_words(meta),
            # What the owner confirms (`confirm: true` when it is added), where a job from it acts by itself.
            "confirm": schedact.template_acts(meta), "track": _track(pool, tenants, template_id, now),
        })
    return {"schema": 1, "companies": overview.company_rows(tenants), "templates": out}
