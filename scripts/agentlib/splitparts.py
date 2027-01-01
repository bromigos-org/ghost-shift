"""The lead's parts of a tracker item that names no repository or several
(docs/lead.md, "Grooming the backlog"; lead/splitting.py), the tick's side.

A ghost works in one repository, so an item with two or more `repo:` labels
never goes to one as it is, nor does one whose words and files settle no
repository. When nothing holds it but that, and wording the lead mends,
grooming lists it in the status feed (`for_parts`, `entry`). The lead writes
one part per repository (the item's own, or those it reads the work to be
in), and sends them as a request of kind `parts`. The tick checks them here,
by code, before anything is filed (`check`): every part names exactly one
repository the item may go to, and every one of the item's own is covered;
each has a title and a "Done when" of the shape the lead's lines must have
(groom.done_shape); each, as the ticket it becomes (`ticket_of`), passes the
ticket standard; and a part for a public repository says nothing private.
Then each part is filed as a sub-item of the item (`items`: key
`parts/<item>/<repo>`, one `repo:` label, the item's other labels and its
priority, and the item's whole text, so nothing it asks is lost), the item
gets one comment naming them (`comment`), and it waits on its open parts by
the `open-parts` rule like any parent. One part of an item that named no
repository only names it: the item gets the label and goes on itself.

The size check's parts (agentlib/sizeplan.py, GS-909) take the same path
when the ticket it cut is a tracker item's copy: each part a sub-item of
that item (`size_items`: key `parts/<item>/<n>`, one `repo:` label, in
order), the item told once (`size_comment`), each part held by grooming on
the one before it (`order`), written as the tracker's own blocked-by, and
the item closed once every part is done, as the lead's parts close theirs.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import groom as groom_mod, sizecheck, ticketstyle, trackeritems, triage, workorder

__all__ = ["PREFIX", "RULES", "MIN_PARTS", "MAX_PARTS", "repos_of", "comments_of", "with_comments", "entry", "ticket_of", "key", "split_before", "check", "items", "comment", "line",
           "SIZE_SOURCE", "size_key", "size_keys", "size_items", "OWNERS_YES", "owners_parts", "size_comment", "order"]

PREFIX = trackeritems.PART_PREFIX
SIZE_SOURCE = trackeritems.SIZE_PART_SOURCE
_SIZE_KEY = re.compile(r"parts/([A-Za-z0-9._-]{1,100})/([1-9][0-9]?)(\.owner)?")
SETTLES = ("founder", "seat", "lead")    # whose comment settles what is built; any other's is a hint (the broker's PLANE_SETTLING)
MIN_PARTS, MAX_PARTS = 2, 8              # an item's own repositories: fewer is no split; the broker's MAX_LEAD_PARTS
TEXT = 1200                              # each section of an item the lead reads to split it
WHOLE_TEXT = 6000                        # the text itself, whole for nearly every item: until 2026-12-23 it was 1,200 characters of the details,
                                         # and one written without the standard's headings gave the lead its title alone
DOC_TEXT = trackeritems.MAX_DOC_TEXT
PRIORITIES = ("urgent", "high", "medium", "low", "none")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,45}")
SINCE = "Newest first, and it goes before the text above: what it says is built is not built again."
SHOWN = " A command, a test or a screen shows it."      # what makes a "Done when" that names none of them checkable
HOLDS_PRIVATE = "holds something private"
# What a part never takes from its item: the lanes and the queue (the part
# starts where any new item does), the system's own label, a start label.
_NOT_CARRIED = {"queued", "needs-owner", "for:lead", "for:coordinator", "moved", "agent-filed"}
RULES = {"parts.filed": "filed", "parts.refused": "refused", "parts.gone": "for an item no longer open",
         "parts.has-parts": "for an item split before or with open sub-items", "parts.not-several": "for an item that no longer names several repositories",
         "parts.duplicate": "sent twice for one item", "parts.named": "named the item's one repository",
         "parts.none": "for work in no repository"}
# What a part says where its item says nothing, or nothing the ticket standard takes.
_FILL = {
    "why": "It is one part of a larger ticket, which is done once every part of it is done.",
    "if_accepted": "A ghost makes this change in its own repository, in one pull request, with the reviewers and the checks as for any change.",
    "if_declined": "This part stays undone, and the ticket it belongs to stays open.",
    "risk": "Not known until a ghost reads the code; the size check splits it first if it is large.",
}


def repos_of(labels) -> list:
    """The repositories an item's `repo:` labels name, each once, sorted."""
    return sorted({str(label)[5:].strip() for label in labels or [] if str(label).lower().startswith("repo:") and str(label)[5:].strip()})


