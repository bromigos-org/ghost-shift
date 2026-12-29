"""A business's own admin system, read through the broker (example-org/control
docs/admin.md).

Some businesses expose their admin numbers over MCP (the Model Context
Protocol, streamable HTTP) behind an OAuth client-credentials login. The
broker holds the client's id and secret (files the lab's secret store
fills), mints short-lived tokens itself, and calls only the tools the
configuration names, with the arguments it fixes: a scheduled job cannot
choose a tool or an argument. Every answer is held to a shape the
configuration declares (counts, dates and allowlisted dimensions); an
answer with anything else in it, a free-text value that could be a person,
is refused whole, never trimmed. The schedule's observe job asks for the
results (`POST /v1/admin/read`, by its identity token) and hands them to the
model as a file.

BROKER_ADMIN_CONFIG (strict JSON):

    {"businesses": {"<name>": {
        "token_url": "https://admin.example/oauth/token",
        "mcp_url": "https://admin.example/mcp",
        "issuer": "https://admin.example",   # optional: the OAuth issuer; else the token endpoint's origin
        "auth": "basic" | "post",            # how the client authenticates at the token endpoint
        "scopes": ["marketing.view"],
        "queries": [{"name": "comment_trends", "tool": "get_comment_trends",
                     "arguments": {"days": 14},
                     "shape": {"keys": ["date", "count", "total", ...],
                               "dimensions": {"platform": ["instagram", "tiktok"]},
                               "max_items": 400}}]}}}

The credentials: BROKER_ADMIN_DIR/<business>/client_id and client_secret.

A business may hold more than one connection to its admin system (a second
service client with other scopes, for one tool): `connections` names each,
with its scopes (and `auth`), and a query says which it uses
(`"connection": "<name>"`; without it, the business's own). A named
connection's credentials are BROKER_ADMIN_DIR/<business>@<name>/client_id and
client_secret. Each connection logs in and opens its MCP session on its own;
one that cannot fails its own queries only.

The MCP client is the official SDK's (`mcp`, pinned in requirements.txt):
it asks for MCP 2026-07-28 (`server/discover`, stateless) and falls back
to the initialize handshake of the older revisions; every HTTP request it
makes goes through the desk's own `send` (no redirect followed, answers
capped at MAX_ANSWER_BYTES). The SDK is imported only when a session
opens. Before client credentials are sent, the token endpoint is held to
its issuer (RFC 8414 metadata; RFC 9207 `iss`), and a token is kept per
issuer: see `AdminDesk._issuer`. Everything else is the standard library.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

__all__ = ["AdminSite", "AdminQuery", "AdminConnection", "AdminPropose", "check_arguments", "AdminDesk", "AdminError", "AdminConfigError", "parse_admin_config", "check_shape",
           "tool_error_code", "tool_error_why", "MAX_TEXT_CHARS"]

# How many queries a business may list. A job reads only those it names
# (docs/admin.md, "Which reads a job gets"), so the list can be long.
MAX_QUERIES = 24
MAX_ANSWER_BYTES = 2 * 1024 * 1024
# The most unnamed fields' paths a read reports as dropped (check_shape).
MAX_DROPPED = 20
CALL_SECONDS = 15.0
# A login (the OAuth token, the MCP session's `initialize`) may wait this long:
# NORTHWIND's admin system took more than 15 seconds to answer the first request
# of a read at times (2026-11-30 to 12-02: the broker's TimeoutError 15 s after
# the job's tracker read, five times), and answered the next read in under a
# second. A login that times out is asked once more, within the read's deadline.
LOGIN_SECONDS = 30.0
# A tool's own call may take longer than a login: NORTHWIND's funnel_health reads
# its sources with 20-second timeouts of its own, so a call is given more than
# that, within the read's DEADLINE_SECONDS.
TOOL_CALL_SECONDS = 45.0
# A query may set its own limit (`seconds`), within these bounds.
QUERY_SECONDS_MIN, QUERY_SECONDS_MAX = 5, 120
DEADLINE_SECONDS = 90.0
# A job's read, all of it (logins, sessions and every call): its reads go
# READ_AT_ONCE at a time, each within its own limit, all within this.
READ_SECONDS = 150.0
READ_AT_ONCE = 4
TOKEN_RENEW_SHARE = 0.8
# How long an issuer's checked metadata is kept before it is read again.
ISSUER_SECONDS = 3600.0
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
_TOOL_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SCOPE_RE = re.compile(r"[a-z][a-z0-9_.:-]{0,63}")
_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_URL_RE = re.compile(r"(https://[A-Za-z0-9.-]{1,200}|http://(127\.0\.0\.1|localhost))(:[0-9]{1,5})?/[A-Za-z0-9._/-]{0,200}")
_VALUE_RE = re.compile(r"[A-Za-z0-9 _.:/-]{1,64}")
# A dimension's allowed value, fixed in the configuration: also "<3", the way an admin system
# shows a suppressed small count (k-anonymity) where a number would stand.
_DIM_RE = re.compile(r"[A-Za-z0-9 _.:/<>-]{1,64}")
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:?[0-9]{2})?)?")
_SECRET_RE = re.compile(r"[!-~]{8,512}")
# A field's `max` (its characters, or an integer's highest value): at most
# MAX_FIELD_MAX. An act's `string` field may declare more, up to
# MAX_TEXT_CHARS (acts.py: a whole draft's text, NORTHWIND's `doc`); every path
# such a value travels takes that much (docs/tools.md, "Large fields").
MAX_FIELD_MAX = 2000
MAX_TEXT_CHARS = 32000
# The code a product puts on a tool's own error (an MCP `isError` answer):
# NORTHWIND's `{error: "refused", ...detail, message}`, where the detail's own
# `error` (`invalid`, `forbidden_for_service`, `rate_limited`, `not_found`)
# comes after the spread and so is the `error` that stands. Held to this
# shape, else no code at all ("Something went wrong..." is a sentence).
_TOOL_CODE_RE = re.compile(r"[a-z_]{1,64}")


def tool_error_code(data) -> str:
    """The product's code on a tool's own error: its answer's `error`, when
    that is a short code; '' for anything else (a sentence, a number, none)."""
    code = data.get("error") if isinstance(data, dict) else None
    return code if isinstance(code, str) and _TOOL_CODE_RE.fullmatch(code) else ""


def tool_error_why(data) -> str:
    """`tool_error:<code>`, or `tool_error` when the answer holds no code of
    the safe shape: the reason a read, a proposal or an act gives."""
    code = tool_error_code(data)
    return f"tool_error:{code}" if code else "tool_error"


def tool_answer(result: dict):
    """An MCP tool's answer: its `structuredContent`, else its one text
    content as JSON; None when neither."""
    data = result.get("structuredContent")
    if data is None:
        texts = [c.get("text") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
        try:
            data = json.loads(texts[0]) if len(texts) == 1 else None
        except (ValueError, TypeError):
            data = None
    return data


class AdminConfigError(ValueError):
    pass


class AdminError(Exception):
    def __init__(self, reason: str, status: int = 0):
        super().__init__(reason)
        self.reason, self.status = reason, status


@dataclass(frozen=True)
class AdminQuery:
    name: str
    tool: str
    arguments: dict
    keys: frozenset
    dimensions: dict          # key -> frozenset of allowed values
    max_items: int
    types: dict = field(default_factory=dict)   # key -> {"type": own_text|id|url|drop|phrase, ...}
    connection: str = ""      # "" the business's own connection, else one of its `connections`
    # A page source (docs/pages.md): {"every", "about", "params": {argument: [allowed values]}},
    # or None when pages may not show it.
    page: dict | None = None
    # How it is read: `mcp` (a tool of the connection's MCP server), or `http`
    # (a GET of `path` on the connection's `api_url`, the endpoint a product's
    # command-line tool reads), the answer held to the same shape either way.
    via: str = "mcp"
    path: str = ""
    # How long its own call may take (`seconds`, QUERY_SECONDS_MIN to _MAX).
    seconds: float = TOOL_CALL_SECONDS
    # `any_job: true`: also read for an `admin-read` job that names no reads.
    # Left out, it is read only for a job that names it (fail closed: a new
    # query, money or sales, never reaches a job that did not ask for it).
    any_job: bool = False
    # `audience: owners`: read only for an owners-only job (docs/schedules.md,
    # "Owners only"), never for one whose digest members read, even if it
    # names it. Never with `any_job`.
    audience: str = "members"
    # `shape.unnamed: drop`: a field the shape does not name is taken out (its
    # path reported) instead of refusing the whole answer. Left out (`refuse`),
    # such a field refuses the answer: the canary for a tool that starts to
    # answer row by row or person by person.
    unnamed: str = "refuse"
    # `via: ga4` (a Google Analytics report, docs/admin.md "Google Analytics"):
    # {"dimensions", "metrics", "days", "limit"}, fixed by the lab; None otherwise.
    report: dict | None = None
    # `lead: true`: the business's lead may read it too, for a founder who asks
    # in their own chat with VECTOR (broker.py `LeadPort.admin_read`; decision
    # 20261203-000916). Counts only: never with `audience: owners`, a `page`,
    # or a field of the business's or its customers' words. Left out, the lead
    # never reads it.
    lead: bool = False
    # `about`: one plain sentence on what it reads, for the company's
    # capability card (capabilities.py); "" lets the card say it from the shape.
    about: str = ""


# The field types a read for the lead may not hold: words, not counts.
LEAD_REFUSED_TYPES = ("own_text", "phrase", "json_text")


@dataclass(frozen=True)
class AdminConnection:
    """A second service client of the same admin system: its scopes and how
    it authenticates. Its credentials are its own (see the module's doc).
    A connection may also be to another of the business's systems (its
    product's MCP server or API, for acts: acts.py): then it names its own
    `mcp_url`, `token_url` or `api_url`, and with `auth: token` it holds one
    bearer token (the file `token`) instead of a client id and secret."""
    scopes: tuple
    auth: str = "basic"
    mcp_url: str = ""
    token_url: str = ""
    api_url: str = ""
    issuer: str = ""
    # `auth: google`: a Google Analytics 4 property (its number), read as the
    # company's Google Cloud service account (gcp.py) with the read-only
    # analytics scope; no credential of its own.
    property: str = ""


@dataclass(frozen=True)
class AdminPropose:
    """The one proposing tool a business allows, and what its arguments may
    be: per field a type (string, integer, boolean), a length or a list of
    values, and whether it is required. Nothing else is ever sent."""
    tool: str
    per_day: int
    fields: dict              # name -> {"type", "max", "values", "required"}


@dataclass(frozen=True)
class AdminSite:
    token_url: str
    mcp_url: str
    auth: str
    scopes: tuple
    queries: tuple
    propose: AdminPropose | None = None
    # Customer-derived phrases (a `phrase` field: words commenters wrote,
    # k-anonymous upstream) pass only when this is on. Off: each is replaced
    # by an opaque id, stable within one read, so counts still line up.
    customer_phrases: bool = False
    connections: dict = field(default_factory=dict)   # name -> AdminConnection
    # The business's acts, budgets and switches (acts.py `ActsSite`), or None.
    acts: object = None
    # The OAuth issuer its token endpoint belongs to; "" means the token
    # endpoint's own origin (AdminDesk._issuer).
    issuer: str = ""


def _only(data: dict, keys, where: str) -> None:
    extra = sorted(set(data) - set(keys))
    if extra:
        raise AdminConfigError(f"unknown key(s) in {where}: {', '.join(extra)}")


def _fixed(value, depth: int = 0) -> bool:
    """A fixed argument: numbers, booleans, short plain strings, lists and
    objects of them; nothing a job could fill."""
    if depth > 3:
        return False
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(_VALUE_RE.fullmatch(value))
    if isinstance(value, list):
        return len(value) <= 20 and all(_fixed(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return len(value) <= 20 and all(isinstance(k, str) and _KEY_RE.fullmatch(k) and _fixed(v, depth + 1) for k, v in value.items())
    return False


def parse_admin_config(text: str, businesses) -> dict:
    """{business: AdminSite}, strictly."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise AdminConfigError("the admin configuration is not JSON") from error
    if not isinstance(data, dict):
        raise AdminConfigError("the admin configuration is an object")
    _only(data, ("businesses",), "the admin configuration")
    raw = data.get("businesses")
    if not isinstance(raw, dict):
        raise AdminConfigError("`businesses` maps a business to its admin system")
    sites = {}
    for name, entry in raw.items():
        where = f"businesses.{name}"
        if name not in businesses:
            raise AdminConfigError(f"`{where}` is not a business of the broker's configuration")
        if not isinstance(entry, dict):
            raise AdminConfigError(f"`{where}` is an object")
        _only(entry, ("token_url", "mcp_url", "issuer", "auth", "scopes", "queries", "propose", "customer_phrases", "connections", *ACT_KEYS), where)
        if "issuer" in entry and not _issuer_ok(entry["issuer"]):
            raise AdminConfigError(f"`{where}.issuer` is the OAuth issuer's https address")
        connections = _connections(entry.get("connections", {}), f"{where}.connections")
        if not isinstance(entry.get("customer_phrases", False), bool):
            raise AdminConfigError(f"`{where}.customer_phrases` is true or false")
        for key in ("token_url", "mcp_url"):
            if not isinstance(entry.get(key), str) or not _URL_RE.fullmatch(entry[key]):
                raise AdminConfigError(f"`{where}.{key}` is an https address")
        if entry.get("auth", "basic") not in ("basic", "post"):
            raise AdminConfigError(f"`{where}.auth` is basic or post")
        scopes = entry.get("scopes", [])
        if not isinstance(scopes, list) or not all(isinstance(s, str) and _SCOPE_RE.fullmatch(s) for s in scopes):
            raise AdminConfigError(f"`{where}.scopes` is a list of scope names")
        queries = entry.get("queries", [] if "acts" in entry else None)
        if not isinstance(queries, list) or not (0 if "acts" in entry else 1) <= len(queries) <= MAX_QUERIES:
            many = f" ({len(queries)} listed)" if isinstance(queries, list) else ""
            raise AdminConfigError(f"`{where}.queries` names 1 to {MAX_QUERIES} queries (or none, for a business with acts only){many}")
        made, seen = [], set()
        # Each Google Analytics report by its query's name (ga4_query), set on its query below.
        reports = {}
        for number, query in enumerate(queries):
            qwhere = f"{where}.queries[{number}]"
            if isinstance(query, dict) and query.get("via") == "ga4":
                # A Google Analytics report: its tool and its shape follow from the report (ga4_query).
                query, reports[str(query.get("name"))] = ga4_query(query, connections, qwhere)
            if not isinstance(query, dict):
                raise AdminConfigError(f"`{qwhere}` is an object")
            _only(query, ("name", "tool", "arguments", "shape", "connection", "page", "via", "path", "seconds", "any_job", "audience", "lead",
                           "about"), qwhere)
            seconds, any_job = query.get("seconds", TOOL_CALL_SECONDS), query.get("any_job", False)
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not QUERY_SECONDS_MIN <= seconds <= QUERY_SECONDS_MAX:
                raise AdminConfigError(f"`{qwhere}.seconds` is {QUERY_SECONDS_MIN} to {QUERY_SECONDS_MAX}: how long its call may take")
            if not isinstance(any_job, bool):
                raise AdminConfigError(f"`{qwhere}.any_job` is true or false: whether a job that names no reads gets it")
            audience = query.get("audience", "members")
            if audience not in ("members", "owners") or (audience == "owners" and any_job):
                raise AdminConfigError(f"`{qwhere}.audience` is members or owners (an owners-only read is never `any_job`)")
            connection = query.get("connection", "")
            if connection != "" and connection not in connections:
                raise AdminConfigError(f"`{qwhere}.connection` is one of `{where}.connections`")
            qname, tool, arguments, shape = query.get("name"), query.get("tool"), query.get("arguments", {}), query.get("shape")
            if not isinstance(qname, str) or not _NAME_RE.fullmatch(qname) or qname in seen:
                raise AdminConfigError(f"`{qwhere}.name` is a unique short name")
            if not isinstance(tool, str) or not _TOOL_RE.fullmatch(tool):
                raise AdminConfigError(f"`{qwhere}.tool` is a tool's name")
            if not isinstance(arguments, dict) or not _fixed(arguments):
                raise AdminConfigError(f"`{qwhere}.arguments` holds fixed values only")
            if not isinstance(shape, dict):
                raise AdminConfigError(f"`{qwhere}.shape` says what the answer may hold")
            _only(shape, ("keys", "dimensions", "max_items", "types", "unnamed"), f"{qwhere}.shape")
            unnamed = shape.get("unnamed", "refuse")
            if unnamed not in ("refuse", "drop"):
                raise AdminConfigError(f"`{qwhere}.shape.unnamed` is refuse (the default) or drop")
            keys, dimensions, most = shape.get("keys", []), shape.get("dimensions", {}), shape.get("max_items", 500)
            types = _types(shape.get("types", {}), f"{qwhere}.shape.types")
            if not isinstance(keys, list) or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) for k in keys):
                raise AdminConfigError(f"`{qwhere}.shape.keys` is a list of field names")
            if not isinstance(dimensions, dict) or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) and isinstance(v, list) and v
                                                           and all(isinstance(x, str) and _DIM_RE.fullmatch(x) for x in v)
                                                           for k, v in dimensions.items()):
                raise AdminConfigError(f"`{qwhere}.shape.dimensions` maps a field to its allowed values")
            if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= 5000:
                raise AdminConfigError(f"`{qwhere}.shape.max_items` is 1 to 5000")
            via, path = query.get("via", "mcp"), query.get("path", "")
            if via not in ("mcp", "http", "ga4") or (via == "http") != bool(path):
                raise AdminConfigError(f"`{qwhere}.via` is mcp, http with a `path`, or ga4 with a `report`")
            if via != "ga4" and connection and connections[connection].auth == "google":
                raise AdminConfigError(f"`{qwhere}`: a Google Analytics connection is for `via: ga4` reads alone")
            if via == "http" and (not connection or not connections[connection].api_url or not isinstance(path, str)
                                  or not re.fullmatch(r"/[A-Za-z0-9/_.-]{1,200}", path) or ".." in path):
                raise AdminConfigError(f"`{qwhere}`: an http read names a connection with an `api_url` and a plain `path`")
            lead = query.get("lead", False)
            if not isinstance(lead, bool):
                raise AdminConfigError(f"`{qwhere}.lead` is true or false: whether the business's lead may read it")
            if lead and (audience == "owners" or query.get("page") is not None
                         or any(spec.get("type") in LEAD_REFUSED_TYPES for spec in types.values())):
                raise AdminConfigError(f"`{qwhere}.lead`: a read for the lead is counts only: never `audience: owners`, a `page`, "
                                       f"or a field typed {', '.join(LEAD_REFUSED_TYPES)}")
            about = query.get("about", "")
            if not isinstance(about, str) or len(about) > 200 or not re.fullmatch(r"[^\x00-\x1f\x7f]*", about):
                raise AdminConfigError(f"`{qwhere}.about` is one plain sentence of at most 200 characters: what the read reads")
            seen.add(qname)
            page = _page(query.get("page"), arguments, types, f"{qwhere}.page")
            made.append(AdminQuery(qname, tool, arguments, frozenset(keys), {k: frozenset(v) for k, v in dimensions.items()}, most, types, connection,
                                   page, via, path, float(seconds), any_job, audience, unnamed=unnamed, lead=lead, about=about))
        propose = _propose(entry.get("propose"), f"{where}.propose", {q.tool for q in made})
        acts = None
        if any(key in entry for key in ACT_KEYS):
            from acts import parse_acts  # beside this file; it builds on this module
            acts = parse_acts(entry, where, connections, {q.tool for q in made} | ({propose.tool} if propose else set()))
            for act in acts.acts.values():
                if act.connection and connections.get(act.connection) is not None and connections[act.connection].auth == "google":
                    raise AdminConfigError(f"`{where}.acts`: {act.name} names a Google Analytics connection, which is read-only")
        if reports:
            from dataclasses import replace
            made = [replace(q, report=reports[q.name]) if q.name in reports else q for q in made]
        sites[name] = AdminSite(entry["token_url"], entry["mcp_url"], entry.get("auth", "basic"), tuple(scopes), tuple(made),
                                propose, entry.get("customer_phrases", False), connections, acts, entry.get("issuer", ""))
    return sites


