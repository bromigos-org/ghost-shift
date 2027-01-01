"""The lane's egress proxy, as a model's process sees it (docs/security.md,
"The egress grant"; the lab's docs/egress-proxy.md).

On a business's shell pool (the repository variable AGENT_SHELL) the runner
pod's environment names the lane's egress proxy (HTTPS_PROXY and the rest)
and its CA. The Claude CLI is started with a clean environment
(claude_cli.run_print), so those settings are handed to it here, and through
it to every tool it starts: otherwise its traffic would try the direct way
out, which the lane refuses once the proxy enforces.

With an egress grant (scripts/account_token.py leaves it in
$RUNNER_TEMP/agent-egress/grant.json) the proxy URL names the proxy's run
port with the grant as its password, so that the proxy knows the connection
is this run's: it lets the run read its own repository, and adds the run's
GitHub token on the way out. Without a grant the lane port, anonymous: the
lane's host list and nothing of any run.

Off the shell pool (no HTTPS_PROXY in the job's environment) nothing is
added, and a run is exactly as before.

The lab's model gateway is inside the lab, so a shell reaches it directly
(the pod's NO_PROXY names `.svc` and `.cluster.local`, and route_gateway
adds the gateway's own host). But when the run's gateway key is held
(ticket 48, ticket 2258: the grant file's `held` names `gateway_key`), the
job holds only a stand-in and the proxy puts the key in on the way. Then the
gateway's calls go through the run port instead: route_gateway leaves out of
NO_PROXY every entry that would send the gateway around the proxy, and adds
back the other lab services the shell reaches directly, as the pod names
them in EGRESS_DIRECT_HOSTS (the lab's helm/business). gateway_opener does
the same for this job's own calls to the gateway (the scout, the rewrite).

A scheduled job that reads the open web on the lab's forge
(docs/security.md, "A scheduled job that reads the web") opens every page
through the run port too: `web_opener` for the engine's own page tool and
feeds, `web_env` for Claude's. `why_refused` says why a page didn't open.

Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.parse
import urllib.request

GRANT_DIR = "agent-egress"
GRANT_FILE = "grant.json"
_PROXY_RE = re.compile(r"http://([a-z0-9.-]{1,200}):([0-9]{1,5})/?")
_GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
# What the shell pod's template sets beside the proxy, passed on as it is.
PASSED = ("NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE")
_GIT_CONFIG_RE = re.compile(r"GIT_CONFIG_(?:COUNT|KEY_[0-9]|VALUE_[0-9])")
PROXY_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
NO_PROXY_KEYS = ("NO_PROXY", "no_proxy")
# The broker's held fields (broker/egress.py HELD_FIELDS) a grant file may name.
HELD_FIELDS = ("token", "gateway_key", "scout_key")
# The lab services a shell reaches directly, as its pod names them (the lab's
# helm/business): NO_PROXY entries, comma-separated.
DIRECT_ENV = "EGRESS_DIRECT_HOSTS"
_ENTRY_RE = re.compile(r"\.?[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)*")


def _read_file(temp_dir: str) -> dict:
    """The token step's grant file when its grant and proxy are well formed, or {}."""
    if not temp_dir:
        return {}
    try:
        with open(os.path.join(temp_dir, GRANT_DIR, GRANT_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    grant, proxy = (data.get("grant"), data.get("proxy")) if isinstance(data, dict) else (None, None)
    if not isinstance(grant, str) or not _GRANT_RE.fullmatch(grant) or not isinstance(proxy, str) or not _PROXY_RE.fullmatch(proxy):
        return {}
    return data


def read_grant(temp_dir: str) -> tuple[str, str]:
    """(grant, proxy run port URL) from the token step's file, or ("", "")."""
    data = _read_file(temp_dir)
    if not data:
        return "", ""
    return data["grant"], data["proxy"].rstrip("/")


def read_held(temp_dir: str) -> tuple:
    """The fields of the run's redeem answer the broker held back (the grant
    file's `held`): only with a usable grant, only known fields."""
    held = _read_file(temp_dir).get("held")
    if not isinstance(held, list):
        return ()
    return tuple(name for name in HELD_FIELDS if name in held)


def proxy_env(environ, temp_dir: str = "") -> dict:
    """The proxy settings to hand a model's process: {} off the shell pool."""
    lane = environ.get("HTTPS_PROXY", "")
    if not _PROXY_RE.fullmatch(lane):
        return {}
    env = {key: environ[key] for key in PASSED if environ.get(key)}
    env.update({key: value for key, value in environ.items() if _GIT_CONFIG_RE.fullmatch(key)})
    url = lane.rstrip("/")
    grant, proxy = read_grant(temp_dir)
    if grant:
        host, port = _PROXY_RE.fullmatch(proxy).groups()
        url = f"http://ghost:{grant}@{host}:{port}"
    env.update({key: url for key in PROXY_KEYS})
    return env


def _covers(entry: str, host: str) -> bool:
    """Whether a NO_PROXY entry could send `host` around the proxy, by the
    loosest reading among the clients a run starts (curl, Python, Go, Rust,
    Node): the host itself, or a name under it, with or without a leading
    dot; `*` covers everything."""
    entry = entry.strip().lower()
    if entry == "*":
        return True
    bare = entry.lstrip("*").lstrip(".")
    return bool(bare) and (host == bare or host.endswith("." + bare))


def _entries(value: str) -> list:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def direct_hosts(environ) -> list:
    """EGRESS_DIRECT_HOSTS as NO_PROXY entries, each held to a name's shape
    (an entry that is not one is left out)."""
    return [entry for entry in _entries(environ.get(DIRECT_ENV, "")) if _ENTRY_RE.fullmatch(entry.lower())]


def _loopback(host: str) -> bool:
    """A name or address of the caller's own machine: never the lab's gateway,
    and never sent through the proxy (2026-12-16: a ghost's run of this
    repository's tests, on a shell whose grant holds the gateway key, sent its
    fake gateway's calls to 127.0.0.1 through the run port, 28 refusals an
    hour that became a shift-doctor ticket)."""
    import ipaddress

    name = (host or "").lower().strip("[]").rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def gateway_held(environ, temp_dir: str, field: str = "gateway_key") -> bool:
    """Whether this run's key for the gateway (`gateway_key`, or a Claude
    run's `scout_key`) is held at the proxy: on the shell pool (the lane's
    proxy in the job's environment), with a usable grant whose file names
    that field as held."""
    return bool(_PROXY_RE.fullmatch(environ.get("HTTPS_PROXY", ""))) and field in read_held(temp_dir)


def route_gateway(env: dict, environ, temp_dir: str, gateway_url: str) -> None:
    """Sets NO_PROXY and no_proxy in a model process's `env` (after
    proxy_env) for the lab's gateway at `gateway_url`.

    Its key not held: the gateway is reached directly, so its host is added
    (as before). Held: every entry that would send the gateway around the
    proxy is left out (`.svc` and `.cluster.local` for a gateway in the cluster),
    and the other lab services the shell reaches directly (EGRESS_DIRECT_HOSTS)
    are added, but for those that cover the gateway too (by either of its
    cluster names)."""
    host = (urllib.parse.urlsplit(gateway_url).hostname or "").lower()
    if not host or _loopback(host):
        return
    if not gateway_held(environ, temp_dir):
        for name in NO_PROXY_KEYS:
            env[name] = ",".join(part for part in (env.get(name, ""), host) if part)
        return
    # The gateway by either of its cluster names (`<svc>.<ns>.svc` and the same
    # under `.cluster.local`): neither may go around the proxy.
    short = host[: -len(".cluster.local")] if host.endswith(".svc.cluster.local") else host
    names = {host, short, short + ".cluster.local"} if short.endswith(".svc") else {host}
    pod = _entries(env.get("NO_PROXY", "")) + _entries(env.get("no_proxy", ""))
    kept = [entry for entry in pod + direct_hosts(environ) if not any(_covers(entry, name) for name in names)]
    value = ",".join(dict.fromkeys(kept))
    for name in NO_PROXY_KEYS:
        env[name] = value


class _RunPort(urllib.request.BaseHandler):
    """Sends a plain-HTTP request through the proxy's run port, with the
    run's grant as the proxy's password (as proxy_env's URL does)."""

    handler_order = 100

    def __init__(self, hostport: str, grant: str):
        self.hostport = hostport
        self.auth = "Basic " + base64.b64encode(f"ghost:{grant}".encode()).decode()

    def http_open(self, request):
        if not request.has_proxy():
            request.set_proxy(self.hostport, "http")
            request.add_unredirected_header("Proxy-Authorization", self.auth)
        return None


class _RunPortAll(_RunPort):
    """The same for every request, https ones in a tunnel. NO_PROXY is never asked: nothing goes around the proxy."""

    https_open = _RunPort.http_open


def gateway_opener(environ, temp_dir: str, gateway_url: str, field: str = "gateway_key", default=urllib.request.urlopen):
    """An opener (urlopen's signature) for this job's own calls to the
    gateway with the key `field`: `default` unless that key is held (gateway_held);
    then a request to the gateway's host and port goes through the proxy's
    run port with the grant, so the proxy puts the key in, and any other
    request goes to `default`."""
    parts = urllib.parse.urlsplit(gateway_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or not host or _loopback(host) or not gateway_held(environ, temp_dir, field):
        return default
    port = parts.port or 80
    grant, proxy = read_grant(temp_dir)
    proxy_host, proxy_port = _PROXY_RE.fullmatch(proxy).groups()
    through = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RunPort(f"{proxy_host}:{proxy_port}", grant))

    def opener(request, *args, **kwargs):
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        target = urllib.parse.urlsplit(url)
        if target.scheme == "http" and (target.hostname or "").lower() == host and (target.port or 80) == port:
            return through.open(request, *args, **kwargs)
        return default(request, *args, **kwargs)

    return opener


# ------------------------------------------------------------------ the open web of a scheduled job

# Why the lab's proxy refused a request to the open web (lab-infra docs/open-web.md), by its own word in the answer's header.
REASON_HEADER = "X-Egress-Reason"
_REASON_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")
# Those that say the run may ask for nothing more: its limit is met, or its count is gone.
CAP_REASONS = ("web-cap", "web-cap-small", "web-cap-after", "web-closed")


def has_web(temp_dir: str) -> bool:
    """Did the broker give this run the open web (the grant file's `web`)?"""
    return _read_file(temp_dir).get("web") is True


def web_env(temp_dir: str) -> dict:
    """For the environment of a model's process whose own tool opens pages: with the open web, nothing goes around the proxy, not
    the lab's own names either. {} without."""
    return {name: "" for name in NO_PROXY_KEYS} if has_web(temp_dir) else {}


def web_opener(temp_dir: str, direct: tuple = (), redirects: bool = True, default=urllib.request.urlopen):
    """An opener (urlopen's signature) that sends every request, and every redirect it follows, through the proxy's run port with
    this run's grant; None when the run has no open web. `direct`: addresses of the lab's own services (its search engine) whose
    host and port are asked with `default`, when a request names them itself: a redirect to one goes to the proxy, which refuses it."""
    if not has_web(temp_dir):
        return None
    grant, proxy = read_grant(temp_dir)
    host, port = _PROXY_RE.fullmatch(proxy).groups()
    through = urllib.request.OpenerDirector()       # http and https alone: no file, ftp or data address
    for handler in (_RunPortAll(f"{host}:{port}", grant), urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPErrorProcessor(), urllib.request.UnknownHandler(), *([urllib.request.HTTPRedirectHandler()] if redirects else [])):
        through.add_handler(handler)

    def at(url: str) -> tuple:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme, (parts.hostname or "").lower(), parts.port or {"http": 80, "https": 443}.get(parts.scheme)

    inside = {at(url) for url in direct if url}

    def opener(request, *args, **kwargs):
        if at(request.full_url if isinstance(request, urllib.request.Request) else str(request)) in inside:
            return default(request, *args, **kwargs)
        return through.open(request, *args, **kwargs)

    return opener


def why_refused(error) -> str:
    """Why a page didn't open, in one word or two: the proxy's own reason (`web-cap`), the site's status (`HTTP 403`), or `no answer`."""
    headers = getattr(error, "headers", None)
    reason = headers.get(REASON_HEADER) if headers is not None and hasattr(headers, "get") else None
    if isinstance(reason, str) and _REASON_RE.fullmatch(reason):
        return reason
    code = getattr(error, "code", None)
    if isinstance(code, int) and not isinstance(code, bool) and 100 <= code <= 599:
        return f"HTTP {code}"
    if "Tunnel connection failed: 403" in str(getattr(error, "reason", "") or error):
        return "web-not-let-through"        # the proxy refused the name before any request, and a refused tunnel shows no header
    return "no answer"


def ask_why(url: str, opener, timeout: float = 10) -> str:
    """The same for a page Claude's own tool could not open: the tool says neither who refused nor why, so the address is asked
    once more, for its headers alone. What the proxy refuses it refuses again; "" when it opens now."""
    try:
        with opener(urllib.request.Request(url, method="HEAD"), timeout=timeout):
            return ""
    except (OSError, ValueError) as error:          # URLError and HTTPError are OSErrors
        return why_refused(error)
