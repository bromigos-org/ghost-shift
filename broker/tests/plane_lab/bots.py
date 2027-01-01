# The agent fleet's bot users in one Plane workspace (docs/plane.md "Agents",
# "Ghost accounts" and "A workspace per business"), from the environment the
# Job gives it: the shared bot `bot_<GHOSTS_USERNAME>_<workspace>` with its
# token from Vault, and with GHOSTS_ACCOUNTS one bot user per ghost of the cast,
# `bot_ghost_<id>_<workspace>`, each with a token derived from that
# workspace's own seed. Run inside the backend image (`manage.py shell`) by
# templates/ghosts-bot.yaml for the Bromigos workspace and by
# templates/workspaces.yaml for each other business's: one implementation.
# Idempotent; never prints a token.
import hashlib, json, os, re, sys
from django.db import transaction
from plane.db.models import APIToken, IssueView, Label, Project, ProjectMember, User, Workspace, WorkspaceMember

MEMBER = 15
PROJECT_ROLE = {"member": 15, "admin": 20}[os.environ.get("GHOSTS_PROJECT_ROLE", "member")]
slug, name = os.environ["GHOSTS_WORKSPACE"], os.environ["GHOSTS_USERNAME"]
VAULT, JOB = os.environ.get("GHOSTS_VAULT_PATH", "fleet/plane"), os.environ.get("GHOSTS_JOB", "plane-ghosts-bot")
display = os.environ["GHOSTS_DISPLAY_NAME"]
wanted = [p for p in os.environ.get("GHOSTS_PROJECTS", "").split(",") if p]
ready = os.environ.get("GHOSTS_READY_LABEL", "")
labels = ([ready] if ready else []) + [f"repo:{r}" for r in os.environ.get("GHOSTS_REPO_LABELS", "").split(",") if r]
view_name = os.environ.get("GHOSTS_PROJECTS_VIEW", "")
token = os.environ.get("GHOSTS_API_TOKEN", "").strip()
if not re.fullmatch(r"plane_api_[0-9a-f]{32}", token):
    sys.exit(f"ghosts_api_token in Vault {VAULT} is not a Plane API token (plane_api_ and 32 hex digits)")
workspace = Workspace.objects.filter(slug=slug).first()
if workspace is None:
    print(f"no workspace {slug!r} yet (first sign-in not done): nothing to do until the next sync")
    sys.exit(0)