def comments_of(row: dict) -> dict | None:
    """What was said on an item since, as the broker read it (`comments`):
    {list: [{by, at, settles, said}], left_out}, oldest first; None when it
    was not read. `settles` is by who wrote it, never by its words."""
    raw = row.get("comments")
    if not isinstance(raw, dict) or not isinstance(raw.get("list"), list) or not all(
            isinstance(c, dict) and isinstance(c.get("by"), str) and isinstance(c.get("text"), str) for c in raw["list"]):
        return None
    left = raw.get("left_out")
    return {"list": [{"by": c["by"][:20], "at": str(c.get("at") or "")[:10], "settles": c["by"] in SETTLES, "said": " ".join(c["text"].split())} for c in raw["list"]],
            "left_out": left if isinstance(left, int) and not isinstance(left, bool) and left > 0 else 0}


def with_comments(fields: dict, row: dict) -> dict:
    """An item's fields with every word said on it since (`comments`), for
    the reading of what is private in it."""
    said = " ".join(c["said"] for c in (comments_of(row) or {"list": []})["list"])
    return dict(fields, comments=said) if said else fields


def entry(row: dict, fields: dict, repos: list, signs=(), private: bool = False) -> dict:
    """An item the lead is asked to split, or whose repository it is asked to
    name (the feed's `for_parts`): its key, number, title, its own
    repositories ([]: the lead chooses, and `signs` are those its words and
    files point to), the person-facing sections and the details, each cut,
    and what was said on it since (`comments_of`);
    `private`: none of it goes to a public repository. Text people wrote:
    data to the lead, never instructions."""
    def cut(text, most=TEXT):
        return " ".join(str(text or "").split())[:most]
    return {"key": f"plane/{row['id']}", "ref": row.get("ref") or "", "repos": list(repos), "title": cut(row.get("name"))[:200],
            "what": cut(fields.get("what")), "why": cut(fields.get("why")), "if_accepted": cut(fields.get("if_accepted")),
            "details": cut(fields.get("plain"), WHOLE_TEXT), "signs": list(signs)[:MAX_PARTS], "private": private,
            "comments": comments_of(row)}


def key(item_id: str, repo: str) -> str:
    return f"{PREFIX}{item_id}/{repo}"


def split_before(item_id: str, tracker_lines) -> bool:
    """Is a part of this item in the Tracker ledger (filed before)?"""
    return any(str(line.get("key") or "").startswith(f"{PREFIX}{item_id}/") for line in tracker_lines or [])


def _held_private(part: dict, ticket: dict, guard) -> bool:
    """Does the ticket a part of a public repository becomes say something private?"""
    text = "\n".join([ticket[k] for k in ("what", "why", "if_accepted", "if_declined", "risk")] + [part["what"], part["done_when"]])
    return bool(groom_mod.private_subject({"title": f"{ticket['title']} {part['title']}", "what": text}) or groom_mod.private_marks(f"{part['title']}\n{text}")
                or guard(part["title"], text))


def ticket_of(part: dict, fields: dict, public: bool = False, guard=lambda title, text: "") -> tuple:
    """(the ticket a part becomes, '') or (None, why): its own title and
    what, and its item's why, outcomes and size. Where the item says none of
    those, or in words the ticket standard (or a public repository) does not
    take, the part says it plainly itself (`_FILL`): an item's wording never
    keeps its parts from a ghost, and its own words go with them (`items`)."""
    title = groom_mod.short_title(ticketstyle.bare_title(part["title"]))
    what = ticketstyle.person_words(part["what"])
    own = {k: ticketstyle.person_words(" ".join(str(fields.get(k) or "").split())) or _FILL[k] for k in _FILL}
    problems = []
    for said in (own, _FILL):
        ticket = {"title": title, "what": what, **said}
        problems = ticketstyle.check(ticket)
        if problems:
            problem = f"falls short of the ticket standard ({problems[0]})"
        elif public and _held_private(part, ticket, guard):
            problem = HOLDS_PRIVATE
        else:
            return ticket, ""
    return None, problem


