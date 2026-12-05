"""Plane 1.5.1's public API as the real server routes it: every path under
/api/v1/workspaces/<slug>/ and the verbs it serves (`http_method_names` in
makeplane/plane-backend:v1.5.1, plane/api/urls/*.py). Read from the image
sha256:d7b76302e6e3f9b79cde7fc55deb2731cab7f9d1bb699df85ac5710ab2c75ae0, the
one the lab runs (infrastructure helm/plane). Only the url modules plane/api/urls/__init__.py
includes are served: estimate.py and schema.py are in the image but not included, so Plane
1.5.1 answers 404 ("Page not found.") for every estimates path (found by plane_e2e.sh, after
this table first listed them).

Why: the tracker hub's first mirror in the lab failed every item because the
broker sent PUT to the work-item list, which Plane 1.5.1 does not serve
(405), while the test fake accepted it. Every fake Plane in these tests is a
`Plane151` and answers what the real one would refuse, 405 for a known path
and an unserved verb and 404 for a path Plane does not have, before the
fake's own code runs; test_plane_routes also checks every call in
broker.py against this table.

To move to a newer Plane: take the url files from its backend image and
regenerate ROUTES (the path, and the as_view(http_method_names=...) verbs) from the modules
its urls/__init__.py includes, and only those.
"""

import functools
import json
import re

ROUTES = (
    ("assets/", ('POST',)),
    ("assets/<uuid:asset_id>/", ('GET', 'PATCH')),
    ("projects/<uuid:project_id>/cycles/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/cycles-lite/", ('GET',)),
    ("projects/<uuid:project_id>/cycles/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/cycles/<uuid:cycle_id>/cycle-issues/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/cycles/<uuid:cycle_id>/cycle-issues/<uuid:issue_id>/", ('GET', 'DELETE')),
    ("projects/<uuid:project_id>/cycles/<uuid:cycle_id>/transfer-issues/", ('POST',)),
    ("projects/<uuid:project_id>/cycles/<uuid:cycle_id>/archive/", ('POST',)),
    ("projects/<uuid:project_id>/archived-cycles/", ('GET',)),
    ("projects/<uuid:project_id>/archived-cycles/<uuid:cycle_id>/unarchive/", ('DELETE',)),
    ("projects/<uuid:project_id>/intake-issues/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/intake-issues/<uuid:issue_id>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/labels/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/labels/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/members/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/members/<uuid:pk>/", ('PATCH', 'DELETE', 'GET')),
    ("projects/<uuid:project_id>/project-members/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/project-members-lite/", ('GET',)),
    ("projects/<uuid:project_id>/project-members/<uuid:pk>/", ('PATCH', 'DELETE', 'GET')),
    ("members/", ('GET',)),
    ("members-lite/", ('GET',)),
    ("projects/<uuid:project_id>/modules/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/modules-lite/", ('GET',)),
    ("projects/<uuid:project_id>/modules/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/modules/<uuid:module_id>/module-issues/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/modules/<uuid:module_id>/module-issues/<uuid:issue_id>/", ('DELETE',)),
    ("projects/<uuid:project_id>/modules/<uuid:pk>/archive/", ('POST',)),
    ("projects/<uuid:project_id>/archived-modules/", ('GET',)),
    ("projects/<uuid:project_id>/archived-modules/<uuid:pk>/unarchive/", ('DELETE',)),
    ("projects/", ('GET', 'POST')),
    ("projects-lite/", ('GET',)),
    ("projects/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/archive/", ('POST', 'DELETE')),
    ("projects/<uuid:project_id>/summary/", ('GET',)),
    ("projects/<uuid:project_id>/states/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/states/<uuid:state_id>/", ('GET', 'PATCH', 'DELETE')),
    ("issues/search/", ('GET',)),
    ("issues/<str:project_identifier>-<str:issue_identifier>/", ('GET',)),
    ("projects/<uuid:project_id>/issues/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/issues/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/links/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/links/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/comments/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/comments/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/activities/", ('GET',)),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/activities/<uuid:pk>/", ('GET',)),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/issue-attachments/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/issues/<uuid:issue_id>/issue-attachments/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("work-items/search/", ('GET',)),
    ("work-items/<str:project_identifier>-<str:issue_identifier>/", ('GET',)),
    ("projects/<uuid:project_id>/work-items/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/work-items/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/links/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/links/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/comments/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/comments/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/activities/", ('GET',)),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/activities/<uuid:pk>/", ('GET',)),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/attachments/", ('GET', 'POST')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/attachments/<uuid:pk>/", ('GET', 'PATCH', 'DELETE')),
    ("projects/<uuid:project_id>/work-items/<uuid:issue_id>/relations/", ('GET', 'POST')),
)

_PART = {"uuid": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "str": r"[^/]+"}


def _pattern(path: str) -> re.Pattern:
    out, at = "", 0
    for m in re.finditer(r"<(uuid|str):\w+>", path):
        out += re.escape(path[at:m.start()]) + _PART[m.group(1)]
        at = m.end()
    return re.compile(out + re.escape(path[at:]))


_COMPILED = tuple((_pattern(p), verbs) for p, verbs in ROUTES)
PREFIX = re.compile(r"^https?://[^/]+/api/v1/workspaces/[^/]+/")


def verdict(method: str, path: str) -> int | None:
    """None when Plane 1.5.1 serves `method` on `path` (relative to the
    workspace, query string allowed); else 405 or 404, as it answers."""
    route = path.split("?", 1)[0]
    known = [verbs for pattern, verbs in _COMPILED if pattern.fullmatch(route)]
    if not known:
        return 404
    return None if any(method.upper() in verbs for verbs in known) else 405


def _guarded(call):
    if getattr(call, "_plane151", False):
        return call

    @functools.wraps(call)
    def guard(self, method, url, headers, body, timeout):
        m = PREFIX.match(url)
        status = verdict(method, url[m.end():]) if m else 404
        if status is not None:
            self.refused.append((method, url[m.end():] if m else url, status))
            return status, json.dumps({"detail": "refused as Plane 1.5.1 would"}).encode()
        return call(self, method, url, headers, body, timeout)

    guard._plane151 = True
    return guard


class Plane151:
    """Base of every fake Plane: its `__call__` (and each subclass's) first
    answers as Plane 1.5.1 for a verb or path the real server does not
    serve, and keeps it in `refused`."""

    refused: list

    def __new__(cls, *args, **kwargs):
        self = super().__new__(cls)
        self.refused = []
        return self

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "__call__" in cls.__dict__:
            cls.__call__ = _guarded(cls.__dict__["__call__"])
