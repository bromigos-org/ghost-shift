#!/usr/bin/env python3
"""The edition publisher (docs/sessions.md, "Proof editions"): a CronJob in
the lab, beside the session store, from the store's own image.

Each run asks the store's writers' port what to do (`GET /v1/publish/queue`,
its own `publisher` writer token) and does it:

  * publish: the sealed edition's items are read from the agent-media bucket
    (the store's read-only user), each checked against the checksum it was
    sealed with, and copied off the lab to the public bucket (Cloudflare R2,
    `proof-editions`) under a random 128-bit path, with a static page and a
    manifest beside them. Then `POST /v1/publish/done`.
  * remove: every object under the path is deleted (at the published expiry,
    at the edition's own, or when it was revoked). Then
    `POST /v1/publish/removed`. The bucket's lifecycle rule deletes anything
    older than 30 days as well, whatever happens here.

The page is plain HTML the publisher writes: no script, no form, no request
to anything but the files beside it (its Content-Security-Policy says so).
Nothing on it reaches the lab, and the link grants nothing in the lab: it
is a read-only copy with an expiry. A download made before removal can't be
recalled; that is why only sealed, previewed editions are published.

The public bucket's keys may be a temporary credential bound to that one
bucket (`PUBLIC_SESSION_TOKEN_FILE`), minted for each run by cfkeys.py in
the run's first container from the lab's own Cloudflare token: then this
process never holds a token that reaches anything else. cfkeys.py also
reads the openings there, so this process needs no analytics token either.

Standard library only (objstore.py beside it).
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import objstore  # noqa: E402

MAX_ITEM_BYTES = 64 * 1024 * 1024
STORE_SECONDS = 30.0
TYPES = {
    "mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif", "webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "wav": "audio/wav", "srt": "application/x-subrip", "vtt": "text/vtt", "txt": "text/plain; charset=utf-8", "json": "application/json",
}
_PATH_RE = re.compile(r"[0-9a-f]{32}")
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){1,2}")
CSP = "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def log(**fields) -> None:
    sys.stdout.write(json.dumps({"event": "publisher", **fields}, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def store_call(url: str, token_file: str):
    """A function (method, path, body) -> (status, JSON) on the store's
    writers' port, with the publisher's token read on each call."""
    def call(method: str, path: str, body: dict | None = None) -> tuple:
        token = objstore.read_key(token_file)
        if token is None:
            raise RuntimeError("no publisher token")
        data = None if body is None else json.dumps(body).encode("ascii")
        request = urllib.request.Request(url + path, data=data, method=method,
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "edition-publisher"})
        opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=STORE_SECONDS) as response:
                status, raw = response.status, response.read(8 * 1024 * 1024)
        except urllib.error.HTTPError as error:
            with error:
                status, raw = error.code, error.read(65536)
        try:
            return status, json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return status, {}
    return call


def _file_name(item: dict) -> str:
    return f"{int(item['n'])}-{item['name']}"


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


def page(job: dict) -> str:
    """The static page of one edition: its items beside it, nothing else."""
    esc = html.escape
    rows = []
    for item in job["items"]:
        name, kind = _file_name(item), item.get("kind") or "file"
        ext = name.rsplit(".", 1)[-1]
        clip = item.get("clip")
        fragment = f"#t={clip['from_ms'] / 1000:g},{clip['to_ms'] / 1000:g}" if clip else ""
        if ext in ("mp4", "webm"):
            media = f'<video controls preload="metadata" src="{esc(name + fragment)}"></video>'
        elif ext in ("png", "jpg", "jpeg", "gif", "webp"):
            media = f'<img alt="{esc(item["name"])}" src="{esc(name)}">'
        elif ext == "wav":
            media = f'<audio controls preload="metadata" src="{esc(name + fragment)}"></audio>'
        else:
            media = f'<a href="{esc(name)}">{esc(item["name"])}</a>'
        facts = [esc(kind), f"{int(item.get('bytes') or 0) // 1024 or 1} KiB"]
        if clip:
            facts.append(f"clip {_clock(clip['from_ms'])} to {_clock(clip['to_ms'])}")
        hunk = item.get("hunk")
        if hunk:
            facts.append(f"{esc(hunk['file'])} lines {int(hunk['from'])} to {int(hunk['to'])}")
        sha = f'<code title="SHA-256, as sealed">{esc(item.get("sha256") or "")}</code>'
        rows.append(f"<li><div class=\"m\">{media}</div><p>{esc(item['name'])} · {' · '.join(facts)}</p><p>{sha}</p></li>")
    note = f"<p class=\"note\">{esc(job['note'])}</p>" if job.get("note") else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CSP}"><meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>Proof edition {int(job['number'])}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;background:#0d0f14;color:#e7e9ee}}
li{{list-style:none;margin:0 0 2rem}}video,img{{max-width:100%;border-radius:6px}}code{{font-size:12px;word-break:break-all;color:#9aa3b2}}
.note{{color:#c9ced8}}a{{color:#8ab4ff}}footer{{color:#9aa3b2;font-size:14px}}</style></head>
<body><h1>Proof edition {int(job['number'])} · {esc(job.get('short_session') or '')}</h1>{note}
<ul>{''.join(rows)}</ul>
<footer>A read-only copy, removed by {esc(job['expires_at'])}. Sealed as {esc(job.get('sealed_sha256') or '')}.</footer>
</body></html>
"""