# ------------------------------------------------------------- Google Analytics
# A `via: ga4` read (docs/admin.md, "Google Analytics"): one report of the
# Google Analytics Data API, its dimensions, metrics and days fixed by the lab,
# read as the company's Google Cloud service account (gcp.py), which the
# property lists as a Viewer, with the read-only analytics scope. No free-form
# query: a job names the report, never a dimension or a metric.
GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
GA4_URL = "https://analyticsdata.googleapis.com/v1beta/properties/{property}:runReport"
GA4_TOOL = "ga4_run_report"
# Standard dimensions and metrics only: a name with a colon is a custom one
# (`customUser:...`, `customEvent:...`), which can hold anything a site sends,
# a person's id included: never.
_GA4_NAME_RE = re.compile(r"[a-z][A-Za-z0-9]{1,47}")
GA4_MAX_DIMENSIONS, GA4_MAX_METRICS, GA4_MAX_DAYS, GA4_MAX_ROWS = 4, 8, 90, 1000
# The counts of people (and of visits, each one person's): a row where any of
# them is below the floor is dropped inside the broker, so no single visitor
# can be picked out. A report holds at least one.
GA4_PEOPLE = frozenset({"activeUsers", "totalUsers", "newUsers", "active1DayUsers", "active7DayUsers", "active28DayUsers", "sessions",
                        "engagedSessions", "purchasers", "firstTimePurchasers", "totalPurchasers", "returningUsers"})
GA4_FLOOR = 3
# The answer's own keys, beside the report's dimensions and metrics.
GA4_KEYS = ("days", "rows", "row_count", "dropped_rows")
_GA4_DATE_RE = re.compile(r"(20[0-9]{2})([01][0-9])([0-3][0-9])")


