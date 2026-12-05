# Not the lab's: what the lab has before its Jobs run (a person who owns a workspace, and
# that person's API token, for the steps a person does: assigning, labelling). Run in the
# Plane backend image with `manage.py shell`, like the lab's Job scripts beside it.
import os
from django.db import transaction
from plane.db.models import APIToken, User, Workspace, WorkspaceMember

email, token = os.environ["E2E_OWNER_EMAIL"], os.environ["E2E_OWNER_TOKEN"]
with transaction.atomic():
    owner = User.objects.filter(email=email).first()
    if owner is None:
        owner = User(username="owner", email=email, display_name="owner", first_name="Owner", is_password_autoset=True, is_email_verified=True)
        owner.set_unusable_password()
        owner.save()
    home = Workspace.objects.filter(slug="home").first() or Workspace.objects.create(name="Home", slug="home", owner=owner)
    WorkspaceMember.objects.get_or_create(workspace=home, member=owner, defaults={"role": 20, "company_role": ""})
    if not APIToken.objects.filter(token=token).exists():
        APIToken.objects.create(user=owner, token=token, label="e2e owner", user_type=0, workspace=None)
print("the owner and the home workspace")
