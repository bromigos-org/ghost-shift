"""A business reads what its runs spent, from the lab's trace store
(the related change; infrastructure docs/traces.md, agents docs/schedules.md "Model costs
and quality").

`POST /v1/traces/costs`, for a schedule's observe job (the identity
`/v1/observe` takes), answers one business's model usage over the last days,
counted by code from the store's generations: tokens, the store's cost
(an estimate at each model's list price, `api_equivalent_usd`), and the
number of calls, by model, writer family, plan, workflow, project,
schedule, ghost and ticket, per day. And its coverage: generations with no
ticket or no family, and the models the store has no price for.

Only the business's own spans are read: every span the engine sends carries
the tag `company:<business>` (agents agentlib/traces.py), and the query is
filtered to it. Never a prompt or an answer: the store holds none, and only
the counts, names and tags listed here leave this module.

The lab configures it (BROKER_TRACES_CONFIG, a file of its own:
`{"url": "http://langfuse-web.traces:3000", "businesses": ["bromigos"]}`)
and hands the store's project key in two files under BROKER_TRACES_DIR
(`public_key`, `secret_key`). Not configured, or the business not listed:
404. Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MAX_DAYS = 31
# The work runs' quality scores (agents agentlib/attemptscores.py): each
# name and the type the store keeps it as; nothing else is written.
SCORE_NAMES = {"review_verdict": "CATEGORICAL", "merged_hours": "NUMERIC",
               **{f"{what}_{days}d": "BOOLEAN" for what in ("merged", "reverted", "fixed_again") for days in (7, 30)}}
VERDICTS = ("approve", "reject", "error")
MAX_SCORES = 500            # a request's scores
QUALITY_DAYS = 45           # the scores read back for the answer's quality
_KEY_TEXT = re.compile(r"[A-Za-z0-9._#@:/-]{1,80}")
_FAMILY = re.compile(r"[a-z]{0,20}")
PAGE = 1000                 # observations a page (the store's maximum)
MAX_PAGES = 200             # 200,000 generations: past it the answer says it is partial
TIMEOUT = 20
MAX_TICKETS = 50            # the costliest tickets listed
DIMENSIONS = ("model", "family", "plan", "workflow", "project", "schedule", "ghost")
# The plans every company shares: one price for the pool, split by use.
POOLED = ("claude-max", "chatgpt", "copilot")
_URL_RE = re.compile(r"https?://[a-z0-9.-]{1,200}(:[0-9]{1,5})?")
_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_KEY_RE = re.compile(r"(pk|sk)-lf-[A-Za-z0-9-]{8,200}")


class TracesConfigError(ValueError):
    pass


class TracesError(Exception):
    pass


@dataclass(frozen=True)
class TracesConfig:
    url: str
    businesses: tuple


def parse_traces_config(text: str, known: set) -> TracesConfig:
    """The traces configuration file: JSON, strict."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise TracesConfigError("the traces configuration is not JSON") from error
    if not isinstance(data, dict) or set(data) - {"url", "businesses"}:
        raise TracesConfigError("the traces configuration has exactly `url` and `businesses`")
    url = data.get("url")
    if not isinstance(url, str) or not _URL_RE.fullmatch(url.rstrip("/")):
        raise TracesConfigError("`url` must be the trace store's in-cluster address, http://host:port")
    names = data.get("businesses")
    if not isinstance(names, list) or not all(isinstance(n, str) and n in known for n in names):
        raise TracesConfigError("`businesses` lists businesses this broker serves")
    return TracesConfig(url.rstrip("/"), tuple(names))


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else 0.0


def _meta(observation: dict, key: str) -> str:
    metadata = observation.get("metadata") if isinstance(observation.get("metadata"), dict) else {}
    value = metadata.get(key)
    return value if isinstance(value, str) and _NAME_RE.fullmatch(value.replace("#", "-")) else ""


