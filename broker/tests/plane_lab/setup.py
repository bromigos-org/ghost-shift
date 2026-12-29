# Plane project setup: what Plane's public API cannot set, made from the
# chart's files. Run by templates/project-setup.yaml inside the backend
# image (`python manage.py shell`), with Plane's own models:
#   SETUP_MODE=all     (PostSync Job): settings, estimate, labels, states, cycles,
#                      roll-over, views (with a queue per ghost and per person), pages
#   SETUP_MODE=cycles  (weekly CronJob): cycles, roll-over, the views that
#                      name the current cycle
# Idempotent; never prints a secret. docs/plane.md "Project setup".
import datetime
import hashlib
import html
import json
import os
import sys
import zoneinfo

import yaml
from django.db import transaction
from django.test import RequestFactory
from django.utils import timezone

from plane.db.models import (Cycle, Estimate, EstimatePoint, Intake, IssueView, Label, Page, Project,
                             ProjectPage, State, User, Workspace)
from plane.utils.filters.converters import LegacyToRichFiltersConverter

CONTENT = os.environ.get("SETUP_CONTENT", "/content")
MODE = os.environ.get("SETUP_MODE", "all")
SLUG = os.environ["SETUP_WORKSPACE"]
PROJECTS = [p for p in os.environ.get("SETUP_PROJECTS", "").split(",") if p]
SHARED_BOT = f"bot_{os.environ['SETUP_SHARED_BOT']}_{SLUG}"
GHOST_PREFIX, GHOST_SUFFIX = "bot_ghost_", f"_{SLUG}"
HOST = os.environ.get("SETUP_HOST", "")
ACTIVE_GROUPS = ["backlog", "unstarted", "started"]


def load():
    """The project template: content/project.yaml (Bromigos's roadmap project), or the one
    SETUP_CONFIG names (content/projects/<name>.yaml, e.g. a business's ghost project)."""
    with open(os.path.join(CONTENT, os.environ.get("SETUP_CONFIG", "project.yaml"))) as f:
        return yaml.safe_load(f)


def emoji(code):
    return {"in_use": "emoji", "emoji": {"value": str(code)}} if code else {}


def week_bounds(day, tz):
    """Monday 00:00 to Sunday 23:59:59 of the week holding `day`, in tz, as aware datetimes."""
    monday = day - datetime.timedelta(days=day.weekday())
    start = datetime.datetime.combine(monday, datetime.time(0, 0), tzinfo=tz)
    end = datetime.datetime.combine(monday + datetime.timedelta(days=6), datetime.time(23, 59, 59), tzinfo=tz)
    return monday, start, end


def ensure_settings(cfg, workspace, project, users):
    s = cfg.get("settings", {})
    changed = []
    lead = workspace.owner if s.get("lead") == "workspace-owner" else None
    if lead and project.project_lead_id != lead.id:
        project.project_lead = lead; changed.append("project_lead")
    if s.get("defaultAssignee") == "none":
        # No default assignee (one set earlier is cleared).
        if project.default_assignee_id is not None:
            project.default_assignee = None; changed.append("default_assignee")
    else:
        dflt = users.get(s.get("defaultAssignee"))
        if dflt and project.default_assignee_id != dflt.id:
            project.default_assignee = dflt; changed.append("default_assignee")
    if s.get("emoji") and (project.emoji != str(s["emoji"]) or project.logo_props != emoji(s["emoji"])):
        project.emoji, project.logo_props = str(s["emoji"]), emoji(s["emoji"]); changed += ["emoji", "logo_props"]
    for field, key in (("intake_view", "intake"),):
        if key in s and getattr(project, field) != bool(s[key]):
            setattr(project, field, bool(s[key])); changed.append(field)
    for field, key in (("archive_in", "archiveInMonths"), ("close_in", "closeInMonths")):
        if key in s and getattr(project, field) != int(s[key]):
            setattr(project, field, int(s[key])); changed.append(field)
    tzname = cfg.get("cycles", {}).get("timezone")
    if tzname and project.timezone != tzname:
        project.timezone = tzname; changed.append("timezone")
    for flag in ("module_view", "cycle_view", "issue_views_view", "page_view"):
        if not getattr(project, flag):
            setattr(project, flag, True); changed.append(flag)
    if changed:
        project.save(update_fields=sorted(set(changed)))
        print(f"{project.identifier}: settings {', '.join(sorted(set(changed)))}")
    if project.intake_view and not Intake.objects.filter(project=project, is_default=True).exists():
        Intake.objects.create(project=project, workspace=workspace, name="Intake", is_default=True,
                              description="Ghost-filed proposals and outside requests. Accept to make a work item.")
        print(f"{project.identifier}: intake on")