username = f"bot_{name}_{slug}"
with transaction.atomic():
    user = User.objects.filter(username=username).first()
    if user is None:
        user = User(username=username, email=f"{username}@bots.invalid", display_name=display, first_name=display,
                    is_bot=True, is_password_autoset=True, is_email_verified=True)
        user.set_unusable_password()
        user.save()
        print(f"made the bot user {display!r}")
    elif not (user.is_bot and user.is_active and user.display_name == display):
        user.is_bot, user.is_active, user.display_name = True, True, display
        user.save()
    member = WorkspaceMember.objects.filter(workspace=workspace, member=user).first()
    if member is None:
        WorkspaceMember.objects.create(workspace=workspace, member=user, role=MEMBER, company_role="")
        print(f"added it to workspace {slug} as a member")
    elif member.role != MEMBER or not member.is_active:
        member.role, member.is_active = MEMBER, True
        member.save()
    projects = Project.objects.filter(workspace=workspace)
    if wanted:
        projects = projects.filter(identifier__in=wanted)
    found = set()
    for project in projects:
        found.add(project.identifier)
        row = ProjectMember.objects.filter(project=project, member=user).first()
        if row is None:
            ProjectMember.objects.create(project=project, member=user, role=PROJECT_ROLE, workspace=workspace)
            print(f"added it to project {project.identifier} with role {PROJECT_ROLE}")
        elif row.role != PROJECT_ROLE or not row.is_active:
            row.role, row.is_active = PROJECT_ROLE, True
            row.save()
        for label in labels:
            if not Label.objects.filter(project=project, name__iexact=label).exists():
                Label.objects.create(project=project, workspace=workspace, name=label, external_source="ghosts",
                                     color="#7c3aed" if label == ready else "#64748b")
                print(f"made the label {label} in {project.identifier}")
        if view_name:
            # The projects view: every item that says which project it
            # is about (a repo: label), grouped by that label. Its own
            # savepoint: a view Plane refuses never undoes the rest.
            try:
                with transaction.atomic():
                    repo_ids = sorted(str(i) for i in Label.objects.filter(project=project, name__istartswith="repo:").values_list("id", flat=True))
                    view = IssueView.objects.filter(project=project, name=view_name, owned_by=user).first()
                    if view is None and repo_ids:
                        view = IssueView(workspace=workspace, project=project, name=view_name, owned_by=user, access=1,
                                         description="Every item that names its project (a repo: label), grouped by project. Kept by the ghosts bot.")
                        view.filters = {"labels": repo_ids}
                        view.display_filters = {**view.display_filters, "group_by": "labels", "layout": "list", "show_empty_groups": False}
                        view.save()
                        print(f"made the view {view_name} in {project.identifier}")
                    elif view is not None and sorted((view.filters or {}).get("labels") or []) != repo_ids:
                        view.filters = {**(view.filters or {}), "labels": repo_ids}
                        view.save()
                        print(f"updated the view {view_name} in {project.identifier}: {len(repo_ids)} project label(s)")
            except Exception as error:  # noqa: BLE001 - a view is a convenience; never fail the sync for it
                print(f"could not make the view {view_name} in {project.identifier}: {type(error).__name__}")
    held = APIToken.objects.filter(token=token).first()
    if held is not None and held.user_id != user.id:
        sys.exit("the value of ghosts_api_token is another user's API token: give the bot a value of its own")
    if held is None:
        APIToken.objects.create(user=user, token=token, label=f"{display} (agent fleet)", user_type=1, workspace=workspace,
                                description=f"Provisioned by helm/plane (Job {JOB}) from Vault {VAULT} ghosts_api_token")
        print("made its API token from Vault")
    elif not held.is_active or held.workspace_id != workspace.id or held.expired_at is not None:
        held.is_active, held.workspace, held.expired_at = True, workspace, None
        held.save()
    off = APIToken.objects.filter(user=user, is_active=True).exclude(token=token).update(is_active=False)
    if off:
        print(f"switched off {off} older token(s) of the bot")
# One account per ghost of the cast (values.yaml ghostsBot.accounts).
accounts = json.loads(os.environ.get("GHOSTS_ACCOUNTS", "[]"))
seed = os.environ.get("GHOSTS_TOKEN_SEED", "").strip()
avatar_base = os.environ.get("GHOSTS_AVATAR_BASE", "")
if accounts and not re.fullmatch(r"[0-9a-f]{64}", seed):
    sys.exit(f"ghost_token_seed in Vault {VAULT} is not 64 hex digits")