def ga4_query(query: dict, connections: dict, where: str) -> tuple:
    """(the query, its report): a `via: ga4` read as an ordinary query, with
    its tool, no arguments, and the shape its report allows (each dimension a
    line of the business's own text, a date as a date, every metric a
    number). Raises AdminConfigError."""
    for key in ("tool", "arguments", "shape", "path"):
        if key in query:
            raise AdminConfigError(f"`{where}`: a Google Analytics report sets no `{key}`: its `report` says it all")
    connection = query.get("connection", "")
    if connection not in connections or connections[connection].auth != "google":
        raise AdminConfigError(f"`{where}.connection` names a Google Analytics connection ({{\"auth\": \"google\", \"property\"}})")
    report = query.get("report")
    if not isinstance(report, dict):
        raise AdminConfigError(f"`{where}.report` is {{dimensions, metrics, days, limit}}")
    _only(report, ("dimensions", "metrics", "days", "limit"), f"{where}.report")
    dimensions, metrics = report.get("dimensions", []), report.get("metrics")
    for key, names, most in (("dimensions", dimensions, GA4_MAX_DIMENSIONS), ("metrics", metrics, GA4_MAX_METRICS)):
        if (not isinstance(names, list) or not (0 if key == "dimensions" else 1) <= len(names) <= most or len(set(names)) != len(names)
                or not all(isinstance(n, str) and _GA4_NAME_RE.fullmatch(n) for n in names)):
            raise AdminConfigError(f"`{where}.report.{key}` is a list of at most {most} standard Google Analytics names (no custom ones)")
    if set(dimensions) & set(metrics) or set(dimensions + metrics) & set(GA4_KEYS):
        raise AdminConfigError(f"`{where}.report`: a name is a dimension or a metric, once, and none of {', '.join(GA4_KEYS)}")
    if not set(metrics) & GA4_PEOPLE:
        raise AdminConfigError(f"`{where}.report.metrics` holds a count of people ({', '.join(sorted(GA4_PEOPLE)[:4])}, ...): "
                               f"rows counting fewer than {GA4_FLOOR} are dropped by it")
    days, limit = report.get("days", 28), report.get("limit", 100)
    for key, value, high in (("days", days, GA4_MAX_DAYS), ("limit", limit, GA4_MAX_ROWS)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
            raise AdminConfigError(f"`{where}.report.{key}` is a whole number from 1 to {high}")
    types = {d: {"type": "own_text", "max": 200} for d in dimensions if d != "date"}
    shape = {"keys": list(GA4_KEYS) + list(dimensions) + list(metrics), "max_items": limit,
             **({"types": types} if types else {})}
    out = {k: v for k, v in query.items() if k != "report"}
    out.update(tool=GA4_TOOL, arguments={}, shape=shape, via="ga4")
    return out, {"dimensions": list(dimensions), "metrics": list(metrics), "days": days, "limit": limit}


def ga4_rows(answer: dict, report: dict) -> tuple:
    """(rows, dropped) of a runReport answer: each row as {dimension: value,
    metric: number}, dates as YYYY-MM-DD; a row where any count of people is
    below GA4_FLOOR is dropped (counted, never kept); a row of another shape
    is dropped too."""
    dims, metrics = report["dimensions"], report["metrics"]
    heads = [h.get("name") for h in answer.get("dimensionHeaders") or [] if isinstance(h, dict)]
    mheads = [h.get("name") for h in answer.get("metricHeaders") or [] if isinstance(h, dict)]
    if (answer.get("rows") and (heads != dims or mheads != metrics)):
        raise AdminError("ga4_headers")
    rows, dropped = [], 0
    for row in answer.get("rows") or []:
        values = [v.get("value") for v in (row.get("dimensionValues") or []) if isinstance(v, dict)] if isinstance(row, dict) else []
        numbers = [v.get("value") for v in (row.get("metricValues") or []) if isinstance(v, dict)] if isinstance(row, dict) else []
        if len(values) != len(dims) or len(numbers) != len(metrics) or not all(isinstance(v, str) for v in values + numbers):
            dropped += 1
            continue
        out = {}
        try:
            for name, text in zip(metrics, numbers):
                number = float(text)
                out[name] = int(number) if number.is_integer() else round(number, 4)
        except ValueError:
            dropped += 1
            continue
        if any(out[name] < GA4_FLOOR for name in metrics if name in GA4_PEOPLE):
            dropped += 1
            continue
        for name, text in zip(dims, values):
            day = _GA4_DATE_RE.fullmatch(text) if name == "date" else None
            out[name] = f"{day.group(1)}-{day.group(2)}-{day.group(3)}" if day else text
        rows.append(out)
    return rows, dropped


def _page(raw, arguments: dict, types: dict, where: str) -> dict | None:
    """A query pages may show (docs/pages.md): how often it is read for
    them, a line about it, and the arguments a page may choose, each among
    listed plain values (one of them the query's own fixed value). A query
    whose answer may carry customers' phrases is never a page source."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AdminConfigError(f"`{where}` is an object")
    _only(raw, ("every", "about", "params", "audience", "min_group", "counts"), where)
    # Who may see its answers (a page for members, or for owners only), and
    # the smallest group a count may describe: a count of one is a person, so
    # counts below `min_group` in the `counts` fields go out as "<k".
    # Both fail closed when left out (a setting written before they existed
    # still starts the broker): no audience is owners only, and a source with
    # no smallest group is never read for a page.
    if raw.get("audience", "owners") not in ("members", "owners"):
        raise AdminConfigError(f"`{where}.audience` is members or owners: who may see what it answers")
    min_group = raw.get("min_group")
    if min_group is not None and (isinstance(min_group, bool) or not isinstance(min_group, int) or not 0 <= min_group <= 100):
        raise AdminConfigError(f"`{where}.min_group` is 0 to 100: the smallest group a count may describe")
    counts = raw.get("counts", [])
    if not isinstance(counts, list) or len(counts) > 40 or not all(isinstance(k, str) and _KEY_RE.fullmatch(k) for k in counts):
        raise AdminConfigError(f"`{where}.counts` lists the answer's count fields")
    if (min_group or 0) > 1 and not counts:
        raise AdminConfigError(f"`{where}.counts` names the fields `min_group` holds")
    every = raw.get("every", PAGE_EVERY)
    if isinstance(every, bool) or not isinstance(every, int) or not 60 <= every <= 86400:
        raise AdminConfigError(f"`{where}.every` is 60 to 86400 seconds")
    about = raw.get("about", "")
    if not isinstance(about, str) or len(about) > 200 or not re.fullmatch(r"[^\x00-\x1f\x7f]*", about):
        raise AdminConfigError(f"`{where}.about` is one line of at most 200 characters")
    params = raw.get("params", {})
    if not isinstance(params, dict) or len(params) > 6:
        raise AdminConfigError(f"`{where}.params` maps at most six of the query's arguments to their allowed values")
    for name, values in params.items():
        if name not in arguments:
            raise AdminConfigError(f"`{where}.params.{name}` is one of the query's own arguments")
        if (not isinstance(values, list) or not 1 <= len(values) <= 12 or arguments[name] not in values
                or not all((isinstance(v, int) and not isinstance(v, bool) and abs(v) <= 10 ** 9)
                           or (isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,40}", v)) or isinstance(v, bool) for v in values)):
            raise AdminConfigError(f"`{where}.params.{name}` lists 1 to 12 plain values, the fixed one among them")
    if any(spec.get("type") == "phrase" for spec in types.values()):
        raise AdminConfigError(f"`{where}`: a query with customers' phrases is never a page source")
    if any(spec.get("type") == "json_text" for spec in types.values()):
        raise AdminConfigError(f"`{where}`: a query with a whole document (json_text) is never a page source")
    return {"every": every, "about": about, "params": {k: list(v) for k, v in params.items()}, "audience": raw.get("audience", "owners"), "min_group": min_group,
            "counts": list(counts)}


def suppress_small(data, counts: list, min_group: int):
    """Counts below the smallest group, in the named fields, become "<k"
    (zero stays zero): an aggregate over one or two people is those people."""
    if min_group <= 1 or not counts:
        return data
    marker = f"<{min_group}"

    def walk(node):
        if isinstance(node, dict):
            return {k: (marker if k in counts and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < min_group else walk(v))
                    for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(data)


def source_name(site: AdminSite, query: AdminQuery) -> str:
    """A query's name as a page source: `admin.<name>` on the business's own
    admin system (its client or a second client of it), `<connection>.<name>`
    on another system the business connected (its own MCP server or API)."""
    connection = site.connections.get(query.connection) if query.connection else None
    if connection is not None and (connection.mcp_url or connection.api_url or connection.auth == "google"):
        return f"{query.connection}.{query.name}"
    return f"admin.{query.name}"


# How often a page source is read by default, and how many page reads a
# business may make in a day (docs/pages.md).
PAGE_EVERY = 300
PAGE_READS_PER_DAY = 2000


# A business's acts (acts.py, docs/tools.md): what it may make through its own
# product, the budgets, and the switches. Parsed by acts.py.
ACT_KEYS = ("acts", "budgets", "caps", "acts_switch", "connection_switches", "outward_switch", "outward_connections", "writer_families", "time_zone",
            "verb_grants")


def _connections(raw, where: str) -> dict:
    """{name: AdminConnection}, strictly: each a short name, with its scopes
    and optionally `auth` (basic, post, or token: one bearer token, no
    scopes), and its own `mcp_url`, `token_url` or `api_url`."""
    if not isinstance(raw, dict) or len(raw) > 4:
        raise AdminConfigError(f"`{where}` maps at most 4 names to {{scopes, auth}}")
    out = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or not isinstance(entry, dict):
            raise AdminConfigError(f"`{where}.{name}` is a short name and an object")
        _only(entry, ("scopes", "auth", "mcp_url", "token_url", "api_url", "issuer", "property"), f"{where}.{name}")
        if "issuer" in entry and not _issuer_ok(entry["issuer"]):
            raise AdminConfigError(f"`{where}.{name}.issuer` is the OAuth issuer's https address")
        auth = entry.get("auth", "basic")
        if auth not in ("basic", "post", "token", "google"):
            raise AdminConfigError(f"`{where}.{name}.auth` is basic, post, token or google")
        if auth == "google" or "property" in entry:
            # A Google Analytics property: its number, and nothing else (no scopes, no address, no credential).
            if auth != "google" or set(entry) - {"auth", "property"} or not isinstance(entry.get("property"), str) \
                    or not re.fullmatch(r"[1-9][0-9]{4,19}", entry["property"]):
                raise AdminConfigError(f"`{where}.{name}`: a Google Analytics connection is {{\"auth\": \"google\", \"property\": \"<its number>\"}}")
            out[name] = AdminConnection((), "google", property=entry["property"])
            continue
        scopes = entry.get("scopes", [] if auth == "token" else None)
        if not isinstance(scopes, list) or (not scopes and auth != "token") or not all(isinstance(x, str) and _SCOPE_RE.fullmatch(x) for x in scopes):
            raise AdminConfigError(f"`{where}.{name}.scopes` is a list of scope names")
        for key in ("mcp_url", "token_url", "api_url"):
            if key in entry and (not isinstance(entry[key], str) or not (_URL_RE.fullmatch(entry[key]) or (key == "api_url" and _URL_RE.fullmatch(entry[key] + "/")))):
                raise AdminConfigError(f"`{where}.{name}.{key}` is an https address")
        out[name] = AdminConnection(tuple(scopes), auth, entry.get("mcp_url", ""), entry.get("token_url", ""), entry.get("api_url", ""),
                                    entry.get("issuer", ""))
    return out


FIELD_TYPES = ("own_text", "id", "url", "drop", "phrase", "json_text")
# A `json_text` field's `max`: the business's own document (a draft's body as
# a JSON object), kept as its compact JSON text, at most this long.
MAX_JSON_TEXT_CHARS = 200000
# The most paths an answer reports as too long (check_shape `too_long`).
MAX_TOO_LONG = 20
_ID_RE = re.compile(r"[0-9]{1,30}(_[0-9]{1,30})?|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# An id field may declare its system's prefix or prefixes (`"prefix": "a_"`,
# or a list): then an id is also one of them and an opaque body.
#  - With `length` (6 to 64), the body is exactly that many characters of
#    `alphabet` (`base64url`, the default: letters, digits, `_` and `-`;
#    `alnum`; `hex`): `a_AbCdEfGhIjKlMnOp`, whether or not it holds a digit.
#    The system's own fixed length is what keeps a word or a name out.
#  - Without it, 6 to 64 base64url characters with at least one digit
#    (`ast_8f3kq2`), never a word or a name (`ast_JaneDoe`).
_ID_PREFIX_RE = re.compile(r"[a-z][a-z0-9]{0,15}_")
_PREFIXED_BODY_RE = re.compile(r"[A-Za-z0-9_-]{6,64}")
ID_ALPHABETS = {"base64url": "A-Za-z0-9_-", "alnum": "A-Za-z0-9", "hex": "0-9a-f"}


def id_ok(value, prefix=None) -> bool:
    """An id: digits, digits_digits or a UUID; or, when the field declares a
    prefix (_prefix: {prefixes, length, alphabet}, or one prefix as a
    string), one of them and an opaque body as declared."""
    if not isinstance(value, str):
        return False
    if _ID_RE.fullmatch(value):
        return True
    if not prefix:
        return False
    if isinstance(prefix, str):
        prefix = {"prefixes": (prefix,), "length": 0, "alphabet": "base64url"}
    for start in prefix["prefixes"]:
        if not value.startswith(start):
            continue
        body = value[len(start):]
        if prefix["length"]:
            if re.fullmatch(f"[{ID_ALPHABETS[prefix['alphabet']]}]{{{prefix['length']}}}", body):
                return True
        elif _PREFIXED_BODY_RE.fullmatch(body) and any(c.isdigit() for c in body):
            return True
    return False


def _prefix(spec: dict, kind: str, where: str):
    """An id field's declared prefixes, `length` and `alphabet`
    ({prefixes, length, alphabet}), or "" for none."""
    prefix, length, alphabet = spec.get("prefix", ""), spec.get("length"), spec.get("alphabet")
    if not prefix:
        if length is not None or alphabet is not None:
            raise AdminConfigError(f"`{where}`: `length` and `alphabet` come with a `prefix`")
        return ""
    prefixes = [prefix] if isinstance(prefix, str) else prefix
    if (kind != "id" or not isinstance(prefixes, list) or not 1 <= len(prefixes) <= 12 or len(set(map(str, prefixes))) != len(prefixes)
            or not all(isinstance(p, str) and _ID_PREFIX_RE.fullmatch(p) for p in prefixes)):
        raise AdminConfigError(f"`{where}.prefix` is for an id: a short lowercase prefix ending in `_` (`a_`), or a list of up to 12")
    if length is not None and (isinstance(length, bool) or not isinstance(length, int) or not 6 <= length <= 64):
        raise AdminConfigError(f"`{where}.length` is 6 to 64: the exact length of the id after its prefix")
    if alphabet is not None and (length is None or alphabet not in ID_ALPHABETS):
        raise AdminConfigError(f"`{where}.alphabet` is one of {', '.join(ID_ALPHABETS)}, with `length`")
    return {"prefixes": tuple(prefixes), "length": length or 0, "alphabet": alphabet or "base64url"}
_HOST_RE = re.compile(r"[a-z0-9.-]{1,200}")
_PHRASE_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)?(?: [^\W_]+(?:'[^\W_]+)?){0,2}|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]{1,8}")


def _types(raw, where: str, text_max: int = MAX_FIELD_MAX) -> dict:
    """A shape's typed fields: `own_text` (the business's own words: one
    line, at most `max` characters), `id` (digits, digits_digits or a
    UUID; or with `prefix`, that prefix and an opaque body: id_ok), `url` (https, on one of `hosts` when listed), `drop` (removed
    from the answer before it leaves the broker), `phrase` (words customers
    wrote, k-anonymous upstream: see AdminSite.customer_phrases; with `k` and
    `k_field`, a row holding that field must count at least `k` people),
    `json_text` (the business's own document, any JSON at that key, kept as
    its compact JSON text of at most `max` characters, 1 to
    MAX_JSON_TEXT_CHARS, `max` required; nothing inside it is checked, and a
    longer one becomes null: check_shape `too_long`)."""
    if not isinstance(raw, dict):
        raise AdminConfigError(f"`{where}` maps a field to its type")
    out = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not _KEY_RE.fullmatch(name) or not isinstance(spec, dict) or spec.get("type") not in FIELD_TYPES:
            raise AdminConfigError(f"`{where}.{name}` is {{\"type\": one of {', '.join(FIELD_TYPES)}}}")
        _only(spec, ("type", "max", "hosts", "k", "k_field", "prefix", "length", "alphabet"), f"{where}.{name}")
        most, hosts, k, k_field = spec.get("max", 200), spec.get("hosts", []), spec.get("k", 3), spec.get("k_field", "")
        ceiling = text_max if spec["type"] == "own_text" else MAX_JSON_TEXT_CHARS if spec["type"] == "json_text" else MAX_FIELD_MAX
        if spec["type"] == "json_text" and "max" not in spec:
            raise AdminConfigError(f"`{where}.{name}.max` is required for json_text: the most characters its JSON text may hold "
                                   f"(1 to {MAX_JSON_TEXT_CHARS})")
        if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= ceiling:
            raise AdminConfigError(f"`{where}.{name}.max` is 1 to {ceiling}")
        if not isinstance(hosts, list) or not all(isinstance(h, str) and _HOST_RE.fullmatch(h) for h in hosts):
            raise AdminConfigError(f"`{where}.{name}.hosts` is a list of host names")
        if isinstance(k, bool) or not isinstance(k, int) or not 2 <= k <= 100 or not isinstance(k_field, str) or (k_field and not _KEY_RE.fullmatch(k_field)):
            raise AdminConfigError(f"`{where}.{name}`: `k` 2 to 100, `k_field` a field name")
        out[name] = {"type": spec["type"], "max": most, "hosts": tuple(hosts), "k": k, "k_field": k_field,
                     "prefix": _prefix(spec, spec["type"], f"{where}.{name}")}
    return out


def _propose(raw, where: str, read_tools: set, string_max: int = MAX_FIELD_MAX, files: bool = False) -> AdminPropose | None:
    """The proposing tool's fields (or an act's: acts.py, with `string_max`
    up to MAX_TEXT_CHARS for its `string` fields, and `files` for its
    `base64` fields)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AdminConfigError(f"`{where}` is an object")
    _only(raw, ("tool", "per_day", "fields"), where)
    tool, per_day, fields = raw.get("tool"), raw.get("per_day", 5), raw.get("fields")
    if not isinstance(tool, str) or not _TOOL_RE.fullmatch(tool) or tool in read_tools:
        raise AdminConfigError(f"`{where}.tool` is a tool's name, not one of the reading queries'")
    if isinstance(per_day, bool) or not isinstance(per_day, int) or not 1 <= per_day <= 20:
        raise AdminConfigError(f"`{where}.per_day` is 1 to 20")
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 20:
        raise AdminConfigError(f"`{where}.fields` names 1 to 20 fields")
    made = {}
    for name, spec in fields.items():
        if not isinstance(name, str) or not _KEY_RE.fullmatch(name) or not isinstance(spec, dict):
            raise AdminConfigError(f"`{where}.fields` maps a field name to its spec")
        fwhere = f"{where}.fields.{name}"
        _only(spec, ("type", "max", "min", "values", "required", "max_items", "contains", "hosts", "prefix", "length", "alphabet",
                     "min_ahead_hours", "max_ahead_days", "max_bytes", "pattern"), fwhere)
        kind, most, values, required = spec.get("type"), spec.get("max", 200), spec.get("values"), spec.get("required", False)
        max_items, contains, hosts = spec.get("max_items", 20), spec.get("contains", ""), spec.get("hosts", [])
        kinds = FIELD_KINDS if files else tuple(k for k in FIELD_KINDS if k != "base64")
        if kind not in kinds or not isinstance(required, bool):
            raise AdminConfigError(f"`{fwhere}`: type {', '.join(kinds[:-1])} or {kinds[-1]}; required true or false")
        if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 100 or not isinstance(contains, str) or len(contains) > 40:
            raise AdminConfigError(f"`{fwhere}`: `max_items` 1 to 100, `contains` a short text")
        if not isinstance(hosts, list) or not all(isinstance(h, str) and _HOST_RE.fullmatch(h) for h in hosts):
            raise AdminConfigError(f"`{fwhere}.hosts` is a list of host names")
        ceiling = string_max if kind == "string" else MAX_FIELD_MAX
        if isinstance(most, bool) or not isinstance(most, int) or not 1 <= most <= ceiling:
            more = f" (an act's string field: 1 to {string_max})" if string_max > MAX_FIELD_MAX else ""
            raise AdminConfigError(f"`{fwhere}.max` is 1 to {MAX_FIELD_MAX}{more}")
        if values is not None and (not isinstance(values, list) or not values or not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in values)):
            raise AdminConfigError(f"`{fwhere}.values` is a list of allowed values")
        least = spec.get("min")
        if least is not None and (kind != "string" or isinstance(least, bool) or not isinstance(least, int) or not 1 <= least <= most):
            raise AdminConfigError(f"`{fwhere}.min` is for a string: its fewest characters, 1 to its `max` ({most})")
        ahead, latest = spec.get("min_ahead_hours"), spec.get("max_ahead_days")
        if kind != "time" and (ahead is not None or latest is not None):
            raise AdminConfigError(f"`{fwhere}`: `min_ahead_hours` and `max_ahead_days` are for a field of type time")
        if ahead is not None and (isinstance(ahead, bool) or not isinstance(ahead, int) or not 0 <= ahead <= MAX_AHEAD_HOURS):
            raise AdminConfigError(f"`{fwhere}.min_ahead_hours` is 0 to {MAX_AHEAD_HOURS}: how many hours ahead the time must be at least")
        if latest is not None and (isinstance(latest, bool) or not isinstance(latest, int) or not 1 <= latest <= MAX_AHEAD_DAYS
                                   or latest * 24 < (ahead or 0)):
            raise AdminConfigError(f"`{fwhere}.max_ahead_days` is 1 to {MAX_AHEAD_DAYS}, and no sooner than `min_ahead_hours`")
        pattern = spec.get("pattern")
        if pattern is not None:
            # A string's whole value, held to the business's own shape (NORTHWIND's lifecycle keys: ^[a-z][a-z0-9_]{2,62}$).
            if kind != "string" or not isinstance(pattern, str) or not 2 <= len(pattern) <= MAX_PATTERN or not pattern.startswith("^") \
                    or not pattern.endswith("$"):
                raise AdminConfigError(f"`{fwhere}.pattern` is for a string: one regular expression from ^ to $, at most {MAX_PATTERN} characters")
            try:
                pattern = re.compile(pattern)
            except re.error:
                raise AdminConfigError(f"`{fwhere}.pattern` is not a regular expression") from None
        size = spec.get("max_bytes")
        if (kind == "base64") != (size is not None):
            raise AdminConfigError(f"`{fwhere}.max_bytes` comes with type base64, and a base64 field has one")
        if size is not None and (isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_BASE64_BYTES):
            raise AdminConfigError(f"`{fwhere}.max_bytes` is 1 to {MAX_BASE64_BYTES}: the most bytes the decoded file may hold")
        if kind == "base64" and values is not None and not all(isinstance(v, str) and re.fullmatch(r"[a-z]+/[a-z0-9.+-]{1,64}", v) for v in values):
            raise AdminConfigError(f"`{fwhere}.values` of a base64 field lists media types (image/png): a file then comes as data:<type>;base64,...")
        made[name] = {"type": kind, "max": most, "values": tuple(values) if values else None, "required": required, "max_items": max_items,
                      "contains": contains, "hosts": tuple(hosts), "prefix": _prefix(spec, kind, fwhere), "min": least,
                      "min_ahead_hours": (ahead or 0) if kind == "time" else None, "max_ahead_days": latest, "max_bytes": size, "pattern": pattern}
    return AdminPropose(tool, per_day, made)


