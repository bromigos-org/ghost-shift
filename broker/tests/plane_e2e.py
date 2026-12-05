"""The broker's PlaneDesk against a real Plane (broker/tests/plane_e2e.sh starts it and seeds it
with the lab's own Job scripts): each thing the broker does in Plane, answered by the server.

Every call is recorded; the run fails on any answer the broker did not expect (a 4xx or 5xx other
than the 409 Plane gives for an external id it already has, and the 404 for a lookup by an
external id it has not), on a result that is not the one the
lab needs, and when doing the same thing again writes anything.

Run twice by plane_e2e.sh: first with the system's account a plain project member (as the other company's
is), then (PLANE_E2E_PHASE=admin) with it the project's admin (as the lab's Plane values make
Bromigos's), where a person's accept and decline from a card are taken.
"""

import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(1, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))

import broker  # noqa: E402
import tickets_tick  # noqa: E402  (the card's line from the broker's answer)

URL, OWNER, BOT, SEED = (os.environ[k] for k in ("PLANE_E2E_URL", "PLANE_E2E_OWNER_TOKEN", "PLANE_E2E_BOT_TOKEN", "PLANE_E2E_SEED"))
WS = "acme"
TRUSTED, STRANGER, APP = ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3")
TICKET_A, TICKET_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2"
calls = []


def check(ok, what, *detail):
    if not ok:
        raise SystemExit(f"plane_e2e: FAILED: {what} {json.dumps(detail, default=str)[:1500]}")
    print(f"  ok  {what}")


def recording_send(method, url, headers, body, timeout):
    status, raw = broker._plane_send(method, url, headers, body, timeout)
    path, _, query = url.split("/workspaces/", 1)[-1].partition("?")
    calls.append((method, path + ("?external_id" if "external_id=" in query else ""), status))
    return status, raw