prefix, suffix = "bot_ghost_", f"_{slug}"
with transaction.atomic():
    keep = set()
    for acct in accounts:
        gid, callsign, role = acct["id"], acct["callsign"], acct["role"]
        uname = f"{prefix}{gid}{suffix}"
        keep.add(uname)
        # A ghost of the cast with no portrait yet has no avatar (Plane shows its initial); never an old lore portrait.
        # The cast's portraits are brodec.ai's /ghosts/cast/<id>.webp (avatarBase); /ghosts/art/ holds only the old roster's.
        avatar = f"{avatar_base}{gid}.webp" if avatar_base and acct.get("portrait") else ""
        ghost = User.objects.filter(username=uname).first()
        if ghost is None:
            ghost = User(username=uname, email=f"{uname}@bots.invalid", display_name=callsign, first_name=callsign,
                         avatar=avatar, is_bot=True, is_password_autoset=True, is_email_verified=True)
            ghost.set_unusable_password()
            ghost.save()
            print(f"made the ghost account {callsign!r}")
        elif not (ghost.is_bot and ghost.is_active and ghost.display_name == callsign and ghost.first_name == callsign and ghost.avatar == avatar):
            ghost.is_bot, ghost.is_active, ghost.display_name, ghost.first_name, ghost.avatar = True, True, callsign, callsign, avatar
            ghost.save()
        wm = WorkspaceMember.objects.filter(workspace=workspace, member=ghost).first()
        if wm is None:
            WorkspaceMember.objects.create(workspace=workspace, member=ghost, role=MEMBER, company_role=role)
        elif wm.role != MEMBER or not wm.is_active or wm.company_role != role:
            wm.role, wm.is_active, wm.company_role = MEMBER, True, role
            wm.save()
        for project in projects:
            pm = ProjectMember.objects.filter(project=project, member=ghost).first()
            if pm is None:
                ProjectMember.objects.create(project=project, member=ghost, role=MEMBER, workspace=workspace)
            elif pm.role != MEMBER or not pm.is_active:
                pm.role, pm.is_active = MEMBER, True
                pm.save()
        gtoken = "plane_api_" + hashlib.sha256(f"{seed}:{gid}".encode()).hexdigest()[:32]
        gheld = APIToken.objects.filter(token=gtoken).first()
        if gheld is not None and gheld.user_id != ghost.id:
            sys.exit(f"the derived token for {gid} belongs to another user: rotate ghost_token_seed")
        if gheld is None:
            APIToken.objects.create(user=ghost, token=gtoken, label=f"{callsign} (ghost)", user_type=1, workspace=workspace,
                                    description=f"Provisioned by helm/plane (Job {JOB}), derived from Vault {VAULT} ghost_token_seed")
        elif not gheld.is_active or gheld.workspace_id != workspace.id or gheld.expired_at is not None:
            gheld.is_active, gheld.workspace, gheld.expired_at = True, workspace, None
            gheld.save()
        APIToken.objects.filter(user=ghost, is_active=True).exclude(token=gtoken).update(is_active=False)
    gone = User.objects.filter(username__startswith=prefix, username__endswith=suffix, is_bot=True).exclude(username__in=keep)
    for ghost in gone:
        APIToken.objects.filter(user=ghost, is_active=True).update(is_active=False)
        ProjectMember.objects.filter(member=ghost, workspace=workspace, is_active=True).update(is_active=False)
        WorkspaceMember.objects.filter(member=ghost, workspace=workspace, is_active=True).update(is_active=False)
        print(f"switched off {ghost.display_name!r}, no longer in the cast")
print(f"{len(accounts)} ghost accounts, each a member with one API token")
# The workspace's webhook to its business's agent broker (GHOSTS_WEBHOOK_URL;
# agents docs/plane.md "The early tick"): work items and comments only, its
# secret derived from this workspace's own seed, the way the broker's
# ExternalSecret derives it. Empty: no webhook (one there is left alone).
hook_url = os.environ.get("GHOSTS_WEBHOOK_URL", "")
if hook_url:
    from plane.db.models import Webhook
    if not re.fullmatch(r"[0-9a-f]{64}", seed):
        sys.exit(f"ghost_token_seed in Vault {VAULT} is not 64 hex digits (the webhook's secret is derived from it)")
    secret = "plane_wh_" + hashlib.sha256(f"{seed}:webhook:{slug}".encode()).hexdigest()[:48]
    shape = {"is_active": True, "secret_key": secret, "issue": True, "issue_comment": True, "project": False, "module": False, "cycle": False}
    hook = Webhook.objects.filter(workspace=workspace, url=hook_url).first()
    if hook is None:
        Webhook.objects.create(workspace=workspace, url=hook_url, **shape)
        print(f"made the webhook to {hook_url} (work items and comments)")
    elif any(getattr(hook, field) != value for field, value in shape.items()):
        for field, value in shape.items():
            setattr(hook, field, value)
        hook.save()
        print(f"set the webhook to {hook_url} back to work items and comments, active, with its derived secret")
# The wall (docs/plane.md "A workspace per business"): a Plane API token
# works in every workspace its user belongs to, so this workspace's bot users
# are members of this workspace alone. A membership elsewhere is switched off.
with transaction.atomic():
    ours = User.objects.filter(is_bot=True, username__startswith="bot_", username__endswith=f"_{slug}")
    elsewhere = WorkspaceMember.objects.filter(member__in=ours, is_active=True).exclude(workspace=workspace)
    for row in elsewhere:
        row.is_active = False
        row.save(update_fields=["is_active"])
        ProjectMember.objects.filter(member=row.member, workspace=row.workspace, is_active=True).update(is_active=False)
        print(f"switched off {row.member.display_name!r} in another workspace: its token must work here alone")
missing = sorted(set(wanted) - found)
if missing:
    sys.exit(f"no project {', '.join(missing)} in workspace {slug}: fix ghostsBot.projects")
print(f"{display}: a member of {slug}, role {PROJECT_ROLE} in {', '.join(sorted(found)) or 'no project'}, with one API token")
