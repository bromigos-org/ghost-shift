"""What a business's model usage cost, split the four ways it is paid
(ticket 638; docs/schedules.md, "Model costs and quality").

The trace store counts tokens and prices them at each model's list price
(the broker's `POST /v1/traces/costs`, agents broker/tracesread.py). Most of
our calls are not billed that way, so this keeps four numbers apart, by
plan:

- billed: what an API key actually charged (plan `api`): the store's cost;
- subscription allocation: a plan's monthly price, for the window's share
  of the month (plans `claude-max`,
  `chatgpt`, `copilot`; business.yml `traces.plans`). A plan every company
  shares (POOLED: the Claude accounts, the ChatGPT plan, the Copilot plan)
  is priced for the whole pool, and a
  company is allocated its share of the pool's tokens in the window (the
  broker's `pool` counts, over every company): never the whole price to
  each company. With no pool count, its share is unknown and shows $0.00,
  and the note says so;
- local GPU: the lab's own models, at business.yml's figure per million
  tokens (`costs.lab_usd_per_million_tokens`), standing in for power and
  the GPUs' time;
- API-equivalent: what the same tokens would cost at list price (the
  store's own estimate), the yardstick for "is a cheaper model worth it".

And the coverage that says how far to trust it: generations with no ticket
or no family, and the models the store has no price for.

`write_into` gives the model `_costs.json`; `compose` makes the run's
answer: code's headline and coverage, the model's words, and the "For the
page" note of the company's Dossier "Model costs and quality" (code's
tables, then the model's few lines on what stands out). Code decides every
number in them. Standard library only.
"""
from __future__ import annotations

import base64
import json

__all__ = ["unpack", "split", "share", "render", "paid_by", "paid_by_table", "by_schedule", "schedule_table", "schedule_summary", "write_into", "compose", "FILE",
           "SUBSCRIPTIONS", "POOLED"]

FILE = "_costs.json"
SUBSCRIPTIONS = ("claude-max", "chatgpt", "copilot")
# The plans one price covers for every company together (agents broker/tracesread.py POOLED).
POOLED = ("claude-max", "chatgpt", "copilot")
MAX_ROWS = 8
MAX_NOTE = 3900      # the page's note holds 4000 characters (agentlib/pagefile.py)
MAX_SAID = 900       # the model's own words under the tables


def unpack(text: str) -> dict | None:
    """The observe job's output (base64 JSON of the broker's answer), or None
    for anything odd."""
    if not text or len(text) > 4 * 1024 * 1024:
        return None
    try:
        data = json.loads(base64.b64decode(text.encode("ascii"), validate=True).decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("by"), dict) or not isinstance(data.get("totals"), dict):
        return None
    return data


def _tokens(row: dict) -> int:
    return int(row.get("input_tokens") or 0) + int(row.get("output_tokens") or 0)


def split(data: dict, plans: dict, lab_per_million: float) -> dict:
    """{plans: [{plan, calls, tokens, billed_usd, allocated_usd, gpu_usd,
    api_equivalent_usd}], totals: {...}}. `plans`: {plan: monthly_usd}."""
    days = int((data.get("window") or {}).get("days") or 7)
    rows = []
    for row in data["by"].get("plan") or []:
        plan = str(row.get("name") or "unknown")
        tokens, listed = _tokens(row), float(row.get("api_equivalent_usd") or 0)
        price = float(plans.get(plan, 0)) * min(days, 30) / 30 if plan in SUBSCRIPTIONS else 0.0
        if plan in POOLED:
            price *= share(data, plan, tokens) or 0.0
        rows.append({
            "plan": plan, "calls": int(row.get("calls") or 0), "tokens": tokens,
            "billed_usd": round(listed, 2) if plan == "api" else 0.0,
            "allocated_usd": round(price, 2),
            "gpu_usd": round(tokens / 1_000_000 * lab_per_million, 2) if plan == "lab" else 0.0,
            "api_equivalent_usd": round(listed, 2),
        })
    totals = {k: round(sum(r[k] for r in rows), 2) for k in ("billed_usd", "allocated_usd", "gpu_usd", "api_equivalent_usd")}
    totals.update(calls=sum(r["calls"] for r in rows), tokens=sum(r["tokens"] for r in rows))
    return {"days": days, "plans": rows, "totals": totals}


