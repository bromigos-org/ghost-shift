#!/usr/bin/env python3
"""The edition publisher's Cloudflare side, from the lab's own Cloudflare
token (docs/pages.md, "Sharing"; docs/sessions.md, "Proof editions"). Two
commands, both from the store's image:

  mint    the publisher's run's first container. From the lab's R2 token
          (its file, never printed) it mints a temporary S3 credential bound
          to the one public bucket (Cloudflare's temporary access
          credentials: object read and write, that bucket alone, a TTL a
          little longer than a run) and leaves it in a memory-only folder
          for the publisher's own container, which never sees the token.
          Then, if a token it was given may read the public host's per-path
          counts, it tells the store when each shared page was last opened;
          either way it tells the store whether openings are counted
          (`{"counting": …}`), so the owners' card says how links lapse.
  check   what each token it is given may do, as Cloudflare answers:
          permission names and yes or no, one line each. Never a value, a
          part of one, or a length; never an id.

R2's S3 side takes a token's id as its access key id (Cloudflare, "R2 >
Authentication"); a temporary credential names its parent by that id and
can never do more than its parent ("R2 > Temporary credentials").

Standard library only (publisher.py and objstore.py beside it).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import objstore  # noqa: E402
import publisher  # noqa: E402

API = "https://api.cloudflare.com/client/v4"
DEFAULT_TTL = 1200


def log(**fields) -> None:
    print(json.dumps({"component": "cfkeys", **fields}, sort_keys=True), flush=True)


def _yes(flag) -> str:
    return "yes" if flag else "no"


def _file(path: str) -> str:
    """How a held file stands, for the log: `yes` (read, not empty), `empty`,
    `no` (not there) or `unreadable:<OSError class>` (there but this user
    cannot read it: its mode and the pod's group). Never its content, its
    length or its path (2026-12-02: a Job said `no` for a file that was there
    but root:root 0440 under a pod with no fsGroup)."""
    if not path or not os.path.lexists(path):
        return "no"
    try:
        with open(path, "rb") as handle:
            return "yes" if handle.read(4096).strip() else "empty"
    except OSError as error:
        return "unreadable:" + type(error).__name__


def cf(method: str, path: str, token: str, body: dict | None = None) -> tuple:
    """(HTTP status, the answer's JSON or None). Never raises for an answer."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "proof-publisher"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read(4 * 1024 * 1024))
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read(65536))
        except ValueError:
            return error.code, None
    except (OSError, ValueError, urllib.error.URLError):
        return 0, None


def ok(answer: tuple) -> bool:
    status, doc = answer
    return status == 200 and isinstance(doc, dict) and doc.get("success") is True


def whose(token: str, account: str, api=cf) -> tuple:
    """(token id, "account" or "user") of an active token, or (None, None).
    The id is R2's access key id for it; it is kept in memory, never shown."""
    for kind, path in (("account", f"/accounts/{account}/tokens/verify"), ("user", "/user/tokens/verify")):
        answer = api("GET", path, token)
        if ok(answer) and (answer[1].get("result") or {}).get("status") == "active" and (answer[1]["result"].get("id") or ""):
            return answer[1]["result"]["id"], kind
    return None, None


def temporary_keys(token: str, account: str, parent: str, bucket: str, ttl: int, api=cf) -> dict | None:
    """A temporary S3 credential bound to `bucket` alone, object read and write."""
    answer = api("POST", f"/accounts/{account}/r2/temp-access-credentials", token,
                 {"bucket": bucket, "parentAccessKeyId": parent, "permission": "object-read-write", "ttlSeconds": int(ttl)})
    result = answer[1].get("result") if ok(answer) else None
    if not isinstance(result, dict) or not all(isinstance(result.get(k), str) and result[k] for k in ("accessKeyId", "secretAccessKey", "sessionToken")):
        return None
    return result


def _write(folder: str, name: str, value: str) -> None:
    path = os.path.join(folder, name)
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o440)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(value)
    os.replace(path + ".new", path)


