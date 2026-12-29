"""Who a run on the lab's own forge is (docs/security.md, "A run on the forge").

Forgejo signs a job an identity token as GitHub does, with fewer claims. This
module holds what the broker asks of one whose signature and times it has
checked (broker.py `verify_forge_token`), and of the configuration that says
which forge, repository and workflow file may use which of its routes. Read
from Forgejo 15.0.13 (services/actions/auth.go, routers/api/actions/id_token.go)
and from tokens it signed (their claims are in tests/test_forge_identity.py).

What such a token does not have, and what stands in for it:

  * No `jti`. Two requests of one run in the same second get the same token,
    byte for byte. Each token still counts once: `replay_key` is the hash of
    what the forge signed.
  * No job, and no environment. A right is a workflow file's, never a job's:
    which of its jobs get a token at all is `enable-openid-connect` in that
    file, on the default branch.
  * No numeric ids: the repository is known by its name alone, so nobody but
    the forge's admins may rename, move or create one in its organisation.
  * `ref_protected` is "false" for a protected branch too: never read.
  * Forgejo gives every job a token that can write the repository, whatever
    the file's `permissions:` says. A job can so push a branch with its own
    copy of a workflow and start it there: that run's token is real, and
    names the branch. Only `ref` and `workflow_ref` tell it from main's.
    It can start main's own file too, with inputs of its choosing: only
    `actor` tells that run from the engine's, `forgejo-actions` instead of
    the account that dispatches for the engine (`dispatchers`).

A scheduled run's token names the branch bare (`main`, `...work.yml@main`,
no `ref_type`): Forgejo makes schedules from the default branch alone
(services/actions/notifier_helper.go `handleSchedules`). That form is taken
for `schedule` and for no other event.

Pure: no network, no clock. Standard library only.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

__all__ = ["ROUTES", "LIMITED_ROUTES", "TICKS", "Forge", "ForgeRepository", "ForgeIdError", "Only", "limited", "may", "may_kind", "parse", "check", "keys_place", "replay_key"]

# The broker's routes a forge run may be let on, by the name the configuration uses, with the events that may start
# such a run. A route not here takes no forge run, whatever the configuration says.
ROUTES = {
    "ledger_write": ("workflow_dispatch",),
    # A model's run, registered for its own pod (forgeruns.py). Which files, the configuration says; what each may ask
    # for is what the business's GitHub workflow of the same file name may.
    "ticket": ("workflow_dispatch",),
    # The first job of a chain's home run (runchain.py): it names the job that may take what the run gets, and hands that job's passes over.
    "chain": ("workflow_dispatch",),
    # The tick, which begins chains and reads which go.
    "chain_start": ("workflow_dispatch", "schedule"),
    # Who else reads which chains go, and begins none (the shift doctor's own first step).
    "chain_show": ("workflow_dispatch",),
    # A scheduled run's jobs: what it reads before its model, its ticket for GitHub tokens, an owners-only digest kept.
    "schedule_read": ("workflow_dispatch",),
    "schedule_ticket": ("workflow_dispatch",),
    "schedule_keep": ("workflow_dispatch",),
    # The ledgers and the kept runs, read only: a home step's second job, by the grant it took (broker.py `_step_run`), never by a token.
    "ledger_read": ("workflow_dispatch",),
    # The lab's checks on its ticket's commit, and that ticket's pull request opened and approved: the same, by the grant alone (broker.py `_forge_ask`).
    "forge_checks": ("workflow_dispatch",),
    "forge_pull": ("workflow_dispatch",),
    # The business's tick, its session run, and a shadow of the tick that only reads: three files, and which of them
    # count is the business's switch (ticks.py). By the engine's dispatch, or by the forge's own schedule of main's file.
    "tick": ("schedule", "workflow_dispatch"),
    "sessions": ("schedule", "workflow_dispatch"),
    "tick_shadow": ("schedule", "workflow_dispatch"),
    "ledger_pass": ("workflow_dispatch",),
    # The tick's ticket writes and log reads on the forge (broker.py RUN_ROUTES): its schedule and its dispatch.
    "forge_issue": ("schedule", "workflow_dispatch"),
    "forge_log": ("schedule", "workflow_dispatch"),
    # A release's tag (forgetags.py). A push to the branch counts when an account of the engine's landed it.
    "version_tag": ("push", "workflow_dispatch"),
    # The always-on desk's two runs (deskcalls.py): the call it was started for, the call's record, the page handed over; and what the call left.
    # Which of the two asks what, the broker holds to the file's name (broker.py `_desk_run`).
    "desk": ("workflow_dispatch",),
}
TICKS = ("tick", "sessions", "tick_shadow")
# The routes a tick's own file may be listed for beside `tick`: each asks the switch of a tick (broker.py `_chain_run`, `_ticks_own`).
TICKS_TOO = ("chain_start", "forge_issue", "forge_log")

# Of those, what only a run that has met nothing of a model's may ask. Never one file's together with `schedule_keep`.
READS = ("schedule_read", "ledger_read")
# The routes that ask `may` what a limited repository's run is about (`only`, below). A limited repository is let on no other:
# a route joins this list in the change that makes it ask.
LIMITED_ROUTES = ("chain", "chain_start", "ledger_pass", "forge_checks", "forge_pull")

# The keys come from the forge's own address in the cluster, or over https.
_KEYS_URL_RE = re.compile(r"(?:https://[a-z0-9][a-z0-9.-]{0,200}(?::[0-9]{1,5})?"
                          r"|http://[a-z0-9][a-z0-9-]{0,62}\.[a-z0-9][a-z0-9-]{0,62}\.svc(?:\.cluster\.local)?(?::[0-9]{1,5})?)"
                          r"/api/actions/\.well-known/keys")
_ISSUER_RE = re.compile(r"https?://[a-z0-9][a-z0-9.-]{0,200}(?::[0-9]{1,5})?/api/actions")
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_WORKFLOW_RE = re.compile(r"\.forgejo/workflows/[a-z0-9][a-z0-9-]{0,60}\.yml")
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,17}")
_KIND_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
# Who a run is by when a job's own token, or the forge's own schedule, started it.
FORGE_ACTOR = "forgejo-actions"
_COMMIT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class ForgeIdError(ValueError):
    """The configuration's `forge` is not one."""


