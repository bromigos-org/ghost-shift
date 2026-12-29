"""Each company's own Google Cloud identity, for the account broker
(docs/gcp.md).

A company's agents work on its Google Cloud project as a service account of
that project, never as a person. Nothing is stored to get there: no key, no
refresh token, no sign-in. The broker's pod carries a Kubernetes service
account token that the cluster signs, made out to the company's workload
identity provider (the chart's projected volume, an hour long, renewed by the
kubelet). The company's project trusts the cluster's signing keys, which the
owner uploaded once (`bromigos connect gcloud`), for that one subject: the
broker's own Kubernetes service account. So:

  1. the projected token goes to Google's Security Token Service (STS),
     which answers a federated token for the pool's principal;
  2. that token asks IAM Credentials for an access token of the company's
     service account (generateAccessToken), which works only because the
     company bound roles/iam.workloadIdentityUser on that service account to
     exactly that principal;
  3. the access token lives at most an hour, in this process's memory.

Who gets what:

  * `access_token(business, scopes)` is the broker's own use (ticket 484's
    Pub/Sub puller, the acts below): the token never leaves the broker.
  * `client_token(business, argv)` is for an ordinary gcloud command a ghost,
    a scheduled job's model or a builder runs (scripts/gcloud-wrap): only a
    read command of a group the company lists, only with the read-only scope
    (`cloud-platform.read-only`: Google refuses every write method to it,
    whatever roles the service account has), at most 15 minutes, and every
    issuance logged with the command's group and verb.
  * `act(business, verb, target, args, actor)` is everything else: typed
    reads with no customer-data path (billing costs, Cloud Run errors through
    an ERROR-only log view, the edge) and the operational writes an alert
    needs (roll back, shift traffic, scale within caps, restart, run a job,
    an error group's status, an alert policy on or off, Cloud Scheduler,
    publishing to the company's own topics). Each checked field by field,
    capped per day, written to the ledger before it is sent, and answered
    with what was done. Infrastructure changes and the hard limits (billing,
    IAM, service accounts, secrets, deleting anything) are never acts: the
    refusal says whose decision it is or which path it takes.

Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import linkpasswords  # beside this file: a password in a link

STS_URL = "https://sts.googleapis.com/v1/token"
IAM_URL = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{email}:generateAccessToken"
# Every host the desk calls, by HTTPS; any other address is refused before it is sent.
HOSTS = ("sts.googleapis.com", "iamcredentials.googleapis.com", "run.googleapis.com", "monitoring.googleapis.com",
         "clouderrorreporting.googleapis.com", "pubsub.googleapis.com", "cloudscheduler.googleapis.com", "logging.googleapis.com",
         "bigquery.googleapis.com", "compute.googleapis.com", "certificatemanager.googleapis.com", "dns.googleapis.com",
         "searchconsole.googleapis.com", "cloudtrace.googleapis.com", "containeranalysis.googleapis.com", "securitycenter.googleapis.com",
         "secretmanager.googleapis.com", "container.googleapis.com")

CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
READ_ONLY = "https://www.googleapis.com/auth/cloud-platform.read-only"
SEARCH_CONSOLE_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
# Google Analytics' Data API, read-only: the broker's `via: ga4` admin reads (admin.py; docs/admin.md, "Google Analytics").
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
# What a Search Analytics read may be split by (one, or two as date and query),
# and its most rows: 90 days of two dimensions want more than a top 25.
SEARCH_DIMENSIONS = ("page", "query", "country", "device", "date")
SEARCH_MAX_ROWS = 1000
# The scopes the broker's own use may ask for (access_token).
SCOPES = frozenset({CLOUD_PLATFORM, READ_ONLY, "https://www.googleapis.com/auth/pubsub", "https://www.googleapis.com/auth/monitoring",
                    "https://www.googleapis.com/auth/monitoring.read", "https://www.googleapis.com/auth/logging.read",
                    "https://www.googleapis.com/auth/bigquery.readonly", SEARCH_CONSOLE_SCOPE, ANALYTICS_SCOPE})
TOKEN_LIFETIME = 3600
CLIENT_LIFETIME = 900
# A cached token is renewed this long before it ends.
RENEW_MARGIN = 300
CALL_SECONDS = 20
MAX_ANSWER_BYTES = 4 * 1024 * 1024
MAX_PROJECTED_BYTES = 16384
CERT_WARN_DAYS = 21
EDGE_CACHE_SECONDS = 6 * 3600
MAX_READS_PER_DAY = 2000
MAX_LEDGER_LINES = 200000
RESTART_LABEL = "bromigos-restarted"

_PROJECT_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_NUMBER_RE = re.compile(r"[1-9][0-9]{5,19}")
_POOL_RE = re.compile(r"[a-z][a-z0-9-]{2,30}[a-z0-9]")
_SA_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com")
_KID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_NAME_RE = re.compile(r"[a-z]([-a-z0-9]{0,61}[a-z0-9])?")
_REVISION_RE = re.compile(r"[a-z]([-a-z0-9]{0,61}[a-z0-9])?")
_REGION_RE = re.compile(r"[a-z]{2,12}-[a-z]{2,12}[0-9]{1,2}")
_TOPIC_RE = re.compile(r"[A-Za-z][A-Za-z0-9._~+%-]{2,254}")
_GROUP_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_POLICY_ID_RE = re.compile(r"[0-9]{1,30}")
_TABLE_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]\.[A-Za-z0-9_]{1,1024}\.[A-Za-z0-9_]{1,1024}")
_VIEW_RE = re.compile(r"projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/locations/[a-z0-9-]{1,30}/buckets/[A-Za-z0-9_-]{1,100}/views/[A-Za-z0-9_-]{1,100}")
_GROUP_WORD_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")
_SITE_RE = re.compile(r"sc-domain:[a-z0-9.-]{3,253}|https://[a-z0-9.-]{3,253}/")
_ATTR_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BUSINESS_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_ACTOR_RE = re.compile(r"[A-Za-z0-9_.:/-]{1,120}")

# ------------------------------------------------------------- the gcloud rule

# The groups a company may list for ordinary gcloud reads. Anything else is not
# a group the wrapper takes, whatever the company's list says.
GCLOUD_GROUPS = frozenset({"run", "monitoring", "error-reporting", "scheduler", "pubsub", "builds", "artifacts", "compute", "dns",
                           "certificate-manager", "functions", "sql", "redis", "app", "firebase", "container"})
DEFAULT_GCLOUD_GROUPS = ("run", "monitoring", "error-reporting", "scheduler", "pubsub", "builds")
# The last word of a read command; every other verb is not a read.
READ_VERBS = frozenset({"list", "describe", "get", "get-iam-policy", "list-tags", "list-revisions", "read"})
# Never through the wrapper, whatever a company lists: the founders' (billing,
# IAM, service accounts, secrets, keys, the project itself) or the identity's own.
HARD_GROUPS = frozenset({"iam", "secrets", "billing", "kms", "auth", "config", "projects", "organizations", "resource-manager",
                         "services", "access-context-manager", "identity", "logging", "beta-billing", "privateca"})
# Flags that would change who acts, or where.
REFUSED_FLAGS = ("--impersonate-service-account", "--access-token-file", "--account", "--billing-project", "--configuration",
                 "--credential-file-override", "--project", "--flags-file")
# gcloud's global flags that take a value as the next word.
_VALUE_FLAGS = frozenset({"--format", "--region", "--location", "--zone", "--filter", "--limit", "--page-size", "--sort-by",
                          "--verbosity", "--service", "--job", "--freshness", "--order", "--platform", "--trace-token"})

# --------------------------------------------------------------- acts and reads

# Names that are never acts: whose decision each is, said in the refusal.
_HARD_WORDS = re.compile(r"billing|budget|iam|binding|service_account|serviceaccount|secret|key|delete|destroy|purge|project|role|org", re.I)
_INFRA_WORDS = re.compile(r"create|deploy|provision|new|add|build|replace|import|migrate|enable_api|disable_api", re.I)
HARD_LIMIT_SAY = ("This is the founders' decision, never an act: billing and budgets, IAM and service accounts, secret values, "
                  "deleting data or projects, and anything that raises cost past the company's caps. Put it to the founders as a decision card.")
INFRA_SAY = ("Creating or changing infrastructure goes through the company's infrastructure as code: a Terraform pull request to its "
             "infra repository, which its pipeline applies. Not an act.")

WRITE_VERBS = ("rollback_revision", "shift_traffic", "scale_service", "restart_service", "run_job", "set_error_group_status",
               "set_alert_policy_enabled", "pause_scheduler_job", "resume_scheduler_job", "run_scheduler_job", "publish_event")
READ_ACTS = ("billing_costs", "run_errors", "edge_reads", "search_console", "traces", "image_cves", "scc_findings", "secret_ages", "gke_health",
             "error_groups", "outside_users", "paying_customers")
# The platform's daily count of outside users (platform functions/src/outsideUsers.ts):
# one number a day, no account in it, read with roles/monitoring.viewer.
OUTSIDE_USERS_METRIC = "custom.googleapis.com/bromigos/outside_daily_users"
# The platform's daily count of paying customers (platform functions/src/payingCustomers.ts,
# from live Stripe in production): one number a day, no customer in it, read the same way.
# No Stripe key ever reaches the lab.
PAYING_CUSTOMERS_METRIC = "custom.googleapis.com/bromigos/paying_customers"
# A secret whose newest version is older than this is stale: a rotate step for the founders.
SECRET_STALE_DAYS = 365
# The security ghost's finding (agents scripts/agentlib/security.py `finding`):
# the same fields and the same id, so its `clean` takes these as they are.
FINDING_KINDS = ("dependency", "code", "secret", "image", "config", "settings", "web", "tls")
SEVERITIES = ("critical", "high", "medium", "low", "info")
VERBS = WRITE_VERBS + READ_ACTS

# Personal data and credentials out of a log line (run_errors).
_SCRUB = (
    (linkpasswords.RULE, "[redacted]"),   # first: a password before its host reads as an e-mail address
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[token]"),
    (re.compile(r"(?i)\b(bearer|token|key|secret|password|passwd|authorization|api[_-]?key)\b[\"']?\s*[:=]\s*[\"']?[^\s\"',;]+"), r"\1=[redacted]"),
    (re.compile(r"\bya29\.[A-Za-z0-9_.-]+"), "[token]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[ip]"),
    (re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b"), "[ip]"),
    (re.compile(r"\+?\d[\d ().-]{8,}\d"), "[number]"),
    (re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}"), "[token]"),
    # Ids: a UUID, a prefixed key or record id (cus_, sk_live_, pi_...), and any unbroken run of 16
    # or more letters and digits with both in it (a Firebase uid, an order or session id; a slug
    # with dashes, as a page's path, stays).
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "[id]"),
    (re.compile(r"\b[a-z]{2,8}_(?:(?:live|test)_)?[A-Za-z0-9]{10,}\b"), "[id]"),
    (re.compile(r"\b(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{16,}\b"), "[id]"),
    (re.compile(r"(https?://[^\s?#]+)\?[^\s#]*"), r"\1?[query]"),
)


class GcpUnavailable(Exception):
    """The company's cloud identity can't be used now. `reason` is one word
    (not_configured, held, no_token_file, sts_refused, impersonation_refused,
    google_unreachable, bad_scope, no_client_tokens); `say` is the sentence."""

    def __init__(self, reason: str, say: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.say = say or reason


class GcpRefused(Exception):
    """A command or an act the rules refuse; `why` names the field or the rule."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class GcpConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ActsPolicy:
    switch: bool = False
    per_day: int = 20
    verbs: tuple = ()
    regions: tuple = ()
    topics: tuple = ()
    max_instances: int = 10
    max_min_instances: int = 1