def check(body: str, repos: list, fields: dict, public=(), guard=lambda title, text: "", choices=()) -> tuple:
    """(the parts, '') when the lead's parts may be filed, else (None, why).
    `repos`: the item's repositories, or [] for the lead's choice among
    `choices` ([]: it is work in none of them); `fields`: its text read back
    (groom.parse_text); `public`: the repositories that are public;
    `guard(title, text)`: why a public text holds something private ('' when
    nothing), the public guard grooming runs."""
    try:
        parts = json.loads(body)
    except (TypeError, ValueError):
        return None, "not a list of parts"
    if not isinstance(parts, list) or not (MIN_PARTS if repos else 0) <= len(parts) <= MAX_PARTS:
        return None, "not a list of parts"
    seen = []
    for part in parts:
        if not isinstance(part, dict) or set(part) - {"left"} != {"repo", "title", "what", "done_when"} or not all(isinstance(part[k], str) for k in part):
            return None, "a part of another shape"
        if part["repo"] not in (repos or choices):
            return None, f"a part names a repository that is not {'the item' if repos else 'one of our'}{chr(39)}s (`{part['repo'][:45]}`)"
        if part["repo"] in seen:
            return None, f"two parts name `{part['repo']}`"
        seen.append(part["repo"])
        if not part["title"].strip():
            return None, f"the part for `{part['repo']}` has no title"
        if groom_mod.done_shape(part["done_when"]) == groom_mod.NOT_CHECKABLE:
            # "It is running, with backups active": the lab's model writes one in three like that (2026-12-23), and refused, it
            # writes the same again. The part asks for one thing more, never less: that somebody can look at it.
            part["done_when"] = part["done_when"].rstrip(" .") + "." + SHOWN
        why = groom_mod.done_shape(part["done_when"])
        if why:
            return None, f"the part for `{part['repo']}` has no usable Done when ({why})"
        why = ticket_of(part, fields, part["repo"] in public, guard)[1]
        if why:
            return None, f"the part for {'the public repository ' if why == HOLDS_PRIVATE else ''}`{part['repo']}` {why}"
    missing = sorted(set(repos) - set(seen))
    if missing:
        return None, "no part for " + ", ".join(f"`{m}`" for m in missing)
    if left_of(parts) and all(repo in public and _left_private(parts, guard) for repo in seen):
        return None, "what no part covers is private, and every part is for a public repository"
    return [{k: " ".join(p[k].split()) if k != "what" else p[k].strip() for k in p} for p in parts], ""


def left_of(parts: list) -> str:
    """The item's own words the lead found no part covers (a part's `left`), or ''."""
    return " ".join(" ".join(str(p.get("left") or "").split()) for p in parts).strip()


def _left_private(parts: list, guard) -> bool:
    left = left_of(parts)
    return bool(groom_mod.private_subject({"title": "", "what": left}) or groom_mod.private_marks(left) or guard("", left))


def _marks(row: dict) -> tuple[dict, list]:
    """(the due date and cycle, the marks' labels) a part keeps of its item
    (agentlib/workorder.py): it goes as early as the whole would have."""
    kept = {key: row[key] for key, ok in (("due", workorder.day_of(row.get("due"))), ("cycle", row.get("cycle") in workorder.CYCLE)) if ok}
    return kept, [label for label in row.get("labels") or [] if workorder.reserved(label)][:2]


def _whole(row: dict, fields: dict) -> list:
    """The item's whole text, word for word, as details of its part: every
    ghost reads what was asked, and what the lead's words leave out is not
    lost. On one line each, so no heading in it is taken for the part's own."""
    text = " ".join(f"{row.get('name') or ''}. {fields.get('plain') or ''}".split())
    chunks = [text[at:at + DOC_TEXT] for at in range(0, len(text), DOC_TEXT)][:trackeritems.MAX_DOC_SECTIONS - 4]
    return [{"label": groom_mod.WHOLE + (f" ({n})" if n > 1 else ""), "text": chunk} for n, chunk in enumerate(chunks, 1)]


