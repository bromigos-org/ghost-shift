# A business's internal ghost workspace (values.yaml `workspaces`, docs/plane.md
# "A workspace per business"): the workspace, its owner and admins, and its
# "Ghost work" project with Plane's default states, made with Plane's own
# models the way Plane's create views make them. Run by
# templates/workspaces.yaml, first of three steps (then content/bots.py for
# the bot users, then content/setup.py with the ghost project's template).
# Idempotent; never prints a secret or an address.
#
# The wall: a Plane API token works in every workspace its user belongs to
# (plane/api/middleware/api_authentication.py checks no workspace), so no
# bot user of another workspace may be a member here, and this workspace's
# own bot users are made by content/bots.py for it alone.
import os
import re
import sys

from django.db import transaction

from plane.db.models import DEFAULT_STATES, Project, ProjectIdentifier, ProjectMember, State, User, Workspace, WorkspaceMember

ADMIN, MEMBER = 20, 15
SLUG = os.environ["WORKSPACE_SLUG"]
NAME = os.environ["WORKSPACE_NAME"]
OWNER_OF = os.environ.get("WORKSPACE_OWNER_OF", "")
ADMINS = [e for e in os.environ.get("WORKSPACE_ADMINS", "").split(",") if e]
MEMBERS = [e for e in os.environ.get("WORKSPACE_MEMBERS", "").split(",") if e]
PROJECT, PROJECT_NAME = os.environ["WORKSPACE_PROJECT"], os.environ["WORKSPACE_PROJECT_NAME"]

if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", SLUG):
    sys.exit("a workspace slug is lower-case letters, digits and dashes")

owner_ws = Workspace.objects.filter(slug=OWNER_OF).first()
if owner_ws is None:
    print(f"no workspace {OWNER_OF!r} yet, whose owner owns this one: nothing to do until the next sync")
    sys.exit(0)
owner = owner_ws.owner


def ensure_member(workspace, user, role):
    row = WorkspaceMember.objects.filter(workspace=workspace, member=user).first()
    if row is None:
        WorkspaceMember.objects.create(workspace=workspace, member=user, role=role, company_role="")
        return "added"
    if row.role < role or not row.is_active:
        row.role, row.is_active = max(row.role, role), True
        row.save()
        return "updated"
    return ""


with transaction.atomic():
    workspace = Workspace.objects.filter(slug=SLUG).first()
    if workspace is None:
        workspace = Workspace.objects.create(name=NAME, slug=SLUG, owner=owner)
        print(f"made the workspace {SLUG}")
    elif workspace.name != NAME:
        workspace.name = NAME
        workspace.save(update_fields=["name"])
    ensure_member(workspace, owner, ADMIN)
    for n, (emails, role) in enumerate(((ADMINS, ADMIN), (MEMBERS, MEMBER))):
        for i, email in enumerate(emails):
            user = User.objects.filter(email__iexact=email, is_bot=False).first()
            word = "admin" if role == ADMIN else "member"
            if user is None:
                print(f"{word} {i + 1}: no Plane account yet; invite them from Workspace settings > Members")
                continue
            done = ensure_member(workspace, user, role)
            if done:
                print(f"{word} {i + 1}: {done}")
    # No bot user of another workspace is a member here (see the wall above).
    strangers = WorkspaceMember.objects.filter(workspace=workspace, member__is_bot=True, member__username__startswith="bot_",
                                               is_active=True).exclude(member__username__endswith=f"_{SLUG}")
    for row in strangers:
        row.is_active = False
        row.save(update_fields=["is_active"])
        ProjectMember.objects.filter(workspace=workspace, member=row.member, is_active=True).update(is_active=False)
        print("switched off a bot member of another workspace")

    project = Project.objects.filter(workspace=workspace, identifier=PROJECT).first()
    if project is None:
        project = Project.objects.create(workspace=workspace, name=PROJECT_NAME, identifier=PROJECT, network=2, project_lead=owner,
                                         description="Where this company's ghosts are assigned, talk to each other and file proposals. "
                                                     "The company's own tracker stays where its people work.")
        if not ProjectIdentifier.objects.filter(project=project).exists():
            ProjectIdentifier.objects.create(project=project, name=PROJECT, workspace=workspace)
        State.objects.bulk_create([State(name=s["name"], color=s["color"], project=project, sequence=s["sequence"], workspace=workspace,
                                         group=s["group"], default=s.get("default", False)) for s in DEFAULT_STATES])
        print(f"made the project {PROJECT} ({PROJECT_NAME})")
    if not ProjectMember.objects.filter(project=project, member=owner).exists():
        ProjectMember.objects.create(project=project, member=owner, role=ADMIN, workspace=workspace)
    for row in WorkspaceMember.objects.filter(workspace=workspace, is_active=True, role=ADMIN, member__is_bot=False):
        pm = ProjectMember.objects.filter(project=project, member=row.member).first()
        if pm is None:
            ProjectMember.objects.create(project=project, member=row.member, role=ADMIN, workspace=workspace)
        elif not pm.is_active or pm.role != ADMIN:
            pm.is_active, pm.role = True, ADMIN
            pm.save()
print(f"workspace {SLUG}: its owner, {len(ADMINS)} admin(s) and {len(MEMBERS)} member(s) named, project {PROJECT}")