# A field's types. `time`: an ISO 8601 moment with its offset (or Z), never a
# naive one; `base64`: a file, standard base64 with its padding (acts only).
FIELD_KINDS = ("string", "integer", "boolean", "string_list", "url", "id", "time", "base64")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})")
_BASE64_RE = re.compile(r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")
_BASE64URL_RE = re.compile(r"(?:[A-Za-z0-9_-]{4})*(?:[A-Za-z0-9_-]{2}(?:==)?|[A-Za-z0-9_-]{3}=?)?")
_DATA_URL_RE = re.compile(r"data:([a-z]+/[a-z0-9.+-]{1,64});base64,")
MAX_AHEAD_HOURS = 720
MAX_AHEAD_DAYS = 365
# A `base64` field's `max_bytes`: at most 25 MiB decoded (about 33.4 MiB as
# base64). broker.py's ghost act route takes a body that large only when a
# business's configuration has such a field (docs/tools.md, "Times and files").
MAX_BASE64_BYTES = 26214400
# A string field's `pattern`: one regular expression the whole value must match, from ^ to $.
MAX_PATTERN = 200


def moment(value) -> float | None:
    """A `time` field's value as a moment (seconds since the epoch), or None
    when it is not an ISO 8601 time with its offset or Z."""
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value).timestamp()
    except ValueError:
        return None