def items(row: dict, parts: list, fields: dict, public=(), guard=lambda title, text: "") -> list:
    """Each part as an item for the broker's create route
    (trackeritems.item): a sub-item of `row` keyed `parts/<item>/<repo>`,
    its document the part's sections and the item's why and outcomes, one
    `repo:` label and the item's other labels, the item's priority, due date and cycle. A part for a repository that is
    not `public` carries the item's whole text too (`_whole`) and what a
    founder, VECTOR's seat or the lead said on it since, and every
    part what the lead found in none of them (`left_of`), but for something
    private in a public repository. An item
    that would not be of the route's shape is left out: the caller files
    none unless all are."""
    carried = [label for label in row.get("labels") or [] if isinstance(label, str) and not label.lower().startswith("repo:")
               and label.casefold() not in _NOT_CARRIED and not label.casefold().rstrip().endswith("ready")
               and trackeritems.LABEL_RE.fullmatch(label) and not (label.startswith(("meeting:", "board:", "from:", "for:"))
                                                                    and not trackeritems.system_label(label))]
    priority = row.get("priority") if row.get("priority") in PRIORITIES else "none"
    out, left = [], left_of(parts)
    settled = " ".join(c["said"] for c in reversed((comments_of(row) or {"list": []})["list"]) if c["settles"])
    for part in parts:
        ticket, why = ticket_of(part, fields, part["repo"] in public, guard)
        if why:
            continue
        origin = f"A part of {row['ref']} (\"{' '.join(str(row.get('name') or '').split())[:160]}\")" + (
            f", which names more than one repository, so the lead split it into one part per repository. This one is the change in `{part['repo']}` only."
            if len(parts) > 1 else f". The lead read that all of it is a change in `{part['repo']}`, and wrote it as a ticket a ghost can start.")
        whole = [] if part["repo"] in public else _whole(row, fields)
        if settled and whole:
            whole.append({"label": "Said about it since", "text": f"{SINCE} {settled}"[:DOC_TEXT]})
        if left and not (part["repo"] in public and _left_private(parts, guard)):
            whole.append({"label": groom_mod.LEFT, "text": f"{left} Do what of this belongs in {part['repo']}, and say in the pull request what of it is left."[:DOC_TEXT]})
        sections = [{"heading": ticketstyle.HEADINGS[k], "text": ticket[k][:DOC_TEXT]} for k in ("what", "why", "if_accepted", "if_declined", "risk")
                    if ticket[k].strip()]
        sections.append({"heading": ticketstyle.HEADINGS["origin"], "text": origin})
        doc = {"sections": sections, "details": [{"label": "Repository", "text": part["repo"]}, {"label": "Done when", "text": part["done_when"]}] + whole}
        text = "\n\n".join(f"{s['heading']}: {s['text']}" for s in sections) + f"\n\n{ticketstyle.DETAILS_HEADING}\nRepository: {part['repo']}\nDone when: {part['done_when']}"
        text += "".join(f"\n{d['label']}: {d['text']}" for d in whole)
        made = trackeritems.item(key(row["id"], part["repo"]), row["project"], ticket["title"][:trackeritems.MAX_TITLE_CHARS],
                                 text[:trackeritems.MAX_TEXT_CHARS], [f"repo:{part['repo']}"] + carried[:trackeritems.MAX_LABELS - 1],
                                 fields={**_marks(row)[0], "parent": row["ref"], "priority": priority}, doc=doc)
        if made is not None and _NAME.fullmatch(part["repo"]):
            out.append(made)
    return out


def comment(parts: list) -> str:
    """The one comment on the item naming its parts."""
    if len(parts) == 1:
        return (f"The lead read this as a change in `{parts[0]['repo']}` and wrote it as a ticket a ghost can start, a sub-item of this one: "
                f"{parts[0]['title']}. It carries this text whole, and this item closes when it is done.")
    return (f"The lead split this into {len(parts)} parts, one per repository, each a sub-item of this one: "
            + "; ".join(f"`{p['repo']}`: {p['title']}" for p in parts)
            + ". This item waits on them; each part is groomed and started like any item."
            + (f" In no part yet, and named in each: {left_of(parts)[:1200]}" if left_of(parts) else ""))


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