@dataclass(frozen=True)
class Site:
    business: str
    project: str
    project_number: str
    pool: str
    provider: str
    service_account: str
    token_file: str
    managed: str = "lab"
    held: bool = False
    jwks_kids: tuple = ()
    client_service_account: str = ""
    gcloud_tokens: bool = False
    gcloud_groups: tuple = DEFAULT_GCLOUD_GROUPS
    logs: bool = False
    log_view: str = ""
    billing_table: str = ""
    search_site: str = ""
    secret_stale_days: int = SECRET_STALE_DAYS
    reads: tuple = ()
    acts: ActsPolicy = ActsPolicy()

    @property
    def audience(self) -> str:
        return (f"//iam.googleapis.com/projects/{self.project_number}/locations/global/workloadIdentityPools/{self.pool}"
                f"/providers/{self.provider}")


def _only(data: dict, known, where: str) -> None:
    extra = sorted(set(data) - set(known))
    if extra:
        raise GcpConfigError(f"{where}: unknown key {extra[0]!r}")


def _text(data: dict, key: str, regex, where: str, required: bool = True) -> str:
    value = data.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not regex.fullmatch(value):
        raise GcpConfigError(f"{where}.{key} is not of its shape")
    return value


def _words(data: dict, key: str, allowed, where: str, default: tuple = ()) -> tuple:
    value = data.get(key, list(default))
    if not isinstance(value, list) or len(value) > 50 or not all(isinstance(v, str) for v in value):
        raise GcpConfigError(f"{where}.{key} is a list of names")
    bad = [v for v in value if (v not in allowed if not callable(allowed) else not allowed(v))]
    if bad:
        raise GcpConfigError(f"{where}.{key}: {bad[0][:60]!r} is not one it takes")
    return tuple(dict.fromkeys(value))


def _number(data: dict, key: str, low: int, high: int, default: int, where: str) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise GcpConfigError(f"{where}.{key} is a whole number from {low} to {high}")
    return value