def manifest(job: dict) -> dict:
    return {"schema": 1, "number": job["number"], "short_session": job.get("short_session"), "note": job.get("note"), "expires_at": job["expires_at"],
            "sealed_sha256": job.get("sealed_sha256"),
            "items": [{"file": _file_name(i), "name": i["name"], "kind": i.get("kind"), "bytes": i.get("bytes"), "sha256": i.get("sha256"),
                       "clip": i.get("clip"), "hunk": i.get("hunk")} for i in job["items"]]}


def _read(media: objstore.Bucket, item: dict) -> bytes:
    connection, response = media.get(item["key"])
    try:
        if response.status != 200:
            raise objstore.StorageError(f"get_{response.status}")
        data = response.read(MAX_ITEM_BYTES + 1)
    finally:
        connection.close()
    if len(data) > MAX_ITEM_BYTES:
        raise objstore.StorageError("too_large")
    return data


def publish_one(job: dict, media, public) -> None:
    """Copy one sealed edition. Every item must match the checksum it was
    sealed with, or nothing is reported done."""
    path = job["path"]
    if not _PATH_RE.fullmatch(path):
        raise ValueError("path")
    for item in job["items"]:
        if not _NAME_RE.fullmatch(item.get("name") or ""):
            raise ValueError("name")
        data = _read(media, item)
        if hashlib.sha256(data).hexdigest() != item.get("sha256"):
            raise ValueError("checksum")
        public.put(f"{path}/{_file_name(item)}", data, TYPES.get(item["name"].rsplit(".", 1)[-1], "application/octet-stream"),
                   {"cache-control": "public, max-age=300"})
    public.put(f"{path}/manifest.json", json.dumps(manifest(job), indent=1).encode("utf-8"), "application/json", {"cache-control": "no-cache"})
    public.put(f"{path}/index.html", page(job).encode("utf-8"), "text/html; charset=utf-8", {"cache-control": "no-cache"})


def remove_one(job: dict, public) -> int:
    path = job["path"]
    if not _PATH_RE.fullmatch(path):
        raise ValueError("path")
    keys = public.list(path + "/")
    for key in keys:
        if key.startswith(path + "/"):
            public.delete(key)
    return len(keys)


def publish_page(job: dict, public) -> None:
    """A page shared outside (docs/pages.md, "Shared outside"): one static
    file the store drew, checked against the checksum the owner confirmed."""
    path = job["path"]
    if not _PATH_RE.fullmatch(path):
        raise ValueError("path")
    data = (job.get("html") or "").encode("utf-8")
    if not data or hashlib.sha256(data).hexdigest() != job.get("sha256"):
        raise ValueError("checksum")
    public.put(f"{path}/index.html", data, "text/html; charset=utf-8", {"cache-control": "no-cache"})


GRAPHQL = "https://api.cloudflare.com/client/v4/graphql"
OPENED_QUERY = """query Opened($zone: string!, $host: string!, $since: Time!, $paths: [string!]) {
  viewer { zones(filter: {zoneTag: $zone}) {
    httpRequestsAdaptiveGroups(limit: 2000, orderBy: [datetimeMinute_DESC],
      filter: {datetime_geq: $since, clientRequestHTTPHost: $host, clientRequestPath_in: $paths, edgeResponseStatus: 200, clientRequestHTTPMethodName: "GET"}) {
      count dimensions { clientRequestPath datetimeMinute } } } } }"""


