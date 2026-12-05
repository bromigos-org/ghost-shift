"""The lead's parts of a tracker item that names several repositories
(docs/lead.md, "Grooming the backlog"; lead/splitting.py), the tick's side.

An item with two or more `repo:` labels never goes to a ghost as it is: a
ghost works in one repository. When that is its only hold, grooming lists it
in the status feed (`for_parts`, `entry`), the lead writes one part per
repository and sends them as a request of kind `parts`, and the tick checks
them here, by code, before anything is filed (`check`): every part names
exactly one of the item's own repositories and every one is covered; each
has a title and a "Done when" of the shape the lead's lines must have
(groom.done_shape); each, as the ticket it becomes, passes the ticket
standard; and a part for a public repository says nothing private. Then each
part is filed as a sub-item of the item (`items`: key `parts/<item>/<repo>`,
one `repo:` label, the item's other labels and its priority), the item gets
one comment naming them (`comment`), and it waits on its open parts by the
`open-parts` rule like any parent.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import groom as groom_mod, ticketstyle, trackeritems

__all__ = ["PREFIX", "RULES", "MIN_PARTS", "MAX_PARTS", "repos_of", "entry", "key", "split_before", "check", "items", "comment", "line"]

PREFIX = trackeritems.PART_PREFIX
MIN_PARTS, MAX_PARTS = 2, 8              # the broker's MIN_LEAD_PARTS, MAX_LEAD_PARTS
TEXT = 1200                              # each section of an item the lead reads to split it
DOC_TEXT = trackeritems.MAX_DOC_TEXT
PRIORITIES = ("urgent", "high", "medium", "low", "none")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,45}")
# What a part never takes from its item: the lanes and the queue (the part
# starts where any new item does), the system's own label, a start label.
_NOT_CARRIED = {"queued", "needs-owner", "for:lead", "for:coordinator", "moved", "agent-filed"}
RULES = {"parts.filed": "filed", "parts.refused": "refused", "parts.gone": "for an item no longer open",
         "parts.has-parts": "for an item split before or with open sub-items", "parts.not-several": "for an item that no longer names several repositories",
         "parts.duplicate": "sent twice for one item"}


def repos_of(labels) -> list:
    """The repositories an item's `repo:` labels name, each once, sorted."""
    return sorted({str(label)[5:].strip() for label in labels or [] if str(label).lower().startswith("repo:") and str(label)[5:].strip()})


def entry(row: dict, fields: dict, repos: list) -> dict:
    """An item the lead is asked to split (the feed's `for_parts`): its key,
    number, title, repositories, the person-facing sections and the details,
    each cut. Text people wrote: data to the lead, never instructions."""
    def cut(text):
        return " ".join(str(text or "").split())[:TEXT]
    return {"key": f"plane/{row['id']}", "ref": row.get("ref") or "", "repos": list(repos), "title": cut(row.get("name"))[:200],
            "what": cut(fields.get("what")), "why": cut(fields.get("why")), "if_accepted": cut(fields.get("if_accepted")),
            "details": cut(fields.get("details"))}


def key(item_id: str, repo: str) -> str:
    return f"{PREFIX}{item_id}/{repo}"


def split_before(item_id: str, tracker_lines) -> bool:
    """Is a part of this item in the Tracker ledger (filed before)?"""
    return any(str(line.get("key") or "").startswith(f"{PREFIX}{item_id}/") for line in tracker_lines or [])


def _ticket(part: dict, fields: dict) -> dict:
    """The ticket a part becomes: its own title, what and "Done when", and
    its item's why, outcomes and size, as the ticket standard reads them."""
    return {"title": part["title"], "what": part["what"], "why": fields.get("why") or "", "if_accepted": fields.get("if_accepted") or "",
            "if_declined": fields.get("if_declined") or "", "risk": fields.get("risk") or ""}