@dataclass(frozen=True)
class ForgeRepository:
    repository: str
    branch: str
    # Route name (ROUTES) -> the workflow files on `branch` whose runs may use it.
    routes: dict
    # What its runs may be about, for a control repository that isn't trusted with all the business has; None: everything.
    only: "Only | None" = None
    # Other repositories of the forge, each with that same default branch, whose version tags its `version_tag` runs may
    # make too: a product released together with it.
    also_tags: tuple = ()


@dataclass(frozen=True)
class Only:
    kinds: tuple                # of chain (runchain.py CHAINS)
    repositories: tuple         # names, of the repository's own owner


@dataclass(frozen=True)
class Forge:
    # What its tokens say (`iss`): the forge's public address, which need not be where the keys are read.
    issuer: str
    keys_url: str
    # The accounts that start runs for the engine, as the forge writes them. Nobody else's dispatch counts.
    dispatchers: tuple
    repositories: tuple


def parse(raw, where: str) -> Forge:
    """A business's `forge` in the configuration, strict like the rest."""
    if not isinstance(raw, dict) or set(raw) - {"model_repositories"} != {"issuer", "keys_url", "dispatchers", "repositories"}:
        raise ForgeIdError(f"`{where}` has `issuer`, `keys_url`, `dispatchers`, `repositories` and, where models run apart, `model_repositories`")
    if not isinstance(raw["issuer"], str) or not _ISSUER_RE.fullmatch(raw["issuer"]):
        raise ForgeIdError(f"`{where}.issuer` is the forge's address with /api/actions, as its tokens name it")
    if not isinstance(raw["keys_url"], str) or not _KEYS_URL_RE.fullmatch(raw["keys_url"]):
        raise ForgeIdError(f"`{where}.keys_url` is the forge's /api/actions/.well-known/keys, over https or at a service of the cluster")
    dispatchers = raw["dispatchers"]
    if (not isinstance(dispatchers, list) or not 1 <= len(dispatchers) <= 5 or not all(isinstance(d, str) and _LOGIN_RE.fullmatch(d) for d in dispatchers)
            or len({d.lower() for d in dispatchers}) != len(dispatchers) or FORGE_ACTOR in {d.lower() for d in dispatchers}):
        raise ForgeIdError(f"`{where}.dispatchers` is a list of 1 to 5 different forge accounts, never {FORGE_ACTOR} (every job's own token)")
    entries = raw["repositories"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 10:
        raise ForgeIdError(f"`{where}.repositories` is a list of 1 to 10 repositories")
    found = []
    for n, entry in enumerate(entries):
        at = f"{where}.repositories[{n}]"
        if not isinstance(entry, dict) or set(entry) - {"only", "also_tags"} != {"repository", "branch", "routes"}:
            raise ForgeIdError(f"`{at}` has `repository`, `branch`, `routes` and, for a limited one, `only`, or, for releases, `also_tags`")
        if not isinstance(entry["repository"], str) or not _REPOSITORY_RE.fullmatch(entry["repository"]):
            raise ForgeIdError(f"`{at}.repository` is <owner>/<name>")
        if not isinstance(entry["branch"], str) or not _BRANCH_RE.fullmatch(entry["branch"]):
            raise ForgeIdError(f"`{at}.branch` is the default branch's name")
        routes = entry["routes"]
        if not isinstance(routes, dict) or not routes:
            raise ForgeIdError(f"`{at}.routes` maps at least one route to its workflow files")
        for route, files in routes.items():
            if route not in ROUTES:
                raise ForgeIdError(f"`{at}.routes` names a route no forge run may use: {str(route)[:40]}")
            if (not isinstance(files, list) or not 1 <= len(files) <= 20 or not all(isinstance(f, str) and _WORKFLOW_RE.fullmatch(f) for f in files)
                    or len(set(files)) != len(files)):
                raise ForgeIdError(f"`{at}.routes.{route}` is a list of different .forgejo/workflows files")
        both = {f for name in READS for f in routes.get(name, ())} & set(routes.get("schedule_keep", ()))
        if both:
            raise ForgeIdError(f"`{at}.routes` lists {sorted(both)[0]} for a read and for `schedule_keep`: the file that keeps a digest handles what a model wrote, and reads nothing here")
        if any(len(routes.get(route, ())) > 1 for route in TICKS):
            raise ForgeIdError(f"`{at}.routes` names one file for each of {', '.join(TICKS)}: the broker's clock starts that one")
        # A tick's file is a tick's and nothing else's: letting it in never gives a run's rights, nor one side's file another's.
        # But the tick's own file may do what is the tick's to do on a route it shares (TICKS_TOO), and is asked the same switch there.
        listed = [f for route, files in routes.items() for f in files if not (route in TICKS_TOO and [f] == routes.get("tick"))]
        if any(listed.count(f) > 1 for route in TICKS for f in routes.get(route, ())):
            raise ForgeIdError(f"`{at}.routes` lists a file of {', '.join(TICKS)} twice: it is for one of them, and for no other route")
        only = _only(entry["only"], f"{at}.only") if "only" in entry else None
        if only is not None and (set(routes) - set(LIMITED_ROUTES) or entry["branch"] != "main"):
            raise ForgeIdError(f"`{at}`: with `only` its branch is `main` and it may use {', '.join(LIMITED_ROUTES)} and no other route")
        tags = entry.get("also_tags", [])
        if (not isinstance(tags, list) or len(tags) > 5 or not all(isinstance(t, str) and _REPOSITORY_RE.fullmatch(t) for t in tags)
                or len({t.lower() for t in [entry["repository"], *tags]}) != len(tags) + 1 or (tags and "version_tag" not in routes)):
            raise ForgeIdError(f"`{at}.also_tags` is a list of at most 5 other repositories, <owner>/<name>, beside the route `version_tag`")
        found.append(ForgeRepository(entry["repository"], entry["branch"], {route: tuple(files) for route, files in routes.items()}, only, tuple(tags)))
    # A forge takes two names that differ in case for one repository.
    if len({r.repository.lower() for r in found}) != len(found):
        raise ForgeIdError(f"`{where}.repositories` names a repository twice")
    if len([r for r in found if set(r.routes) & set(TICKS)]) > 1:
        raise ForgeIdError(f"`{where}`: {', '.join(TICKS)} are routes of one repository")
    # Whose ledger lines a run's are goes by its repository's name (broker.py `other_repository`).
    if len({r.repository.lower().rpartition("/")[2] for r in found}) != len(found):
        raise ForgeIdError(f"`{where}.repositories` has two repositories of one name, in two organisations")
    # Where a model's jobs run, a model holds a token that writes the repository. So such a repository's runs may only be
    # registered (`ticket`, forgeruns.py, which gives the caller nothing), and only its runs may be.
    models = raw.get("model_repositories", [])
    if not isinstance(models, list) or len(models) > 10 or not all(isinstance(m, str) and _REPOSITORY_RE.fullmatch(m) for m in models):
        raise ForgeIdError(f"`{where}.model_repositories` is a list of at most 10 repositories, <owner>/<name>")
    apart = {m.lower() for m in models}
    if any(r.repository.lower() in apart and set(r.routes) != {"ticket"} for r in found):
        raise ForgeIdError(f"`{where}.repositories` names a repository where models run (`model_repositories`): it may use no route but `ticket`")
    if any(t.lower() in apart for r in found for t in r.also_tags):
        raise ForgeIdError(f"`{where}.repositories`: `also_tags` names a repository where models run (`model_repositories`)")
    registers = [r.repository.lower() for r in found if "ticket" in r.routes]
    if len(registers) > 1 or set(registers) - apart:
        raise ForgeIdError(f"`{where}`: `ticket` is a route of one repository, one where models run (`model_repositories`)")
    return Forge(raw["issuer"], raw["keys_url"], tuple(dispatchers), tuple(found))


def _only(raw, at: str) -> Only:
    if not isinstance(raw, dict) or set(raw) != {"kinds", "repositories"}:
        raise ForgeIdError(f"`{at}` has exactly `kinds` and `repositories`")
    for name, shape in (("kinds", _KIND_RE), ("repositories", _NAME_RE)):
        if (not isinstance(raw[name], list) or not 1 <= len(raw[name]) <= 10 or not all(isinstance(v, str) and shape.fullmatch(v) for v in raw[name])
                or len({v.lower() for v in raw[name]}) != len(raw[name])):
            raise ForgeIdError(f"`{at}.{name}` is a list of 1 to 10 different names")
    return Only(tuple(raw["kinds"]), tuple(raw["repositories"]))


def limited(forge: Forge | None, home: str) -> bool:
    """Whether what the runs of this repository may be about is limited; True for one the configuration doesn't have."""
    found = next((r for r in forge.repositories if r.repository == home), None) if forge is not None else None
    return found is None or found.only is not None


def may(forge: Forge | None, home: str, repo, kind: str | None = None) -> bool:
    """THE one rule of what a run of the control repository `home` may be about: `repo` (a name without its owner) and, for a chain,
    its kind (`""`: it is none, which a limited one's may not be). Every route that does something for a repository on such a run's word, or gives it a pass, asks here and has
    no rule of its own. A run that names no repository is about everything, which a limited one never is."""
    if not limited(forge, home):
        return True
    only = next((r.only for r in forge.repositories if r.repository == home), None) if forge is not None else None
    return (only is not None and isinstance(repo, str) and repo.lower() in {name.lower() for name in only.repositories}
            and (kind is None or kind in only.kinds))


def may_kind(forge: Forge | None, home: str, kind: str) -> bool:
    """Whether a run of `home` in a chain of this kind may do what is about no repository, but about its own ledgers alone
    (broker.py `other_repository`): a limited one's when the kind is one of its."""
    only = next((r.only for r in forge.repositories if r.repository == home), None) if forge is not None else None
    return not limited(forge, home) or (only is not None and kind in only.kinds)


def keys_place(keys_url: str) -> tuple:
    """Where a (checked) keys_url is read, however it is written: a service
    of the cluster by its short or its long name, a port said or not. The
    address, not the keys: two names of one server are two places here."""
    scheme, _, rest = keys_url.partition("://")
    host, _, port = rest.split("/", 1)[0].partition(":")
    return host.removesuffix(".").removesuffix(".cluster.local"), int(port or (443 if scheme == "https" else 80))


def check(claims: dict, forge: Forge, route: str) -> tuple:
    """(what the run is, '') when these (verified) claims are of a run that
    may use `route`: {"repository", "workflow", "run_id", "run_attempt",
    "sha", "event"}; (None, why) for any other. Every claim must be a string
    and exactly the expected one."""
    def claim(name: str) -> str:
        value = claims.get(name)
        return value if isinstance(value, str) else ""

    if claims.get("iss") != forge.issuer:
        return None, "wrong_issuer"
    found = next((r for r in forge.repositories if r.repository == claim("repository")), None)
    if found is None:
        return None, "unknown_repository"
    if claim("repository_owner") != found.repository.split("/", 1)[0]:
        return None, "wrong_owner"
    event = claim("event_name")
    # A limited repository's run is started by the engine or by a person, never by the forge's own clock.
    if event not in ROUTES.get(route, ()) or (found.only is not None and event != "workflow_dispatch"):
        return None, "wrong_event"
    # A pull request's run names its branches here. A run of main has none.
    if claims.get("base_ref") != "" or claims.get("head_ref") != "":
        return None, "wrong_event"
    # A schedule is the forge's own; anything else is started by an account of the engine's, never by a job's token.
    if event != "schedule" and claim("actor").lower() == FORGE_ACTOR:
        return None, "started_by_a_job"         # said by name in the broker's log: a job tried to start a run as the engine
    if claim("actor") not in ((FORGE_ACTOR,) if event == "schedule" else forge.dispatchers):
        return None, "wrong_actor"
    ref, kind = (found.branch, "") if event == "schedule" else (f"refs/heads/{found.branch}", "branch")
    if claim("ref") != ref or claims.get("ref_type") != kind or claim("sub") != f"repo:{found.repository}:ref:{ref}":
        return None, "wrong_ref"
    workflow = next((path for path in found.routes.get(route, ()) if claim("workflow_ref") == f"{found.repository}/{path}@{ref}"), None)
    if workflow is None:
        return None, "wrong_workflow"
    if not _NUMBER_RE.fullmatch(claim("run_id")) or not _NUMBER_RE.fullmatch(claim("run_attempt")):
        return None, "bad_run"
    if not _COMMIT_RE.fullmatch(claim("sha")):
        return None, "bad_commit"
    return {"repository": found.repository, "workflow": workflow, "run_id": claim("run_id"), "run_attempt": claim("run_attempt"),
            "sha": claim("sha"), "event": event}, ""


_WORD = re.compile(r"[0-9a-f]{32}")


def one_of_a_kind(claims: dict, audience: str) -> dict:
    """The claims with the plain audience, when the run asked for `<audience>#<32 hex digits>`; as they are otherwise.
    Forgejo's token has no number, so two of one second are the same bytes and count once (`replay_key`). A run that
    needs several puts a random word behind the audience. The word gives nothing: it is in what the forge signed, the
    audience before it is compared as ever, and each such token still counts once."""
    said = claims.get("aud")
    place, mark, word = said.partition("#") if isinstance(said, str) else ("", "", "")
    return {**claims, "aud": audience} if mark and place == audience and _WORD.fullmatch(word) else claims


def replay_key(token: str) -> str:
    """What one forge token counts once by: the hash of what the forge
    signed, never of the whole token (a signature's last base64url character
    can be written in more ways than one)."""
    return "forge-" + hashlib.sha256(token.rsplit(".", 1)[0].encode("ascii")).hexdigest()