def share(data: dict, plan: str, tokens: int) -> float | None:
    """This company's share of a pooled plan's use in the window: its own
    tokens over the pool's (the broker's `pool` counts, every company's), at
    most 1; None when the pool count is missing or empty."""
    pooled = ((data.get("pool") or {}).get(plan) or {}) if isinstance(data.get("pool"), dict) else {}
    total = pooled.get("tokens") if isinstance(pooled, dict) else None
    if isinstance(total, bool) or not isinstance(total, (int, float)) or total <= 0:
        return None
    return min(1.0, max(0.0, tokens / total))


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _table(rows: list, title: str) -> str:
    if not rows:
        return ""
    lines = [f"| {title} | Calls | Tokens (in / out) | List price |", "| --- | ---: | ---: | ---: |"]
    for row in rows[:MAX_ROWS]:
        lines.append(f"| {row.get('name') or 'unknown'} | {int(row.get('calls') or 0):,} | {int(row.get('input_tokens') or 0):,} / "
                     f"{int(row.get('output_tokens') or 0):,} | {_money(float(row.get('api_equivalent_usd') or 0))} |")
    return "\n".join(lines)


def paid_by(data: dict, subscriptions, days: int) -> list[dict]:
    """Who pays what, and how much of it this company used in the window:
    [{payer, monthly_usd, window_usd, used_usd, others_usd}], one row per
    payer, the largest first. A subscription's window price is its monthly
    price for the window's share of the month; this company used its share
    of the subscription's plan's pool (`share`), the other companies the
    rest. `used_usd` is None when the pool's use could not be read."""
    rows: dict = {}
    for sub in subscriptions or ():
        if not isinstance(sub, dict) or sub.get("plan") not in SUBSCRIPTIONS:
            continue
        usd = float(sub.get("usd") or 0)
        window = usd * min(days, 30) / 30
        mine = next((_tokens(r) for r in (data.get("by") or {}).get("plan") or [] if r.get("name") == sub["plan"]), 0)
        part = share(data, sub["plan"], mine) if mine else (0.0 if share(data, sub["plan"], 0) is not None else None)
        row = rows.setdefault(str(sub.get("payer") or "?"), {"payer": str(sub.get("payer") or "?"), "monthly_usd": 0.0, "window_usd": 0.0,
                                                               "used_usd": 0.0, "others_usd": 0.0})
        row["monthly_usd"] += usd
        row["window_usd"] += window
        if part is None or row["used_usd"] is None:
            row["used_usd"] = row["others_usd"] = None
        else:
            row["used_usd"] += window * part
            row["others_usd"] += window * (1 - part)
    out = sorted(rows.values(), key=lambda r: (-r["monthly_usd"], r["payer"]))
    for row in out:
        for key in ("monthly_usd", "window_usd", "used_usd", "others_usd"):
            row[key] = round(row[key], 2) if row[key] is not None else None
    return out


def paid_by_table(rows: list, company: str, days: int) -> str:
    """The Dossier's "Paid by": each payer's monthly total, and how much of
    what they paid for these days this company and the other companies used."""
    if not rows:
        return ""
    lines = [f"Paid by (what each payer pays, and who used it in these {days} days; the basis for settling up):", "",
             f"| Payer | A month | These {days} days | Used by {company} | Used by the other companies |", "| --- | ---: | ---: | ---: | ---: |"]
    for r in rows:
        used = _money(r["used_usd"]) if r["used_usd"] is not None else "unknown"
        others = _money(r["others_usd"]) if r["others_usd"] is not None else "unknown"
        lines.append(f"| {r['payer']} | {_money(r['monthly_usd'])} | {_money(r['window_usd'])} | {used} | {others} |")
    return "\n".join(lines)