def ensure_estimate(cfg, workspace, project):
    e = cfg.get("estimate")
    if not e:
        return
    est = Estimate.objects.filter(project=project, name=e["name"]).first()
    if est is None:
        est = Estimate.objects.create(project=project, workspace=workspace, name=e["name"], description=e.get("description", ""),
                                      type="categories", last_used=True)
        print(f"{project.identifier}: estimate {e['name']}")
    have = {p.value: p for p in EstimatePoint.objects.filter(estimate=est)}
    for key, value in enumerate(e["points"]):
        if value not in have:
            EstimatePoint.objects.create(estimate=est, project=project, workspace=workspace, key=key, value=value)
        elif have[value].key != key:
            have[value].key = key; have[value].save(update_fields=["key"])
    if project.estimate_id != est.id:
        project.estimate = est; project.save(update_fields=["estimate"])


def view_labels(cfg):
    """Every label a view filters on: a view naming a missing label would match everything."""
    names = []
    for v in cfg.get("views") or []:
        names += (v.get("filters") or {}).get("labels") or []
    return names


def ensure_labels(cfg, workspace, project):
    wanted = dict(cfg.get("labels") or {})
    for name in view_labels(cfg):
        wanted.setdefault(name, "#64748b")
    for name, color in wanted.items():
        if not Label.objects.filter(project=project, name__iexact=name).exists():
            Label.objects.create(project=project, workspace=workspace, name=name, color=color, external_source="helm/plane")
            print(f"{project.identifier}: label {name}")


def ensure_states(cfg, workspace, project):
    """The states the engine moves items through beyond Plane's defaults (agents
    docs/lead.md, "Close what is done, and show what is in review"): each made
    when the project has no state of that name, placed right after the state
    named in `after` (between it and the next one), never changed or removed.
    An `after` the project lacks fails the Job: the board's order would be a guess."""
    for want in cfg.get("states") or []:
        name, group = want["name"], want["group"]
        if group not in ("backlog", "unstarted", "started", "completed", "cancelled"):
            raise SystemExit(f"{project.identifier}: state {name} has an unknown group {group}")
        if State.objects.filter(project=project, name__iexact=name).exists():
            continue
        ordered = list(State.objects.filter(project=project).order_by("sequence"))
        anchor = next((st for st in ordered if st.name.casefold() == want["after"].casefold()), None)
        if anchor is None:
            raise SystemExit(f"{project.identifier}: state {name} goes after {want['after']}, which the project does not have")
        later = [st.sequence for st in ordered if st.sequence > anchor.sequence]
        sequence = (anchor.sequence + later[0]) / 2 if later else anchor.sequence + 15000
        State.objects.create(project=project, workspace=workspace, name=name, group=group, color=want.get("color", "#64748b"),
                             sequence=sequence, default=False, description=want.get("description", ""))
        print(f"{project.identifier}: state {name} ({group})")


def ensure_cycles(cfg, workspace, project, actor):
    c = cfg.get("cycles")
    if not c:
        return None
    tz = zoneinfo.ZoneInfo(c.get("timezone", "UTC"))
    # A week becomes current on its eve (Sunday), so a sync late on a Sunday
    # never makes a cycle that ends within hours.
    today = (timezone.now() + datetime.timedelta(days=1)).astimezone(tz).date()
    current = None
    for i in range(int(c.get("ahead", 2)) + 1):
        monday, start, end = week_bounds(today + datetime.timedelta(weeks=i), tz)
        name = c.get("name", "Week of {monday}").format(monday=monday.isoformat())
        cyc = Cycle.objects.filter(project=project, name=name, archived_at__isnull=True).first()
        if cyc is None:
            cyc = Cycle.objects.create(project=project, workspace=workspace, name=name, start_date=start, end_date=end,
                                       owned_by=actor, timezone=str(tz), external_source="helm/plane", external_id=f"week:{monday}")
            print(f"{project.identifier}: cycle {name}")
        elif cyc.start_date != start or cyc.end_date != end or cyc.timezone != str(tz):
            cyc.start_date, cyc.end_date, cyc.timezone = start, end, str(tz)
            cyc.save(update_fields=["start_date", "end_date", "timezone"])
        if i == 0:
            current = cyc
    return current


