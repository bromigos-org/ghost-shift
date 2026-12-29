"""A version tag on a business's lab forge, for its release workflow
(docs/security.md, "A release's tag on the forge").

`v*` tags publish packages by themselves, so on the forge one account alone
may make them: RELEASE, the only name in the repository's `v*` rule. Forgejo
can't give a secret to one workflow (a repository's secret goes to every
push's run, a branch's changed copy too), so no job holds that account. The
release workflow asks here instead (`POST /v1/forge/tag`), with the identity
token the forge signed for it.

Who may ask is forgeid.py's (`version_tag`): a run of a file the configuration
lists for that route, main's copy, on main, started by one of the engine's
accounts, of no pull request. What may be tagged is this module's:

  * the run's own repository, or one the configuration lists beside it
    (`also_tags`: a product released together with it);
  * a version's name (`TAG`), nothing else;
  * a commit that is on main now;
  * a tag that isn't there. One that is, on that very commit, is said as
    `there` and nothing is written, so a release that stopped after its tag
    can go on. On another commit it is refused: a tag is never moved.

It is made as RELEASE (`Sudo`, by the engine's account, an admin), so the
forge's own rule is asked too, and the tag's run names RELEASE as its actor:
that is what the package key exchange wants. Standard library only.
"""

from __future__ import annotations

import json
import re

__all__ = ["TAG_ROUTE", "MAX_TAG_BODY", "RELEASE", "read_tag", "make"]

TAG_ROUTE = "/v1/forge/tag"
MAX_TAG_BODY = 1024
RELEASE = "forge-release"
TAG = re.compile(r"v(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}(?:-rc[1-9][0-9]{0,2})?", re.ASCII)
_SHA = re.compile(r"[0-9a-f]{40}", re.ASCII)
# The forge writes the tag and starts what waits for it while it answers.
TIMEOUT_SECONDS = 20


def read_tag(document) -> dict | None:
    """{"tag", "commit", "repository"} of a request's body, or None. The repository is "" for the run's own."""
    if (not isinstance(document, dict) or set(document) - {"repository"} != {"schema", "tag", "commit"}
            or type(document["schema"]) is not int or document["schema"] != 1):
        return None
    tag, commit, repository = document["tag"], document["commit"], document.get("repository", "")
    if not isinstance(tag, str) or not TAG.fullmatch(tag) or not isinstance(commit, str) or not _SHA.fullmatch(commit) or not isinstance(repository, str):
        return None
    return {"tag": tag, "commit": commit, "repository": repository}


def _json(raw: bytes) -> dict:
    try:
        found = json.loads(raw)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _commit(found: dict) -> str:
    """The commit a tag, or a branch, is on in the forge's answer."""
    commit = found.get("commit") if isinstance(found.get("commit"), dict) else {}
    value = commit.get("sha") or commit.get("id")
    return value if isinstance(value, str) and _SHA.fullmatch(value) else ""


def make(send, repository: str, branch: str, tag: str, commit: str) -> tuple:
    """(what was done, why): `made`, or `there` when the tag was on that
    commit already; None with why not. `send(method, path, data, sudo,
    timeout)` asks the forge as the engine's account (forgetokens.py `_send`):
    (status, bytes), 0 without the account, -1 without an answer and -2 for
    a repository that doesn't live on the forge. Refused: `another_commit`,
    `not_on_main`, `not_allowed`, `not_at_home`. Anything else:
    not now, and asked again it is safe."""
    repo = f"/repos/{repository}"

    def ask(method: str, path: str, data: dict | None = None, sudo: str = "") -> tuple:
        status, raw = send(method, repo + path, data, sudo, TIMEOUT_SECONDS)
        return status, _json(raw)

    def there() -> tuple:
        """(the commit the tag is on, "" for no such tag; None and why when the forge didn't say)."""
        status, found = ask("GET", f"/tags/{tag}")
        if status == 404 and "message" in found:        # the forge's own words, not another server's page
            return "", ""
        on = _commit(found)
        return (on, "") if status == 200 and found.get("name") == tag and on else (None, _why(status))

    on, why = there()
    if on is None:
        return None, why
    if on:
        return ("there", "ok") if on == commit else (None, "another_commit")
    # Main's newest commit by its id, so that no tag called like the branch is read for it.
    status, found = ask("GET", f"/branches/{branch}")
    newest = _commit(found) if status == 200 and found.get("name") == branch else ""
    if not newest:
        return None, _why(status)
    # What `commit` has and main hasn't: nothing, when it is on main.
    status, found = ask("GET", f"/compare/{newest}...{commit}")
    if status == 404:
        return None, "not_on_main"                      # no such commit, or one with no history in common
    if status != 200 or type(found.get("total_commits")) is not int:
        return None, _why(status)
    if found["total_commits"] != 0:
        return None, "not_on_main"
    status, found = ask("POST", "/tags", {"tag_name": tag, "target": commit, "message": f"{repository.split('/', 1)[1]} {tag[1:]}"}, RELEASE)
    if status == 201 and found.get("name") == tag and _commit(found) == commit:
        return "made", "ok"
    if status in (403, 404, 405, 422):
        return None, "not_allowed"                      # the repository's own rule, or its account, says no
    # No answer, or an odd one: what is there now decides.
    on, why = there()
    if on:
        return ("made", "ok") if on == commit else (None, "another_commit")
    return None, why or _why(status)


def _why(status: int) -> str:
    return {0: "no_account", -1: "away", -2: "not_at_home", 401: "refused", 403: "refused"}.get(status, f"forge_{status}")