def aggregate(observations, days: int, now: datetime) -> dict:
    """The counts the answer carries, from the store's generations."""
    empty = lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "api_equivalent_usd": 0.0}  # noqa: E731
    by = {d: defaultdict(empty) for d in DIMENSIONS}
    per_day: dict = defaultdict(empty)
    tickets: dict = defaultdict(empty)
    totals = empty()
    unpriced: dict = defaultdict(int)
    no_ticket = no_family = count = 0
    for o in observations:
        if not isinstance(o, dict):
            continue
        count += 1
        usage = o.get("usageDetails") if isinstance(o.get("usageDetails"), dict) else {}
        cost = o.get("costDetails") if isinstance(o.get("costDetails"), dict) else {}
        row = {"calls": 1, "input_tokens": int(_number(usage.get("input"))), "output_tokens": int(_number(usage.get("output"))),
               "cache_read_tokens": int(_number(usage.get("cache_read_input_tokens") or usage.get("input_cached_tokens"))),
               "api_equivalent_usd": _number(cost.get("total"))}
        model = o.get("model") or o.get("providedModelName") or ""
        model = model if isinstance(model, str) and _NAME_RE.fullmatch(model) else "unknown"
        if not cost.get("total") and (row["input_tokens"] or row["output_tokens"]):
            unpriced[model] += 1
        facts = {"model": model, **{d: _meta(o, d) for d in DIMENSIONS if d != "model"}}
        ticket = _meta(o, "ticket")
        no_ticket += not ticket and facts["workflow"] in ("work", "review")
        no_family += not facts["family"]
        day = str(o.get("startTime") or "")[:10]
        for target in [totals, per_day[day] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else None,
                       *(by[d][facts[d] or "unknown"] for d in DIMENSIONS), tickets[ticket] if ticket else None]:
            if target is None:
                continue
            for key, value in row.items():
                target[key] += value
    rounded = lambda r: {**r, "api_equivalent_usd": round(r["api_equivalent_usd"], 4)}  # noqa: E731
    return {
        "schema": 1, "window": {"days": days, "until": now.strftime("%Y-%m-%dT%H:%M:%SZ")},
        "totals": rounded(totals),
        "by": {d: sorted(({"name": k, **rounded(v)} for k, v in by[d].items()), key=lambda r: -r["input_tokens"] - r["output_tokens"])
               for d in DIMENSIONS},
        "per_day": [{"day": k, **rounded(v)} for k, v in sorted(per_day.items())],
        "tickets": sorted(({"ticket": k, **rounded(v)} for k, v in tickets.items()),
                          key=lambda r: (-r["api_equivalent_usd"], -r["input_tokens"]))[:MAX_TICKETS],
        "coverage": {"generations": count, "no_ticket": no_ticket, "no_family": no_family,
                     "unpriced_models": [{"model": k, "calls": v} for k, v in sorted(unpriced.items(), key=lambda kv: (-kv[1], kv[0]))]},
    }


def run_trace_id(business: str, run: int) -> str:
    """A work run's trace, named by the business and the run (agents
    agentlib/traces.py `run_trace_id`, the same words): a request can name
    a run, never a trace, so a business only ever scores its own runs."""
    slug = "".join(c if c.isalnum() and c.isascii() else "-" for c in business.lower()).strip("-")
    return hashlib.sha256(f"run|{slug}|{int(run)}".encode()).hexdigest()[:32]


def check_scores(body) -> list:
    """A request's scores, strictly: [(run, name, value, key, family,
    model, ticket)]. Anything odd refuses the whole request."""
    scores = body.get("scores") if isinstance(body, dict) and set(body) == {"scores"} else None
    if not isinstance(scores, list) or not 1 <= len(scores) <= MAX_SCORES:
        raise TracesConfigError("`scores` is a list of 1 to 500 scores")
    out = []
    for score in scores:
        if not isinstance(score, dict) or set(score) - {"run", "name", "value", "key", "family", "model", "ticket"}:
            raise TracesConfigError("a score has run, name, value, key, and its family, model and ticket")
        run, name, value = score.get("run"), score.get("name"), score.get("value")
        if isinstance(run, bool) or not isinstance(run, int) or not 0 < run < 10 ** 12 or name not in SCORE_NAMES:
            raise TracesConfigError("a score names a work run and one of the known scores")
        kind = SCORE_NAMES[name]
        if (kind == "BOOLEAN" and not isinstance(value, bool)) or (kind == "CATEGORICAL" and value not in VERDICTS) or (
                kind == "NUMERIC" and (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 10 ** 6)):
            raise TracesConfigError(f"`{name}` has the wrong kind of value")
        key, family, model, ticket = (score.get(k, "") for k in ("key", "family", "model", "ticket"))
        if not all(isinstance(v, str) for v in (key, family, model, ticket)) or not _KEY_TEXT.fullmatch(key) or not _FAMILY.fullmatch(family) \
                or (model and not _NAME_RE.fullmatch(model)) or (ticket and not _KEY_TEXT.fullmatch(ticket)):
            raise TracesConfigError("a score's key, family, model and ticket are short names")
        out.append((run, name, value, key, family, model, ticket))
    return out


