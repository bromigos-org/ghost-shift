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

Standard library only.
"""

from __future__ import annotations

import json
import os
import re

GRANT_DIR = "agent-egress"
GRANT_FILE = "grant.json"
_PROXY_RE = re.compile(r"http://([a-z0-9.-]{1,200}):([0-9]{1,5})/?")
_GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
# What the shell pod's template sets beside the proxy, passed on as it is.
PASSED = ("NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS", "NODE_USE_ENV_PROXY", "REQUESTS_CA_BUNDLE", "SSL_CERT_FILE")
_GIT_CONFIG_RE = re.compile(r"GIT_CONFIG_(?:COUNT|KEY_[0-9]|VALUE_[0-9])")
PROXY_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")


def read_grant(temp_dir: str) -> tuple[str, str]:
    """(grant, proxy run port URL) from the token step's file, or ("", "")."""
    if not temp_dir:
        return "", ""
    try:
        with open(os.path.join(temp_dir, GRANT_DIR, GRANT_FILE), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return "", ""
    grant, proxy = (data.get("grant"), data.get("proxy")) if isinstance(data, dict) else (None, None)
    if not isinstance(grant, str) or not _GRANT_RE.fullmatch(grant) or not isinstance(proxy, str) or not _PROXY_RE.fullmatch(proxy):
        return "", ""
    return grant, proxy.rstrip("/")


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