def write_into(data_dir: str, data: dict | None, plans: dict, lab_per_million: float, subscriptions=()) -> dict:
    """`_costs.json` for the model: the store's counts, the split, and why
    there are none when there are none. Returns what it wrote."""
    import os

    if data is None:
        out = {"schema": 1, "usage": None, "split": None, "plans": plans, "subscriptions": list(subscriptions or ()), "lab_usd_per_million_tokens": lab_per_million,
               "why": "the observe job handed over no model usage (the broker or the trace store did not answer, or the lab reads no store for this business)"}
    else:
        out = {"schema": 1, "usage": data, "split": split(data, plans, lab_per_million), "plans": plans, "subscriptions": list(subscriptions or ()),
               "lab_usd_per_million_tokens": lab_per_million, "why": ""}
    with open(os.path.join(data_dir, FILE), "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=1, sort_keys=True)
    return out


def _section(text: str, heading: str) -> tuple[str, str]:
    """(the text without the section, the section's body) for a `## heading`."""
    lines, out, body, inside = (text or "").splitlines(), [], [], False
    for line in lines:
        mark = line.lstrip("#")
        level = len(line) - len(mark)
        if level and mark[:1] == " ":
            if mark.strip().lower() == heading.lower():
                inside = True
                continue
            if inside and level <= 2:
                inside = False
        (body if inside else out).append(line)
    return "\n".join(out).strip(), "\n".join(body).strip()


def _share(cell) -> str:
    """`yes of all`, or a dash when nothing is known yet."""
    if not isinstance(cell, dict):
        return "–"
    yes, no = int(cell.get("yes") or 0), int(cell.get("no") or 0)
    return f"{yes} of {yes + no}" if yes + no else "–"


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _calls(row) -> int | None:
    return _count(row.get("calls")) if isinstance(row, dict) else None


def by_schedule(data: dict) -> dict:
    """The scheduled jobs' calls (control#5399): {rows: the jobs that named
    themselves, nameless: the scheduled jobs' calls with no job name, or None
    when the counts cannot say, others: the calls of work, review and lead
    runs (None likewise), plans: {job: {plan: calls}} or None, complete:
    whether every scheduled job's call is named and its plan counted}.

    The broker counts every call with no schedule tag under "unknown", and
    only a scheduled job's run is tagged with one (schedule.py
    `send_schedule_trace`), so the jobs' calls with no name are the workflow
    `schedule`'s calls less the named jobs'. That holds only when the
    workflow rows hold every call (broker/tracesread.py `aggregate` counts
    each call under exactly one workflow, "unknown" included) and the named
    jobs are no more than the workflow's calls: otherwise it is None, never
    0. `plans` is the broker's count of each job's calls by the plan that
    paid (`schedule_plans`), None when its answer has none: never guessed."""
    by = data.get("by") if isinstance(data.get("by"), dict) else {}
    rows = [r for r in by.get("schedule") or [] if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"]
            and r["name"] != "unknown" and _calls(r) is not None]
    workflows = by.get("workflow") if isinstance(by.get("workflow"), list) else None
    total = _calls(data.get("totals") or {})
    named = sum(_calls(r) for r in rows)
    nameless = others = None
    # A call with no workflow tag (the broker's "unknown" row) could be a scheduled job's that lost every tag: then
    # the workflow counts cannot say how many of the jobs' calls have no name, and the answer is None, never 0.
    if workflows is not None and total is not None and all(_calls(r) is not None for r in workflows) and sum(_calls(r) for r in workflows) == total \
            and not any(_calls(r) and (not isinstance(r.get("name"), str) or r["name"].strip() in ("", "unknown")) for r in workflows):
        ran = sum(_calls(r) for r in workflows if r.get("name") == "schedule")
        if named <= ran:
            nameless, others = ran - named, total - ran
    plans, refused = None, 0
    if isinstance(data.get("schedule_plans"), list):
        plans = {}
        for item in data["schedule_plans"]:
            if not isinstance(item, dict) or not isinstance(item.get("schedule"), str) or not isinstance(item.get("plan"), str) or not _calls(item) \
                    or not item["schedule"].strip() or not item["plan"].strip():
                refused += 1   # a row that cannot be read: what it counted is not known
                continue
            job = plans.setdefault(item["schedule"], {})
            job[item["plan"]] = job.get(item["plan"], 0) + item["calls"]
    # Complete only when the plan rows and the jobs' own counts agree exactly: the same jobs, the same calls each, and
    # every plan named. A plan row for a job the counts do not have, or a job with no plan row, is not complete.
    complete = (nameless == 0 and plans is not None and not refused and set(plans) == {r["name"] for r in rows}
                and all(sum((plans.get(r["name"]) or {}).values()) == _calls(r) and "unknown" not in (plans.get(r["name"]) or {}) for r in rows))
    return {"rows": rows, "nameless": nameless, "others": others, "plans": plans, "complete": complete}


def nameless_words(jobs: dict) -> str:
    """The coverage line's part on the scheduled jobs' calls with no job name."""
    if jobs["nameless"] is None:
        return ("the scheduled jobs' calls without a job name could not be counted (the workflow counts are missing, do not add up, "
                "or some calls have no workflow)")
    return f"{jobs['nameless']:,} scheduled jobs' calls without a job name"


def schedule_summary(jobs: dict, names: int | None = None) -> str:
    """The jobs the Claude subscription paid for, and how far that list can
    be trusted: "no job" only when every scheduled job's call is named and
    its plan counted. Kept on the page whatever else is cut."""
    plans, rows = jobs["plans"], jobs["rows"]
    if plans is None:
        return "Which plan paid for each scheduled job is not counted by the broker yet." if rows or jobs["nameless"] else ""
    claude = [r["name"] for r in rows if (plans.get(r["name"]) or {}).get("claude-max")]
    if claude:
        listed = claude if names is None else claude[:names]
        if len(listed) == len(claude):
            line = "On the Claude subscription (claude-max): " + ", ".join(listed) + "."
        elif listed:
            line = (f"On the Claude subscription (claude-max): {len(claude):,} jobs: " + ", ".join(listed)
                    + f" and {len(claude) - len(listed):,} more jobs not named here for room.")
        else:
            line = f"On the Claude subscription (claude-max): {len(claude):,} jobs, not named here for room."
    elif jobs["complete"]:
        line = "No scheduled job used the Claude subscription (claude-max)."
    else:
        line = "No named scheduled job is counted on the Claude subscription (claude-max)."
    if not jobs["complete"]:
        line += (" Incomplete: some scheduled jobs' calls have no job name or no plan counted, or the counts could not say, "
                 "so jobs may be missing from this.")
    return line


def schedule_table(jobs: dict, limit: int | None = None) -> str:
    """The Dossier's calls per scheduled job and the plans that paid for
    them, at most `limit` jobs (None: all), the rest said in one line, never
    left out quietly. Empty when no call named its job."""
    rows, plans = jobs["rows"], jobs["plans"]
    if not rows:
        return ""
    shown = rows if limit is None else rows[:limit]
    out = []
    if shown:
        lines = ["| Scheduled job | Calls | Tokens | Paid by |", "| --- | ---: | ---: | --- |"]
        for row in shown:
            paid = "not counted" if plans is None else ", ".join(
                f"{plan} {calls:,}" for plan, calls in sorted((plans.get(row["name"]) or {}).items(), key=lambda kv: (-kv[1], kv[0]))) or "–"
            lines.append(f"| {row['name']} | {_calls(row):,} | {_tokens(row):,} | {paid} |")
        out.append("\n".join(lines))
    rest = rows[len(shown):]
    if rest:
        out.append(f"{len(rest):,} more scheduled jobs not shown here for room ({sum(_calls(r) for r in rest):,} calls).")
    if jobs["others"]:
        out.append(f"{jobs['others']:,} calls came from work, review and lead runs, not a scheduled job.")
    return "\n\n".join(out)


def quality_table(quality: dict) -> str:
    """Quality beside cost, by writer family: what became of the work runs'
    changes (the broker's read of their scores, agentlib/attemptscores.py).
    Empty when there are no scores yet."""
    rows = (quality or {}).get("family") or []
    if not rows:
        return ""
    lines = ["| Writer | Merged in 7 days | Merged in 30 days | Reverted in 30 days | Started again in 30 days | Reviews approved | Hours to merge (median) |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in rows[:MAX_ROWS]:
        reviews = row.get("reviews") or {}
        approved = {"yes": reviews.get("approve", 0), "no": reviews.get("reject", 0) + reviews.get("error", 0)}
        hours = row.get("merged_hours_median")
        lines.append(f"| {row.get('name') or 'unknown'} | {_share(row.get('merged_7d'))} | {_share(row.get('merged_30d'))} | "
                     f"{_share(row.get('reverted_30d'))} | {_share(row.get('fixed_again_30d'))} | {_share(approved)} | "
                     f"{hours if hours is not None else '–'} |")
    return "Quality, by writer (each labelling's change, scored by code from the ledgers):\n\n" + "\n".join(lines)


def render(data: dict, plans: dict, lab_per_million: float, company: str, room: int = MAX_NOTE, subscriptions=()) -> tuple[str, str, str]:
    """(the headline, the coverage line, the page's note): every number from
    code. The note fits in `room` characters, its narrowest tables dropped first."""
    spent = split(data, plans, lab_per_million)
    t, cov = spent["totals"], data.get("coverage") or {}
    head = (f"{company}'s model usage over the last {spent['days']} days: {t['calls']:,} model calls, {t['tokens']:,} tokens. "
            f"Paid: {_money(t['billed_usd'])} billed, {_money(t['allocated_usd'])} of subscriptions, {_money(t['gpu_usd'])} of the lab's GPUs; "
            f"at list price the same tokens would have cost {_money(t['api_equivalent_usd'])}.")
    unset = [p for p in SUBSCRIPTIONS if any(r["plan"] == p for r in spent["plans"]) and not plans.get(p)]
    if unset:
        head += f" No monthly price is set for {', '.join(unset)}, so its share shows $0.00."
    for r in spent["plans"]:
        if r["plan"] in POOLED and plans.get(r["plan"]):
            part = share(data, r["plan"], r["tokens"])
            pool_tokens = int((((data.get("pool") or {}).get(r["plan"]) or {}).get("tokens")) or 0) if part is not None else 0
            head += (f" {r['plan']} is one ${float(plans[r['plan']]):,.0f} a month for every company together; {company}'s part is its share of the "
                     f"pool's tokens in these {spent['days']} days, {round(100 * part)}% ({r['tokens']:,} of {pool_tokens:,}), so "
                     f"{_money(r['allocated_usd'])}." if part is not None else
                     f" {r['plan']} is one price for every company together, and the pool's use in these days could not be read, so "
                     f"{company}'s part shows $0.00.")
    if any(r["plan"] == "lab" for r in spent["plans"]) and not lab_per_million:
        head += " No figure is set for the lab's GPUs, so they show $0.00."
    split_lines = ["| Plan | Calls | Tokens | Billed | Subscription share | Lab GPUs | At list price |", "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in spent["plans"]:
        split_lines.append(f"| {r['plan']} | {r['calls']:,} | {r['tokens']:,} | {_money(r['billed_usd'])} | {_money(r['allocated_usd'])} | "
                           f"{_money(r['gpu_usd'])} | {_money(r['api_equivalent_usd'])} |")
    unpriced = ", ".join(f"{u['model']} ({int(u['calls']):,} calls)" for u in cov.get("unpriced_models") or []) or "none"
    jobs = by_schedule(data)
    coverage = (f"Coverage: {int(cov.get('generations') or 0):,} model calls counted; {int(cov.get('no_ticket') or 0):,} work or review calls "
                f"without a ticket; {int(cov.get('no_family') or 0):,} without a writer family; {nameless_words(jobs)}. Models with no price in the store: {unpriced}.")
    by, tickets = data["by"], data.get("tickets") or []
    payers = paid_by_table(paid_by(data, subscriptions, spent["days"]), company, spent["days"])
    parts = [head, ("\n".join(split_lines) if spent["plans"] else "") + (f"\n\n{payers}" if payers else ""), quality_table(data.get("quality") or {}),
             _table(by.get("model") or [], "Model"),
             _table(by.get("workflow") or [], "Workflow"), _table(by.get("ghost") or [], "Ghost"), _table(by.get("project") or [], "Project"),
             ("Costliest tickets at list price: " + "; ".join(f"{x['ticket']} {_money(float(x.get('api_equivalent_usd') or 0))}" for x in tickets[:5]) + ".")
             if tickets else "", schedule_table(jobs), schedule_summary(jobs), coverage]
    # project, ghost, tickets, workflow, model go first; then the scheduled jobs' table shrinks, saying how many
    # jobs it no longer shows. The plan split, quality, the headline, the Claude jobs and the coverage stay.
    drop = [6, 5, 7, 4, 3]
    shrink = [MAX_ROWS, 3, 0]
    note = "\n\n".join(p for p in parts if p)
    while len(note) > room and (drop or shrink):
        if drop:
            parts[drop.pop(0)] = ""
        else:
            parts[8] = schedule_table(jobs, shrink.pop(0))
        note = "\n\n".join(p for p in parts if p)
    # Last, the Claude jobs' names shorten, saying how many it no longer names; its warning and the coverage stay whole.
    names = len(jobs["rows"])
    while len(note) > room and names > 0:
        names = names // 2
        parts[9] = schedule_summary(jobs, names)
        note = "\n\n".join(p for p in parts if p)
    return head, coverage, note[:room]


def compose(costs: dict, answer: str, company: str) -> str:
    """The run's answer as the digest and the page take it: code's headline
    and coverage first, the model's words, then `## For the page` with
    code's tables and, under them, the model's own page section."""
    rest, said = _section(answer, "For the page")
    said = said[:MAX_SAID].rsplit(" ", 1)[0] + "…" if len(said) > MAX_SAID else said
    usage = (costs or {}).get("usage")
    if not usage:
        why = (costs or {}).get("why") or "the observe job handed over no model usage"
        line = f"No model usage this run: {why}."
        return f"{line}\n\n{rest}\n\n## For the page\n\n{line}\n"
    tail = f"\n\n### What stands out\n\n{said}" if said else ""
    head, coverage, note = render(usage, costs.get("plans") or {}, float(costs.get("lab_usd_per_million_tokens") or 0), company,
                                  room=MAX_NOTE - len(tail), subscriptions=costs.get("subscriptions") or ())
    return f"{head}\n\n{coverage}\n\n{rest}\n\n## For the page\n\n{note}{tail}\n"