def quality(scores) -> dict:
    """The answer's quality from the business's scores: per writer family
    and per model, how many of their runs' changes merged, were reverted or
    were started again within 7 and 30 days, the reviews' verdicts, and the
    median hours to merge. Counts only."""
    by = {"family": defaultdict(lambda: defaultdict(lambda: [0, 0])), "model": defaultdict(lambda: defaultdict(lambda: [0, 0]))}
    hours: dict = {"family": defaultdict(list), "model": defaultdict(list)}
    verdicts: dict = {"family": defaultdict(lambda: defaultdict(int)), "model": defaultdict(lambda: defaultdict(int))}
    for score in scores:
        meta = score.get("metadata") if isinstance(score.get("metadata"), dict) else {}
        name, value = score.get("name"), score.get("value")
        for dimension in ("family", "model"):
            group = meta.get(dimension) if isinstance(meta.get(dimension), str) and _NAME_RE.fullmatch(meta.get(dimension) or "") else "unknown"
            if SCORE_NAMES.get(name) == "BOOLEAN" and isinstance(value, (bool, int, float)):
                by[dimension][group][name][0 if value else 1] += 1
            elif name == "merged_hours" and isinstance(value, (int, float)):
                hours[dimension][group].append(float(value))
            elif name == "review_verdict" and value in VERDICTS:
                verdicts[dimension][group][value] += 1

    def median(values: list):
        values = sorted(values)
        return round(values[len(values) // 2] if len(values) % 2 else (values[len(values) // 2 - 1] + values[len(values) // 2]) / 2, 1) if values else None

    out = {}
    for dimension in ("family", "model"):
        groups = set(by[dimension]) | set(hours[dimension]) | set(verdicts[dimension])
        out[dimension] = sorted(({"name": group, **{name: {"yes": counts[0], "no": counts[1]} for name, counts in by[dimension][group].items()},
                                  "reviews": dict(verdicts[dimension][group]), "merged_hours_median": median(hours[dimension][group])}
                                 for group in groups), key=lambda row: row["name"])
    return out


class TracesDesk:
    """The trace store, read for one business at a time."""

    def __init__(self, config: TracesConfig | None, key_dir: str, opener=urllib.request.urlopen, clock=lambda: datetime.now(timezone.utc)):
        self.config, self.key_dir, self.opener, self.clock = config, key_dir, opener, clock

    def serves(self, business: str) -> bool:
        return self.config is not None and business in self.config.businesses

    def _auth(self) -> str:
        keys = []
        for name in ("public_key", "secret_key"):
            try:
                with open(f"{self.key_dir}/{name}", encoding="ascii") as handle:
                    value = handle.read(512).strip()
            except (OSError, UnicodeDecodeError) as error:
                raise TracesError("the trace store's key is not mounted") from error
            if not _KEY_RE.fullmatch(value):
                raise TracesError("the trace store's key has an unexpected shape")
            keys.append(value)
        return "Basic " + base64.b64encode(f"{keys[0]}:{keys[1]}".encode()).decode()

    def generations(self, company: str, since: datetime, tag: str = ""):
        """Every generation of the company's spans since then, page by page.
        With `tag` in place of a company, every company's generations that
        carry it (the shared plans' pool totals, `pool`)."""
        auth = self._auth()
        cursor = ""
        for _page in range(MAX_PAGES):
            # The store's own filters (checked against Langfuse 4.80.0): the
            # company's tag, generations only, since then.
            filters = [{"type": "arrayOptions", "column": "tags", "operator": "any of", "value": [tag or f"company:{company}"]},
                       {"type": "stringOptions", "column": "type", "operator": "any of", "value": ["GENERATION"]},
                       {"type": "datetime", "column": "startTime", "operator": ">=", "value": since.strftime("%Y-%m-%dT%H:%M:%S.000Z")}]
            query = {"filter": json.dumps(filters), "limit": str(PAGE), "fields": "core,basic,usage,metadata,model"}
            if cursor:
                query["cursor"] = cursor
            request = urllib.request.Request(f"{self.config.url}/api/public/v2/observations?{urllib.parse.urlencode(query)}",
                                             headers={"Authorization": auth, "Accept": "application/json"})
            try:
                with self.opener(request, timeout=TIMEOUT) as response:
                    page = json.loads(response.read(64 * 1024 * 1024))
            except urllib.error.HTTPError as error:
                error.close()
                raise TracesError(f"the trace store answered HTTP {error.code}") from error
            except (urllib.error.URLError, OSError, ValueError) as error:
                raise TracesError(f"the trace store could not be read ({type(error).__name__})") from error
            data = page.get("data") if isinstance(page, dict) else None
            if not isinstance(data, list):
                raise TracesError("the trace store's answer was not a list of observations")
            yield from data
            cursor = ((page.get("meta") or {}).get("cursor") or "") if isinstance(page.get("meta"), dict) else ""
            if not cursor or len(data) < PAGE:
                return

    def _call(self, method: str, path: str, auth: str, body=None) -> dict:
        request = urllib.request.Request(f"{self.config.url}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": auth, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=TIMEOUT) as response:
                answer = json.loads(response.read(16 * 1024 * 1024) or b"{}")
        except urllib.error.HTTPError as error:
            error.close()
            raise TracesError(f"the trace store answered HTTP {error.code}") from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise TracesError(f"the trace store could not be read ({type(error).__name__})") from error
        if not isinstance(answer, dict):
            raise TracesError("the trace store's answer was not an object")
        return answer

    def write_scores(self, business: str, scores: list) -> dict:
        """Each score on its run's trace (`run_trace_id`), with an id from the
        trace, the name and the key, so writing it again replaces it. The
        business, family, model and ticket go as the score's metadata, which
        the read below filters on."""
        auth, written = self._auth(), 0
        for run, name, value, key, family, model, ticket in scores:
            trace = run_trace_id(business, run)
            body = {"id": hashlib.sha256(f"{trace}|{name}|{key}".encode()).hexdigest()[:32], "traceId": trace, "name": name,
                    "value": value if not isinstance(value, bool) else (1 if value else 0), "dataType": SCORE_NAMES[name],
                    "metadata": {"company": business, "family": family, "model": model, "ticket": ticket, "run": str(run)}}
            self._call("POST", "/api/public/scores", auth, body)
            written += 1
        return {"written": written}

    def scores(self, business: str, since: datetime) -> list:
        """The business's own scores since then (their metadata names it: only
        this broker writes scores), page by page."""
        auth, cursor, out = self._auth(), "", []
        for _page in range(MAX_PAGES):
            query = {"limit": "100", "fields": "core,details", "fromTimestamp": since.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
            if cursor:
                query["cursor"] = cursor
            page = self._call("GET", f"/api/public/v3/scores?{urllib.parse.urlencode(query)}", auth)
            data = page.get("data") if isinstance(page.get("data"), list) else []
            out += [s for s in data if isinstance(s, dict) and s.get("name") in SCORE_NAMES
                    and isinstance(s.get("metadata"), dict) and s["metadata"].get("company") == business]
            cursor = ((page.get("meta") or {}).get("cursor") or "") if isinstance(page.get("meta"), dict) else ""
            if not cursor or len(data) < 100:
                break
        return out

    def pool(self, plan: str, since: datetime) -> dict:
        """A plan every company shares (POOLED), over all of them since then:
        {tokens, calls}, counts only. What a company's own share of the
        plan's price is measured against (agents agentlib/costs.py); nothing
        of another company but the sum leaves this module."""
        tokens = calls = 0
        for observation in self.generations("", since, tag=f"plan:{plan}"):
            # As `aggregate` counts a generation's tokens.
            usage = observation.get("usageDetails") if isinstance(observation.get("usageDetails"), dict) else {}
            tokens += int(_number(usage.get("input"))) + int(_number(usage.get("output")))
            calls += 1
        return {"tokens": tokens, "calls": calls}

    def costs(self, business: str, days: int) -> dict:
        days = max(1, min(int(days), MAX_DAYS))
        now = self.clock()
        document = aggregate(self.generations(business, now - timedelta(days=days)), days, now)
        # The shared plans' totals over every company (the related change follow-up): a
        # company's share of a pooled plan's price is its share of the pool's use.
        try:
            document["pool"] = {plan: self.pool(plan, now - timedelta(days=days)) for plan in POOLED}
        except TracesError:
            document["pool"] = {}
        # Quality beside cost: the scores of the last weeks (a 30-day window needs them).
        document["quality"] = quality(self.scores(business, now - timedelta(days=QUALITY_DAYS)))
        return document