def plane(method, path, body=None, token=OWNER):
    """A person's call (the owner's token): what a founder does in Plane's web app."""
    req = urllib.request.Request(f"{URL}/api/v1/workspaces/{WS}/{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Api-Key": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None


def writes_since(mark):
    return [c for c in calls[mark:] if c[0] in ("POST", "PATCH", "PUT", "DELETE")]


def a_desk():
    tokens = tempfile.mkdtemp()
    os.makedirs(os.path.join(tokens, WS, "ghosts"))
    with open(os.path.join(tokens, WS, broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as f:
        f.write(BOT + "\n")
    for gid in ("deepwire", "fandroid"):
        with open(os.path.join(tokens, WS, "ghosts", gid), "w", encoding="ascii") as f:
            f.write("plane_api_" + hashlib.sha256(f"{SEED}:{gid}".encode()).hexdigest()[:32] + "\n")
    sites = broker.parse_plane_config(json.dumps({"businesses": {WS: {"url": URL, "workspace": WS, "web": "https://plane.e2e.invalid"}}}), {WS})
    return broker.PlaneDesk(sites, tokens, send=recording_send)


def triage_move(desk, key, title):
    """A ghost's proposal in the intake, moved out of it to the coordinator
    (docs/lead.md, "A lane checked again"): (the number it was filed under,
    the broker's result, the project's id)."""
    (made,) = desk.create(WS, [{"key": key, "project": "GHOST", "title": title, "text": "Why: it is slow.", "labels": [], "assignee": "", "link": None,
                                "fields": {}, "intake": True, "ghost": "fandroid"}], 5)
    check(made["result"] == "created" and made.get("ref"), "a proposal in the intake to move", made)
    update = {"project": "GHOST", "item": f"key:{key}", "key": "lane/coordinator/e2e", "as": "fandroid", "lane": "for:coordinator", "intake_copy": "keep",
              "text": "Moved out of the owner's intake to the coordinator: it is a kind of change the coordinator handles (release).", "links": [], "state": ""}
    (moved,) = desk.updates(WS, [update])
    (again,) = desk.updates(WS, [update])
    check(again["result"] in ("posted", "present"), "the same move again is taken", again)
    _status, projects = plane("GET", "projects/")
    project = next(p for p in (projects.get("results", projects) if isinstance(projects, dict) else projects) if p["identifier"] == "GHOST")
    return made["ref"], moved, project["id"]


def label_names(project_id, ids):
    _status, listed = plane("GET", f"projects/{project_id}/labels/?per_page=1000")
    names = {l["id"]: l["name"] for l in (listed.get("results", listed) if isinstance(listed, dict) else listed)}
    return sorted(names.get(i, i) for i in ids or [])


def admin_phase():
    """With the system's account a project admin (this business's: the lab's
    helm/plane values `ghostsBot.projectRole: admin`): a proposal leaves
    the intake by being accepted in place."""
    desk = a_desk()
    print("a proposal moved out of the intake by a project admin's account: accepted in place, its number unchanged")
    number, moved, project_id = triage_move(desk, "ghost/7000/author/1", "Upgrade the parser library")
    check((moved.get("intake"), moved.get("from"), moved.get("ref")) == ("accepted", number, number), "accepted in place, the same number", moved)
    _status, listed = plane("GET", f"projects/{project_id}/intake-issues/?per_page=100")
    rows = listed.get("results", listed) if isinstance(listed, dict) else listed
    row = next((r for r in rows if (r.get("issue_detail") or {}).get("external_id") == "ghost/7000/author/1"), None)
    check(row is not None and row.get("status") == 1, "Plane keeps it accepted", row and row.get("status"))
    item = row["issue_detail"]["id"]
    _status, states = plane("GET", f"projects/{project_id}/states/?per_page=100")
    groups = {s["id"]: s["group"] for s in (states.get("results", states) if isinstance(states, dict) else states)}
    _status, detail = plane("GET", f"projects/{project_id}/work-items/{item}/")
    check(groups.get(detail.get("state")) not in (None, "triage"), "out of the triage state, in the project's default one (where a filed item starts)",
          groups.get(detail.get("state")))
    check("for:coordinator" in label_names(project_id, detail.get("labels")), "labelled with its lane", label_names(project_id, detail.get("labels")))
    card_decisions_as_admin(desk)
    no_call_refused()


def main():
    desk = a_desk()
    # Plane 1.5.1 lets only a project admin make a label. This bot is a
    # member here (as the other company's), so the triage labels are made beforehand, by
    # the owner, as a business that keeps its bot a member must (Bromigos's
    # bot is BROMI's admin and makes them itself: the admin phase).
    _status, projects = plane("GET", "projects/")
    ghost = next(p for p in (projects.get("results", projects) if isinstance(projects, dict) else projects) if p["identifier"] == "GHOST")
    for name in ("queued", "for:lead", "for:coordinator", "needs-owner", "moved"):
        status, _made = plane("POST", f"projects/{ghost['id']}/labels/", {"name": name})
        check(status in (200, 201, 409), f"the owner made the label {name}", status)

    print("the index of an empty project")
    doc = desk.index(WS, ("GHOST",))
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    check(project.get("id") and project["items"] == [], "GHOST is there and empty", project)

    print("the tracker hub's mirror: a trusted author's ticket in full, a stranger's link only")
    policy = {"body": "full", "titles": "neutral", "trusted": (TRUSTED,)}
    meta = {TICKET_A: {"ref": "ENG-7", "title": "Fix the founders' export", "description": "Steps: open the export.", "priority": 2,
                       "url": "https://linear.app/acme/issue/ENG-7/x", "creator": TRUSTED, "group": "started", "archived": False},
            TICKET_B: {"ref": "ENG-8", "title": "Customer jane@example.org cannot sign in", "description": "Account 12345", "priority": 1,
                       "url": "https://linear.app/acme/issue/ENG-8/y", "creator": STRANGER, "group": "unstarted", "archived": False}}

    def entries(key):
        return [{"item": t, "ghost": g, "key": key, "text": "A ghost picked this up.", "state": "group:started",
                 "links": [{"title": "GitHub: app#12", "url": "https://github.com/acme/app/issues/12"}],
                 "fields": broker.mirror_fields("linear", meta[t], APP, policy)} for t, g in ((TICKET_A, "deepwire"), (TICKET_B, None))]
    results = desk.mirror(WS, "linear", "GHOST", entries("picked/app/12"))
    check([r["result"] for r in results] == ["mirrored", "mirrored"], "both mirrored", results)
    status, mine = plane("GET", f"projects/{project['id']}/work-items/?external_id={TICKET_B}&external_source=linear")
    check(status == 200 and mine["name"] == "Linear ENG-8" and "jane" not in json.dumps(mine) and "12345" not in json.dumps(mine),
          "the stranger's ticket: neutral title, no description, as Plane keeps it", status, mine and mine.get("name"))
    status, full = plane("GET", f"projects/{project['id']}/work-items/?external_id={TICKET_A}&external_source=linear")
    check(status == 200 and "Steps: open the export." in (full.get("description_html") or ""), "the trusted author's ticket in full")
    members = {m["id"]: m for m in plane("GET", "members/")[1]}
    check([members[a]["display_name"] for a in full["assignees"]] == ["Deepwire"], "assigned to its ghost's own account",
          [members.get(a, {}).get("display_name") for a in full["assignees"]])
    mark = len(calls)
    again = desk.mirror(WS, "linear", "GHOST", entries("picked/app/12"))
    check([r["result"] for r in again] == ["mirrored", "mirrored"] and not writes_since(mark), "the same again writes nothing", writes_since(mark))
    status, dup = plane("POST", f"projects/{project['id']}/work-items/", {"name": "x", "external_source": "linear", "external_id": TICKET_A})
    check(status == 409 and dup.get("id") == full["id"], "a second create for a known external id: 409 with the item's id (the raced path)", status, dup)

    print("an update: the comment as the ghost, its links and its state, once")
    update = {"project": project["id"], "item": full["id"], "key": "pr/app/13", "text": "A pull request: <app#13> & more.",
              "links": [{"title": "GitHub: app#13", "url": "https://github.com/acme/app/pull/13"}], "state": "group:started", "as": "deepwire"}
    done = desk.updates(WS, [update])
    check(done[0]["result"] == "posted" and done[0].get("as") == "ghost", "posted as the ghost", done)
    status, comments = plane("GET", f"projects/{project['id']}/work-items/{full['id']}/comments/")
    rows = comments.get("results", comments) if isinstance(comments, dict) else comments
    check(any(members.get(c.get("actor") or c.get("created_by"), {}).get("display_name") == "Deepwire" for c in rows), "the comment is the ghost's own")
    mark = len(calls)
    check(desk.updates(WS, [update])[0]["result"] == "present", "the same update again is present")

    print("a proposal created by a ghost, in the intake, and a plain item with its fields")
    made = desk.create(WS, [{"key": "lead/" + "a" * 32, "project": "GHOST", "title": "Cache the tracker index", "text": "Why: it is slow.",
                             "labels": ["proposal", "agent-filed"], "assignee": "", "link": None, "fields": {}, "intake": True, "ghost": "fandroid"},
                            {"key": "lead/" + "b" * 32, "project": "GHOST", "title": "Fix the <b>pricing</b> page", "text": "It shows 0.",
                             "labels": ["repo:app"], "assignee": "", "link": {"title": "Call notes", "url": "https://example.com/notes"},
                             "fields": {"estimate": "M", "due": "2026-12-24"}, "intake": False, "ghost": ""}], 5)
    check([m["result"] for m in made] == ["created", "created"], "both created", made)
    check(made[1].get("fields", {}).get("estimate") == "unsupported" and made[1]["fields"].get("due") == "ok", "the due date set; the estimate said unsupported (Plane serves no estimates to the API)", made[1])
    proposal = made[0]
    check(proposal.get("key_set") == "ok", "the proposal's key is its external id", proposal)
    status, _ = plane("PATCH", f"projects/{project['id']}/work-items/{proposal['id']}/",
                      {"name": "Make the tracker index fast", "description_html": "<h3>What this is</h3><p>Rewritten by a person.</p>"})
    check(status == 200, "a person renamed and rewrote the proposal", status)
    status, listed = plane("GET", f"projects/{project['id']}/intake-issues/?per_page=100")
    count = len(listed.get("results", listed) if isinstance(listed, dict) else listed)
    resent = desk.create(WS, [{"key": "lead/" + "a" * 32, "project": "GHOST", "title": "Cache the tracker index", "text": "Why: it is slow.",
                               "labels": [], "assignee": "", "link": None, "fields": {}, "intake": True, "ghost": "fandroid"}], 5)
    check(resent[0]["result"] == "present" and resent[0]["id"] == proposal["id"], "the same key again finds the renamed proposal", resent)
    status, listed = plane("GET", f"projects/{project['id']}/intake-issues/?per_page=100")
    check(len(listed.get("results", listed) if isinstance(listed, dict) else listed) == count, "nothing new in the intake")
    # (Plane's work-item detail route leaves intake items out: read it from the intake.)
    rows = listed.get("results", listed) if isinstance(listed, dict) else listed
    kept = next((r.get("issue_detail") or {} for r in rows if (r.get("issue_detail") or {}).get("id") == proposal["id"]), {})
    check(kept.get("name") == "Make the tracker index fast", "its new name is left alone", kept.get("name"))
    again = desk.create(WS, [{"key": "lead/" + "b" * 32, "project": "GHOST", "title": "Fix the pricing page", "text": "", "labels": [], "assignee": "",
                              "link": None, "fields": {}, "intake": False, "ghost": ""}], 5)
    check(again[0]["result"] == "present", "the same key again is present", again)

    print("a person's decline from a card, as Act sends it, while the system's account is a plain member (as the other company's is): not taken, nothing moved")
    decided = desk.updates(WS, [decision("ref:" + proposal["ref"], "decline", "e2e-1")])
    said = decided[0].get("intake")
    check(said == "not_taken" and decided[0].get("state") == "none" and "lane" not in decided[0], "not_taken, and no state or label changed after it", decided)
    status, now = intake_row(project["id"], proposal["id"])
    check(now.get("status") == -2 and group_of(project["id"], now) == "triage", "Plane keeps it pending, in the triage state", now.get("status"), group_of(project["id"], now))
    line = tickets_tick.tracker_outcome({"choice_id": "e2e-1", "line": "Declined: x is cancelled with your reason."}, {"choice/e2e-1": decided[0]})
    check(line["state"] == "refused" and line["line"] == tickets_tick.NOT_TAKEN, "the card's line: the plain refusal", line)
    print("an update by the key an item was created with (Plane answers one item for an external id and source)")
    by_key = desk.updates(WS, [{"project": "GHOST", "item": "key:lead/" + "b" * 32, "key": "started/app/77", "text": "Started by the system.",
                                "links": [], "state": "group:started"}])
    check(by_key[0]["result"] == "posted", "found by its key and updated", by_key)

    print("handing an item to a ghost: a person labels it and assigns a ghost; the broker reads who did it from the activity log")
    labels = {l["name"]: l["id"] for l in plane("GET", f"projects/{project['id']}/labels/")[1]["results"]}
    deepwire = next(i for i, m in members.items() if m["display_name"] == "Deepwire")
    plain = made[1]["id"]
    status, _ = plane("PATCH", f"projects/{project['id']}/work-items/{plain}/", {"labels": [labels["ghost-ready"], labels["repo:app"]], "assignees": [deepwire]})
    check(status == 200, "the owner labelled and assigned it", status)
    accounts = {"deepwire": "bot_ghost_deepwire_acme@bots.invalid", "fandroid": "bot_ghost_fandroid_acme@bots.invalid"}
    found = None
    for _ in range(30):                               # the worker writes the activity log a moment later
        doc = desk.items(WS, ("GHOST",), "ghost-ready", accounts=accounts, start=("deepwire",))
        found = next((i for p in doc["projects"] for i in p["items"] if i["id"] == plain), None)
        if found and found.get("ready_by") and found.get("assigned_by"):
            break
        time.sleep(2)
    check(found and found["ready_by"] and found["ready_by"].get("role") == 20 and not found["ready_by"].get("bot"), "ready by the owner (role 20, a person)", found)
    check(found["assigned_by"] and found["assigned_by"].get("role") == 20, "assigned to the ghost by the owner", found and found.get("assigned_by"))

    print("handing an item to any ghost: only a person's assignment of the shared account counts (the crew's Any ghost card)")
    shared = next(i for i, m in members.items() if m["display_name"] == "ghosts")
    status, handed_item = plane("POST", f"projects/{project['id']}/work-items/", {"name": "Any ghost may take this"})
    check(status == 201, "the owner made an item", status)
    by_default = handed_item.get("assignees") or []
    if by_default:
        # The project's default assignee (the lab's GHOST had `defaultAssignee: ghosts`) is put on
        # at creation with no activity entry: never a hand-over. The person clears it first.
        status, _ = plane("PATCH", f"projects/{project['id']}/work-items/{handed_item['id']}/", {"assignees": []})
        check(status == 200, f"the project's default assignee ({len(by_default)}) taken off", status)
    status, _ = plane("PATCH", f"projects/{project['id']}/work-items/{handed_item['id']}/", {"assignees": [shared]})
    check(status == 200, "and handed it to any ghost", status)
    by_id = {}
    for _ in range(30):
        doc = desk.index(WS, ("GHOST",))
        by_id = {i["item"]: i for i in doc["projects"][0]["items"]}
        if by_id.get(handed_item["id"], {}).get("handed") is True:
            break
        time.sleep(2)
    check(by_id.get(handed_item["id"], {}).get("handed") is True, "handed: a person put the shared account on", by_id.get(handed_item["id"]))
    check(by_id.get(mine["id"], {}).get("handed") is False, "not handed: the broker's own mirror put it there", by_id.get(mine["id"]))

    print("the index and the snapshot of a project with items")
    doc = desk.index(WS, ("GHOST",))
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    check(len(project["items"]) >= 3, "the index lists the items", len(project["items"]))
    snap = desk.snapshot(WS, ("GHOST",))
    check(snap["projects"][0]["items"], "the snapshot reads them")

    print("a proposal moved out of the intake by a member's account: Plane keeps the intake decision from it, so it is re-made under its key")
    number, moved, project_id = triage_move(desk, "ghost/7000/author/2", "Speed up the parser's reads")
    check(moved.get("in_place") == "not_taken" and moved.get("intake") == "kept", "the accept not taken; the intake copy kept", moved)
    check(moved.get("from") == number and moved.get("ref") and moved["ref"] != number, "a new number, and the one it was", moved)
    _status, listed = plane("GET", f"projects/{project_id}/intake-issues/?per_page=100")
    rows = listed.get("results", listed) if isinstance(listed, dict) else listed
    copy = next((r for r in rows if (r.get("issue_detail") or {}).get("external_id") == "ghost/7000/author/2" + broker.INTAKE_COPY), None)
    check(copy is not None and copy.get("status") == -2, "the copy still pending in the intake, under the key's copy id", copy and copy.get("status"))
    check(label_names(project_id, copy["issue_detail"].get("labels")) == ["moved"], "the copy labelled moved",
          label_names(project_id, copy["issue_detail"].get("labels")))
    _status, made = plane("GET", f"projects/{project_id}/work-items/?external_id=ghost/7000/author/2&external_source=ghosts")
    check(isinstance(made, dict) and "for:coordinator" in label_names(project_id, made.get("labels")), "the new item has the key and its lane", made)
    groom_backlog(desk, project_id)
    keep_cards(desk, project_id)

    no_call_refused()


def groom_backlog(desk, project_id):
    """The lead's grooming (docs/lead.md, "Grooming the backlog"): the backlog
    beside the ready items, with Plane's own fields (the list's `priority`
    and `external_source`), an urgent item's text and writers read first,
    and the `repo:` label an update adds (made by the owner first: a member
    account may not make labels in Plane 1.5.1)."""
    print("the lead's grooming: the backlog listed, an urgent item's text read, its repository labelled")
    status, _label = plane("POST", f"projects/{project_id}/labels/", {"name": "repo:app"})
    check(status in (200, 201, 409), "the repo:app label is there (made by the owner; 409: already)", status)
    status, item = plane("POST", f"projects/{project_id}/work-items/", {"name": "Keep a file's last line", "priority": "urgent",
                                                                       "description_html": "<p>Done when: a test reads a file without a final newline.</p>"})
    check(status == 201, "the owner made an urgent item", status)
    doc = desk.items(WS, ("GHOST",), "ghost-ready", backlog=True, offset=0)
    check(doc.get("groom") is True, "the document says it lists the backlog", doc.get("groom"))
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    row = next((r for r in project.get("backlog") or [] if r["id"] == item["id"]), None)
    check(row is not None and row["priority"] == "urgent" and row["system"] is False, "listed, with its priority", row)
    check("Done when" in (row.get("description_html") or "") and [w.get("role") for w in row.get("written_by") or []] == [20],
          "its text read, written by the owner (role 20)", row)
    check(all(r["state"]["group"] not in ("completed", "cancelled", "triage") for r in project["backlog"]), "nothing done, cancelled or in the intake")
    (labelled,) = desk.updates(WS, [{"project": project_id, "item": item["id"], "key": "repo/app", "links": [], "state": "", "repo": "app",
                                     "text": "The lead set this item's repository to `app`, the one its own words name."}])
    check(labelled["result"] == "posted" and labelled.get("repo") == "ok", "the repository label added", labelled)
    _status, detail = plane("GET", f"projects/{project_id}/work-items/{item['id']}/")
    check("repo:app" in label_names(project_id, detail.get("labels")), "Plane keeps it", label_names(project_id, detail.get("labels")))
    status, bare = plane("POST", f"projects/{project_id}/work-items/", {"name": "Say when the export is finished",
                                                                       "description_html": "<p>The export has no end check.</p>"})
    check(status == 201, "the owner made an item without a Done when", status)
    words = {"project": project_id, "item": bare["id"], "key": "donewhen/e2e", "links": [], "state": "", "done_when": "the export page shows Finished & its size.",
             "text": "The lead added how anyone can tell this is finished."}
    (added,) = desk.updates(WS, [words])
    check(added["result"] == "posted" and added.get("done_when") == "ok", "the lead's Done when appended", added)
    _status, detail = plane("GET", f"projects/{project_id}/work-items/{bare['id']}/?fields=id,description_html")
    check("Done when:</strong> the export page shows Finished &amp; its size." in (detail.get("description_html") or ""), "Plane keeps it after the text",
          detail.get("description_html"))
    (again,) = desk.updates(WS, [dict(words, key="donewhen/e2e-2")])
    check(again.get("done_when") == "unchanged", "never twice", again)
    relations(desk, project_id, item, bare)


def relations(desk, project_id, item, bare):
    """Plane's own blocked-by, both ways against Plane 1.5.1: the
    broker writes it from an update's `blocked_by`, and reads it back as the
    open blockers of a backlog row whose text it read."""
    print("the tracker's own blocked-by: written by an update, read back on the backlog")
    _status, made = plane("GET", f"projects/{project_id}/work-items/{bare['id']}/?fields=id,sequence_id")
    ref = f"GHOST-{made['sequence_id']}"
    (related,) = desk.updates(WS, [{"project": project_id, "item": item["id"], "key": "relation/e2e", "links": [], "state": "", "blocked_by": [ref],
                                    "text": f"What this waits on, now also as the tracker's own blocked-by: {ref}."}])
    check(related["result"] == "posted" and related.get("blocked_by") == "ok", "the relation written", related)
    status, raw = plane("GET", f"projects/{project_id}/work-items/{item['id']}/relations/")
    check(status == 200 and bare["id"] in json.dumps(raw), "Plane keeps it (its own answer names the blocker)", status, raw)
    doc = desk.items(WS, ("GHOST",), "ghost-ready", backlog=True, offset=0)
    check(doc.get("relations") is True, "the document says it reads relations", doc.get("relations"))
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    row = next((r for r in project.get("backlog") or [] if r["id"] == item["id"]), None)
    check(row is not None and row.get("blocked_by") == [made["sequence_id"]], "read back as the row's open blocker", row and row.get("blocked_by"), raw)
    sub_items(desk, project_id, item)


def sub_items(desk, project_id, item):
    """A sub-item names its parent on the backlog (grooming never
    promotes a parent with open parts), against Plane 1.5.1."""
    print("a sub-item: its parent's number on the backlog")
    status, part = plane("POST", f"projects/{project_id}/work-items/", {"name": "The first part of the urgent item", "parent": item["id"]})
    check(status == 201, "the owner made a sub-item", status)
    _status, parent = plane("GET", f"projects/{project_id}/work-items/{item['id']}/?fields=id,sequence_id")
    doc = desk.items(WS, ("GHOST",), "ghost-ready", backlog=True, offset=0)
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    row = next((r for r in project.get("backlog") or [] if r["id"] == part["id"]), None)
    check(row is not None and row.get("parent") == parent["sequence_id"], "the part names its parent", row and row.get("parent"))


def keep_cards(desk, project_id):
    """The card keeper (docs/lead.md, "Keeping the cards true"): the owner's
    open item (`needs-owner`) and his pending intake proposals listed, with
    their text, the items finished lately apart; and a settled card closed
    the way act.py closes one (its comment, then finished)."""
    print("the card keeper: the owner's cards listed with their text, what closed lately apart, a settled card finished")
    _status, labels = plane("GET", f"projects/{project_id}/labels/")
    owner = next(l["id"] for l in (labels.get("results", labels) if isinstance(labels, dict) else labels) if l["name"] == "needs-owner")
    status, mine = plane("POST", f"projects/{project_id}/work-items/", {"name": "Pick the wording for the upload error page", "labels": [owner],
                                                                       "description_html": "<p>The upload page needs words only the owner picks.</p>"})
    check(status == 201, "the owner's item, labelled needs-owner", status)
    _status, states = plane("GET", f"projects/{project_id}/states/")
    done = next(st["id"] for st in (states.get("results", states) if isinstance(states, dict) else states) if st["group"] == "completed")
    status, finished = plane("POST", f"projects/{project_id}/work-items/", {"name": "Already finished", "state": done})
    check(status == 201, "an item finished", status)
    doc = desk.items(WS, ("GHOST",), "ghost-ready", keep=True, offset=0)
    check(doc.get("keep") is True, "the document says it lists the owner's cards", doc.get("keep"))
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    cards = {c["id"]: c for c in (project.get("keep") or {}).get("cards") or []}
    check(mine["id"] in cards and cards[mine["id"]]["labels"] == ["needs-owner"] and cards[mine["id"]]["intake"] is False,
          "the owner's item is a card", cards.get(mine["id"]))
    check("only the owner picks" in (cards[mine["id"]].get("description_html") or ""), "its text read", cards[mine["id"]])
    pending = [c for c in cards.values() if c["intake"]]
    check(pending and all(c["group"] == "triage" and c["ref"].startswith("GHOST-") for c in pending), "the pending intake proposals are cards", pending)
    closed = {c["id"]: c for c in (project.get("keep") or {}).get("closed") or []}
    check(closed.get(finished["id"], {}).get("group") == "completed" and mine["id"] not in closed, "what finished lately is apart", list(closed.values())[:3])
    (settled,) = desk.updates(WS, [{"project": project_id, "item": mine["id"], "key": "keep/done/e2e", "links": [], "state": "group:completed",
                                    "text": "Settled by app#4: the wording shipped there. Reopen it if not."}])
    check(settled["result"] == "posted", "the settled card's comment", settled)
    _status, detail = plane("GET", f"projects/{project_id}/work-items/{mine['id']}/")
    groups = {st["id"]: st["group"] for st in (states.get("results", states) if isinstance(states, dict) else states)}
    check(groups.get(detail.get("state")) == "completed", "Plane has it finished", detail.get("state"))
    doc = desk.items(WS, ("GHOST",), "ghost-ready", keep=True, offset=0)
    project = next(p for p in doc["projects"] if p["identifier"] == "GHOST")
    check(mine["id"] not in {c["id"] for c in project["keep"]["cards"]} and mine["id"] in {c["id"] for c in project["keep"]["closed"]},
          "no longer a card; closed lately", project["keep"])


def no_call_refused():
    # expected: 409 for an external id Plane has, 404 for a lookup by one it has not, and 403 for an
    # intake decision by an account that is not the project's admin (the outcome is checked above)
    refused = [c for c in calls if c[2] >= 400 and c[2] != 409 and not (c[2] == 404 and c[1].endswith("?external_id"))
               and not (c[2] == 403 and c[0] == "PATCH" and "/intake-issues/" in c[1])]
    check(not refused, f"no call refused by Plane ({len(calls)} calls)", refused)
    print(f"plane_e2e: {len(calls)} calls to a real Plane, every answer as the broker expects")


def decision(item, choice, choice_id, reason=""):
    """The update Act sends for a person's accept or decline (scripts/act.py,
    `choice_elsewhere`): as the lead (a ghost's account), lane none, and a
    decline's cancelled state."""
    words = "Accepted by the owner from the Command Center." if choice == "accept" else \
        "Declined by the owner from the Command Center" + (f": {reason}" if reason else ".")
    return {"project": "GHOST", "item": item, "key": f"choice/{choice_id}", "text": words, "links": [],
            "state": "group:cancelled" if choice == "decline" else "", "as": "deepwire", "lane": "none", "intake": choice}


def intake_row(project_id, item):
    status, listed = plane("GET", f"projects/{project_id}/intake-issues/?per_page=100")
    rows = listed.get("results", listed) if isinstance(listed, dict) else listed
    return status, next((r for r in rows if (r.get("issue_detail") or {}).get("id") == item), {})


def group_of(project_id, row):
    states = {s["id"]: s for s in plane("GET", f"projects/{project_id}/states/")[1]["results"]}
    state = (row.get("issue_detail") or {}).get("state") or row.get("state")
    if isinstance(state, dict):                       # the intake's listing gives the state itself
        if state.get("group"):                        # (the triage state is not in the states route)
            return state["group"]
        state = state.get("id")
    return (states.get(state) or {}).get("group")


def card_decisions_as_admin(desk):
    """In the admin phase (the system's account the project's admin, as the
    lab's Plane values make Bromigos's): a person's accept and decline from a
    card are taken, and Plane keeps them so."""
    project = next(p for p in desk.index(WS, ("GHOST",))["projects"] if p["identifier"] == "GHOST")
    made = desk.create(WS, [{"key": "lead/" + k * 32, "project": "GHOST", "title": t, "text": "Why: it matters.", "labels": ["proposal", "agent-filed"],
                             "assignee": "", "link": None, "fields": {}, "intake": True, "ghost": "fandroid"}
                            for k, t in (("c", "Index the tracker by ref"), ("d", "Rewrite the board in a weekend"))], 5)
    check([m["result"] for m in made] == ["created", "created"], "two new proposals in the intake", made)
    take, drop = made
    states = {s["id"]: s for s in plane("GET", f"projects/{project['id']}/states/")[1]["results"]}
    default = next(s for s in states.values() if s.get("default"))

    print("accepted from a card, as the lead: the shared account (the project's admin) decides it, read back")
    mark = len(calls)
    done = desk.updates(WS, [decision("ref:" + take["ref"], "accept", "e2e-2")])
    check(done[0]["result"] == "posted" and done[0].get("intake") == "ok", "accepted: ok", done)
    asked = [c[2] for c in calls[mark:] if c[0] == "PATCH" and "/intake-issues/" in c[1]]
    check(asked == [403, 200], "the lead's account (a member) refused, the shared account (the admin) took it", asked)
    status, row = intake_row(project["id"], take["id"])
    check(row.get("status") == 1, "Plane's intake says accepted (1)", row.get("status"))
    status, item = plane("GET", f"projects/{project['id']}/work-items/{take['id']}/")
    check(status == 200 and states.get(item.get("state"), {}).get("group") == "backlog" and item.get("state") == default["id"],
          "out of the intake: a work item now, in the project's default state, the backlog", status, states.get(item.get("state")))
    check(f"GHOST-{item.get('sequence_id')}" == take["ref"], "the same number as the proposal had", item.get("sequence_id"), take["ref"])
    line = tickets_tick.tracker_outcome({"choice_id": "e2e-2", "line": f"Accepted: {take['ref']} is in the backlog."}, {"choice/e2e-2": done[0]})
    check(line == {"choice_id": "e2e-2", "state": "done", "line": f"Accepted: {take['ref']} is in the backlog."}, "the card's line: accepted", line)

    print("declined from a card with a reason: decided, then cancelled, the reason as a comment")
    gone = desk.updates(WS, [decision("ref:" + drop["ref"], "decline", "e2e-3", "too big for now")])
    check(gone[0]["result"] == "posted" and gone[0].get("intake") == "ok" and gone[0].get("state") == "ok", "declined: ok, and its state set", gone)
    status, row = intake_row(project["id"], drop["id"])
    check(row.get("status") == -1, "Plane's intake says declined (-1)", row.get("status"))
    status, item = plane("GET", f"projects/{project['id']}/work-items/{drop['id']}/")
    check(status == 200 and states.get(item.get("state"), {}).get("group") == "cancelled", "kept, in the cancelled state", status, states.get(item.get("state")))
    status, comments = plane("GET", f"projects/{project['id']}/work-items/{drop['id']}/comments/")
    rows = comments.get("results", comments) if isinstance(comments, dict) else comments
    check(any("too big for now" in (c.get("comment_html") or "") for c in rows), "the reason is on it")
    line = tickets_tick.tracker_outcome({"choice_id": "e2e-3", "line": f"Declined: {drop['ref']} is cancelled with your reason."}, {"choice/e2e-3": gone[0]})
    check(line["state"] == "done", "the card's line: declined", line)
    pending = desk.items(WS, ("GHOST",), "ghost-ready", intake=True)["projects"][0].get("intake", [])
    check("Index the tracker by ref" not in pending and "Rewrite the board in a weekend" not in pending, "neither is pending in the intake any more", pending)

    print("the same choices again (the tick asks until it has an answer): checked again, nothing changes")
    again = desk.updates(WS, [decision("ref:" + take["ref"], "accept", "e2e-2"), decision("ref:" + drop["ref"], "decline", "e2e-3", "too big for now")])
    check([(r["result"], r.get("intake")) for r in again] == [("present", "ok"), ("present", "ok")], "present, ok", again)
    check(intake_row(project["id"], take["id"])[1].get("status") == 1 and intake_row(project["id"], drop["id"])[1].get("status") == -1, "Plane keeps both")


if __name__ == "__main__":
    admin_phase() if os.environ.get("PLANE_E2E_PHASE") == "admin" else main()