def parse_config(text: str, businesses) -> dict:
    """BROKER_GCP_CONFIG: {"businesses": {"<business>": {...}}}, strict: an
    unknown key or a value of another shape stops the broker. Keys of a
    business: project, project_number, pool, provider, service_account
    (required); token_file, managed (lab or external), held, jwks_kids,
    client_service_account, gcloud {tokens, groups}, logs, log_view,
    billing {table}, reads, acts {switch, per_day, verbs, regions, topics,
    max_instances, max_min_instances}. A business that is `held` is known and
    answers `held` until the owner has connected it."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise GcpConfigError("the gcp configuration is not JSON") from error
    if not isinstance(data, dict):
        raise GcpConfigError("the gcp configuration is an object")
    _only(data, {"businesses"}, "gcp")
    raw = data.get("businesses")
    if not isinstance(raw, dict):
        raise GcpConfigError("gcp.businesses is an object")
    sites = {}
    for name, entry in raw.items():
        where = f"gcp.{name}"
        if name not in businesses:
            raise GcpConfigError(f"{where}: not a business this broker serves")
        if not isinstance(entry, dict):
            raise GcpConfigError(f"{where} is an object")
        _only(entry, {"project", "project_number", "pool", "provider", "service_account", "token_file", "managed", "held", "jwks_kids",
                      "client_service_account", "gcloud", "logs", "log_view", "billing", "search_console", "secrets", "reads", "acts", "note"}, where)
        held = entry.get("held", False)
        if not isinstance(held, bool):
            raise GcpConfigError(f"{where}.held is true or false")
        managed = entry.get("managed", "lab")
        if managed not in ("lab", "external"):
            raise GcpConfigError(f"{where}.managed is lab (the owner's `bromigos connect gcloud`) or external (the company's own Terraform)")
        project = _text(entry, "project", _PROJECT_RE, where)
        # A held business may not know its number or its service account yet.
        number = _text(entry, "project_number", _NUMBER_RE, where, required=not held)
        sa = _text(entry, "service_account", _SA_RE, where, required=not held)
        client_sa = _text(entry, "client_service_account", _SA_RE, where, required=False)
        token_file = entry.get("token_file", f"/var/run/secrets/gcp/{name}/token")
        if not isinstance(token_file, str) or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,200}", token_file) or ".." in token_file:
            raise GcpConfigError(f"{where}.token_file is an absolute path")
        kids = entry.get("jwks_kids", [])
        if not isinstance(kids, list) or len(kids) > 16 or not all(isinstance(k, str) and _KID_RE.fullmatch(k) for k in kids):
            raise GcpConfigError(f"{where}.jwks_kids is a list of the key ids the provider was given")
        gcloud = entry.get("gcloud", {})
        if not isinstance(gcloud, dict):
            raise GcpConfigError(f"{where}.gcloud is an object")
        _only(gcloud, {"tokens", "groups"}, where + ".gcloud")
        tokens = gcloud.get("tokens", False)
        if not isinstance(tokens, bool):
            raise GcpConfigError(f"{where}.gcloud.tokens is true or false")
        groups = _words(gcloud, "groups", GCLOUD_GROUPS, where + ".gcloud", DEFAULT_GCLOUD_GROUPS)
        logs = entry.get("logs", False)
        if not isinstance(logs, bool):
            raise GcpConfigError(f"{where}.logs is true or false")
        view = _text(entry, "log_view", _VIEW_RE, where, required=logs)
        if view and not view.startswith(f"projects/{project}/"):
            raise GcpConfigError(f"{where}.log_view is a view of the company's own project")
        # Logs may hold customer data: a token that leaves the broker must never
        # read them, so a company that reads logs hands gcloud another identity.
        if logs and tokens and (not client_sa or client_sa == sa):
            raise GcpConfigError(f"{where}: logs with gcloud.tokens needs a client_service_account of its own, without the log view")
        billing = entry.get("billing", {})
        if not isinstance(billing, dict):
            raise GcpConfigError(f"{where}.billing is an object")
        _only(billing, {"table"}, where + ".billing")
        table = _text(billing, "table", _TABLE_RE, where + ".billing", required=False)
        search = entry.get("search_console", {})
        if not isinstance(search, dict):
            raise GcpConfigError(f"{where}.search_console is an object")
        _only(search, {"site"}, where + ".search_console")
        site_url = _text(search, "site", _SITE_RE, where + ".search_console", required=False)
        secrets = entry.get("secrets", {})
        if not isinstance(secrets, dict):
            raise GcpConfigError(f"{where}.secrets is an object")
        _only(secrets, {"stale_days"}, where + ".secrets")
        stale_days = _number(secrets, "stale_days", 30, 3650, SECRET_STALE_DAYS, where + ".secrets")
        reads = _words(entry, "reads", READ_ACTS, where)
        if "search_console" in reads and not site_url:
            raise GcpConfigError(f"{where}.reads: search_console needs search_console.site (sc-domain:<domain> or https://<host>/)")
        if "run_errors" in reads and not logs:
            raise GcpConfigError(f"{where}.reads: run_errors needs logs: true and its log_view (the company's opt-in)")
        # Error text can carry customer data, as logs do: a company that keeps logs from the tokens it
        # hands out keeps its error groups from them too. Its errors are read by the broker alone
        # (run_errors, error_groups), scrubbed before a run sees them.
        if logs and tokens and "error-reporting" in groups:
            if "groups" in gcloud:
                raise GcpConfigError(f"{where}.gcloud.groups: error-reporting is never in the tokens a company with logs hands out; "
                                     "its error groups are the broker's error_groups read")
            groups = tuple(g for g in groups if g != "error-reporting")
        if "billing_costs" in reads and not table:
            raise GcpConfigError(f"{where}.reads: billing_costs needs billing.table, the billing export's table")
        acts = entry.get("acts", {})
        if not isinstance(acts, dict):
            raise GcpConfigError(f"{where}.acts is an object")
        _only(acts, {"switch", "per_day", "verbs", "regions", "topics", "max_instances", "max_min_instances"}, where + ".acts")
        switch = acts.get("switch", "off")
        if switch not in ("on", "off"):
            raise GcpConfigError(f"{where}.acts.switch is on or off")
        topics = _words(acts, "topics", lambda v: bool(_TOPIC_RE.fullmatch(v)) and not v.startswith("goog"), where + ".acts")
        verbs = _words(acts, "verbs", WRITE_VERBS, where + ".acts")
        if "publish_event" in verbs and not topics:
            raise GcpConfigError(f"{where}.acts: publish_event needs the topics it may publish to")
        policy = ActsPolicy(switch=switch == "on", per_day=_number(acts, "per_day", 0, 500, 20, where + ".acts"), verbs=verbs,
                            regions=_words(acts, "regions", lambda v: bool(_REGION_RE.fullmatch(v)), where + ".acts"), topics=topics,
                            max_instances=_number(acts, "max_instances", 1, 1000, 10, where + ".acts"),
                            max_min_instances=_number(acts, "max_min_instances", 0, 100, 1, where + ".acts"))
        sites[name] = Site(business=name, project=project, project_number=number, pool=_text(entry, "pool", _POOL_RE, where),
                           provider=_text(entry, "provider", _POOL_RE, where), service_account=sa, token_file=token_file, managed=managed,
                           held=held, jwks_kids=tuple(kids), client_service_account=client_sa, gcloud_tokens=tokens, gcloud_groups=groups,
                           logs=logs, log_view=view, billing_table=table, search_site=site_url,
                           secret_stale_days=stale_days, reads=reads, acts=policy)
    return sites


def check_command(argv, site: Site) -> tuple:
    """(group, verb) of an ordinary gcloud read command, or GcpRefused. `argv`
    is gcloud's arguments without `gcloud`. A command is a group the company
    lists, then names, ending in a read verb; the identity's own flags are the
    wrapper's, never the caller's."""
    if not isinstance(argv, list) or not 1 <= len(argv) <= 64 or not all(isinstance(a, str) and 0 < len(a) <= 2000 for a in argv):
        raise GcpRefused("command: a list of gcloud's arguments, at most 64")
    if any(_CONTROL_RE.search(a) for a in argv):
        raise GcpRefused("command: control characters")
    words, skip = [], False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg.startswith("-"):
            flag = arg.split("=", 1)[0]
            if flag in REFUSED_FLAGS:
                raise GcpRefused(f"command: {flag} is the wrapper's, not the caller's")
            if flag in _VALUE_FLAGS and "=" not in arg:
                skip = True
            continue
        words.append(arg)
    if words and words[0] in ("alpha", "beta"):
        words = words[1:]
    if len(words) < 2:
        raise GcpRefused("command: a group and a read verb, e.g. run services list")
    group = words[0]
    if not _GROUP_WORD_RE.fullmatch(group):
        raise GcpRefused("command: not a gcloud group")
    if group in HARD_GROUPS:
        raise GcpRefused(f"command: {group} is never through the agents' identity. " + (
            "Logs are read through the broker's run_errors act, which strips personal data." if group == "logging" else HARD_LIMIT_SAY))
    if group not in site.gcloud_groups:
        raise GcpRefused(f"command: {group} is not a group this company lets its agents read ({', '.join(site.gcloud_groups)})")
    # The verb is the last word that is a command word, not a resource name:
    # gcloud's resource names come after the verb, so look for a read verb.
    verb = next((w for w in words[1:] if w in READ_VERBS), None)
    if verb is None:
        raise GcpRefused("command: only reads (list, describe, get, read) go through gcloud; a change is an act through the broker")
    position = words.index(verb)
    if any(not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", w) for w in words[1:position]):
        raise GcpRefused("command: not a gcloud command")
    return group, verb


def scrub(text: str, most: int = 200) -> str:
    """A log message with emails, addresses, numbers, tokens and query strings out."""
    text = " ".join(_CONTROL_RE.sub(" ", text if isinstance(text, str) else "").split())[:4000]
    for pattern, replacement in _SCRUB:
        text = pattern.sub(replacement, text)
    return text[:most]


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def token_kid(token: str) -> str:
    """The key id in a JWT's header: which of the cluster's keys signed it.
    A public name, not a value."""
    try:
        header = json.loads(_b64url(token.split(".", 1)[0]))
    except (ValueError, UnicodeDecodeError, IndexError):
        return ""
    kid = header.get("kid") if isinstance(header, dict) else None
    return kid if isinstance(kid, str) and _KID_RE.fullmatch(kid) else ""


def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read(65536) if error.fp else b""


def _utc(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text) -> float | None:
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})", text.strip())
    if match is None:
        return None
    zone = "+00:00" if match.group(4) == "Z" else match.group(4)
    try:
        fraction = float(match.group(3)) if match.group(3) else 0.0
        return datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}{zone}").timestamp() + fraction
    except ValueError:
        return None


def _last(path) -> str:
    return str(path).rsplit("/", 1)[-1][:200] if isinstance(path, str) else ""


@dataclass
class GcpDesk:
    """The companies' cloud identities, the tokens they mint (in memory only),
    their acts and the ledger of those acts."""
    sites: dict = field(default_factory=dict)
    state_dir: str = ""
    send: object = _send
    clock: object = time.time
    log: object = None
    # (business, reason|None) after each use: the credential book's note.
    note: object = None
    _tokens: dict = field(default_factory=dict)
    _counts: dict = field(default_factory=dict)
    _reads: dict = field(default_factory=dict)
    _keys: dict = field(default_factory=dict)
    _edge: dict = field(default_factory=dict)
    _secrets: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _ledger_lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self):
        if self.state_dir:
            self._read_ledger()

    # ---------------------------------------------------------------- plumbing

    def _log(self, **fields) -> None:
        if self.log is not None:
            self.log(time=_utc(self.clock()), event="gcp", **fields)

    def _note(self, business: str, reason: str | None) -> None:
        if self.note is not None:
            self.note(business, reason)

    def site(self, business: str) -> Site:
        site = self.sites.get(business)
        if site is None:
            raise GcpUnavailable("not_configured", "this company has no Google Cloud identity in the lab")
        if site.held:
            raise GcpUnavailable("held", "this company's Google Cloud identity is not connected yet: its owner runs `bromigos connect gcloud` once")
        return site

    def _call(self, method: str, url: str, token: str | None, body=None, form: dict | None = None) -> tuple:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in HOSTS:
            raise GcpUnavailable("bad_host", "the desk calls Google's API hosts alone")
        headers = {"Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            status, raw = self.send(method, url, headers, data, CALL_SECONDS)
        except (OSError, ValueError) as error:
            raise GcpUnavailable("google_unreachable", "Google did not answer") from error
        if len(raw) > MAX_ANSWER_BYTES:
            return status, {}
        try:
            answer = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def projected_token(self, site: Site) -> str:
        try:
            with open(site.token_file, "rb") as handle:
                raw = handle.read(MAX_PROJECTED_BYTES + 1)
        except OSError as error:
            raise GcpUnavailable("no_token_file", "the broker's pod has no projected token for this company (the lab's chart mounts it)") from error
        token = raw.decode("ascii", "replace").strip()
        if len(raw) > MAX_PROJECTED_BYTES or token.count(".") != 2:
            raise GcpUnavailable("no_token_file", "the projected token file holds no token")
        return token

    def signing_kid(self, business: str) -> str:
        """The key id that signed the broker's projected token now: which of
        the cluster's keys is current, for the shift doctor's rotation check."""
        site = self.sites.get(business)
        if site is None or site.held:
            return ""
        try:
            return token_kid(self.projected_token(site))
        except GcpUnavailable:
            return ""

    # ------------------------------------------------------------------ tokens

    def _mint(self, site: Site, email: str, scopes: tuple, lifetime: int) -> tuple:
        """(access token, expires at) for `email`, by STS and IAM Credentials."""
        subject = self.projected_token(site)
        status, answer = self._call("POST", STS_URL, None, form={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange", "audience": site.audience, "scope": CLOUD_PLATFORM,
            "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "subject_token_type": "urn:ietf:params:oauth:token-type:jwt", "subject_token": subject})
        federated = answer.get("access_token")
        if status != 200 or not isinstance(federated, str) or not federated:
            reason = str(answer.get("error") or status)[:40]
            self._log(business=site.business, step="sts", decision="refused", status=status, reason=reason)
            self._note(site.business, "sts_refused")
            raise GcpUnavailable("sts_refused", "Google's token service refused the lab's identity: the provider's keys may be out of date "
                                 "(after a key rotation, re-run `bromigos connect gcloud`), or the provider was changed")
        status, answer = self._call("POST", IAM_URL.format(email=urllib.parse.quote(email, safe="@.")), federated,
                                    body={"scope": list(scopes), "lifetime": f"{lifetime}s"})
        token, expires = answer.get("accessToken"), _parse_time(answer.get("expireTime"))
        if status != 200 or not isinstance(token, str) or not token:
            self._log(business=site.business, step="impersonate", decision="refused", status=status)
            self._note(site.business, "impersonation_refused")
            raise GcpUnavailable("impersonation_refused", "the company's service account did not let the lab act as it "
                                 "(roles/iam.workloadIdentityUser for the broker's principal is missing or changed)")
        self._note(site.business, None)
        return token, expires or (self.clock() + lifetime)

    def access_token(self, business: str, scopes: tuple = (CLOUD_PLATFORM,)) -> str:
        """An access token of the company's service account, for the broker's
        own use. Never handed out. Cached in memory until RENEW_MARGIN before
        it ends."""
        scopes = tuple(sorted(set(scopes or (CLOUD_PLATFORM,))))
        if not set(scopes) <= SCOPES:
            raise GcpUnavailable("bad_scope", "a scope the broker does not ask for")
        site = self.site(business)
        key = (business, site.service_account, scopes)
        now = self.clock()
        with self._lock:
            held = self._tokens.get(key)
            if held is not None and held[1] - RENEW_MARGIN > now:
                return held[0]
        token, expires = self._mint(site, site.service_account, scopes, TOKEN_LIFETIME)
        with self._lock:
            self._tokens[key] = (token, expires)
        self._log(business=business, step="token", decision="minted", scopes=len(scopes), use="broker")
        return token

    def client_token(self, business: str, argv, actor: str) -> dict:
        """A token for one ordinary gcloud read command: read-only scope, 15
        minutes, logged with the command's group and verb (never its names)."""
        site = self.site(business)
        if not site.gcloud_tokens:
            raise GcpUnavailable("no_client_tokens", "this company does not let its agents run gcloud with its identity; ask the broker's acts")
        group, verb = check_command(argv, site)
        token, expires = self._mint(site, site.client_service_account or site.service_account, (READ_ONLY,), CLIENT_LIFETIME)
        self._log(business=business, step="client_token", decision="minted", group=group, verb=verb, actor=_actor(actor), words=len(argv))
        return {"token": token, "expires_at": _utc(expires), "project": site.project, "group": group, "verb": verb}

    # -------------------------------------------------------------------- acts

    def act(self, business: str, verb: str, target: str = "", args: dict | None = None, actor: str = "broker", key: str = "") -> dict:
        """One act or typed read, by name. Returns {"verb", "target", "did",
        "at", ...}; raises GcpRefused (a rule) or GcpUnavailable (Google or
        the identity). A write is in the ledger before it is sent; the same
        key again is the first answer again, never a second act."""
        args = {} if args is None else args
        if not isinstance(verb, str) or not isinstance(target, str) or not isinstance(args, dict):
            raise GcpRefused("verb, target and args: a name, a name and an object")
        if verb not in VERBS:
            if _HARD_WORDS.search(verb or ""):
                raise GcpRefused(f"{verb[:40]}: " + HARD_LIMIT_SAY)
            if _INFRA_WORDS.search(verb or ""):
                raise GcpRefused(f"{verb[:40]}: " + INFRA_SAY)
            raise GcpRefused(f"{verb[:40]}: not an act (acts: {', '.join(VERBS)})")
        site = self.site(business)
        actor = _actor(actor)
        if verb in READ_ACTS:
            if verb not in site.reads:
                raise GcpRefused(f"{verb}: not a read this company turned on")
            self._count_read(business)
            answer = getattr(self, "_" + verb)(site, target, args)
            self._log(business=business, step="read", verb=verb, decision="answered", actor=actor, items=answer.get("count"))
            return {"verb": verb, "target": target, "did": "read", "at": _utc(self.clock()), **answer}
        policy = site.acts
        if not policy.switch:
            raise GcpRefused(f"{verb}: the company's acts switch is off")
        if verb not in policy.verbs:
            raise GcpRefused(f"{verb}: not an act this company allows")
        if key and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,119}", key):
            raise GcpRefused("key: 1 to 120 of a-z, 0-9, dot, dash, underscore")
        call = getattr(self, "_" + verb)(site, target, args)   # checked; nothing sent yet
        if key:
            with self._lock:
                done = self._keys.get((business, key))
            if done is not None:
                if done[0] != (verb, target, json.dumps(args, sort_keys=True)):
                    raise GcpRefused("key: already used for another act")
                return dict(done[1], repeated=True)
        if not self.state_dir:
            raise GcpRefused(f"{verb}: no ledger (the broker has no state directory), so nothing is changed")
        day = _utc(self.clock())[:10]
        with self._lock:
            used = self._counts.get((business, day), 0)
            if used >= policy.per_day:
                raise GcpRefused(f"{verb}: the company's {policy.per_day} acts for today are used")
            self._counts[(business, day)] = used + 1
        self._append({"at": _utc(self.clock()), "business": business, "verb": verb, "target": target[:200], "actor": actor,
                      "state": "sent", "key": key})
        token = self.access_token(business, (CLOUD_PLATFORM,))
        method, url, body = call
        if verb == "restart_service":
            status, current = self._call("GET", url.split("?", 1)[0], token)
            labels = ((current.get("template") or {}).get("labels") or {}) if status == 200 else None
            if not isinstance(labels, dict):
                labels = None
            body = {"template": {"labels": {**labels, **body["template"]["labels"]}}} if labels is not None else None
        if body is None:
            status, answer = status, {}
        else:
            status, answer = self._call(method, url, token, body=body)
        ok = 200 <= status < 300
        result = {"verb": verb, "target": target, "did": call_words(verb, target, args) if ok else "nothing: Google refused it",
                  "at": _utc(self.clock()), "status": status, "operation": _last(answer.get("name")) if ok else "",
                  "reason": "" if ok else str((answer.get("error") or {}).get("status") or status)[:60]}
        self._append({"at": result["at"], "business": business, "verb": verb, "target": target[:200], "actor": actor,
                      "state": "done" if ok else "failed", "status": status, "key": key})
        self._log(business=business, step="act", verb=verb, decision="done" if ok else "failed", status=status, actor=actor)
        if ok and key:
            with self._lock:
                self._keys[(business, key)] = ((verb, target, json.dumps(args, sort_keys=True)), result)
        return result

    def acts_today(self, business: str) -> int:
        with self._lock:
            return self._counts.get((business, _utc(self.clock())[:10]), 0)

    def _count_read(self, business: str) -> None:
        day = _utc(self.clock())[:10]
        with self._lock:
            used = self._reads.get((business, day), 0)
            if used >= MAX_READS_PER_DAY:
                raise GcpRefused(f"reads: the company's {MAX_READS_PER_DAY} reads for today are used")
            self._reads[(business, day)] = used + 1

    def _ledger_path(self) -> str:
        return os.path.join(self.state_dir, "gcp_acts.jsonl")

    def _append(self, line: dict) -> None:
        with self._ledger_lock:
            descriptor = os.open(self._ledger_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(line, separators=(",", ":"), sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    def _read_ledger(self) -> None:
        """Today's counts again after a restart: every act sent counts."""
        try:
            with open(self._ledger_path(), encoding="utf-8") as handle:
                lines = handle.readlines()[-MAX_LEDGER_LINES:]
        except OSError:
            return
        for raw in lines:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and line.get("state") == "sent" and isinstance(line.get("business"), str) and isinstance(line.get("at"), str):
                slot = (line["business"], line["at"][:10])
                self._counts[slot] = self._counts.get(slot, 0) + 1

    # -- the writes: each checks its fields and returns (method, url, body)

    def _region(self, site: Site, args: dict) -> str:
        region = args.get("region")
        if not isinstance(region, str) or not _REGION_RE.fullmatch(region):
            raise GcpRefused("region: a Google Cloud region, e.g. us-central1")
        if site.acts.regions and region not in site.acts.regions:
            raise GcpRefused(f"region: not one of the company's ({', '.join(site.acts.regions)})")
        return region

    def _service(self, site: Site, target: str, args: dict, keys) -> str:
        _only_args(args, keys)
        if not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: the Cloud Run service's name")
        return f"https://run.googleapis.com/v2/projects/{site.project}/locations/{self._region(site, args)}/services/{target}"

    def _rollback_revision(self, site: Site, target: str, args: dict) -> tuple:
        url = self._service(site, target, args, {"region", "revision"})
        revision = args.get("revision")
        if not isinstance(revision, str) or not _REVISION_RE.fullmatch(revision) or not revision.startswith(target + "-"):
            raise GcpRefused("revision: a revision of this service (its name starts with the service's)")
        return "PATCH", url + "?updateMask=traffic", {"traffic": [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", "revision": revision, "percent": 100}]}

    def _shift_traffic(self, site: Site, target: str, args: dict) -> tuple:
        url = self._service(site, target, args, {"region", "split"})
        split = args.get("split")
        if not isinstance(split, dict) or not 1 <= len(split) <= 8:
            raise GcpRefused("split: {revision or LATEST: percent}, 1 to 8 of them")
        traffic = []
        for name, percent in split.items():
            if not isinstance(percent, int) or isinstance(percent, bool) or not 0 <= percent <= 100:
                raise GcpRefused("split: each percent a whole number from 0 to 100")
            if name == "LATEST":
                traffic.append({"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": percent})
            elif isinstance(name, str) and _REVISION_RE.fullmatch(name) and name.startswith(target + "-"):
                traffic.append({"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", "revision": name, "percent": percent})
            else:
                raise GcpRefused("split: each key a revision of this service, or LATEST")
        if sum(t["percent"] for t in traffic) != 100:
            raise GcpRefused("split: the percents add up to 100")
        return "PATCH", url + "?updateMask=traffic", {"traffic": traffic}

    def _scale_service(self, site: Site, target: str, args: dict) -> tuple:
        url = self._service(site, target, args, {"region", "min_instances", "max_instances"})
        low, high = args.get("min_instances"), args.get("max_instances")
        for name, value in (("min_instances", low), ("max_instances", high)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise GcpRefused(f"{name}: a whole number")
        if high < 1 or high > site.acts.max_instances:
            raise GcpRefused(f"max_instances: 1 to the company's cap of {site.acts.max_instances}; more is the founders' decision (cost)")
        if low > site.acts.max_min_instances or low > high:
            raise GcpRefused(f"min_instances: at most the company's cap of {site.acts.max_min_instances}, and at most max_instances; "
                             "more is the founders' decision (cost)")
        return "PATCH", url + "?updateMask=template.scaling", {"template": {"scaling": {"minInstanceCount": low, "maxInstanceCount": high}}}

    def _restart_service(self, site: Site, target: str, args: dict) -> tuple:
        url = self._service(site, target, args, {"region"})
        # A new revision with the same settings: Cloud Run's restart. Only the
        # broker's own label changes (act() reads the template's labels first,
        # so every other label stays as it is).
        stamp = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y%m%dt%H%M%Sz")
        return "PATCH", url + "?updateMask=template.labels", {"template": {"labels": {RESTART_LABEL: stamp}}}

    def _run_job(self, site: Site, target: str, args: dict) -> tuple:
        _only_args(args, {"region"})
        if not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: the Cloud Run job's name")
        return "POST", f"https://run.googleapis.com/v2/projects/{site.project}/locations/{self._region(site, args)}/jobs/{target}:run", {}

    def _set_error_group_status(self, site: Site, target: str, args: dict) -> tuple:
        _only_args(args, {"status"})
        if not _GROUP_ID_RE.fullmatch(target):
            raise GcpRefused("target: the error group's id")
        status = args.get("status")
        if status not in ("OPEN", "ACKNOWLEDGED", "RESOLVED", "MUTED"):
            raise GcpRefused("status: OPEN, ACKNOWLEDGED, RESOLVED or MUTED")
        name = f"projects/{site.project}/groups/{target}"
        return "PUT", f"https://clouderrorreporting.googleapis.com/v1beta1/{name}", {"name": name, "groupId": target, "resolutionStatus": status}

    def _set_alert_policy_enabled(self, site: Site, target: str, args: dict) -> tuple:
        _only_args(args, {"enabled"})
        if not _POLICY_ID_RE.fullmatch(target):
            raise GcpRefused("target: the alert policy's number")
        if not isinstance(args.get("enabled"), bool):
            raise GcpRefused("enabled: true or false")
        return ("PATCH", f"https://monitoring.googleapis.com/v3/projects/{site.project}/alertPolicies/{target}?updateMask=enabled",
                {"enabled": args["enabled"]})

    def _scheduler(self, site: Site, target: str, args: dict, what: str) -> tuple:
        _only_args(args, {"region"})
        if not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: the Cloud Scheduler job's name")
        return "POST", f"https://cloudscheduler.googleapis.com/v1/projects/{site.project}/locations/{self._region(site, args)}/jobs/{target}:{what}", {}

    def _pause_scheduler_job(self, site, target, args):
        return self._scheduler(site, target, args, "pause")

    def _resume_scheduler_job(self, site, target, args):
        return self._scheduler(site, target, args, "resume")

    def _run_scheduler_job(self, site, target, args):
        return self._scheduler(site, target, args, "run")

    def _publish_event(self, site: Site, target: str, args: dict) -> tuple:
        _only_args(args, {"data", "attributes"})
        if target not in site.acts.topics:
            raise GcpRefused(f"target: a topic the company lets its agents publish to ({', '.join(site.acts.topics)})")
        data, attributes = args.get("data"), args.get("attributes", {})
        if not isinstance(data, str) or not 1 <= len(data) <= 10000 or _CONTROL_RE.search(data):
            raise GcpRefused("data: text of 1 to 10,000 characters")
        if (not isinstance(attributes, dict) or len(attributes) > 16
                or not all(isinstance(k, str) and _ATTR_KEY_RE.fullmatch(k) and not k.startswith("goog") and isinstance(v, str) and len(v) <= 256
                           and not _CONTROL_RE.search(v) for k, v in attributes.items())):
            raise GcpRefused("attributes: at most 16 short names to text of at most 256 characters")
        message = {"data": base64.b64encode(data.encode("utf-8")).decode("ascii"), **({"attributes": attributes} if attributes else {})}
        return "POST", f"https://pubsub.googleapis.com/v1/projects/{site.project}/topics/{target}:publish", {"messages": [message]}

    # -- the typed reads: each returns {"count", ...} of named fields only

    def _read(self, site: Site, method: str, url: str, body=None) -> tuple:
        token = self.access_token(site.business, (CLOUD_PLATFORM,))
        return self._call(method, url, token, body=body)

    def _billing_costs(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, {"days", "top"})
        days, top = args.get("days", 30), args.get("top", 20)
        for name, value, high in (("days", days, 90), ("top", top, 50)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= high:
                raise GcpRefused(f"{name}: a whole number from 1 to {high}")
        # One fixed query: no SQL from anyone; the table is the lab's configuration.
        query = (f"SELECT service.description AS service, sku.description AS sku, currency, "
                 f"ROUND(SUM(cost) + SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)), 2) AS cost "
                 f"FROM `{site.billing_table}` WHERE usage_start_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @days DAY) "
                 f"AND project.id = @project GROUP BY service, sku, currency ORDER BY cost DESC LIMIT @top")
        body = {"query": query, "useLegacySql": False, "parameterMode": "NAMED", "timeoutMs": 20000, "maxResults": top,
                "maximumBytesBilled": str(2 * 1024 ** 3),
                "queryParameters": [{"name": "days", "parameterType": {"type": "INT64"}, "parameterValue": {"value": str(days)}},
                                    {"name": "top", "parameterType": {"type": "INT64"}, "parameterValue": {"value": str(top)}},
                                    {"name": "project", "parameterType": {"type": "STRING"}, "parameterValue": {"value": site.project}}]}
        status, answer = self._read(site, "POST", f"https://bigquery.googleapis.com/bigquery/v2/projects/{site.project}/queries", body)
        if status != 200 or answer.get("jobComplete") is False:
            raise GcpUnavailable("google_refused", f"BigQuery did not answer the billing query ({status})")
        rows = []
        for row in (answer.get("rows") or [])[:top]:
            cells = [c.get("v") if isinstance(c, dict) else None for c in (row.get("f") or [])] if isinstance(row, dict) else []
            if len(cells) != 4:
                continue
            try:
                cost = round(float(cells[3]), 2)
            except (TypeError, ValueError):
                continue
            rows.append({"service": scrub(cells[0] or "", 120), "sku": scrub(cells[1] or "", 160), "currency": str(cells[2] or "")[:3], "cost": cost})
        return {"count": len(rows), "days": days, "costs": rows}

    def _search_console(self, site: Site, target: str, args: dict) -> dict:
        """Search Console's clicks, impressions, click rate and position for
        the company's property, by one or two of page, query, country, device
        and date (`by`: a name, or a list of two, as ["date", "query"] for
        each query by day). Read-only: the token's scope is
        webmasters.readonly."""
        _only_args(args, {"days", "by", "top"})
        days, by, top = args.get("days", 28), args.get("by", "page"), args.get("top", 25)
        for name, value, high in (("days", days, 90), ("top", top, SEARCH_MAX_ROWS)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= high:
                raise GcpRefused(f"{name}: a whole number from 1 to {high}")
        dims = [by] if isinstance(by, str) else by
        if (not isinstance(dims, list) or not 1 <= len(dims) <= 2 or len(set(map(str, dims))) != len(dims)
                or not all(isinstance(d, str) and d in SEARCH_DIMENSIONS for d in dims)):
            raise GcpRefused("by: one of page, query, country, device or date, or a list of two of them")
        end = datetime.fromtimestamp(self.clock(), timezone.utc).date() - timedelta(days=2)   # Search Console's data lags two days
        start = end - timedelta(days=days - 1)
        token = self.access_token(site.business, (SEARCH_CONSOLE_SCOPE,))
        url = f"https://searchconsole.googleapis.com/webmasters/v3/sites/{urllib.parse.quote(site.search_site, safe='')}/searchAnalytics/query"
        status, answer = self._call("POST", url, token, body={"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": dims,
                                                               "rowLimit": top, "dataState": "final"})
        if status != 200:
            raise GcpUnavailable("google_refused", f"Search Console did not answer ({status}): is the service account a user of the property?")
        rows = []
        for row in (answer.get("rows") or [])[:top]:
            keys = row.get("keys") if isinstance(row, dict) else None
            if not isinstance(keys, list) or len(keys) != len(dims):
                continue
            numbers = {k: row.get(k) for k in ("clicks", "impressions", "ctr", "position")}
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in numbers.values()):
                continue
            # A day is a date and nothing else (the redactor would take it for a number); the rest is scrubbed.
            if "date" in dims and not re.fullmatch(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]", str(keys[dims.index("date")])):
                continue
            rows.append({**{d: str(k) if d == "date" else scrub(str(k), 300) for d, k in zip(dims, keys)}, "clicks": int(numbers["clicks"]),
                         "impressions": int(numbers["impressions"]), "ctr": round(float(numbers["ctr"]), 4),
                         "position": round(float(numbers["position"]), 1)})
        return {"count": len(rows), "from": start.isoformat(), "to": end.isoformat(), "by": by, "rows": rows}

    def _pages(self, site: Site, url: str, key: str, most: int, token_param: str = "pageToken") -> tuple:
        """(items, complete) of a list Google answers in pages, at most `most` items and 10 pages."""
        items, page = [], ""
        for _ in range(10):
            sep = "&" if "?" in url else "?"
            status, answer = self._read(site, "GET", url + (f"{sep}{token_param}={urllib.parse.quote(page)}" if page else ""))
            if status != 200:
                if items:
                    return items, False
                raise GcpUnavailable("google_refused", f"Google did not answer the list ({status}): is the API on, and the role given?")
            items += [i for i in answer.get(key) or [] if isinstance(i, dict)]
            page = answer.get("nextPageToken") or ""
            if len(items) >= most or not isinstance(page, str) or not page:
                return items[:most], not page or len(items) < most
        return items[:most], False

    def _traces(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, {"hours", "limit"})
        hours, limit = args.get("hours", 6), args.get("limit", 500)
        for name, value, high in (("hours", hours, 24), ("limit", limit, 1000)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= high:
                raise GcpRefused(f"{name}: a whole number from 1 to {high}")
        if target and not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: a service's name, or empty for all")
        now = self.clock()
        query = urllib.parse.urlencode({"view": "ROOTSPAN", "startTime": _utc(now - hours * 3600), "endTime": _utc(now), "pageSize": min(limit, 1000)})
        traces, complete = self._pages(site, f"https://cloudtrace.googleapis.com/v1/projects/{site.project}/traces?{query}", "traces", limit)
        groups: dict = {}
        for trace in traces:
            for span in (trace.get("spans") or [])[:1]:
                if not isinstance(span, dict):
                    continue
                start, end = _parse_time(span.get("startTime")), _parse_time(span.get("endTime"))
                if start is None or end is None or end < start:
                    continue
                labels = span.get("labels") if isinstance(span.get("labels"), dict) else {}
                service = next((str(v) for k, v in labels.items() if k.endswith(("service_name", "service.name", "/service", "module_id"))), "")[:63]
                if target and service != target:
                    continue
                endpoint = _endpoint(span.get("name"))
                groups.setdefault((service, endpoint), []).append((end - start) * 1000.0)
        rows = []
        for (service, endpoint), times in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:100]:
            times.sort()
            rows.append({"service": service, "endpoint": endpoint, "count": len(times), "p50_ms": round(_quantile(times, 0.5), 1),
                         "p95_ms": round(_quantile(times, 0.95), 1), "max_ms": round(times[-1], 1)})
        return {"count": len(rows), "hours": hours, "traces": len(traces), "complete": complete, "endpoints": rows}

    def _image_cves(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, {"min_severity", "limit"})
        floor, limit = args.get("min_severity", "high"), args.get("limit", 200)
        if floor not in SEVERITIES:
            raise GcpRefused("min_severity: critical, high, medium, low or info")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise GcpRefused("limit: a whole number from 1 to 1000")
        query = urllib.parse.urlencode({"filter": 'kind="VULNERABILITY"', "pageSize": min(limit, 1000)})
        occurrences, complete = self._pages(site, f"https://containeranalysis.googleapis.com/v1/projects/{site.project}/occurrences?{query}",
                                            "occurrences", limit)
        findings = []
        for occ in occurrences:
            vuln = occ.get("vulnerability") if isinstance(occ.get("vulnerability"), dict) else {}
            severity = _severity(vuln.get("effectiveSeverity") or vuln.get("severity"))
            if SEVERITIES.index(severity) > SEVERITIES.index(floor):
                continue
            cve = _last(occ.get("noteName"))
            image = str(occ.get("resourceUri") or "")[:300]
            issues = [i for i in vuln.get("packageIssue") or [] if isinstance(i, dict)] or [{}]
            for issue in issues[:5]:
                package = str(issue.get("affectedPackage") or "")[:120]
                version = str((issue.get("affectedVersion") or {}).get("fullName") or "")[:80]
                fixed = str((issue.get("fixedVersion") or {}).get("fullName") or "")[:80] if issue.get("fixAvailable") or vuln.get("fixAvailable") else ""
                findings.append(security_finding("container-analysis", "image", severity, image, f"{package} {version}: {cve}".strip(), rule=cve,
                                                 detail=scrub(vuln.get("shortDescription") or "", 300),
                                                 fix=f"upgrade {package} to {fixed}" if fixed else "", same=f"{package}@{version}"))
        return {"count": len(findings), "complete": complete, "findings": findings}

    def _scc_findings(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, {"min_severity", "limit"})
        floor, limit = args.get("min_severity", "medium"), args.get("limit", 200)
        if floor not in SEVERITIES:
            raise GcpRefused("min_severity: critical, high, medium, low or info")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise GcpRefused("limit: a whole number from 1 to 1000")
        query = urllib.parse.urlencode({"filter": 'state="ACTIVE"', "pageSize": min(limit, 1000)})
        results, complete = self._pages(site, f"https://securitycenter.googleapis.com/v1/projects/{site.project}/sources/-/findings?{query}",
                                        "listFindingsResults", limit)
        findings = []
        for result in results:
            found = result.get("finding") if isinstance(result.get("finding"), dict) else {}
            severity = _severity(found.get("severity"))
            if SEVERITIES.index(severity) > SEVERITIES.index(floor) or found.get("mute") == "MUTED":
                continue
            category = str(found.get("category") or "")[:120]
            resource = str(found.get("resourceName") or "")[:300]
            kind = "config" if found.get("findingClass") in ("MISCONFIGURATION", "VULNERABILITY") else "settings"
            findings.append(security_finding("security-command-center", kind, severity, resource, f"{category} on {_last(resource)}", rule=category,
                                             detail=str(found.get("findingClass") or "")[:40],
                                             fix=str(found.get("nextSteps") or "")[:300] and scrub(found.get("nextSteps"), 300)))
        return {"count": len(findings), "complete": complete, "findings": findings}

    def _outside_users(self, site: Site, target: str, args: dict) -> dict:
        """The company's daily counts of outside users, newest first: each
        day's end (UTC) and the number, from the one metric the platform
        writes. Numbers only; `complete` false when a point was not one."""
        return self._daily_count(site, target, args, OUTSIDE_USERS_METRIC)

    def _paying_customers(self, site: Site, target: str, args: dict) -> dict:
        """The company's daily counts of paying customers (live Stripe,
        counted by the platform in production), newest first, the same way:
        numbers only. No point is no count, never 0."""
        return self._daily_count(site, target, args, PAYING_CUSTOMERS_METRIC)

    def _daily_count(self, site: Site, target: str, args: dict, metric: str) -> dict:
        """A platform's one-number-a-day metric, newest first: each day's
        end (UTC) and the number. Two series, a point that is not a whole
        number, two different numbers for one time (that time is left out)
        or Google's own execution errors make `complete` false."""
        _only_args(args, {"days"})
        days = args.get("days", 14)
        if target or not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 60:
            raise GcpRefused("no target; days: a whole number from 1 to 60")
        now = self.clock()
        query = urllib.parse.urlencode({"filter": f'metric.type = "{metric}" AND resource.type = "global"',
                                        "interval.startTime": _utc(now - days * 86400 - 3600),
                                        "interval.endTime": _utc(now), "view": "FULL"})
        status, answer = self._read(site, "GET", f"https://monitoring.googleapis.com/v3/projects/{site.project}/timeSeries?{query}")
        if status != 200:
            raise GcpUnavailable("google_refused", f"Cloud Monitoring did not answer ({status})")
        # A 200 can still carry Google's execution errors: a partial answer.
        points, complete = {}, not answer.get("nextPageToken") and not answer.get("executionErrors")
        clashed = set()
        found = [s for s in (answer.get("timeSeries") or []) if isinstance(s, dict)]
        if len(found) > 1:
            # One metric, one series: more is not this count, and none is chosen.
            return {"metric": metric, "days": days, "complete": False, "points": []}
        for series in found:
            for point in (series.get("points") or []) if isinstance(series, dict) else []:
                end = _parse_time(((point.get("interval") or {}).get("endTime")) if isinstance(point, dict) else None)
                raw = ((point.get("value") or {}).get("int64Value")) if isinstance(point, dict) else None
                if end is None or not isinstance(raw, (str, int)) or isinstance(raw, bool) or not str(raw).isdigit():
                    complete = False
                    continue
                if points.get(_utc(end), int(raw)) != int(raw):
                    # Two numbers for one time: neither is that day's count.
                    complete = False
                    clashed.add(_utc(end))
                points[_utc(end)] = int(raw)
        rows = [{"day_end": end, "count": points[end]} for end in sorted(points, reverse=True) if end not in clashed]
        return {"metric": metric, "days": days, "complete": complete, "points": rows}

    def _secret_ages(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, set())
        now = self.clock()
        base = f"https://secretmanager.googleapis.com/v1/projects/{site.project}/secrets"
        secrets, complete = self._pages(site, base + "?pageSize=250", "secrets", 250)
        rows = []
        for secret in secrets:
            name = _last(secret.get("name"))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", name):
                continue
            # Metadata only: the versions' list (state and times). Never :access.
            status, answer = self._read(site, "GET", f"{base}/{name}/versions?pageSize=25&filter=state%3AENABLED")
            versions = [v for v in (answer.get("versions") or []) if isinstance(v, dict)] if status == 200 else []
            newest = max((t for t in (_parse_time(v.get("createTime")) for v in versions) if t is not None), default=None)
            rotation = secret.get("rotation") if isinstance(secret.get("rotation"), dict) else {}
            age = None if newest is None else int((now - newest) // 86400)
            stale = age is not None and age >= site.secret_stale_days and not rotation.get("nextRotationTime")
            rows.append({"name": name, "created_at": _utc(_parse_time(secret.get("createTime")) or now) if secret.get("createTime") else None,
                         "newest_version_at": _utc(newest) if newest else None, "age_days": age, "enabled_versions": len(versions),
                         "rotation_period": str(rotation.get("rotationPeriod") or "")[:20] or None,
                         "next_rotation_at": str(rotation.get("nextRotationTime") or "")[:40] or None, "stale": stale})
        stale = [row for row in rows if row["stale"]]
        steps = [f"Rotate the secret {row['name']} in {site.project}: its newest version is {row['age_days']} days old. Add a new version in "
                 "Secret Manager, move its users to it, then disable the old one. A founders' step: the agents never read or write a secret's value."
                 for row in stale]
        with self._lock:
            self._secrets[site.business] = (now, [{"name": r["name"], "age_days": r["age_days"]} for r in stale])
        return {"count": len(rows), "complete": complete, "stale_days": site.secret_stale_days, "secrets": rows, "rotate_steps": steps}

    def _gke_health(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, set())
        status, answer = self._read(site, "GET", f"https://container.googleapis.com/v1/projects/{site.project}/locations/-/clusters")
        if status != 200:
            raise GcpUnavailable("google_refused", f"GKE did not answer ({status}): is the API on, and the role given?")
        clusters = []
        for cluster in (answer.get("clusters") or [])[:50]:
            if not isinstance(cluster, dict):
                continue
            pools = [{"name": str(p.get("name") or "")[:63], "status": str(p.get("status") or "")[:20], "version": str(p.get("version") or "")[:40],
                      "nodes": p.get("initialNodeCount") if isinstance(p.get("initialNodeCount"), int) else None,
                      "autoscaling": bool((p.get("autoscaling") or {}).get("enabled"))}
                     for p in (cluster.get("nodePools") or [])[:30] if isinstance(p, dict)]
            clusters.append({"name": str(cluster.get("name") or "")[:63], "location": str(cluster.get("location") or "")[:40],
                             "status": str(cluster.get("status") or "")[:20], "master_version": str(cluster.get("currentMasterVersion") or "")[:40],
                             "node_version": str(cluster.get("currentNodeVersion") or "")[:40], "nodes": cluster.get("currentNodeCount"),
                             "conditions": [str(c.get("code") or c.get("canonicalCode") or "")[:40] for c in (cluster.get("conditions") or [])[:10]
                                            if isinstance(c, dict)],
                             "node_pools": pools, "healthy": cluster.get("status") == "RUNNING" and all(p["status"] == "RUNNING" for p in pools)})
        return {"count": len(clusters), "clusters": clusters, "unhealthy": [c["name"] for c in clusters if not c["healthy"]]}

    def _error_groups(self, site: Site, target: str, args: dict) -> dict:
        """Error Reporting's groups of the last hours (`hours` 1, 6, 24 or
        168), through the broker's own identity: each group's id, count, when
        first and last seen, its services, and its representative message,
        scrubbed (emails, tokens, keys, ids, addresses, numbers) and cut
        short. The text never leaves unscrubbed: a run never gets a token for
        Error Reporting where errors are kept from tokens."""
        _only_args(args, {"hours", "limit"})
        hours, limit = args.get("hours", 24), args.get("limit", 25)
        period = {1: "PERIOD_1_HOUR", 6: "PERIOD_6_HOURS", 24: "PERIOD_1_DAY", 168: "PERIOD_1_WEEK"}.get(hours) if isinstance(hours, int) else None
        if period is None or isinstance(hours, bool):
            raise GcpRefused("hours: 1, 6, 24 or 168")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise GcpRefused("limit: a whole number from 1 to 100")
        if target and not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: a service's name, or empty for all")
        query = f"timeRange.period={period}&order=COUNT_DESC&pageSize={limit}"
        if target:
            query += f"&serviceFilter.service={urllib.parse.quote(target)}"
        status, answer = self._read(site, "GET", f"https://clouderrorreporting.googleapis.com/v1beta1/projects/{site.project}/groupStats?{query}")
        if status != 200:
            raise GcpUnavailable("google_refused", f"Error Reporting did not answer ({status}): is the API on, and the role given?")
        groups = []
        for stat in (answer.get("errorGroupStats") or [])[:limit]:
            if not isinstance(stat, dict):
                continue
            group = stat.get("group") if isinstance(stat.get("group"), dict) else {}
            event = stat.get("representative") if isinstance(stat.get("representative"), dict) else {}
            message = event.get("message") if isinstance(event.get("message"), str) else ""
            count = stat.get("count")
            groups.append({"group": str(group.get("groupId") or "")[:100],
                           "count": int(count) if isinstance(count, (int, str)) and str(count).isdigit() else None,
                           "first_seen": str(stat.get("firstSeenTime") or "")[:40], "last_seen": str(stat.get("lastSeenTime") or "")[:40],
                           "services": sorted({str(c.get("service") or "")[:63] for c in stat.get("affectedServices") or [] if isinstance(c, dict)})[:10],
                           "resolution": str(group.get("resolutionStatus") or "")[:20],
                           "message_hash": hashlib.sha256(message.encode("utf-8")).hexdigest()[:16], "message": scrub(message, 300)})
        return {"count": len(groups), "hours": hours, "groups": groups}

    def _run_errors(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, {"hours", "limit"})
        hours, limit = args.get("hours", 24), args.get("limit", 50)
        for name, value, high in (("hours", hours, 72), ("limit", limit, 100)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= high:
                raise GcpRefused(f"{name}: a whole number from 1 to {high}")
        if target and not _NAME_RE.fullmatch(target):
            raise GcpRefused("target: a Cloud Run service's name, or empty for all")
        since = _utc(self.clock() - hours * 3600)
        query = f'severity>=ERROR AND resource.type="cloud_run_revision" AND timestamp>="{since}"'
        if target:
            query += f' AND resource.labels.service_name="{target}"'
        status, answer = self._read(site, "POST", "https://logging.googleapis.com/v2/entries:list",
                                    {"resourceNames": [site.log_view], "filter": query, "orderBy": "timestamp desc", "pageSize": limit})
        if status != 200:
            raise GcpUnavailable("google_refused", f"Cloud Logging did not answer ({status})")
        errors = []
        for entry in (answer.get("entries") or [])[:limit]:
            if not isinstance(entry, dict):
                continue
            labels = (entry.get("resource") or {}).get("labels") or {}
            payload = entry.get("jsonPayload") if isinstance(entry.get("jsonPayload"), dict) else {}
            message = entry.get("textPayload") if isinstance(entry.get("textPayload"), str) else payload.get("message")
            message = message if isinstance(message, str) else ""
            errors.append({"service": str(labels.get("service_name") or "")[:63], "revision": str(labels.get("revision_name") or "")[:100],
                           "location": str(labels.get("location") or "")[:30], "time": str(entry.get("timestamp") or "")[:40],
                           "severity": str(entry.get("severity") or "")[:12],
                           "message_hash": hashlib.sha256(message.encode("utf-8")).hexdigest()[:16], "message": scrub(message, 200)})
        return {"count": len(errors), "hours": hours, "errors": errors}

    def _edge_reads(self, site: Site, target: str, args: dict) -> dict:
        _only_args(args, set())
        base = f"https://compute.googleapis.com/compute/v1/projects/{site.project}"
        out = {"load_balancers": [], "certificates": [], "dns_zones": [], "unavailable": []}
        now = self.clock()
        status, answer = self._read(site, "GET", base + "/aggregated/forwardingRules?maxResults=200")
        if status == 200:
            for scope, part in (answer.get("items") or {}).items():
                for rule in (part or {}).get("forwardingRules") or []:
                    out["load_balancers"].append({"name": str(rule.get("name") or "")[:63], "scope": _last(scope), "address": str(rule.get("IPAddress") or "")[:45],
                                                  "target": _last(rule.get("target")), "scheme": str(rule.get("loadBalancingScheme") or "")[:30]})
        else:
            out["unavailable"].append({"part": "load_balancers", "status": status})
        certs = []
        status, answer = self._read(site, "GET", base + "/aggregated/sslCertificates?maxResults=200")
        if status == 200:
            for scope, part in (answer.get("items") or {}).items():
                for cert in (part or {}).get("sslCertificates") or []:
                    domains = (cert.get("managed") or {}).get("domains") or cert.get("subjectAlternativeNames") or []
                    certs.append(("compute", cert.get("name"), domains, cert.get("expireTime"), (cert.get("managed") or {}).get("status") or cert.get("type")))
        else:
            out["unavailable"].append({"part": "compute_certificates", "status": status})
        status, answer = self._read(site, "GET", f"https://certificatemanager.googleapis.com/v1/projects/{site.project}/locations/global/certificates")
        if status == 200:
            for cert in answer.get("certificates") or []:
                certs.append(("certificate-manager", _last(cert.get("name")), cert.get("sanDnsnames") or [], cert.get("expireTime"),
                              (cert.get("managed") or {}).get("state") or "self-managed"))
        else:
            out["unavailable"].append({"part": "certificate_manager", "status": status})
        for source, name, domains, expire, state in certs[:200]:
            expires = _parse_time(expire)
            days = None if expires is None else int((expires - now) // 86400)
            out["certificates"].append({"name": str(name or "")[:63], "source": source, "domains": [str(d)[:253] for d in domains[:20] if isinstance(d, str)],
                                        "expires_at": _utc(expires) if expires else None, "days_left": days, "state": str(state or "")[:30],
                                        "expiring": days is not None and days <= CERT_WARN_DAYS})
        status, answer = self._read(site, "GET", f"https://dns.googleapis.com/dns/v1/projects/{site.project}/managedZones")
        if status == 200:
            for zone in answer.get("managedZones") or []:
                out["dns_zones"].append({"name": str(zone.get("name") or "")[:63], "dns_name": str(zone.get("dnsName") or "")[:253],
                                         "visibility": str(zone.get("visibility") or "")[:10]})
        else:
            out["unavailable"].append({"part": "dns", "status": status})
        out["expiring"] = [c for c in out["certificates"] if c["expiring"]]
        with self._lock:
            self._edge[site.business] = (now, out["expiring"], not out["unavailable"] or bool(out["certificates"]))
        out["count"] = len(out["load_balancers"]) + len(out["certificates"]) + len(out["dns_zones"])
        return out

    # ---------------------------------------------------------------- observe

    def observe(self, business: str) -> dict | None:
        """The shift doctor's view of the company's identity: whether it is
        connected, which key ids its provider was given and which signs the
        lab's tokens now, the certificates that expire within 21 days (an
        edge read at most every 6 hours, when the company reads its edge),
        and the acts of today. Names, ids and dates: never a token."""
        site = self.sites.get(business)
        if site is None:
            return None
        block = {"schema": 1, "business": business, "held": site.held, "managed": site.managed, "project": site.project, "provider_kids": list(site.jwks_kids),
                 "signing_kid": self.signing_kid(business), "acts_today": self.acts_today(business), "certificates_expiring": None,
                 # The owner's one-time setup, run again after a key rotation (a company the lab set up).
                 "setup_command": f"bromigos connect gcloud --company {business} --project {site.project}" if site.managed == "lab" else None}
        if not site.held and "edge_reads" in site.reads:
            with self._lock:
                cached = self._edge.get(business)
            if cached is None or self.clock() - cached[0] > EDGE_CACHE_SECONDS:
                try:
                    self._edge_reads(site, "", {})
                except (GcpUnavailable, GcpRefused):
                    pass
                with self._lock:
                    cached = self._edge.get(business)
            if cached is not None:
                block["certificates_expiring"] = [{"name": c["name"], "expires_at": c["expires_at"], "days_left": c["days_left"]} for c in cached[1][:20]]
        block["secrets_stale"] = None
        if not site.held and "secret_ages" in site.reads:
            with self._lock:
                cached = self._secrets.get(business)
            if cached is None or self.clock() - cached[0] > EDGE_CACHE_SECONDS:
                try:
                    self._secret_ages(site, "", {})
                except (GcpUnavailable, GcpRefused):
                    pass
                with self._lock:
                    cached = self._secrets.get(business)
            if cached is not None:
                block["secrets_stale"] = cached[1][:50]
                block["secret_stale_days"] = site.secret_stale_days
        return block


def _quantile(sorted_times: list, q: float) -> float:
    index = min(len(sorted_times) - 1, max(0, int(round(q * (len(sorted_times) - 1)))))
    return sorted_times[index]


def _endpoint(name) -> str:
    """A span's name as an endpoint: no query string, ids and numbers as `:id`,
    personal data out."""
    text = str(name or "").split("?", 1)[0].split("#", 1)[0]
    text = re.sub(r"/[0-9a-fA-F-]{8,}(?=/|$)", "/:id", text)
    text = re.sub(r"/[0-9]+(?=/|$)", "/:id", text)
    return scrub(text, 160) or "(unnamed)"


def _severity(value) -> str:
    word = str(value or "").strip().lower()
    return {"critical": "critical", "high": "high", "medium": "medium", "low": "low", "minimal": "info",
            "severity_unspecified": "medium", "": "medium"}.get(word, "medium")


def _plain(text, most: int) -> str:
    """A name or an address as Google gave it: one line, no control characters, capped."""
    return " ".join(_CONTROL_RE.sub(" ", str(text or "")).split())[:most]


def security_finding(tool: str, kind: str, severity: str, target: str, title: str, path: str = "", line: int = 0, rule: str = "",
                     detail: str = "", commit: str = "", fix: str = "", same: str = "") -> dict:
    """One finding in the security ghost's shape (agents scripts/agentlib/
    security.py `finding`): the same twelve fields, the same id (a digest of
    tool, target, path, rule and `same`), so the security ghost takes it as one
    of its own and files the same finding once."""
    if kind not in FINDING_KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    key = json.dumps([tool, target, path, rule, same], separators=(",", ":"))
    return {"id": hashlib.sha256(key.encode()).hexdigest()[:16], "tool": tool, "kind": kind, "severity": severity if severity in SEVERITIES else "medium",
            "target": _plain(target, 200), "path": _plain(path, 300), "line": line if isinstance(line, int) and not isinstance(line, bool) else 0,
            "rule": _plain(rule, 160), "title": _plain(title, 200), "detail": scrub(detail, 400), "commit": "", "fix": scrub(fix, 300)}


def call_words(verb: str, target: str, args: dict) -> str:
    """What was done, in words, for the record."""
    region = args.get("region", "")
    return {
        "rollback_revision": f"sent all of {target}'s traffic to {args.get('revision')} ({region})",
        "shift_traffic": f"split {target}'s traffic " + ", ".join(f"{k} {v}%" for k, v in sorted((args.get("split") or {}).items())) + f" ({region})",
        "scale_service": f"set {target} to {args.get('min_instances')} to {args.get('max_instances')} instances ({region})",
        "restart_service": f"restarted {target} with a new revision of the same settings ({region})",
        "run_job": f"started a run of the job {target} ({region})",
        "set_error_group_status": f"marked the error group {target} {str(args.get('status', '')).lower()}",
        "set_alert_policy_enabled": f"turned the alert policy {target} {'on' if args.get('enabled') else 'off'}",
        "pause_scheduler_job": f"paused the scheduler job {target} ({region})",
        "resume_scheduler_job": f"resumed the scheduler job {target} ({region})",
        "run_scheduler_job": f"ran the scheduler job {target} now ({region})",
        "publish_event": f"published one message to {target}",
    }.get(verb, verb)[:300]


def _only_args(args: dict, keys) -> None:
    extra = sorted(set(args) - set(keys))
    if extra:
        raise GcpRefused(f"{str(extra[0])[:40]}: not a field of this act")


def _actor(actor) -> str:
    return actor if isinstance(actor, str) and _ACTOR_RE.fullmatch(actor) else "unknown"


def load(path: str, businesses) -> dict:
    """The configuration file, or no companies when there is none."""
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return parse_config(handle.read(), businesses)


# ------------------------------------------------- the module's own interface

_DESK: GcpDesk | None = None


def install(desk: GcpDesk | None) -> None:
    """The desk this process uses; main() installs it at start."""
    global _DESK
    _DESK = desk


def desk() -> GcpDesk | None:
    return _DESK


def access_token(business: str, scopes: tuple = (CLOUD_PLATFORM,)) -> str:
    """An access token of the company's service account for the broker's own
    use (ticket 484's Pub/Sub pull: scopes ("https://www.googleapis.com/auth/pubsub",)).
    Raises GcpUnavailable with a reason."""
    if _DESK is None:
        raise GcpUnavailable("not_configured", "the broker has no Google Cloud configuration")
    return _DESK.access_token(business, tuple(scopes))


def act(business: str, verb: str, target: str = "", args: dict | None = None, actor: str = "broker", key: str = "") -> dict:
    """One act or typed read for the company (GcpDesk.act). Raises GcpRefused
    or GcpUnavailable."""
    if _DESK is None:
        raise GcpUnavailable("not_configured", "the broker has no Google Cloud configuration")
    return _DESK.act(business, verb, target, args, actor, key)
