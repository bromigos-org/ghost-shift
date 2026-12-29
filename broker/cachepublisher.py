"""Who publishes the MCP kit from the lab, for the account broker (docs/caches.md, "The MCP kit, built in the lab").

The kit is built by a Kubernetes Job in the lab, with no GitHub and no forge runner in it (lab-infra helm/kit-build).
Its last pod, the publisher, proves what it is as the shift controller does: with the projected ServiceAccount token
Kubernetes mounts into it, made out to this broker's audience and checked with the API server's TokenReview. So it
holds no key, and nothing new is kept in Vault.

What it may ask (cache.py's routes): /v1/cache/status, /v1/cache/upload and /v1/cache/commit, for its own business,
for the `pip` ecosystem and for the business's control repository alone. Never /v1/cache/lookup, never another
ecosystem or repository: `refusal` says so in words, with how one would be added. A key that is kept already is
answered 409 by the routes themselves, as for everyone. And /v1/forge/read (forgereads.py), for the control repository's
branch and files: the kit is what that repository's main names, and its reviewed scripts check it.

BROKER_CACHE_PUBLISHER_CONFIG (default /config/cache-publisher.json); no file, no publisher:

    {"businesses": {"<name>": {"namespace", "service_account"?, "audience"?}}, "api_server"?}

Standard library only.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass

from deskservice import SA_CA_FILE, SA_TOKEN_FILE, DeskServiceConfig, TokenReviewer

__all__ = ["PublisherConfig", "PublisherConfigError", "PublisherSite", "Publisher", "parse_publisher_config", "refusal", "meant_for", "may_read", "ROUTES", "READS", "ECOSYSTEM"]

ROUTES = ("status", "upload", "commit")
READS = ("branch", "contents")       # forgereads.READS' names
ECOSYSTEM = "pip"
_NAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_AUDIENCE_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,120}")


class PublisherConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PublisherSite:
    business: str
    namespace: str
    service_account: str
    audience: str            # the projected token's: this broker's, never the API server's


@dataclass(frozen=True)
class PublisherConfig:
    sites: dict
    api_server: str = "https://kubernetes.default.svc"
    token_file: str = SA_TOKEN_FILE
    ca_file: str = SA_CA_FILE


def parse_publisher_config(text: str, businesses) -> PublisherConfig:
    """Read strictly; a mistake stops the broker."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise PublisherConfigError(f"not JSON: {error}") from None
    if not isinstance(data, dict) or set(data) - {"businesses", "api_server"} or not isinstance(data.get("businesses"), dict):
        raise PublisherConfigError('{"businesses": {...}, "api_server"?: "https://..."}')
    api = data.get("api_server", "https://kubernetes.default.svc")
    if not isinstance(api, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{2,5})?", api):
        raise PublisherConfigError("api_server: the API server's https address")
    sites, audiences = {}, set()
    for name, entry in data["businesses"].items():
        if name not in businesses:
            raise PublisherConfigError(f"businesses.{name}: not a business of this broker")
        if not isinstance(entry, dict) or set(entry) - {"namespace", "service_account", "audience"}:
            raise PublisherConfigError(f"businesses.{name}: {{namespace, service_account?, audience?}}")
        namespace, account = entry.get("namespace"), entry.get("service_account", "kit-publisher")
        audience = entry.get("audience", f"agent-broker-{name}-kit")
        if not isinstance(namespace, str) or not _NAME_RE.fullmatch(namespace):
            raise PublisherConfigError(f"businesses.{name}.namespace: a namespace")
        if not isinstance(account, str) or not _NAME_RE.fullmatch(account) or account == "default":
            raise PublisherConfigError(f"businesses.{name}.service_account: a ServiceAccount of its own")
        if not isinstance(audience, str) or not _AUDIENCE_RE.fullmatch(audience) or audience == "kubernetes" or audience.startswith("kubernetes."):
            raise PublisherConfigError(f"businesses.{name}.audience: the broker's own audience, never the API server's")
        if audience in audiences:
            raise PublisherConfigError(f"businesses.{name}.audience: each business's publisher has its own")
        audiences.add(audience)
        sites[name] = PublisherSite(name, namespace, account, audience)
    return PublisherConfig(sites, api)


def refusal(ecosystem: str, repo: str, own: str) -> str | None:
    """Why the lab's publisher may not keep this cache, in a sentence for whoever reads the Job's log; None when it may."""
    if ecosystem != ECOSYSTEM:
        return (f"The lab builds the MCP kit alone (ecosystem {ECOSYSTEM}), not {ecosystem[:20]}: no company used the other kinds when it took this over. "
                f"To add one, give its build a step in lab-infra helm/kit-build and name it in agents broker/cachepublisher.py.")
    if repo != own:
        return f"The MCP kit is the control repository's own: repo {own}, not {repo[:100]}."
    return None


def meant_for(token: str, config: PublisherConfig | None) -> bool:
    """Whether a token says it is made out to a publisher's audience: only which check it goes to, never a proof
    (`Publisher.who` asks the API server)."""
    if config is None:
        return False
    try:
        part = token.split(".")[1]
        said = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        audience = said.get("aud") if isinstance(said, dict) else None
    except (IndexError, ValueError):
        return False
    said = audience if isinstance(audience, list) else [audience]
    return any(site.audience in said for site in config.sites.values())


def may_read(kind: str, repo: str, own: str) -> bool:
    """The forge reads the publisher may ask: its control repository's branch and files, not the engine's fork of it."""
    return kind in READS and repo == own


@dataclass
class Publisher:
    """The configuration and the reviewer. No configuration: no publisher."""
    config: PublisherConfig | None = None
    review_send: object = None         # TokenReviewer's send; tests give a stand-in

    def who(self, token: str) -> tuple:
        """(site, pod name, None) for a projected token TokenReview takes for one configured publisher; (None, None, why)
        otherwise. `unavailable`: the API server could not be asked."""
        if self.config is None:
            return None, None, "no_publisher_config"
        cfg = self.config
        reviewer = TokenReviewer(DeskServiceConfig({}, cfg.api_server, cfg.token_file, cfg.ca_file), send=self.review_send)
        why = "not_a_publisher"
        for site in cfg.sites.values():
            pod, refused = reviewer.review(token, site)
            if pod is not None:
                return site, pod["pod_name"], None
            if refused == "unavailable":
                return None, None, "unavailable"
            if refused not in ("not_authenticated", "wrong_audience", "not_the_desk"):
                why = refused
        return None, None, why