def roll_over(workspace, project, current, actor):
    """Plane's own transfer: unfinished items of every ended cycle move to the current week."""
    if current is None:
        return
    from plane.utils.cycle_transfer_issues import transfer_cycle_issues
    request = RequestFactory().post("/", HTTP_HOST=HOST or "localhost", secure=True)
    request.user = actor
    ended = Cycle.objects.filter(project=project, archived_at__isnull=True, end_date__lt=timezone.now()).exclude(pk=current.pk)
    for old in ended:
        open_items = old.issue_cycle.filter(deleted_at__isnull=True, issue__deleted_at__isnull=True,
                                            issue__state__group__in=ACTIVE_GROUPS).count()
        if not open_items:
            continue
        result = transfer_cycle_issues(slug=SLUG, project_id=project.id, cycle_id=old.id, new_cycle_id=current.id,
                                       request=request, user_id=actor.id)
        print(f"{project.identifier}: {open_items} unfinished from {old.name} to {current.name}: {'ok' if result.get('success') else result.get('error')}")


def queue_views(q, accounts, people, slug):
    """One saved view per roster ghost (values.yaml ghostsBot.accounts) and per person
    (ghostsBot.people, agents business.yml `people:`): its open items, in the order the
    engine takes them (agents docs/plane.md: not started first, then the rest, each oldest
    first). Each is named `q["prefix"]` + the account's display name, which is how the setup
    finds the ones a ghost or person who left had (retire_queues). `assignee` names the one
    account: a ghost by its username, a person by their Plane display name."""
    if not q:
        return []
    shape = {"layout": q.get("layout", "list"), "group_by": q.get("group_by"), "order_by": q.get("order_by", "created_at")}
    out = []
    for a in accounts:
        out.append(dict(shape, name=q["prefix"] + a["callsign"], description=q["ghost"].format(name=a["callsign"]),
                        filters=dict(q.get("filters") or {}, assignee={"username": f"bot_ghost_{a['id']}_{slug}"})))
    for p in people:
        out.append(dict(shape, name=q["prefix"] + p["plane"], description=q["person"].format(name=p["plane"]),
                        filters=dict(q.get("filters") or {}, assignee={"display_name": p["plane"]})))
    return out


def queue_user(want):
    """The one active account a queue view is for, or None: a ghost's bot account by
    username, a person (never a bot) by display name, and only when exactly one has it."""
    if "username" in want:
        found = User.objects.filter(username=want["username"], is_bot=True, is_active=True)
    else:
        found = User.objects.filter(display_name=want["display_name"], is_bot=False, is_active=True)
    ids = list(found.values_list("id", flat=True)[:2])
    return ids[0] if len(ids) == 1 else None


def resolve_filters(spec, project, current):
    out = {}
    for key, value in (spec or {}).items():
        if key == "labels":
            ids = [str(i) for i in Label.objects.filter(project=project, name__in=value).values_list("id", flat=True)]
            if len(ids) < len(set(value)):
                raise SystemExit(f"{project.identifier}: a view names labels {value} but only {len(ids)} exist")
            out["labels"] = ids
        elif key == "state_group":
            out["state_group"] = list(value)
        elif key == "cycle":
            out["cycle"] = [str(current.id)] if (value == "current" and current) else []
        elif key == "assignees":
            users = User.objects.filter(is_bot=True, is_active=True).filter(username__startswith=GHOST_PREFIX, username__endswith=GHOST_SUFFIX)
            ids = [str(u) for u in users.values_list("id", flat=True)]
            shared = User.objects.filter(username=SHARED_BOT).values_list("id", flat=True).first()
            if value == "ghosts":
                out["assignees"] = ([str(shared)] if shared else []) + ids
        elif key == "assignee":
            # One account's queue: no account, no view (an empty filter would match everything).
            user = queue_user(value)
            if user is None:
                return None
            out["assignees"] = [str(user)]
        else:
            raise SystemExit(f"view filter {key!r} is not one this setup knows")
    return out