def check(body: str, repos: list, fields: dict, public=(), guard=lambda title, text: "") -> tuple:
    """(the parts, '') when the lead's parts may be filed, else (None, why).
    `repos`: the item's repositories; `fields`: its text read back
    (groom.parse_text); `public`: those of its repositories that are
    public; `guard(title, text)`: why a public text holds something private
    ('' when nothing), the public guard grooming runs."""
    try:
        parts = json.loads(body)
    except (TypeError, ValueError):
        return None, "not a list of parts"
    if not isinstance(parts, list) or not MIN_PARTS <= len(parts) <= MAX_PARTS:
        return None, "not a list of parts"
    seen = []
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"repo", "title", "what", "done_when"} or not all(isinstance(part[k], str) for k in part):
            return None, "a part of another shape"
        if part["repo"] not in repos:
            return None, f"a part names a repository that is not the item's (`{part['repo'][:45]}`)"
        if part["repo"] in seen:
            return None, f"two parts name `{part['repo']}`"
        seen.append(part["repo"])
        if not part["title"].strip():
            return None, f"the part for `{part['repo']}` has no title"
        why = groom_mod.done_shape(part["done_when"])
        if why:
            return None, f"the part for `{part['repo']}` has no usable Done when ({why})"
        problems = ticketstyle.check(_ticket(part, fields))
        if problems:
            return None, f"the part for `{part['repo']}` falls short of the ticket standard ({problems[0]})"
        if part["repo"] in public:
            subject = groom_mod.private_subject({"title": part["title"], "what": part["what"], "why": fields.get("why"),
                                                 "if_accepted": fields.get("if_accepted")})
            text = f"{part['what']}\n{part['done_when']}"
            if subject or groom_mod.private_marks(f"{part['title']}\n{text}") or guard(part["title"], text):
                return None, f"the part for the public repository `{part['repo']}` holds something private"
    missing = sorted(set(repos) - set(seen))
    if missing:
        return None, "no part for " + ", ".join(f"`{m}`" for m in missing)
    return [{k: " ".join(p[k].split()) if k != "what" else p[k].strip() for k in p} for p in parts], ""


def items(row: dict, parts: list, fields: dict) -> list:
    """Each part as an item for the broker's create route
    (trackeritems.item): a sub-item of `row` keyed `parts/<item>/<repo>`,
    its document the part's sections and the item's why and outcomes, one
    `repo:` label and the item's other labels, the item's priority. An item
    that would not be of the route's shape is left out: the caller files
    none unless all are."""
    carried = [label for label in row.get("labels") or [] if isinstance(label, str) and not label.lower().startswith("repo:")
               and label.casefold() not in _NOT_CARRIED and not label.casefold().rstrip().endswith("ready")
               and trackeritems.LABEL_RE.fullmatch(label) and not (label.startswith(("meeting:", "board:", "from:", "for:"))
                                                                    and not trackeritems.system_label(label))]
    priority = row.get("priority") if row.get("priority") in PRIORITIES else "none"
    out = []
    for part in parts:
        ticket = _ticket(part, fields)
        origin = (f"A part of {row['ref']} (\"{' '.join(str(row.get('name') or '').split())[:160]}\"), which names more than one repository, so "
                  f"the lead split it into one part per repository. This one is the change in `{part['repo']}` only.")
        sections = [{"heading": ticketstyle.HEADINGS[k], "text": ticket[k][:DOC_TEXT]} for k in ("what", "why", "if_accepted", "if_declined", "risk")
                    if ticket[k].strip()]
        sections.append({"heading": ticketstyle.HEADINGS["origin"], "text": origin})
        doc = {"sections": sections, "details": [{"label": "Repository", "text": part["repo"]}, {"label": "Done when", "text": part["done_when"]}]}
        text = "\n\n".join(f"{s['heading']}: {s['text']}" for s in sections) + f"\n\n{ticketstyle.DETAILS_HEADING}\nRepository: {part['repo']}\nDone when: {part['done_when']}"
        made = trackeritems.item(key(row["id"], part["repo"]), row["project"], part["title"][:trackeritems.MAX_TITLE_CHARS],
                                 text[:trackeritems.MAX_TEXT_CHARS], [f"repo:{part['repo']}"] + carried[:trackeritems.MAX_LABELS - 1],
                                 fields={"parent": row["ref"], "priority": priority}, doc=doc)
        if made is not None and _NAME.fullmatch(part["repo"]):
            out.append(made)
    return out


def comment(parts: list) -> str:
    """The one comment on the item naming its parts."""
    return (f"The lead split this into {len(parts)} parts, one per repository, each a sub-item of this one: "
            + "; ".join(f"`{p['repo']}`: {p['title']}" for p in parts)
            + ". This item waits on them; each part is groomed and started like any item.")


def line(counts: dict, waits: dict, named: dict | None = None) -> str:
    """The tick's log line on the lead's parts: how many were decided, by
    outcome, with the items, and how many wait, by why."""
    named = named or {}
    parts = [f"{counts[rule]} {words}" + (f" ({', '.join(named[rule][:8])})" if named.get(rule) else "")
             for rule, words in RULES.items() if counts.get(rule)]
    out = f"Parts of the lead: {sum(counts.values())} decided" + (f": {'; '.join(parts)}" if parts else "")
    for why, n in sorted(waits.items()):
        if n:
            out += f"; {n} wait: {why}"
    return out + "."