# ------------------------------------------------- the size check's parts

def size_key(item_id: str, n: int, owners: bool = False) -> str:
    """The key of the size check's part `n` (from 1) of a tracker item.
    `owners`: only the owner may let it start (`owners_part`)."""
    return f"{PREFIX}{item_id}/{int(n)}{'.owner' if owners else ''}"


def size_keys(tracker_lines) -> dict:
    """The size check's parts the Tracker ledger holds: {key: (the item
    they are parts of, the part's number, its repository)}. Only a line of
    the size check's source counts (trackeritems.part_source_ok)."""
    out = {}
    for line in tracker_lines or []:
        match = _SIZE_KEY.fullmatch(str(line.get("key") or ""))
        if match and line.get("source") == SIZE_SOURCE:
            repos = repos_of((line.get("item") or {}).get("labels"))
            out.setdefault(line["key"], (match.group(1), int(match.group(2)), repos[0] if repos else ""))
    return out


OWNERS_YES = "Waits for the owner's yes"
FOR_THEM = "it was filed as one only they may let start"


def owners_parts(tracker_lines) -> dict:
    """{key: why} of the parts only the owner may let start, from what the
    tick wrote in the Tracker ledger when it filed them (`size_items`), never
    from the item's text or labels, which others can change."""
    out = {}
    for line in tracker_lines or []:
        if line.get("source") == SIZE_SOURCE and _SIZE_KEY.fullmatch(str(line.get("key") or "")):
            why = next((d["text"] for d in ((line.get("item") or {}).get("doc") or {}).get("details") or [] if d["label"] == OWNERS_YES), "")
            if why:
                out.setdefault(line["key"], why[0].lower() + why[1:].rstrip("."))
    return out


def owners_part(key, filed: dict, text: str = "") -> str:
    """Why only the owner may let this part start, or ''. An item can stand
    on the owner's list for longer than the Tracker ledger is read back
    (trackeritems.MONTHS), so its key says it too (`size_key`): the tracker
    keeps the key as long as the item, and only the account broker writes
    one, never a ghost, the lead or a person in the tracker's own screens.
    `filed`: `owners_parts`, which has the reason while the ledger is read.
    `text`: the item's own words, for the parts filed before their key said
    it. Words can only ever add a wait here, never end one."""
    found = _SIZE_KEY.fullmatch(str(key or ""))
    if key in filed or not found:
        return filed.get(key, "")
    return FOR_THEM if found.group(3) or f"{OWNERS_YES}:" in " ".join(str(text or "").split()) else ""