def opened(watch: list, analytics: dict | None, since: str, post=None) -> dict:
    """When each live shared page was last opened, from the host's own
    analytics, read outward (nothing calls into the lab): tenant -> [{path,
    at}]. Only the page itself counts (its address, or its index.html), with
    a 200: not its pictures, not a failed fetch."""
    if not watch or not analytics:
        return {}
    wanted = {}
    for job in watch:
        if _PATH_RE.fullmatch(job["path"]):
            wanted[f"/{job['path']}/"] = job
            wanted[f"/{job['path']}/index.html"] = job
    body = {"query": OPENED_QUERY, "variables": {"zone": analytics["zone"], "host": analytics["host"], "since": since, "paths": sorted(wanted)}}
    answer = (post or _graphql)(analytics["token"], body)
    if answer.get("errors"):
        raise ValueError("analytics: " + str(answer["errors"])[:120])
    latest = {}
    for zone in ((answer.get("data") or {}).get("viewer") or {}).get("zones") or []:
        for group in zone.get("httpRequestsAdaptiveGroups") or []:
            job = wanted.get(group["dimensions"]["clientRequestPath"])
            at = group["dimensions"]["datetimeMinute"]
            if job and group.get("count") and at > latest.get(job["path"], ("", ""))[0]:
                latest[job["path"]] = (at, job["tenant"])
    out = {}
    for path, (at, tenant) in latest.items():
        out.setdefault(tenant, []).append({"path": path, "at": at})
    return out


def may_read_opened(analytics: dict, since: str, post=None) -> bool:
    """Whether this token may read the host's per-path counts: the same
    query, for the host's root alone (nothing of anyone's link)."""
    body = {"query": OPENED_QUERY, "variables": {"zone": analytics["zone"], "host": analytics["host"], "since": since, "paths": ["/"]}}
    try:
        answer = (post or _graphql)(analytics["token"], body)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    zones = ((answer.get("data") or {}).get("viewer") or {}).get("zones") if isinstance(answer, dict) else None
    return not answer.get("errors") and isinstance(zones, list) and len(zones) == 1


def _graphql(token: str, body: dict) -> dict:
    request = urllib.request.Request(GRAPHQL, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "proof-publisher"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(4 * 1024 * 1024))


def sweep(public, keep: set) -> int:
    """A safety net: any path in the bucket the store holds no live record of
    is removed (a copy left behind by a failed removal, or anything else)."""
    removed = 0
    for key in public.list(""):
        top = key.split("/", 1)[0]
        if _PATH_RE.fullmatch(top) and top not in keep:
            public.delete(key)
            removed += 1
    return removed