def _since(clock=None) -> str:
    return ((clock or datetime.now)(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")


def mint(env: dict, api=cf, graphql=None, store_call=None) -> int:
    try:
        token, account = objstore.read_key(env["CF_TOKEN_FILE"]), objstore.read_key(env["CF_ACCOUNT_ID_FILE"])
        bucket, folder = env["PUBLIC_BUCKET"], env["KEYS_DIR"]
        ttl = int(env.get("KEYS_TTL_SECONDS") or DEFAULT_TTL)
    except (KeyError, ValueError) as missing:
        log(step="r2_keys", result="not_configured", missing=str(missing))
        return 2
    if not token or not account or not 60 <= ttl <= 86400:
        log(step="r2_keys", result="not_configured", token_file=_file(env["CF_TOKEN_FILE"]), account_file=_file(env["CF_ACCOUNT_ID_FILE"]),
            ttl_in_range=_yes(60 <= ttl <= 86400))
        return 2
    parent, kind = whose(token, account, api)
    if not parent:
        log(step="r2_keys", result="refused", token_active="no")
        return 1
    keys = temporary_keys(token, account, parent, bucket, ttl, api)
    if keys is not None:
        _write(folder, "access_key", keys["accessKeyId"])
        _write(folder, "secret_key", keys["secretAccessKey"])
        _write(folder, "session_token", keys["sessionToken"])
        log(step="r2_keys", result="minted", owned_by=kind, bound_to_one_bucket="yes", permission="object-read-write", ttl_seconds=ttl)
    elif env.get("KEYS_FALLBACK") == "token-pair":
        # Only when the lab chose it (values): the token's own S3 pair, as wide as the token (every bucket it reaches).
        _write(folder, "access_key", parent)
        _write(folder, "secret_key", hashlib.sha256(token.encode("utf-8")).hexdigest())
        _write(folder, "session_token", "")
        log(step="r2_keys", result="token_pair", owned_by=kind, bound_to_one_bucket="no", temporary_credential="no")
    else:
        log(step="r2_keys", result="refused", token_active="yes", owned_by=kind, temporary_credential="no")
        return 1
    # When each shared page was last opened (optional: without it a link lapses on its days alone).
    host, zone = env.get("PUBLIC_HOST"), objstore.read_key(env["CF_ZONE_ID_FILE"]) if env.get("CF_ZONE_ID_FILE") else None
    files = [f for f in (env.get("CF_ANALYTICS_TOKEN_FILES") or "").split(":") if f]
    if not (env.get("PUBLISHER_TOKEN_FILE") and host and zone):
        log(step="opened", counting="no", reason="not_configured")
        return 0
    call = (store_call or publisher.store_call)(env.get("PUBLISHER_STORE_URL", "http://session-store:8091"), env["PUBLISHER_TOKEN_FILE"])
    try:
        return _opened(call, files, zone, host, graphql)
    except (urllib.error.URLError, OSError) as error:
        # The keys are written: this part is optional, and the publisher's own run says whether the store is there
        # (2026-12-17 05:15 and 08:20 PT: the store went away mid-run, and the keys step's traceback failed the Job).
        log(step="opened", counting="unknown", reason="store_unreachable", error=type(error).__name__)
        return 0


def _opened(call, files: list, zone: str, host: str, graphql) -> int:
    """When each shared page was last opened, to the store (mint's optional last part)."""
    since = _since()
    for path in files:
        candidate = objstore.read_key(path)
        if not candidate:
            continue
        analytics = {"token": candidate, "zone": zone, "host": host}
        if publisher.may_read_opened(analytics, since, graphql):
            status, queue = call("GET", "/v1/publish/queue")
            if status != 200:
                log(step="opened", counting="unknown", reason="queue_unavailable", status=status)
                return 0
            moved = publisher.report_opened(call, queue.get("watch") or [], analytics, graphql=graphql)
            log(step="opened", counting="yes", via=os.path.basename(path), moved=moved)
            return 0
        log(step="opened", token=os.path.basename(path), zone_analytics_read="no")
    status, _ = call("POST", "/v1/publish/opened", {"counting": False})
    log(step="opened", counting="no", reason="no token may read the host's analytics", store_took=_yes(status == 200))
    return 0


def _s3_write(account: str, bucket: str, keys: dict) -> bool:
    """A tiny object put and deleted with a temporary credential, outside any
    path the publisher uses (its sweep touches 32-hex paths alone)."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or None) as folder:
        for name, field in (("a", "accessKeyId"), ("s", "secretAccessKey"), ("t", "sessionToken")):
            _write(folder, name, keys[field])
        target = objstore.Bucket(f"https://{account}.r2.cloudflarestorage.com", bucket, "auto", os.path.join(folder, "a"), os.path.join(folder, "s"),
                                 session_token_file=os.path.join(folder, "t"))
        try:
            target.put("_check/probe.txt", b"ok", "text/plain")
            target.delete("_check/probe.txt")
            return True
        except objstore.StorageError:
            return False


def check(env: dict, api=cf, graphql=None, s3_write=_s3_write) -> int:
    folder = env.get("CF_TOKENS_DIR", "")
    account = objstore.read_key(env.get("CF_ACCOUNT_ID_FILE", "")) or ""
    zone = objstore.read_key(env.get("CF_ZONE_ID_FILE", "")) or ""
    bucket, host = env.get("PUBLIC_BUCKET", "proof-editions"), env.get("PUBLIC_HOST", "")
    try:
        names = sorted(n for n in os.listdir(folder) if not n.startswith("."))
    except OSError as error:
        log(step="check", result="not_configured", tokens_dir="unreadable:" + type(error).__name__ if os.path.lexists(folder) else "no")
        return 2
    seen = {}
    for name in names:
        token = objstore.read_key(os.path.join(folder, name))
        if not token:
            log(token=name, check="readable_file", allowed="no", file=_file(os.path.join(folder, name)))
            continue
        found = {}

        def say(what: str, flag, **more) -> None:
            found[what] = bool(flag)
            log(token=name, check=what, allowed=_yes(flag), **more)

        tid, kind = whose(token, account, api)
        say("active", tid, owned_by=kind or "unknown")
        if not tid:
            seen[name] = found
            continue
        own = api("GET", f"/accounts/{account}/tokens/{tid}" if kind == "account" else f"/user/tokens/{tid}", token)
        if ok(own):
            groups = sorted({g.get("name", "?") for p in (own[1]["result"].get("policies") or []) if p.get("effect", "allow") == "allow"
                             for g in (p.get("permission_groups") or [])})
            say("read_own_permissions", True, permissions=groups)
        else:
            say("read_own_permissions", False)
        say("list_token_permission_groups (needed to mint a token)",
            ok(api("GET", f"/accounts/{account}/tokens/permission_groups" if kind == "account" else "/user/tokens/permission_groups", token)))
        say("zone_read", zone and ok(api("GET", f"/zones/{zone}", token)))
        say("dns_read", zone and ok(api("GET", f"/zones/{zone}/dns_records?per_page=1", token)))
        say("zone_analytics_read", zone and host and publisher.may_read_opened({"token": token, "zone": zone, "host": host}, _since(), graphql))
        say("r2_every_bucket_read", account and ok(api("GET", f"/accounts/{account}/r2/buckets?per_page=1", token)))
        found_bucket = account and ok(api("GET", f"/accounts/{account}/r2/buckets/{bucket}", token))
        say("r2_bucket_found", found_bucket, bucket=bucket)
        if found_bucket:
            domains = api("GET", f"/accounts/{account}/r2/buckets/{bucket}/domains/custom", token)
            listed = (domains[1].get("result") or {}).get("domains") or [] if ok(domains) else []
            say("public_host_on", any(d.get("domain") == host and d.get("enabled") for d in listed if isinstance(d, dict)), host=host)
            rules = api("GET", f"/accounts/{account}/r2/buckets/{bucket}/lifecycle", token)
            aged = [r for r in ((rules[1].get("result") or {}).get("rules") or [] if ok(rules) else [])
                    if isinstance(r, dict) and r.get("enabled") and ((r.get("deleteObjectsTransition") or {}).get("condition") or {}).get("type") == "Age"]
            log(token=name, check="bucket_age_cap", present=_yes(aged) if ok(rules) else "unknown")
        keys = temporary_keys(token, account, tid, bucket, 300, api) if account else None
        say("r2_temporary_credential_one_bucket", keys)
        if keys:
            say("r2_write_with_it", s3_write(account, bucket, keys))
        elif found_bucket:
            # The wider fallback's own test: the token's S3 pair (id, SHA-256 of the value).
            say("r2_write_with_token_pair", s3_write(account, bucket, {"accessKeyId": tid, "sessionToken": "",
                                                                        "secretAccessKey": hashlib.sha256(token.encode("utf-8")).hexdigest()}))
        seen[name] = found
    # The arrangement, in a line each.
    r2 = [n for n, f in seen.items() if f.get("r2_temporary_credential_one_bucket") and f.get("r2_write_with_it")]
    counts = [n for n, f in seen.items() if f.get("zone_analytics_read")]
    pair = [n for n, f in seen.items() if f.get("r2_write_with_token_pair")]
    log(summary="publisher_writes", allowed=_yes(r2), via=r2[:1] or None, how="a temporary credential bound to the bucket, minted each run")
    if not r2:
        log(summary="publisher_writes_wider", allowed=_yes(pair), via=pair[:1] or None,
            how="the token's own S3 pair, every bucket the token reaches (values publisher.r2.tokenPairFallback)")
    log(summary="opened_counts", allowed=_yes(counts), via=counts[:1] or None,
        otherwise="links lapse on their days alone; a person adds Zone > Analytics > Read on the zone to one of these tokens")
    log(summary="token_minting", allowed=_yes([n for n, f in seen.items() if f.get("list_token_permission_groups (needed to mint a token)")]))
    # Information only: a no is in the lines above, never a failed sync (the chart runs it as an Argo PostSync hook).
    return 0


def main(argv: list) -> int:
    if len(argv) != 2 or argv[1] not in ("mint", "check"):
        log(result="usage", say="cfkeys.py mint|check")
        return 2
    return mint(dict(os.environ)) if argv[1] == "mint" else check(dict(os.environ))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
