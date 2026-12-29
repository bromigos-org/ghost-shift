"""What each routing choice costs, stated and real (data/routing-costs.json).

On 2026-12-16 a routing change put a metered model on every review of GPT's
work and nobody worked out the bill first. Since then every choice states what
it should cost a month on each plan, at the average day and at the busiest
day's pace, and every Monday the shift doctor's `routing_evidence` check
compares that with what the gateway counted over the last seven days:

- `over`      more than the stated peak: the estimate was wrong, or the work grew;
- `unstated`  a model is paid for by one of the companies' keys and no row says so.

Pure over the file and the lab's series. Standard library only."""

from __future__ import annotations

import json
import os
import re

MONTH_OVER_WEEK = 365 / 12 / 7
SLACK = 1.15                                            # a week is a small sample: this much over the peak is not yet "over"
LEAST = {"usd": 5.0, "credits": 1500.0}                 # a month, under which nothing is worth a word
NOT_ROUTING = re.compile(r"^(bromigo|bromigo-.*|ghost-.*|membench|gnosis)$")   # VECTOR, the builders' tests and people's own tools: not a seat
SERIES = "plan_use_7d"   # one query for both plans: the broker holds few (MAX_OBSERVE_QUERIES)


class CostsError(ValueError):
    pass


def load(root: str) -> dict:
    with open(os.path.join(root, "data", "routing-costs.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    if data.get("schema") != 1 or not isinstance(data.get("rows"), list):
        raise CostsError("data/routing-costs.json is not schema 1")
    for row in data["rows"]:
        if (row.get("plan") not in ("copilot", "chatgpt", "gemini", "claude") or row.get("unit") not in ("usd", "credits", "none") or not row.get("what") or not row.get("models")
                or not all(isinstance(row.get(k), (int, float)) and not isinstance(row.get(k), bool) and row[k] >= 0 for k in ("average", "peak"))
                or row["peak"] < row["average"]):
            raise CostsError(f"data/routing-costs.json: a row needs plan, unit, what, models, average and peak (at least the average): {str(row.get('what'))[:60]}")
        re.compile(row.get("keys") or "")
    return data


def prices(root: str) -> dict:
    """{model: (unit, input, cached input, output)} per million tokens, at the list price: dollars for the Copilot plan's
    routes (`usd_per_million`), the plan's credits for ChatGPT's. {} when the file is not there or not in shape: a review is
    never held up for a price."""
    number = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0
    out = {}
    try:
        data = load(root)
    except (OSError, ValueError, AttributeError, TypeError):
        return out
    for key, unit in (("chatgpt_credits_per_million", "credits"), ("usd_per_million", "usd")):
        table = data.get(key)
        for model, given in table.items() if isinstance(table, dict) else ():
            if isinstance(given, list) and len(given) == 3 and all(map(number, given)):
                out[model] = (unit, *given)
    return out


def row_of(rows: list, plan: str, model: str, key: str) -> dict | None:
    return next((r for r in rows if r["plan"] == plan and model in r["models"] and re.search(r.get("keys") or "", key)), None)


def spent(data: dict, series) -> list[dict]:
    """The last seven days by plan, model and key: {plan, model, key, unit,
    month}, `month` being the week's use carried to a month. `series(name)`
    gives a lab query's series, or None when it could not be read."""
    out, prices, tokens = [], data.get("chatgpt_credits_per_million") or {}, {}
    for item in series(SERIES) or []:
        model, key, kind = (str(item["labels"].get(name) or "") for name in ("model", "api_key_alias", "kind"))
        value = max(0.0, float(item["value"]))
        if kind == "credits":
            out.append({"plan": "copilot", "model": model, "key": key, "unit": "usd", "month": value / 100 * MONTH_OVER_WEEK})
        else:
            tokens.setdefault((model, key), {})[kind] = value
    for (model, key), used in tokens.items():
        if model not in prices:
            continue
        plain, cached, output = prices[model]
        fresh = max(0.0, used.get("input", 0.0) - used.get("cached", 0.0))
        out.append({"plan": "chatgpt", "model": model, "key": key, "unit": "credits",
                    "month": (fresh * plain + used.get("cached", 0.0) * cached + used.get("output", 0.0) * output) / 1e6 * MONTH_OVER_WEEK})
    return [item for item in out if not NOT_ROUTING.match(item["key"])]


def money(amount: float, unit: str) -> str:
    return f"${amount:,.0f}" if unit == "usd" else f"{amount:,.0f} credits"


def compare(data: dict, series) -> tuple[list[dict], list[str]]:
    """(what is wrong, as `routingwatch.beaten` words it; the lines of
    evidence). Both empty when the lab could not be read."""
    rows, real, loose = data["rows"], {}, {}
    for item in spent(data, series):
        row = row_of(rows, item["plan"], item["model"], item["key"])
        if row is None:
            slot = loose.setdefault((item["plan"], item["model"], item["unit"]), [0.0, set()])
            slot[0] += item["month"]
            slot[1].add(item["key"])
        else:
            real[id(row)] = real.get(id(row), 0.0) + item["month"]
    wrong, lines = [], []
    for row in rows:
        if id(row) not in real:
            continue
        month, unit = real[id(row)], row["unit"]
        said = f"{row['what']} ({row['plan']}): {money(month, unit)} a month at the last seven days' pace; stated {money(row['average'], unit)} on average and {money(row['peak'], unit)} at the peak"
        lines.append(said)
        if month > row["peak"] * SLACK and month - row["peak"] > LEAST[unit]:
            wrong.append({"kind": "over", "said": said, "fix": "the choice itself, or its row in data/routing-costs.json if the work has grown and the plan has room"})
    for (plan, model, unit), (month, keys) in sorted(loose.items()):
        if month > LEAST[unit]:
            said = f"`{model}` on the {plan} plan: {money(month, unit)} a month at the last seven days' pace, by {', '.join(sorted(keys))}, and no row states it"
            lines.append(said)
            wrong.append({"kind": "unstated", "said": said, "fix": "a row in data/routing-costs.json, with what it is for"})
    return wrong, lines