def base64_size(value, mimes=None) -> int | None:
    """How many bytes a `base64` field's value decodes to, or None when it is
    not a file of the accepted forms: standard base64 with its padding, or
    base64url (`-` and `_`, padding optional), never the two alphabets mixed,
    no whitespace or line breaks; either one optionally after a
    `data:<mime>;base64,` prefix. With `mimes` (the field's `values`), the
    prefix is required and its type must be one of them."""
    if not isinstance(value, str):
        return None
    found = _DATA_URL_RE.match(value)
    if found:
        if mimes and found.group(1) not in mimes:
            return None
        value = value[found.end():]
    elif mimes:
        return None
    if not value:
        return None
    if _BASE64_RE.fullmatch(value) and len(value) % 4 == 0:
        return len(value) // 4 * 3 - (2 if value.endswith("==") else 1 if value.endswith("=") else 0)
    if _BASE64URL_RE.fullmatch(value) and len(value.rstrip("=")) % 4 != 1 and (not value.endswith("=") or len(value) % 4 == 0):
        body = len(value.rstrip("="))
        return body // 4 * 3 + {0: 0, 2: 1, 3: 2}[body % 4]
    return None


def check_arguments(arguments, propose: AdminPropose, now: float | None = None) -> str:
    """'' when a proposal's arguments are exactly what the spec allows, else
    which field is not (never its value). `now` is the clock a `time` field
    is checked against (the desk's own, so a test is deterministic)."""
    if not isinstance(arguments, dict):
        return "the arguments are not an object"
    for name in arguments:
        if name not in propose.fields:
            return f"{str(name)[:40]}: a field the proposing tool does not take"
    for name, spec in propose.fields.items():
        if name not in arguments:
            if spec["required"]:
                return f"{name}: required"
            continue
        value = arguments[name]
        if spec["type"] == "boolean" and not isinstance(value, bool):
            return f"{name}: not true or false"
        if spec["type"] == "integer" and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= spec["max"]):
            return f"{name}: not a whole number from 0 to {spec['max']}"
        def text_ok(text, least: int = 1) -> bool:
            return (isinstance(text, str) and bool(text.strip()) and least <= len(text) <= spec["max"]
                    and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text))

        if spec["type"] == "string" and not text_ok(value, spec.get("min") or 1):
            if spec.get("min"):
                return f"{name}: not plain text of {spec['min']} to {spec['max']} characters"
            return f"{name}: not plain text of at most {spec['max']} characters"
        if spec["type"] == "string" and spec.get("pattern") is not None and not spec["pattern"].fullmatch(value):
            return f"{name}: not of the shape the business gives it"
        if spec["type"] == "string_list" and (not isinstance(value, list) or not 1 <= len(value) <= spec["max_items"] or not all(text_ok(v) for v in value)):
            return f"{name}: not a list of 1 to {spec['max_items']} texts of at most {spec['max']} characters"
        if spec["type"] == "id" and not id_ok(value, spec.get("prefix", "")):
            return f"{name}: not an id"
        if spec["type"] == "url":
            parts = urllib.parse.urlsplit(value) if isinstance(value, str) and len(value) <= spec["max"] else None
            if parts is None or parts.scheme != "https" or parts.username or (spec["hosts"] and (parts.hostname or "").lower() not in spec["hosts"]):
                return f"{name}: not an https address on an allowed host"
        if spec["type"] == "time":
            at = moment(value)
            if at is None:
                return f"{name}: not a time with its offset (2026-12-03T18:00:00Z or 2026-12-03T10:00:00-08:00)"
            clock = time.time() if now is None else now
            ahead = spec.get("min_ahead_hours") or 0
            if at < clock + ahead * 3600:
                return f"{name}: must be at least {ahead} hours ahead" if ahead else f"{name}: must not be in the past"
            if spec.get("max_ahead_days") and at > clock + spec["max_ahead_days"] * 86400:
                return f"{name}: must be at most {spec['max_ahead_days']} days ahead"
        if spec["type"] == "base64":
            size = base64_size(value, spec["values"])
            if size is None or size > spec["max_bytes"]:
                kinds = f" ({', '.join(map(str, spec['values']))})" if spec["values"] else ""
                return f"{name}: not base64 of at most {spec['max_bytes']} bytes{kinds}"
            continue
        if spec["contains"] and (not isinstance(value, str) or spec["contains"] not in value):
            return f"{name}: does not contain {spec['contains']}"
        if spec["values"] is not None and value not in spec["values"]:
            return f"{name}: not one of the allowed values"
    return ""


def check_shape(value, query: AdminQuery, phrases: bool = False, salt: str = "", dropped: list | None = None,
                too_long: list | None = None) -> str:
    """'' when the answer holds only what the query's shape allows, else
    where it does not (a path, never the value). Counts and numbers,
    booleans and null anywhere; a date or time as the value of a declared
    key; a dimension's value only from its list; a typed field by its type;
    every key declared. As it goes it removes `drop` fields and, unless
    `phrases`, replaces each `phrase` with an opaque id (stable for one
    `salt`), in place.

    `dropped` (a list): a field the shape does not name is taken out, and its
    path put in the list, instead of refusing the answer. A read takes only
    what its shape names, so a field the admin system adds later (NORTHWIND's
    `reasonCode`, 2026-11-30) never turns a good answer into a refusal, and
    never reaches a job either. Without it (an act's answer), an unnamed
    field refuses the answer, as before.

    A `json_text` field's value (any JSON) is replaced by its compact JSON
    text, unchecked inside: the business's own document. Text longer than
    its `max` becomes null, never cut and never a refusal, and its path goes
    in `too_long` (a list, when given). Its text holds no control character
    (JSON escapes all but DEL, which refuses it like own_text)."""
    items = [0]

    def typed(node, path: str, spec: dict, row: dict | None):
        kind = spec["type"]
        if node is None:
            return "", None
        if not isinstance(node, str):
            return f"{path}: not text", None
        if kind == "own_text":
            ok = len(node) <= spec["max"] and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", node)
            return ("" if ok else f"{path}: longer than {spec['max']} characters or not plain text"), node
        if kind == "id":
            return ("" if id_ok(node, spec.get("prefix", "")) else f"{path}: not an id"), node
        if kind == "url":
            parts = urllib.parse.urlsplit(node) if len(node) <= 500 else None
            ok = parts is not None and parts.scheme == "https" and bool(parts.hostname) and not parts.username and (
                not spec["hosts"] or (parts.hostname or "").lower() in spec["hosts"])
            return ("" if ok else f"{path}: not an https address it may be"), node
        # phrase
        if spec["k_field"] and isinstance(row, dict) and spec["k_field"] in row:
            count = row[spec["k_field"]]
            if isinstance(count, bool) or not isinstance(count, int) or count < spec["k"]:
                return f"{path}: fewer than {spec['k']} people", None
        if not phrases:
            import hashlib
            return "", "phrase-" + hashlib.sha256(f"{salt}|{node}".encode("utf-8")).hexdigest()[:10]
        ok = len(node) <= 60 and bool(_PHRASE_RE.fullmatch(node))
        return ("" if ok else f"{path}: not a short phrase"), node

    def walk(node, path: str, key: str) -> str:
        if isinstance(node, dict):
            for k in list(node):
                v = node[k]
                if not isinstance(k, str) or (k not in query.keys and k not in query.dimensions and k not in query.types):
                    if dropped is not None and isinstance(k, str):
                        del node[k]
                        if len(dropped) < MAX_DROPPED:
                            dropped.append(f"{path}.{re.sub(r'[^A-Za-z0-9_]', '_', k)[:40]}")
                        continue
                    return f"{path}.{str(k)[:40]}: a field the shape does not name"
                spec = query.types.get(k)
                if spec and spec["type"] == "drop":
                    del node[k]
                    continue
                if spec and spec["type"] == "json_text":
                    if v is None:
                        continue
                    text = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
                        return f"{path}.{k}: not plain text"
                    if len(text) > spec["max"]:
                        node[k] = None
                        if too_long is not None and len(too_long) < MAX_TOO_LONG:
                            too_long.append(f"{path}.{k}")
                        continue
                    node[k] = text
                    continue
                if spec and not isinstance(v, (dict, list)):
                    found, kept = typed(v, f"{path}.{k}", spec, node)
                    if found:
                        return found
                    node[k] = kept
                    continue
                if spec and isinstance(v, list):
                    for i, each in enumerate(v):
                        found, kept = typed(each, f"{path}.{k}[{i}]", spec, node)
                        if found:
                            return found
                        v[i] = kept
                    continue
                found = walk(v, f"{path}.{k}", k)
                if found:
                    return found
            return ""
        if isinstance(node, list):
            items[0] += len(node)
            if items[0] > query.max_items:
                return f"{path}: more than {query.max_items} items"
            for i, v in enumerate(node):
                found = walk(v, f"{path}[{i}]", key)
                if found:
                    return found
            return ""
        if node is None or isinstance(node, bool) or isinstance(node, (int, float)):
            return ""
        if isinstance(node, str):
            if key in query.dimensions:
                return "" if node in query.dimensions[key] else f"{path}: a value the dimension does not allow"
            if _DAY_RE.fullmatch(node):
                return ""
            return f"{path}: free text, which could name a person"
        return f"{path}: an unexpected value"

    return walk(value, "$", "")