def ensure_views(cfg, workspace, project, owner, current, only_cycle=False, queues=()):
    """The views of project.yaml, then the queues (queue_views); each made, or set back to
    the file when it differs, unarchived. Returns the queue views' names it keeps."""
    converter = LegacyToRichFiltersConverter()
    kept = set()
    for order, v in enumerate([*(cfg.get("views") or []), *queues]):
        if only_cycle and (v.get("filters") or {}).get("cycle") != "current":
            continue
        if (v.get("filters") or {}).get("cycle") == "current" and current is None:
            continue  # an empty cycle filter would match everything
        filters = resolve_filters(v.get("filters"), project, current)
        if filters is None:
            print(f"{project.identifier}: no view {v['name']}: its account is not in Plane yet")
            continue
        if "assignee" in (v.get("filters") or {}):
            kept.add(v["name"])
        display = {"layout": v.get("layout", "list"), "group_by": v.get("group_by"), "sub_group_by": None,
                   "order_by": v.get("order_by", "-created_at"), "type": None, "sub_issue": True,
                   "show_empty_groups": False, "calendar_date_range": ""}
        want = {"description": v.get("description", ""), "filters": filters, "rich_filters": converter.convert(filters, strict=False),
                "display_filters": display, "access": 1, "is_locked": True, "sort_order": 1000.0 * (order + 1),
                "logo_props": emoji(v.get("emoji"))}
        want["archived_at"] = None
        view = IssueView.objects.filter(project=project, name=v["name"], deleted_at__isnull=True).first()
        if view is None:
            IssueView.objects.create(workspace=workspace, project=project, name=v["name"], query={}, owned_by=owner, **want)
            print(f"{project.identifier}: view {v['name']}")
        elif any(getattr(view, k) != val for k, val in want.items()):
            for k, val in want.items():
                setattr(view, k, val)
            view.save()
    return kept


def retire_queues(cfg, project, kept):
    """A queue view whose ghost left the roster, or whose person left `people:`, is
    archived (never deleted: restorable, and made live again if they come back)."""
    prefix = (cfg.get("queues") or {}).get("prefix")
    if not prefix:
        return
    for view in IssueView.objects.filter(project=project, name__startswith=prefix, archived_at__isnull=True,
                                         deleted_at__isnull=True).exclude(name__in=kept):
        view.archived_at = timezone.now()
        view.save(update_fields=["archived_at"])
        print(f"{project.identifier}: archived the queue {view.name}: no longer on the roster or in people")


def roster_page():
    """The ghosts page: every ghost of the cast (ghosts/cast.json) that has an account, as "Job · Name", its handle and its line."""
    with open(os.path.join(CONTENT, "roster.json"), "rb") as f:
        raw = f.read()
    cast = json.loads(raw)
    accounts = {a["id"]: a for a in json.loads(os.environ.get("SETUP_ACCOUNTS", "[]"))}
    rows = []
    for g in cast["ghosts"]:
        if g["id"] not in accounts:
            continue
        rows.append("<tr><td><strong>{}</strong></td><td>{}</td><td>{}</td></tr>".format(
            html.escape(g["display"]), html.escape(g["handle"]), html.escape(g["line"])))
    return ("<p>Every ghost has a Plane account under its job and name, like <strong>Builder \u00b7 Max</strong>. Assign a work "
            "item to the ghost whose job fits it; <strong>ghosts</strong> is the shared \"any ghost\" account. VECTOR, the "
            "lead, runs the shift.</p>"
            "<table><thead><tr><th>Ghost</th><th>Call it</th><th>What it does</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table>"
            f"<p>From the cast version {html.escape(hashlib.sha1(raw).hexdigest()[:12])}.</p>")