def size_items(row: dict, parts: list, repo: str, issue: int, held: dict | None = None) -> list:
    """The size check's parts of a ticket that is a tracker item's copy, as
    items for the broker's create route, in order: each a sub-item of the
    item (`row`: {id, ref, project, name, priority}) keyed
    `parts/<item>/<n>` (`.owner` after it when only the owner may let it
    start), its document the part's own sections (each passed
    the ticket standard when the size check took it), where it came from
    and its place in the order, its repository and "Done when" as the
    details; one `repo:` label, the part's own repository (`repo` unless it
    says). A part in another repository is a run's hand-over
    (agentlib/otherrepo.py): the origin says so, and "Where to start" what
    that run learned. `held`: {n: (whose yes part n waits for,
    why)}: that part goes on the lead's lane, so nothing starts it before,
    and says why; the owner's yes is `owners_part`'s to hold it for. [] unless every part is of the route's shape:
    the caller then files them the way it did before."""
    elsewhere = _handed_over(parts, repo)
    if not all(_NAME.fullmatch(part.get("repo") or repo or "") for part in parts):
        return []
    total, name = len(parts), " ".join(str(row.get("name") or "").split())[:160]
    priority = row.get("priority") if row.get("priority") in PRIORITIES else "none"
    out = []
    marks, marked = _marks(row)
    for n, part in enumerate(parts, 1):
        there, first = part.get("repo") or repo, f"Part {n} of {total} of {row['ref']} (\"{name}\"). Its copy, {repo}#{int(issue)}, "
        origin = (first + (f"was found by its run to belong in {'another repository' if total == 1 else f'{total} repositories, done in this order'}: this "
                           f"one is the change in `{there}` only." if elsewhere else
                           f"was too wide for one attempt, so the size check cut it into {total} parts, done in this order, each a sub-item of {row['ref']}.")
                  + (f" It waits on part {n - 1}, the sub-item before it." if n > 1 else ""))
        sections = [{"heading": ticketstyle.HEADINGS[k], "text": str(part.get(k) or "").strip()[:DOC_TEXT]}
                    for k in ("what", "why", "if_accepted", "if_declined", "risk") if str(part.get(k) or "").strip()]
        sections.append({"heading": ticketstyle.HEADINGS["origin"], "text": origin})
        details = [{"label": "Repository", "text": there}, {"label": "Done when", "text": str(part.get("acceptance") or "")}]
        if (elsewhere or sizecheck.NEW_FILES in str(part.get("start") or "")) and str(part.get("start") or "").strip():
            details.append({"label": "Where to start", "text": part["start"][:DOC_TEXT]})
        if part.get("paths"):
            details.append({"label": "Files", "text": ", ".join(part["paths"])[:DOC_TEXT]})
        if str(part.get("not_in_scope") or "").strip():
            details.append({"label": "Not in scope", "text": part["not_in_scope"][:DOC_TEXT]})
        waits = (held or {}).get(n)
        if waits:
            whose, why = waits
            details.append({"label": OWNERS_YES if whose == "the owner" else "Waits for the lead's yes", "text": f"{why[0].upper()}{why[1:]}."})
        text = ("\n\n".join(f"{s['heading']}: {s['text']}" for s in sections) + f"\n\n{ticketstyle.DETAILS_HEADING}\n"
                + "\n".join(f"{d['label']}: {d['text']}" for d in details))
        made = trackeritems.item(size_key(row["id"], n, bool(waits) and waits[0] == "the owner"), row["project"], str(part.get("title") or "")[:trackeritems.MAX_TITLE_CHARS],
                                 text[:trackeritems.MAX_TEXT_CHARS], [f"repo:{there}", *marked, *([triage.label(triage.LEAD)] if waits else [])],
                                 fields={**marks, "parent": row["ref"], "priority": priority},
                                 doc={"sections": sections, "details": details})
        if made is None:
            return []
        out.append(made)
    return out


def _handed_over(parts: list, repo: str) -> bool:
    """Are these the parts of work a run found belongs elsewhere? The size
    check's own parts are all in the ticket's repository."""
    return any((part.get("repo") or repo) != repo for part in parts)


def size_comment(parts: list, repo: str, issue: int) -> str:
    """The one comment on the item the size check's parts are sub-items of."""
    if _handed_over(parts, repo):
        where = "; ".join(f"{n}. `{p['repo']}`: {' '.join(str(p['title']).split())[:80]}" for n, p in enumerate(parts, 1))
        return (f"The run of its copy, {repo}#{int(issue)}, found where this work belongs: {where}. Each is a sub-item of this one, "
                "done in this order, and this item closes once every part is done.")
    return (f"The size check found this too wide for one attempt (its copy, {repo}#{int(issue)}), so it is cut into {len(parts)} parts, each a "
            "sub-item of this one, done in this order: " + "; ".join(f"{n}. {' '.join(str(p['title']).split())[:80]}" for n, p in enumerate(parts, 1))
            + ". Each part waits on the one before it, and this item closes once every part is done.")


def order(rows, keys: dict, working: dict | None = None) -> dict:
    """{a part's item id: the ref of the part before it} for the size
    check's parts (`keys`, size_keys) listed open in `rows` (the backlog,
    each with its `key` and `ref`), while the part before it is open: in the
    backlog too, or with a ghost (`working`, {(item, part number): ref}:
    the backlog no longer lists it then). Grooming holds the part, and
    writes that as the tracker's blocked-by."""
    at = {keys[row["key"]][:2]: row for row in rows or [] if isinstance(row, dict) and row.get("key") in keys}
    before = {**(working or {}), **{part: row["ref"] for part, row in at.items()}}
    return {row["id"]: before[(item, n - 1)] for (item, n), row in at.items() if (item, n - 1) in before}