def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, dict(response.headers.items()), response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()) if error.headers else {}, error.read(65536) if error.fp else b""
    # No HTTP answer at all: an AdminError with a reason code, never an
    # exception the read cannot place (it was a 500 with a line naming no
    # route, and every query of the read lost with it).
    except TimeoutError as error:
        raise AdminError("timeout") from error
    except urllib.error.URLError as error:
        raise AdminError("timeout" if isinstance(error.reason, TimeoutError) else "unreachable") from error
    except (OSError, http.client.HTTPException) as error:
        raise AdminError("connection_failed") from error


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _issuer_ok(value) -> bool:
    """An OAuth issuer the configuration may name: an https address (or the
    loopback's http), with or without a path."""
    return isinstance(value, str) and bool(_URL_RE.fullmatch(value) or _URL_RE.fullmatch(value + "/"))


def issuers_match(a: str, b: str) -> bool:
    """Two issuer identifiers compared as simple strings (RFC 8414 section
    3.3), except that a root issuer with and without its trailing slash name
    the same server (as the MCP SDK's `issuers_match`)."""
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    return longer == shorter + "/" and shorter == _origin(shorter)


def _metadata_url(issuer: str) -> str:
    """Where an issuer publishes its metadata (RFC 8414 section 3.1): the
    well-known segment between the host and the issuer's own path."""
    parts = urllib.parse.urlsplit(issuer)
    return f"{parts.scheme}://{parts.netloc}/.well-known/oauth-authorization-server{parts.path.rstrip('/')}"


# Request headers the SDK's HTTP client adds that `send` makes itself (or must
# not pass on: no compressed answer, whose size would not be the cap's).
_HOP_HEADERS = {"host", "content-length", "accept-encoding", "connection", "transfer-encoding", "user-agent", "authorization", "cookie"}
_RAW_RESULT = None


def _header_name(name: str) -> str:
    return "-".join(part.capitalize() for part in name.split("-"))