def ensure_pages(cfg, workspace, project, owner):
    for order, p in enumerate(cfg.get("pages") or []):
        if p.get("generate") == "roster":
            body = roster_page()
        else:
            with open(os.path.join(CONTENT, f"page-{p['slug']}.html")) as f:
                # One page's text for every project that has it: @PROJECT@ names this one.
                body = f.read().replace("@PROJECT@", html.escape(project.identifier))
        digest = hashlib.sha256((p["name"] + "\n" + body).encode()).hexdigest()
        ext = f"{project.identifier}:{p['slug']}"
        page = Page.objects.filter(workspace=workspace, external_source="helm/plane", external_id=ext, deleted_at__isnull=True).first()
        props = {"full_width": False, "source_sha256": digest}
        if page is None:
            page = Page.objects.create(workspace=workspace, name=p["name"], description_html=body, description_binary=None,
                                       owned_by=owner, access=0, is_locked=True, logo_props=emoji(p.get("emoji")),
                                       view_props=props, sort_order=1000.0 * (order + 1),
                                       external_source="helm/plane", external_id=ext)
            print(f"{project.identifier}: page {p['name']}")
        elif (page.view_props or {}).get("source_sha256") != digest or page.name != p["name"] or not page.is_locked:
            # Empty binary: the live server rebuilds the document from the HTML on the next open.
            page.name, page.description_html, page.description_binary = p["name"], body, None
            page.description_json, page.is_locked, page.view_props = {}, True, props
            page.logo_props, page.archived_at = emoji(p.get("emoji")), None
            page.save()
            print(f"{project.identifier}: page {p['name']} updated")
        if not ProjectPage.objects.filter(project=project, page=page, deleted_at__isnull=True).exists():
            ProjectPage.objects.create(project=project, page=page, workspace=workspace)


def archive_samples(cfg, workspace, project):
    """Archive (never delete) Plane's onboarding sample views and pages, by name; never ours."""
    samples = cfg.get("archiveSamples") or {}
    now = timezone.now()
    for view in IssueView.objects.filter(project=project, name__in=samples.get("views") or [], archived_at__isnull=True,
                                         deleted_at__isnull=True):
        view.archived_at = now
        view.save(update_fields=["archived_at"])
        print(f"{project.identifier}: archived the sample view {view.name}")
    pages = Page.objects.filter(project_pages__project=project, name__in=samples.get("pages") or [], archived_at__isnull=True,
                                deleted_at__isnull=True).exclude(external_source="helm/plane")
    for page in pages:
        page.archived_at = now.date()
        page.save(update_fields=["archived_at"])
        print(f"{project.identifier}: archived the sample page {page.name}")


def main():
    cfg = load()
    workspace = Workspace.objects.filter(slug=SLUG).first()
    if workspace is None:
        print(f"no workspace {SLUG!r} yet: nothing to do until the next sync")
        return
    owner = workspace.owner
    actor = User.objects.filter(username=SHARED_BOT).first() or owner
    users = {os.environ["SETUP_SHARED_BOT"]: User.objects.filter(username=SHARED_BOT).first()}
    projects = Project.objects.filter(workspace=workspace, archived_at__isnull=True)
    if PROJECTS:
        projects = projects.filter(identifier__in=PROJECTS)
    found = set()
    for project in projects:
        found.add(project.identifier)
        with transaction.atomic():
            if MODE == "all":
                ensure_settings(cfg, workspace, project, users)
                ensure_estimate(cfg, workspace, project)
                ensure_labels(cfg, workspace, project)
                ensure_states(cfg, workspace, project)
            current = ensure_cycles(cfg, workspace, project, actor)
        roll_over(workspace, project, current, actor)
        with transaction.atomic():
            queues = queue_views(cfg.get("queues"), json.loads(os.environ.get("SETUP_ACCOUNTS", "[]")),
                                 json.loads(os.environ.get("SETUP_PEOPLE", "[]")), SLUG) if MODE == "all" else []
            kept = ensure_views(cfg, workspace, project, owner, current, only_cycle=(MODE == "cycles"), queues=queues)
            if MODE == "all":
                retire_queues(cfg, project, kept)
                ensure_pages(cfg, workspace, project, owner)
                archive_samples(cfg, workspace, project)
    missing = sorted(set(PROJECTS) - found)
    if missing:
        sys.exit(f"no project {', '.join(missing)} in workspace {SLUG}")
    print(f"project setup ({MODE}) done for {', '.join(sorted(found)) or 'no project'}")


main()
