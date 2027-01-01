"""A created ticket's blockers as Plane's own blocked-by, against the real
Plane 1.5.1 (control#5452, ticket 3267; run by broker/tests/plane_e2e.sh after
plane_e2e.py's admin phase, with the system's account the project's admin).

Both directions: the broker writes the relations when it creates the item
(its Kind line's `blocked by`, its `waits-on: ticket <ref> done` line), Plane
lists exactly those items under the new item's `blocked_by` and the new item
under each blocker's `blocking`, and the backlog reads them back as the row's
open blockers. A proposal gets its blocker when it is accepted (Plane relates
no item in its intake). The same create again writes nothing.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import plane_e2e as e2e  # noqa: E402  (its env, its recorded calls, its checks)
from plane_e2e import WS, check, plane  # noqa: E402


def related(project_id, work_id, kind) -> list:
    """The ids Plane lists under one relation type of a work item (GET
    work-items/<id>/relations/, grouped by type: {"blocked_by": [{project_id,
    issue_id}], "blocking": [...], ...})."""
    status, raw = plane("GET", f"projects/{project_id}/work-items/{work_id}/relations/")
    check(status == 200 and isinstance(raw, dict) and isinstance(raw.get(kind), list), f"Plane lists the item's {kind}", status, raw)
    return sorted(entry["issue_id"] for entry in raw[kind])


def made_by_owner(project_id, name) -> dict:
    status, item = plane("POST", f"projects/{project_id}/work-items/", {"name": name, "description_html": "<p>Made by the owner.</p>"})
    check(status == 201, f"the owner made {name!r}", status)
    return item


def doc(*refs) -> dict:
    """agentlib/ticketstyle.py `document`'s shape: `blocked_by` as a fact of the Kind detail."""
    return {"sections": [{"heading": "What this is", "text": "The export has no end check."}],
            "details": [{"label": "Done when", "text": "the export page shows Finished."},
                        {"label": "Kind", "text": "fix; about 20 changed lines; blocked by " + ", ".join(refs)}]}


def main():
    desk = e2e.a_desk()
    _status, projects = plane("GET", "projects/")
    project_id = next(p["id"] for p in (projects.get("results", projects) if isinstance(projects, dict) else projects) if p["identifier"] == "GHOST")

    print("a created ticket's blockers, posted as Plane's own blocked-by")
    first, second, third = (made_by_owner(project_id, name) for name in ("Read the export's size", "Write the export's end", "Show the page"))
    refs = [f"GHOST-{held['sequence_id']}" for held in (first, second, third)]
    ticket = {"key": "lead/" + "e" * 32, "project": "GHOST", "title": "Say when the export ends", "text": f"Why: nobody knows.\nwaits-on: ticket {refs[2]} done",
              "labels": ["repo:app"], "assignee": "", "link": None, "fields": {}, "intake": False, "ghost": "", "doc": doc(refs[0], refs[1])}
    (made,) = desk.create(WS, [ticket], 5)
    check(made["result"] == "created" and made.get("blocked_by") == "ok", "created, its blockers related", made)
    check(related(project_id, made["id"], "blocked_by") == sorted(h["id"] for h in (first, second, third)),
          "Plane lists exactly those three as what it is blocked by", related(project_id, made["id"], "blocked_by"))
    check(related(project_id, made["id"], "blocking") == [], "and blocks none of them (not reversed)")
    for held in (first, second, third):
        check(related(project_id, held["id"], "blocking") == [made["id"]], f"GHOST-{held['sequence_id']} lists it as what it blocks")

    mark = len(e2e.calls)
    (again,) = desk.create(WS, [ticket], 5)
    check((again["result"], again.get("blocked_by")) == ("present", "ok") and not e2e.writes_since(mark), "the same again: present, nothing written",
          again, e2e.writes_since(mark))
    # A restarted broker finds out what Plane has by its one create, which Plane
    # refuses (409, `PlaneDesk.create`); the relations are read, not posted.
    fresh = e2e.a_desk()
    mark = len(e2e.calls)
    (later,) = fresh.create(WS, [ticket], 5)
    sent = e2e.writes_since(mark)
    check((later["result"], later["why"], later["id"], later.get("blocked_by")) == ("present", "plane_has_it", made["id"], "ok"),
          "after a restart: the same item, with its blockers", later)
    check([(c[0], c[1].endswith("/work-items/"), c[2]) for c in sent] == [("POST", True, 409)], "one create, refused by Plane; no relation posted", sent)

    print("read back the other way: the backlog row's open blockers")
    docs = desk.items(WS, ("GHOST",), "ghost-ready", backlog=True, offset=0)
    project = next(p for p in docs["projects"] if p["identifier"] == "GHOST")
    row = next((r for r in project.get("backlog") or [] if r["id"] == made["id"]), None)
    check(row is not None and row.get("blocked_by") == sorted(h["sequence_id"] for h in (first, second, third)), "the row carries all three",
          row and row.get("blocked_by"))

    print("a proposal: its blocker when it is accepted (Plane relates no item in its intake)")
    proposal = dict(ticket, key="lead/" + "f" * 32, title="Say when the import ends", text="Why: nobody knows.", labels=["proposal"], intake=True,
                    doc=doc(refs[0]))
    (proposed,) = desk.create(WS, [proposal], 5)
    check(proposed["result"] == "created" and proposed.get("blocked_by") == "on_accept", "proposed; its blocker waits for the accept", proposed)
    (accepted,) = desk.updates(WS, [e2e.decision("ref:" + proposed["ref"], "accept", "e2e-relations")])
    check(accepted["result"] == "posted" and accepted.get("intake") == "ok" and (accepted.get("fields") or {}).get("blocked_by") == "ok",
          "accepted, its blocker related", accepted)
    check(related(project_id, proposed["id"], "blocked_by") == [first["id"]], "Plane lists exactly its blocker",
          related(project_id, proposed["id"], "blocked_by"))
    check(proposed["id"] in related(project_id, first["id"], "blocking"), "and the blocker lists it as what it blocks")
    e2e.no_call_refused()


if __name__ == "__main__":
    main()