class McpSession:
    """One MCP connection to a business's server through the official SDK's
    client (`mcp.Client` over streamable HTTP), held open on an event loop
    of its own (an anyio blocking portal) so the desk's threads can call
    through it at once. `mode="auto"`: MCP 2026-07-28 when the server
    answers `server/discover`, else the initialize handshake of the older
    revisions (the SDK's fallback). Each HTTP request goes through the desk's
    `send` with the connection's token: never a redirect followed, an answer
    over MAX_ANSWER_BYTES refused, no stream of the server's own messages
    (GET answers 405 here), no session end sent (DELETE). What each request
    met (`met`: its status, size, or the reason it had no answer) is kept by
    method and tool, so a failure says its reason code as before. Only
    `tools/call` is asked after the login, and `tools/list` when the desk
    captures the server's tool definitions (tooldefs.py: compared with the
    pins, never shown to a model); an answer is never held to the server's
    own output schema (the query's shape is the check). A tool whose
    definition changed since it was pinned is refused here (`gate`). Close
    it when done."""

    def __init__(self, desk, token: str, url: str, deadline: float):
        self.desk, self.token, self.url, self.deadline = desk, token, url, deadline
        self.limits: dict = {}     # tool -> the seconds its call may take
        self.met: dict = {}        # "server/discover" | "initialize" | "tools/call:<tool>" -> {status, bytes, reason}
        self.protocol = ""
        self.client = None
        # gate(tool) -> '' or why the tool may not be called (tooldefs.ToolDefs.held).
        self.gate = None
        self._portal_cm = self._portal = self._done = self._future = None

    def _seconds(self, method: str, params: dict) -> float:
        if method == "tools/call":
            limit = self.limits.get(params.get("name"), CALL_SECONDS)
        else:
            limit = LOGIN_SECONDS if method in ("initialize", "server/discover") else CALL_SECONDS
        return min(limit, self.deadline - self.desk.monotonic())

    async def _http(self, request):
        """The SDK's one HTTP request, through `send`. Never raises: a request
        with no HTTP answer is a 599 here, its reason kept in `met` (an
        exception would end the SDK's writer and strand every call)."""
        import anyio.to_thread
        import httpx2
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        body = await request.aread()
        try:
            message = json.loads(body)
        except ValueError:
            message = None
        message = message if isinstance(message, dict) else {}
        method = message.get("method") if isinstance(message.get("method"), str) else ""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        key = f"tools/call:{params.get('name')}" if method == "tools/call" else method
        headers = {_header_name(name.decode("latin-1")): value.decode("latin-1") for name, value in request.headers.raw
                   if name.decode("latin-1").lower() not in _HOP_HEADERS}
        headers.update({"Authorization": f"Bearer {self.token}", "User-Agent": "agent-broker"})
        seconds = self._seconds(method, params)
        status, answer_headers, raw, error = 0, {}, b"", None
        if seconds <= 0:
            reason = "deadline"
        else:
            try:
                status, answer_headers, raw = await anyio.to_thread.run_sync(self.desk.send, "POST", str(request.url), headers, body, seconds,
                                                                             abandon_on_cancel=True)
                reason = "too_large" if len(raw) > MAX_ANSWER_BYTES else ""
            except AdminError as caught:
                reason, status, error = caught.reason, caught.status, caught
            except OSError as caught:
                reason, error = f"unreachable:{type(caught).__name__}"[:40], caught
            except Exception as caught:  # noqa: BLE001 - a surprise in send is this request's failure, never the session's
                reason, error = f"error_{type(caught).__name__}"[:40], caught
        if key:
            self.met[key] = {"status": status, "bytes": len(raw), "reason": reason, "error": error}
        if reason:
            return httpx2.Response(599, request=request)
        kept = {k: v for k, v in answer_headers.items() if k.lower() not in ("content-length", "content-encoding", "transfer-encoding", "connection")}
        return httpx2.Response(status, headers=kept, content=raw, request=request)

    async def _hold(self, *, task_status):
        import anyio
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.types import Implementation

        session = self

        class Wire(httpx2.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return await session._http(request)

        self._done = anyio.Event()
        async with httpx2.AsyncClient(transport=Wire(), timeout=None) as http:
            async with Client(streamable_http_client(self.url, http_client=http, terminate_on_close=False), mode="auto", cache=None,
                              client_info=Implementation(name="agent-broker", version="2")) as client:
                self.client, self.protocol = client, client.protocol_version
                task_status.started()
                await self._done.wait()

    def open(self) -> None:
        """Log in: the SDK's discover-or-initialize. Raises what the SDK raised."""
        from anyio.from_thread import start_blocking_portal
        self._portal_cm = start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        self._future, _ = self._portal.start_task(self._hold)

    async def _ask(self, tool: str, arguments: dict, timeout: float):
        global _RAW_RESULT
        from mcp import types
        if _RAW_RESULT is None:
            from pydantic import TypeAdapter
            _RAW_RESULT = TypeAdapter(dict)
        request = types.CallToolRequest(params=types.CallToolRequestParams(name=tool, arguments=arguments))
        return await self.client.session.send_request(request, _RAW_RESULT, request_read_timeout_seconds=timeout)

    def call(self, tool: str, arguments: dict, seconds: float) -> tuple:
        """One `tools/call`: (HTTP status, the result object or None, the
        answer's size in bytes). None with 200 is a JSON-RPC error or a
        result that is not one. Raises AdminError when no HTTP answer came
        (`timeout`, `too_large`, `deadline`, ...)."""
        key = f"tools/call:{tool}"
        held = self.gate(tool) if callable(self.gate) else ""
        if held:
            # Its definition changed since it was pinned: never asked until a person reviews it.
            raise AdminError(held)
        left = self.deadline - self.desk.monotonic()
        if left <= 0:
            raise AdminError("deadline")
        self.limits[tool] = seconds
        self.met.pop(key, None)
        try:
            reply = self._portal.call(self._ask, tool, arguments, min(seconds, left) + 5.0)
        except Exception:  # noqa: BLE001 - an MCP error, a timeout or an answer that is no result: `met` says which
            reply = None
        met = self.met.get(key) or {"status": 0, "bytes": 0, "reason": "timeout", "error": None}
        if met["reason"]:
            raise AdminError(met["reason"], met["status"]) from met["error"]
        return met["status"], reply if isinstance(reply, dict) else None, met["bytes"]

    async def _list(self, cursor, timeout: float):
        global _RAW_RESULT
        from mcp import types
        if _RAW_RESULT is None:
            from pydantic import TypeAdapter
            _RAW_RESULT = TypeAdapter(dict)
        request = types.ListToolsRequest(params=types.PaginatedRequestParams(cursor=cursor) if cursor else None)
        return await self.client.session.send_request(request, _RAW_RESULT, request_read_timeout_seconds=timeout)

    def list_tools(self, most: int, pages: int) -> list | None:
        """The server's `tools/list`, every page (at most `pages`): its tool
        objects as they came, or None when it failed, was not a listing, or
        held more than `most` tools."""
        tools, cursor = [], None
        for _page in range(pages):
            left = min(CALL_SECONDS, self.deadline - self.desk.monotonic())
            if left <= 0:
                return None
            self.met.pop("tools/list", None)
            try:
                reply = self._portal.call(self._list, cursor, left + 5.0)
            except Exception:  # noqa: BLE001 - a server that cannot list keeps its pins
                return None
            met = self.met.get("tools/list") or {"reason": "timeout"}
            if met["reason"] or not isinstance(reply, dict) or not isinstance(reply.get("tools"), list):
                return None
            tools += reply["tools"]
            if len(tools) > most:
                return None
            cursor = reply.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return tools
        return None

    def failure(self) -> AdminError:
        """Why the login failed, from what its requests met: `token_refused`
        (a 401), `initialize_<reason>` (no HTTP answer), else
        `initialize_failed` with the status."""
        login = [self.met.get(k) for k in ("server/discover", "initialize")]
        login = [m for m in login if m]
        if any(m["status"] == 401 for m in login):
            return AdminError("token_refused", 401)
        last = self.met.get("initialize") or (login[-1] if login else None)
        if last and last["reason"]:
            return AdminError(f"initialize_{last['reason']}"[:40], last["status"])
        return AdminError("initialize_failed", last["status"] if last else 0)

    def close(self) -> None:
        portal, self._portal = self._portal, None
        if portal is not None:
            if self._done is not None:
                try:
                    portal.call(self._done.set)
                except Exception:  # noqa: BLE001 - closing what is already closed
                    pass
            if self._future is not None:
                try:
                    self._future.result(timeout=10)
                except Exception:  # noqa: BLE001
                    pass
        cm, self._portal_cm = self._portal_cm, None
        if cm is not None:
            try:
                cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass


@dataclass
class AdminDesk:
    sites: dict = field(default_factory=dict)
    cred_dir: str = ""
    send: object = _send
    monotonic: object = time.monotonic
    _tokens: dict = field(default_factory=dict)
    # Issuers whose metadata named the token endpoint: {issuer: (token_url, until)}.
    _issuers: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Proposals sent, per business: (when, key), for the daily cap and so a
    # key the tick sends again is never sent twice (a restart forgets; the
    # tick's ledger and the tool's own create-only rule still hold).
    _proposed: dict = field(default_factory=dict)
    # The last read's {query: {ms, bytes, protocol}}, for the broker's log line.
    timings: dict = field(default_factory=dict)
    # `google_token(business, scope)`: an access token of the company's Google
    # Cloud service account (gcp.py `access_token`), for `via: ga4` reads; None
    # when the broker has no Google Cloud identity for any company.
    google_token: object = None
    # The broker's log (log_line): one `admin_mcp` line per MCP login, with
    # the protocol version it negotiated. None: no line.
    log: object = None
    # The captured tool definitions (tooldefs.ToolDefs): each session's
    # server is asked for its tools at most every CHECK_SECONDS, a listed
    # tool whose definition changed is held, an unlisted one hidden. None:
    # no capture (tests of other things).
    tooldefs: object = None

    def credentials(self, business: str, connection: str = "", names: tuple = ("client_id", "client_secret")) -> tuple | None:
        found = []
        folder = f"{business}@{connection}" if connection else business
        for name in names:
            try:
                with open(f"{self.cred_dir}/{folder}/{name}", encoding="ascii") as handle:
                    value = handle.read(1024).strip()
            except (OSError, UnicodeDecodeError):
                return None
            if not _SECRET_RE.fullmatch(value):
                return None
            found.append(value)
        return tuple(found)

    def _token_key(self, business: str, site: AdminSite, connection: str = "") -> tuple:
        """Where a connection's token is kept: by business, connection, issuer
        and token endpoint, so a token is only ever sent where the server
        that issued it is (a configuration that names another issuer or
        endpoint logs in afresh)."""
        conn = site.connections[connection] if connection else None
        token_url = (conn.token_url if conn else "") or site.token_url
        issuer = (conn.issuer if conn else "") or site.issuer or _origin(token_url)
        return business, connection, issuer, token_url

    def _issuer(self, issuer: str, token_url: str, deadline: float) -> None:
        """The token endpoint held to its issuer before a client secret is
        sent to it: the issuer's RFC 8414 metadata, read from its own
        well-known address, names that issuer exactly (section 3.3; the check
        the MCP SDK makes, SEP-2468) and this token endpoint. Kept
        ISSUER_SECONDS. Raises AdminError `issuer_<why>`: `issuer_unknown`
        (no metadata), `issuer_mismatch`, `issuer_endpoint`, or the login
        step's reasons (`issuer_timeout`)."""
        now = self.monotonic()
        with self._lock:
            held = self._issuers.get(issuer)
        if held and held[0] == token_url and now < held[1]:
            return
        headers = {"Accept": "application/json", "User-Agent": "agent-broker"}
        status, _headers, raw = self._login("issuer", lambda seconds: self.send("GET", _metadata_url(issuer), headers, None, seconds), deadline)
        try:
            data = json.loads(raw.decode("utf-8")) if status == 200 and len(raw) <= 65536 else None
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            raise AdminError("issuer_unknown", status)
        if not isinstance(data.get("issuer"), str) or not issuers_match(data["issuer"], issuer):
            raise AdminError("issuer_mismatch", status)
        if data.get("token_endpoint") != token_url:
            raise AdminError("issuer_endpoint", status)
        with self._lock:
            self._issuers[issuer] = (token_url, now + ISSUER_SECONDS)

    def _token(self, business: str, site: AdminSite, deadline: float, connection: str = "") -> str:
        now = self.monotonic()
        if connection and site.connections[connection].auth == "token":
            # One bearer token the secret store fills (`token`), read on
            # every call: a rotated token counts at once; nothing is minted.
            held = self.credentials(business, connection, ("token",))
            if held is None:
                raise AdminError("no_credentials")
            return held[0]
        key = self._token_key(business, site, connection)
        _business, _connection, issuer, token_url = key
        with self._lock:
            held = self._tokens.get(key)
            if held and now < held[1]:
                return held[0]
        creds = self.credentials(business, connection)
        if creds is None:
            raise AdminError("no_credentials")
        self._issuer(issuer, token_url, deadline)
        client_id, secret = creds
        scopes, auth = (site.connections[connection].scopes, site.connections[connection].auth) if connection else (site.scopes, site.auth)
        form = {"grant_type": "client_credentials"}
        if scopes:
            form["scope"] = " ".join(scopes)
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": "agent-broker"}
        if auth == "basic":
            pair = f"{urllib.parse.quote(client_id, safe='')}:{urllib.parse.quote(secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form.update(client_id=client_id, client_secret=secret)
        status, _headers, raw = self._login("token", lambda seconds: self.send("POST", token_url, headers, urllib.parse.urlencode(form).encode(), seconds),
                                            deadline)
        try:
            data = json.loads(raw.decode("utf-8")) if status == 200 else {}
        except (ValueError, UnicodeDecodeError):
            data = {}
        data = data if isinstance(data, dict) else {}
        token, lasts = data.get("access_token"), data.get("expires_in")
        if status != 200 or not isinstance(token, str) or not _SECRET_RE.fullmatch(token):
            raise AdminError("token_refused", status)
        if "iss" in data and not (isinstance(data["iss"], str) and issuers_match(data["iss"], issuer)):
            # RFC 9207's `iss`, when the server sends one: a token another
            # issuer says it minted is never kept or used.
            raise AdminError("token_issuer_mismatch", status)
        lasts = lasts if isinstance(lasts, (int, float)) and not isinstance(lasts, bool) and lasts > 0 else 1800
        with self._lock:
            self._tokens[key] = (token, now + lasts * TOKEN_RENEW_SHARE)
        return token

    def _login(self, step: str, ask, deadline: float) -> tuple:
        """One login request (`issuer`, `token`), within LOGIN_SECONDS, asked
        once more after a timeout while the deadline allows. Its failure is
        an AdminError naming the step: `token_timeout`, `initialize_unreachable`."""
        for attempt in range(2):
            seconds = min(LOGIN_SECONDS, deadline - self.monotonic())
            if seconds < 1.0:
                raise AdminError(f"{step}_deadline")
            try:
                return ask(seconds)
            except AdminError as error:
                if error.reason != "timeout" or attempt:
                    raise AdminError(f"{step}_{error.reason}", error.status) from error
        raise AdminError(f"{step}_timeout")

    def mcp_url(self, site: AdminSite, connection: str = "") -> str:
        """Where a connection's MCP server is: its own `mcp_url`, else the business's."""
        return (site.connections[connection].mcp_url if connection else "") or site.mcp_url

    def _session(self, business: str, site: AdminSite, deadline: float, connection: str = "") -> McpSession:
        """An opened MCP session (McpSession) on the connection's server; close
        it when done. Its login (discover or initialize) gets LOGIN_SECONDS a
        request and one more try after a timeout while the deadline allows.
        Raises AdminError: `token_refused` after a 401 (the token is dropped),
        `initialize_<reason>`, `initialize_failed`."""
        token = self._token(business, site, deadline, connection)
        url = self.mcp_url(site, connection)
        for attempt in range(2):
            if min(LOGIN_SECONDS, deadline - self.monotonic()) < 1.0:
                raise AdminError("initialize_deadline")
            session = McpSession(self, token, url, deadline)
            try:
                session.open()
                self._logged(business, connection, url, "opened", protocol=session.protocol)
            except Exception:  # noqa: BLE001 - what the login's requests met says why
                session.close()
                error = session.failure()
            else:
                self._definitions(business, site, connection, session)
                return session
            self._logged(business, connection, url, "failed", reason=error.reason, status=error.status)
            if error.reason == "token_refused":
                with self._lock:
                    self._tokens.pop(self._token_key(business, site, connection), None)
                raise error
            if error.reason != "initialize_timeout" or attempt:
                raise error
        raise AdminError("initialize_timeout")

    def _definitions(self, business: str, site: AdminSite, connection: str, session: McpSession) -> None:
        """Capture the server's tool definitions when due (tooldefs.py) and
        gate the session on the held ones. A listing that fails changes
        nothing: the pins stand."""
        if self.tooldefs is None:
            return
        import tooldefs  # beside this file
        session.gate = lambda tool: self.tooldefs.held(business, connection, tool)
        if not self.tooldefs.due(business, connection):
            return
        try:
            tools = session.list_tools(tooldefs.MAX_TOOLS, tooldefs.MAX_PAGES)
        except Exception:  # noqa: BLE001 - a listing never fails the session; the pins stand
            tools = None
        if tools is None:
            self.tooldefs.failed(business, connection)
            self._logged(business, connection, self.mcp_url(site, connection), "tools_unlisted")
            return
        try:
            self.tooldefs.check(business, connection, tooldefs.listed_tools(site, connection), tools)
        except OSError:
            # The record could not be written: what was checked holds in memory.
            self._logged(business, connection, self.mcp_url(site, connection), "tools_unsaved")

    def held(self, business: str, connection: str, tool: str, recheck: bool = False) -> str:
        """'' when a listed tool may be called, else why not (tooldefs.py).
        With `recheck`, a held tool whose server is due to be asked again is
        asked now (a session opened and closed), so a server that went back
        to the pinned definition is released without waiting for a person."""
        if self.tooldefs is None:
            return ""
        why = self.tooldefs.held(business, connection, tool)
        site = self.sites.get(business)
        if why and recheck and site is not None and self.tooldefs.due(business, connection):
            try:
                self._session(business, site, self.monotonic() + LOGIN_SECONDS + CALL_SECONDS, connection).close()
            except Exception:  # noqa: BLE001 - a server that cannot be reached keeps the tool held
                pass
            why = self.tooldefs.held(business, connection, tool)
        return why

    def _logged(self, business: str, connection: str, url: str, result: str, **more) -> None:
        """One `admin_mcp` line: which server, and the protocol version its
        login negotiated (2026-07-28, or a handshake version) or why it failed."""
        if callable(self.log):
            try:
                self.log(event="admin_mcp", business=business, connection=connection or "", host=urllib.parse.urlsplit(url).netloc, result=result,
                         **more)
            except Exception:  # noqa: BLE001 - a log line never fails a read
                pass

    def propose(self, business: str, items: list) -> list:
        """Each item ({key, arguments}), in order, through the business's one
        proposing tool: its arguments held to the spec (check_arguments),
        each key once, at most `per_day` in 24 hours. Results: [{key,
        result: proposed | present | refused | failed, why}]. Raises
        AdminError when nothing can be asked."""
        site = self.sites[business]
        spec = site.propose
        results, ready = [], []
        now = self.monotonic()
        with self._lock:
            held = [(at, key) for at, key in self._proposed.get(business, []) if now - at < 86400]
            self._proposed[business] = held
            sent = {key for _at, key in held}
        left = (spec.per_day if spec else 0) - len(held)
        for item in items:
            result = {"key": item["key"], "result": "refused", "why": ""}
            results.append(result)
            if spec is None:
                result["why"] = "no_proposing_tool"
            elif item["key"] in sent:
                result.update(result="present", why="sent_before")
            elif check_arguments(item["arguments"], spec):
                result["why"] = "arguments: " + check_arguments(item["arguments"], spec)
            elif left <= 0:
                result["why"] = "daily_cap"
            else:
                left -= 1
                ready.append((item, result))
        if not ready:
            return results
        deadline = self.monotonic() + DEADLINE_SECONDS
        opened = self._session(business, site, deadline)
        try:
            for item, result in ready:
                try:
                    status, reply, _size = opened.call(spec.tool, dict(item["arguments"]), CALL_SECONDS)
                except AdminError as error:
                    result.update(result="failed", why=error.reason)
                    continue
                ok = status == 200 and isinstance(reply, dict) and reply.get("isError") is not True
                if ok:
                    why = "ok"
                elif status != 200:
                    why = f"http_{status}"
                else:
                    # The product's own code on its refusal (tool_error_why), or
                    # plain `tool_error`; never its message.
                    why = tool_error_why(tool_answer(reply)) if isinstance(reply, dict) and reply.get("isError") is True else "tool_error"
                result.update(result="proposed" if ok else "failed", why=why)
                with self._lock:
                    self._proposed.setdefault(business, []).append((self.monotonic(), item["key"]))
        finally:
            opened.close()
        return results

    def read(self, business: str, names=None, owners: bool = False) -> dict:
        """The answers of the queries a job asked for: {name: {status: ok,
        data} or {status: refused | failed | not_listed, why}}.

        `names`: the queries the job names (its schedule's `admin_reads`),
        exactly those and in that order; a name the business does not list is
        `not_listed`. None: a job that names none, which gets only the queries
        marked `any_job`. A query not asked for is never called, and no
        connection is logged into that no asked-for query uses. A query
        marked `audience: owners` is read only when `owners` (the job is
        owners-only); else it is `not_allowed` and never called.

        The calls go READ_AT_ONCE at a time, each within its own `seconds`,
        all within READ_SECONDS. Raises AdminError when nothing can be asked
        (no credentials, the token refused, no session)."""
        site = self.sites[business]
        by_name = {q.name: q for q in site.queries}
        if names is None:
            chosen = [q for q in site.queries if q.any_job]
        else:
            chosen = [by_name[n] for n in dict.fromkeys(names) if n in by_name]
        results = {n: {"status": "not_listed", "why": "the business lists no such query"}
                   for n in dict.fromkeys(names or ()) if n not in by_name}
        if not owners:
            results.update({q.name: {"status": "not_allowed", "why": "an owners-only read, for an owners-only job"} for q in chosen if q.audience == "owners"})
            chosen = [q for q in chosen if q.audience != "owners"]
        self.timings = {}
        if not chosen:
            # Nothing asked for that the business lists (or a business with
            # acts only, docs/tools.md): no login, no call.
            return results
        deadline = self.monotonic() + READ_SECONDS
        # One session per connection the chosen queries use, opened in their
        # order. A connection that cannot log in fails its own queries; only
        # when none can is the read itself refused. An http read's token is
        # fetched here too, once per connection, so the calls below never log in.
        sessions, first_error = {}, None
        for connection in dict.fromkeys(q.connection for q in chosen if q.via == "mcp"):
            try:
                sessions[connection] = self._session(business, site, deadline, connection)
            except AdminError as error:
                sessions[connection] = error
                first_error = first_error or error
        if sessions and all(isinstance(v, AdminError) for v in sessions.values()) and all(q.via == "mcp" for q in chosen):
            raise first_error
        # (Each opened session is closed below, once its queries have answered.)
        tokens = {}
        for connection in dict.fromkeys(q.connection for q in chosen if q.via == "http"):
            try:
                self._token(business, site, deadline, connection)
            except AdminError as error:
                tokens[connection] = error
        # One read's salt: a phrase gets the same opaque id in every query of
        # this read, and none that could be matched across reads.
        import secrets
        salt = secrets.token_hex(16)

        def one(number: int, query: AdminQuery) -> dict:
            if deadline - self.monotonic() <= 0:
                return {"status": "failed", "why": "deadline"}
            if query.via == "ga4":
                return self._ga4(business, site, query, deadline, salt, query.seconds)
            if query.via == "http":
                if query.connection in tokens:
                    return {"status": "failed", "why": tokens[query.connection].reason}
                return self._get(business, site, query, dict(query.arguments), deadline, salt, query.seconds)
            opened = sessions[query.connection]
            if isinstance(opened, AdminError):
                return {"status": "failed", "why": opened.reason}
            return self._call(site, query, dict(query.arguments), opened, salt, query.seconds)

        from concurrent.futures import ThreadPoolExecutor
        try:
            with ThreadPoolExecutor(max_workers=min(READ_AT_ONCE, len(chosen)), thread_name_prefix="admin-read") as pool:
                futures = [(query.name, pool.submit(one, number, query)) for number, query in enumerate(chosen, 2)]
                answers = {}
                for name, future in futures:
                    try:
                        answers[name] = future.result()
                    except AdminError as error:
                        answers[name] = {"status": "failed", "why": error.reason}
                    except Exception as error:  # noqa: BLE001 - one query's surprise fails that query, never the whole read
                        answers[name] = {"status": "failed", "why": f"error_{type(error).__name__}"[:60]}
        finally:
            for opened in sessions.values():
                if isinstance(opened, McpSession):
                    opened.close()
        # In the order asked: the business's order for `any_job`, the job's for names.
        ordered = {}
        for name in (dict.fromkeys(names) if names is not None else [q.name for q in chosen]):
            ordered[name] = answers.get(name) or results[name]
        return ordered

    def _call(self, site: AdminSite, query: AdminQuery, arguments: dict, opened: McpSession, salt: str,
              seconds: float = TOOL_CALL_SECONDS) -> dict:
        """One query's call, its answer held to its shape: {status: ok,
        data} or {status: refused | failed, why}."""
        began = self.monotonic()
        try:
            status, result, size = opened.call(query.tool, arguments, seconds)
        except AdminError as error:
            self.timings[query.name] = {"ms": int((self.monotonic() - began) * 1000), "bytes": 0}
            return {"status": "failed", "why": error.reason}
        # How long the call took, how big its answer was (sizes, never contents) and the protocol.
        self.timings[query.name] = {"ms": int((self.monotonic() - began) * 1000), "bytes": size, "protocol": opened.protocol}
        if status != 200 or not isinstance(result, dict):
            return {"status": "failed", "why": f"http_{status}" if status != 200 else "no_result"}
        data = tool_answer(result)
        if result.get("isError") is True:
            # The product's own code (`tool_error:not_found`), never its message.
            return {"status": "failed", "why": tool_error_why(data)}
        if data is None:
            return {"status": "failed", "why": "not_json"}
        dropped, too_long = [], []
        where = check_shape(data, query, site.customer_phrases, salt, dropped if query.unnamed == "drop" else None, too_long)
        return {"status": "refused", "why": where} if where else {"status": "ok", "data": data, **({"dropped": dropped} if dropped else {}),
                                                                  **({"too_long": too_long} if too_long else {})}

    def read_for_page(self, business: str, name: str, params: dict, seconds: float) -> dict:
        """One page source (docs/pages.md): its source name (source_name), with
        the page's parameters among those its `page` lists, held to its shape
        like every read. {status: ok, data, ms} or {status: refused | failed |
        not_listed, why, ms}. Raises nothing."""
        site = self.sites.get(business)
        query = next((q for q in site.queries if source_name(site, q) == name), None) if site else None
        if query is None or query.page is None:
            return {"status": "not_listed", "why": "no such page source", "ms": 0}
        if query.page.get("min_group") is None:
            return {"status": "not_allowed", "why": "this source does not say the smallest group a count may describe", "ms": 0}
        if any(k not in query.page["params"] or v not in query.page["params"][k] or isinstance(v, bool) != isinstance(query.arguments[k], bool)
               for k, v in params.items()):
            return {"status": "not_listed", "why": "these parameters are not among the source's", "ms": 0}
        began = self.monotonic()
        deadline = began + seconds
        opened = None
        if query.via == "mcp":
            try:
                opened = self._session(business, site, deadline, query.connection)
            except AdminError as error:
                return {"status": "failed", "why": error.reason, "ms": int((self.monotonic() - began) * 1000)}
        import secrets
        if query.via == "ga4":
            result = self._ga4(business, site, query, deadline, secrets.token_hex(16), seconds)
        elif query.via == "http":
            result = self._get(business, site, query, {**query.arguments, **params}, deadline, secrets.token_hex(16), seconds)
        else:
            try:
                result = self._call(site, query, {**query.arguments, **params}, opened, secrets.token_hex(16), seconds)
            finally:
                opened.close()
        if result.get("status") == "ok":
            result["data"] = suppress_small(result["data"], query.page.get("counts") or [], query.page.get("min_group") or 0)
        return {**result, "ms": int((self.monotonic() - began) * 1000)}

    def _ga4(self, business: str, site: AdminSite, query: AdminQuery, deadline: float, salt: str, seconds: float) -> dict:
        """A Google Analytics report (docs/admin.md, "Google Analytics"): the
        Data API's runReport for the connection's property, the dimensions,
        metrics, days and row limit the lab fixed, as the company's service
        account with the read-only analytics scope. Rows counting fewer than
        GA4_FLOOR people are dropped here (`dropped_rows` says how many);
        what is left is held to the query's shape like every read."""
        if self.google_token is None:
            return {"status": "failed", "why": "no_google_identity"}
        began = self.monotonic()
        try:
            token = self.google_token(business, GA4_SCOPE)
        except Exception as error:  # noqa: BLE001 - gcp.py's refusal: its reason code, never its words
            return {"status": "failed", "why": ("google_identity:" + str(getattr(error, "reason", type(error).__name__)))[:60]}
        report = query.report
        body = json.dumps({"dateRanges": [{"startDate": f"{report['days']}daysAgo", "endDate": "yesterday"}],
                           "dimensions": [{"name": d} for d in report["dimensions"]], "metrics": [{"name": m} for m in report["metrics"]],
                           "limit": str(report["limit"]), "keepEmptyRows": False}).encode("utf-8")
        url = GA4_URL.format(property=site.connections[query.connection].property)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, _headers, raw = self.send("POST", url, headers, body, min(seconds, max(1.0, deadline - self.monotonic())))
        except AdminError as error:
            return {"status": "failed", "why": error.reason}
        self.timings[query.name] = {"ms": int((self.monotonic() - began) * 1000), "bytes": len(raw)}
        if len(raw) > MAX_ANSWER_BYTES:
            return {"status": "failed", "why": "too_large"}
        if status != 200:
            # 403: the service account is not a Viewer of the property, or the Data API is off in the company's project.
            return {"status": "failed", "why": f"http_{status}"}
        try:
            answer = json.loads(raw.decode("utf-8"))
            rows, dropped = ga4_rows(answer if isinstance(answer, dict) else {}, report)
        except (ValueError, UnicodeDecodeError):
            return {"status": "failed", "why": "not_json"}
        except AdminError as error:
            return {"status": "failed", "why": error.reason}
        count = answer.get("rowCount")
        data = {"days": report["days"], "rows": rows, "row_count": count if isinstance(count, int) and not isinstance(count, bool) else len(rows) + dropped,
                "dropped_rows": dropped}
        where = check_shape(data, query, site.customer_phrases, salt)
        return {"status": "refused", "why": where} if where else {"status": "ok", "data": data}

    def _get(self, business: str, site: AdminSite, query: AdminQuery, arguments: dict, deadline: float, salt: str, seconds: float) -> dict:
        """An http read: GET the connection's api_url and the query's path,
        its arguments as the query string, with the connection's token; the
        JSON answer held to the query's shape."""
        try:
            token = self._token(business, site, deadline, query.connection)
        except AdminError as error:
            return {"status": "failed", "why": error.reason}
        url = site.connections[query.connection].api_url.rstrip("/") + query.path
        if arguments:
            url += "?" + urllib.parse.urlencode({k: str(v).lower() if isinstance(v, bool) else v for k, v in arguments.items()})
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agent-broker"}
        try:
            status, _headers, raw = self.send("GET", url, headers, None, min(seconds, max(1.0, deadline - self.monotonic())))
        except AdminError as error:
            return {"status": "failed", "why": error.reason}
        if len(raw) > MAX_ANSWER_BYTES:
            return {"status": "failed", "why": "too_large"}
        if status != 200:
            return {"status": "failed", "why": f"http_{status}"}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"status": "failed", "why": "not_json"}
        dropped, too_long = [], []
        where = check_shape(data, query, site.customer_phrases, salt, dropped if query.unnamed == "drop" else None, too_long)
        return {"status": "refused", "why": where} if where else {"status": "ok", "data": data, **({"dropped": dropped} if dropped else {}),
                                                                  **({"too_long": too_long} if too_long else {})}