def report_opened(call, watch: list, analytics: dict, clock=None, graphql=None) -> int:
    """Tells the store whether openings are counted at all (`{"counting":
    …}`; while they are not, the owners' card says a link lapses on its
    days alone), then when each live shared page was last opened. How many
    links' dates moved."""
    import datetime as _dt

    since = ((clock or _dt.datetime.now)(_dt.timezone.utc) - _dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    counting = may_read_opened(analytics, since, graphql)
    status, _ = call("POST", "/v1/publish/opened", {"counting": counting})
    if status != 200:
        log(result="counting_not_taken", status=status)  # a store from before the report: nothing else changes
    moved = 0
    if not counting or not watch:
        return moved
    try:
        for tenant, entries in opened(watch, analytics, since, graphql).items():
            status, answer = call("POST", "/v1/publish/opened", {"tenant": tenant, "opened": entries})
            moved += answer.get("changed", 0) if status == 200 else 0
    except (OSError, ValueError, KeyError, urllib.error.URLError) as error:
        # Never a reason to remove anything: a link lapses only on the store's own record.
        log(result="opened_unavailable", reason=type(error).__name__, detail=str(error)[:60])
    return moved


def run_once(call, media, public, analytics=None, clock=None, graphql=None) -> dict:
    done = {"published": 0, "removed": 0, "failed": 0, "pages": 0, "pages_removed": 0, "opened": 0, "swept": 0}
    try:
        status, queue = call("GET", "/v1/publish/queue")
    except (urllib.error.URLError, OSError) as error:
        # The store is away (restarted, or the lab lost power: 2026-12-17). Nothing was read, so nothing is half done; the
        # next run, five minutes on, does it all. The store's own alarms say it is down; a failed Job here only repeated
        # that, and kept KubeJobFailed and the app's Degraded open for two days.
        log(result="store_away", reason=type(error).__name__)
        done["store_away"] = 1
        return done
    if status != 200:
        log(result="queue_unavailable", status=status)
        done["failed"] += 1
        return done
    for job in queue.get("remove") or []:
        try:
            removed = remove_one(job, public)
            status, _ = call("POST", "/v1/publish/removed", {"tenant": job["tenant"], "edition_id": job["edition_id"], "path": job["path"]})
            log(result="removed", tenant=job["tenant"], objects=removed, status=status)
            done["removed"] += 1
        except (objstore.StorageError, ValueError, KeyError, OSError) as error:
            log(result="remove_failed", tenant=job.get("tenant"), reason=type(error).__name__, detail=str(error)[:40])
            done["failed"] += 1
    for job in queue.get("publish") or []:
        try:
            publish_one(job, media, public)
            status, _ = call("POST", "/v1/publish/done", {"tenant": job["tenant"], "edition_id": job["edition_id"], "path": job["path"]})
            log(result="published", tenant=job["tenant"], items=len(job["items"]), status=status)
            done["published"] += 1
        except (objstore.StorageError, ValueError, KeyError, OSError) as error:
            log(result="publish_failed", tenant=job.get("tenant"), reason=type(error).__name__, detail=str(error)[:40])
            done["failed"] += 1
    # Pages shared outside: revoked or lapsed ones off first, then new ones up.
    for job in queue.get("page_remove") or []:
        try:
            removed = remove_one(job, public)
            status, _ = call("POST", "/v1/publish/page", {"tenant": job["tenant"], "share_id": job["share_id"], "path": job["path"], "done": "removed"})
            log(result="page_removed", tenant=job["tenant"], why=job.get("why"), objects=removed, status=status)
            done["pages_removed"] += 1
        except (objstore.StorageError, ValueError, KeyError, OSError) as error:
            log(result="page_remove_failed", tenant=job.get("tenant"), reason=type(error).__name__, detail=str(error)[:40])
            done["failed"] += 1
    for job in queue.get("pages") or []:
        try:
            publish_page(job, public)
            status, _ = call("POST", "/v1/publish/page", {"tenant": job["tenant"], "share_id": job["share_id"], "path": job["path"], "done": "live"})
            log(result="page_published", tenant=job["tenant"], status=status)
            done["pages"] += 1
        except (objstore.StorageError, ValueError, KeyError, OSError) as error:
            log(result="page_publish_failed", tenant=job.get("tenant"), reason=type(error).__name__, detail=str(error)[:40])
            done["failed"] += 1
    # When each live one was last opened, read outward from the host's analytics.
    if analytics:
        done["opened"] = report_opened(call, queue.get("watch") or [], analytics, clock, graphql)
    if "keep_paths" in queue:
        try:
            done["swept"] = sweep(public, set(queue["keep_paths"]))
        except (objstore.StorageError, OSError) as error:
            log(result="sweep_failed", reason=type(error).__name__)
    return done


def _bucket(prefix: str) -> objstore.Bucket:
    env = os.environ
    return objstore.Bucket(env[f"{prefix}_ENDPOINT"], env[f"{prefix}_BUCKET"], env.get(f"{prefix}_REGION", "auto"), env[f"{prefix}_ACCESS_KEY_FILE"],
                           env[f"{prefix}_SECRET_KEY_FILE"], timeout=120.0, session_token_file=env.get(f"{prefix}_SESSION_TOKEN_FILE") or None)


def main() -> int:
    try:
        call = store_call(os.environ.get("PUBLISHER_STORE_URL", "http://session-store:8091"), os.environ["PUBLISHER_TOKEN_FILE"])
        media, public = _bucket("MEDIA"), _bucket("PUBLIC")
    except KeyError as missing:
        log(result="not_configured", missing=str(missing))
        return 2
    # The host's analytics, for when a shared page was last opened (optional: without it, nothing lapses early;
    # a link lapses only after the company's days with no opening on the store's record).
    analytics = None
    token = objstore.read_key(os.environ["ANALYTICS_TOKEN_FILE"]) if os.environ.get("ANALYTICS_TOKEN_FILE") else None
    if token and os.environ.get("ANALYTICS_ZONE_ID") and os.environ.get("PUBLIC_HOST"):
        analytics = {"token": token, "zone": os.environ["ANALYTICS_ZONE_ID"], "host": os.environ["PUBLIC_HOST"]}
    done = run_once(call, media, public, analytics)
    log(result="done", **done)
    return 1 if done["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
