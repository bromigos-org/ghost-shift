"""The company's lab git mirror, the clone's side (lab-infra docs/git-mirror.md;
architecture "Less GitHub, fewer waits", phase 6, #2834).

The trusted prepare job clones the target from the lab's copy when the
control repository's variable GIT_MIRROR names it
(http://git-mirror.git-mirror-<business>.svc.cluster.local:8080): first it
asks the mirror to fetch the repository and waits until the copy holds what
GitHub had when it asked (POST /v1/fetch {"repo", "wait": true} on the wake
port, 8081), then it fetches from the copy with no token. Anything else (no
variable, the mirror away, behind or refusing, a fetch from it failing)
clones from GitHub exactly as before. GitHub stays the origin: the clone's
`origin` is GitHub's address, and every push goes there.

Standard library only.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

__all__ = ["base_of", "clone_url", "fresh", "WAIT_SECONDS"]

_BASE_RE = re.compile(r"http://git-mirror\.git-mirror-[a-z][a-z0-9-]{0,30}\.svc(\.cluster\.local)?:8080")
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
# The mirror answers a wait within 120 s (lab-infra helm/git-mirror waitSeconds).
WAIT_SECONDS = 150


def base_of(value) -> str | None:
    """The mirror's read address from GIT_MIRROR, or None when it is unset or
    not a company's mirror in the cluster."""
    value = (value or "").strip().rstrip("/") if isinstance(value, str) else ""
    return value if _BASE_RE.fullmatch(value) else None


def clone_url(base: str, org: str, repo: str) -> str:
    if not (_NAME_RE.fullmatch(org or "") and _NAME_RE.fullmatch(repo or "")) or ".." in f"{org}/{repo}":
        raise ValueError("not a repository name")
    return f"{base}/{org}/{repo}.git"


def _post(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "User-Agent": "agents-work"})
    try:
        with opener.open(request, timeout=timeout) as answer:
            return answer.status, answer.read(4096)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read(4096)


def fresh(base: str, org: str, repo: str, post=_post) -> tuple[bool, str]:
    """(whether the copy is current, why in fixed words): the mirror fetched
    `org/repo` after this asked and the fetch succeeded."""
    wake = base[: -len(":8080")] + ":8081/v1/fetch"
    try:
        status, raw = post(wake, json.dumps({"repo": f"{org}/{repo}", "wait": True}).encode(), WAIT_SECONDS)
    except (OSError, ValueError):
        return False, "away"
    if status == 200:
        try:
            return (True, "current") if json.loads(raw).get("ok") is True else (False, "failed")
        except (ValueError, AttributeError):
            return False, "not_json"
    return False, {404: "unknown", 502: "failed", 504: "timeout"}.get(status, "status")
