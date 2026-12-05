"""Items the tick creates in the company's tracker (docs/tickets.md,
"Creating items"; docs/schedules.md, "Filing to the tracker").

Only the tick decides, and only the tick may ask the account broker to
create an item (`POST /v1/<kind>/create`, broker.py). It does it in three
steps, so that an item is made exactly once whatever step a tick dies at:

  1. the plan decides an item (`file_tracker_item`): from a schedule's
     digest that asked for it (`requests`), or from the lead (later);
  2. Act writes the item's line in the `Tracker <yyyy-mm>` ledger here,
     with the whole item, before anything reaches the tracker;
  3. the step after Act (scripts/tickets_tick.py `create`) sends the item
     to the broker, which creates it keyed: the same key twice is one item.

Every tick also sends again the items of the ledger's lines of the last
RESEND_HOURS (the plan's `tracker_resend`): an item a tick wrote down and
then died before creating is created by the next; one that was created
is `present`, and the broker knows that without asking the tracker.

The ledger line, one comment per item:

    <!-- agent-tracker-item key=schedule/founders-brief/123/1 kind=plane source=schedule:founders-brief run=<tick run> -->
    ```json
    {"key": ..., "project": "BROMI", "title": ..., "text": ..., "labels": [...], "assignee": "...", "link": null}
    ```
    <one line for people>

A schedule's request, in its digest (written by its file job, which may
not ask for an identity token, so it only asks):

    <!-- agent-tracker-request schedule=<id> run=<schedule run>
    [{"title": ..., "text": ..., "labels": [...], "assignee": "..."}]
    agent-tracker-request -->

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import markers

__all__ = ["TITLE", "BODY", "MONTHS", "RESEND_HOURS", "MAX_PER_TICK", "item", "comment", "lines", "target", "block", "requests", "schedule_key",
           "assignee_for", "lead_key"]

TITLE = "Tracker"
BODY = ("The tick's ledger of the items it creates in the company's tracker (docs/tickets.md, \"Creating items\"). One line per item, written "
        "before the item is sent to the tracker; written by the tick only. Do not edit.")
MONTHS = 2
RESEND_HOURS = 48
MAX_PER_TICK = 10                  # the broker's MAX_CREATE_ITEMS
MAX_TITLE_CHARS = 200
MAX_TEXT_CHARS = 8000
# The system's own labels (the broker makes them when missing), and the names
# of labels a tracker has (the catalog's; never made). Never a ready label:
# what starts a ghost stays the tick's decision (broker.py `start_label`).
# Triage's lanes (agentlib/triage.py `LABELS`) are the system's too.
_LANES = r"|queued|needs-owner|for:(?:lead|coordinator)|moved"
LABEL_RE = re.compile(r"meeting:[0-9]{4}-[0-9]{2}-[0-9]{2}|board:(todo|research)|roadmap|from:[A-Za-z0-9._-]{1,100}(#[0-9]{1,9})?"
                      r"|[A-Za-z0-9][A-Za-z0-9 :._/+-]{0,49}")
_SYSTEM_RE = re.compile(r"meeting:[0-9]{4}-[0-9]{2}-[0-9]{2}|board:(todo|research)|roadmap|from:[A-Za-z0-9._-]{1,100}(#[0-9]{1,9})?" + _LANES)
MAX_LABELS = 7
FIELD_KEYS = ("module", "cycle", "estimate", "parent", "due", "priority")
_FIELD_RES = {"priority": re.compile(r"urgent|high|medium|low|none"), "cycle": re.compile(r"current|next"), "estimate": re.compile(r"[A-Za-z0-9.]{1,10}"), "parent": re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}"),
              "due": re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")}
KEY_RE = re.compile(r"[a-z]{1,12}(/[A-Za-z0-9._-]{1,100}){1,4}")
# A meeting item's identity (agentlib/wrapup.py): the call and the line of its
# record it was said on. Its key in place of the run's, so a rerun of the
# wrap-up never files the same ask twice.
IDENTITY_RE = re.compile(r"meeting/20[0-9]{2}-[0-9]{2}-[0-9]{2}/L[0-9]{4,6}|security/[0-9a-f]{16}")
# A security finding's identity (agentlib/security.py `key_of`): the finding
# itself, so whichever run or job finds it again files it no second time.
# Which kind of job may use which identity is the planner's to check.
IDENTITY_PREFIX = {"wrapup": "meeting/", "security": "security/"}
PROJECT_RE = re.compile(r"[A-Z0-9]{1,12}")
ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
GHOST_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
LINK_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%#?=&+-]{0,400}")
_SOURCE_RE = re.compile(r"[a-z][a-z0-9:_-]{0,79}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LINE = re.compile(r"\A<!-- agent-tracker-item key=(\S{1,420}) kind=(plane|linear) source=(\S{1,80}) run=([0-9]{1,15}) -->\n```json\n(\{[^\n]{1,20000}\})\n```")
_EDIT_SLACK_SECONDS = 2
_BLOCK = re.compile(r"<!-- agent-tracker-request schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]{0,60000}\])\nagent-tracker-request -->")


def _line_text(value, low: int, high: int, one_line: bool = False) -> bool:
    return (isinstance(value, str) and low <= len(value) <= high and not _CONTROL_RE.search(value)
            and not (one_line and ("\n" in value or "\r" in value)))


def system_label(label: str) -> bool:
    """A label the broker makes when missing (the system's own)."""
    return bool(_SYSTEM_RE.fullmatch(label))


def fields_of(ticket: dict) -> dict:
    """A ticket's optional tracker fields (agentlib/ticketshape.py, after
    apply_catalog held them to the tracker's catalog), as the create route
    takes them: only the ones set."""
    return {key: ticket[key] for key in FIELD_KEYS if key != "priority" and isinstance(ticket.get(key), str) and ticket[key]}


def _ready(label: str) -> bool:
    return label.casefold().rstrip().endswith("ready")


MAX_DOC_SECTIONS, MAX_DOC_HEADING, MAX_DOC_TEXT, MAX_DOC_LABEL = 12, 60, 2000, 40   # the broker's parse_doc


def doc_of(value) -> dict | None:
    """A ticket's document for the broker (agentlib/ticketstyle.py
    `document`, without its footer: the broker writes the key itself), held
    to the shape the broker takes (broker.py `parse_doc`), or None."""
    if not isinstance(value, dict):
        return None
    sections = [{"heading": s["heading"], "text": s["text"][:MAX_DOC_TEXT]} for s in value.get("sections") or []
                if isinstance(s, dict) and _line_text(s.get("heading"), 1, MAX_DOC_HEADING, one_line=True) and isinstance(s.get("text"), str) and s["text"].strip()]
    details = [{"label": d["label"], "text": d["text"][:MAX_DOC_TEXT]} for d in value.get("details") or []
               if isinstance(d, dict) and _line_text(d.get("label"), 1, MAX_DOC_LABEL, one_line=True) and isinstance(d.get("text"), str)]
    if not sections or len(sections) > MAX_DOC_SECTIONS or len(details) > MAX_DOC_SECTIONS:
        return None
    return {"sections": sections, "details": details}


def item(key: str, project: str, title: str, text: str, labels=(), assignee: str = "", link: dict | None = None, fields: dict | None = None,
         intake: bool = False, ghost: str = "", doc: dict | None = None) -> dict | None:
    """An item in the shape the broker's create route takes (broker.py
    `parse_create_request`), or None when any part is of another shape.
    `fields`: the ticket's tracker fields (`fields_of`), sent only when
    there are any (a broker from before them takes no `fields`). `intake`
    (Plane, a ghost's proposal with `tickets.plane.proposals: intake`): into
    the project's intake, pending a member's decision; `ghost`: the roster id
    of the ghost that filed it, whose own account files it there. Both are
    in the item only when set."""
    title = (title or "").strip()
    labels = list(labels)
    if not (isinstance(key, str) and KEY_RE.fullmatch(key) and isinstance(project, str) and PROJECT_RE.fullmatch(project)):
        return None
    if not _line_text(title, 1, MAX_TITLE_CHARS, one_line=True) or not _line_text(text, 0, MAX_TEXT_CHARS):
        return None
    if (len(labels) > MAX_LABELS or len(set(labels)) != len(labels) or not all(isinstance(label, str) and LABEL_RE.fullmatch(label) for label in labels)
            or any(_ready(label) or label == "agent-filed" for label in labels)
            or any(label.startswith(("meeting:", "board:", "from:", "for:")) and not _SYSTEM_RE.fullmatch(label) for label in labels)):
        return None
    fields = dict(fields or {})
    if not set(fields) <= set(FIELD_KEYS) or not all(isinstance(v, str) and v and (key == "module" and len(v) <= 200 and "\n" not in v
                                                                                   or key in _FIELD_RES and _FIELD_RES[key].fullmatch(v))
                                                         for key, v in fields.items()):
        return None
    if not isinstance(assignee, str) or (assignee and not ASSIGNEE_RE.fullmatch(assignee)):
        return None
    if link is not None and not (isinstance(link, dict) and set(link) == {"title", "url"} and _line_text(link["title"], 1, 200, one_line=True)
                                 and isinstance(link["url"], str) and LINK_RE.fullmatch(link["url"])):
        return None
    if not isinstance(intake, bool) or not isinstance(ghost, str) or (ghost and not GHOST_RE.fullmatch(ghost)):
        return None
    if doc is not None and doc_of(doc) != doc:
        return None
    made = {"key": key, "project": project, "title": title, "text": text, "labels": labels, "assignee": assignee, "link": link}
    if fields:
        made["fields"] = fields
    if intake:
        made["intake"] = True
    if ghost:
        made["ghost"] = ghost
    if doc:
        made["doc"] = doc
    return made


def target(cfg) -> tuple[str, str] | None:
    """(kind, project) where created items go: the first configured tracker
    (Plane, then Linear) and its `file_project` (else its first project);
    None when business.yml names no tracker."""
    for kind in cfg.trackers:
        return kind, getattr(cfg, kind).create_project
    return None


def assignee_for(cfg, name: str, kind: str) -> str:
    """The display name in that tracker of the person `name` is (business.yml
    `people`: a GitHub login, or that person's display name in a tracker,
    case ignored), or '' when it is nobody there."""
    wanted = (name or "").strip().casefold()
    if not wanted:
        return ""
    for login, names in sorted(cfg.people.items()):
        if wanted == login.casefold() or wanted in {str(value).casefold() for key, value in names.items() if key != "role"}:
            return names.get(kind, "")
    return ""


def comment(kind: str, source: str, run: int, made: dict, note: str) -> str:
    """The ledger line for one item (`made` is what `item` gave)."""
    if kind not in ("plane", "linear") or not _SOURCE_RE.fullmatch(source) or item(**made) != made or not part_source_ok(made["key"], source):
        raise ValueError("bad Tracker ledger line")
    payload = json.dumps(made, separators=(",", ":"), ensure_ascii=True, sort_keys=True)
    note = _CONTROL_RE.sub("", note.replace("\n", " ").replace("\r", " "))[:300]
    return f"<!-- agent-tracker-item key={made['key']} kind={kind} source={source} run={int(run)} -->\n```json\n{payload}\n```\n{note}"


# A part of an item the lead split (agentlib/splitparts.py): only the
# planner's checked parts carry this key, and grooming takes such an item as
# an ordinary one, so no other source may ever write one down.
PART_PREFIX, PART_SOURCE = "parts/", "lead:parts"


def part_source_ok(key: str, source: str) -> bool:
    """A `parts/` key comes from the lead's checked parts and nothing else."""
    return not str(key).startswith(PART_PREFIX) or source == PART_SOURCE


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed line of the Tracker ledger written by `author` and
    never edited, oldest first, each key once (the first): {key, kind,
    source, run, at, item}. Whether the run that wrote a line checks out is
    the caller's to ask."""
    out, seen = [], set()
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
            data = json.loads(match.group(5))
        except (KeyError, TypeError, ValueError):
            continue
        made = (item(**data) if isinstance(data, dict) and set(data) - {"fields", "intake", "ghost", "doc"} == {"key", "project", "title", "text", "labels", "assignee", "link"}
                else None)
        if made is None or made["key"] != match.group(1) or not _SOURCE_RE.fullmatch(match.group(3)) or not part_source_ok(made["key"], match.group(3)):
            continue
        out.append({"key": made["key"], "kind": match.group(2), "source": match.group(3), "run": int(match.group(4)), "at": at, "item": made})
    out.sort(key=lambda line: line["at"])
    for line in out:
        if line["key"] not in seen:
            seen.add(line["key"])
            line["first"] = True
    return [line for line in out if line.pop("first", False)]


# --------------------------------------------------------- a schedule's ask

def lead_key(request_id: str) -> str:
    return f"lead/{request_id}"


def schedule_key(schedule_id: str, run: int, number: int) -> str:
    return f"schedule/{schedule_id}/{int(run)}/{int(number)}"


def block(schedule_id: str, run: int, wanted: list[dict]) -> str:
    """The digest's request: vetted items (title, text, labels, assignee)
    in an HTML comment no rendered digest shows. `--` is escaped inside
    the JSON so nothing in it can end the comment."""
    payload = json.dumps(wanted, separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")
    return f"<!-- agent-tracker-request schedule={schedule_id} run={int(run)}\n{payload}\nagent-tracker-request -->"


def requests(body: str) -> list[tuple[str, int, list[dict]]]:
    """Every request block in a digest's body: [(schedule id, run, items)],
    each item {title, text, labels, assignee} as the file job wrote it;
    anything of another shape is left out."""
    out = []
    for match in _BLOCK.finditer((body or "").replace("\r\n", "\n")):
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        if not isinstance(data, list):
            continue
        wanted = []
        for entry in data[:10]:
            if (isinstance(entry, dict) and {"title", "text", "labels", "assignee"} <= set(entry) <= {"title", "text", "labels", "assignee", "fields", "identity", "doc"}
                    and item("schedule/x", "X", entry["title"], entry["text"], entry["labels"], entry["assignee"], None, entry.get("fields"),
                             doc=entry.get("doc")) is not None
                    and ("identity" not in entry or (isinstance(entry["identity"], str) and IDENTITY_RE.fullmatch(entry["identity"])))):
                wanted.append(entry)
        out.append((match.group(1), int(match.group(2)), wanted))
    return out
