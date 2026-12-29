"""Who did a run and what it cost, in words, for the run's comment on its
GitHub issue and on its tracker ticket (Plane, Linear): the ghost as
"Job · Character", each role's plan and model, each role's tokens (input,
of which cached, and output), the outcome, and the ticket's running total
over all its runs (docs/how-it-works.md, "Who did it and what it cost").

Everything comes from the ledgers the job or tick already holds: the
Accounts ledger's `spent` lines (the writer's tokens, written by the trusted
`finish` job) and the Reviews ledger's verdict lines (the gate's and the
second reviewer's model and tokens). Plans and accounts are named as the
store names them ("Claude, account 4", "ChatGPT plan", "Copilot", "Lab");
never an address, a token or a raw id. A role whose tokens no ledger holds
says "tokens not recorded", never a guess.
"""

from __future__ import annotations

import re

# Each review line's engine (markers.ReviewEntry.engine) as the role it played.
ENGINE_ROLES = {"gate": "Gate reviewer", "second": "Reviewer (second)", "standins": "Judge (stand-ins)",
                "prefilter": "Judge (pre-filter)", "first": "Judge (first pass)", "design": "Judge (design)",
                "contract": "Judge (contract check)"}
ROLE_ORDER = ("Writer", "Gate reviewer", "Reviewer (second)", "Judge (first pass)", "Judge (pre-filter)", "Judge (stand-ins)",
              "Judge (design)", "Judge (contract check)")
_LAB_MODELS = re.compile(r"^(hive|qwen[0-9a-z.-]*|local-[a-z0-9.-]+|nemotron[a-z0-9.-]*)$")


def ghost_words(role: str, callsign: str) -> str:
    """`Release · Governor Voss`: the ghost's job (its registry role) and its
    character (its callsign); the callsign alone without a role; '' without one."""
    callsign = str(callsign or "").strip()
    if not callsign:
        return ""
    job = str(role or "").replace("_", " ").strip()
    return f"{job[:1].upper()}{job[1:]} · {callsign}" if job else callsign


def plan_of(family: str, account: int | None = None, model: str = "", families: dict | None = None) -> str:
    """The plan a role drew on, by name. A model decides it when it says
    (a Copilot route, the lab's own); else the writer's family and account."""
    model = str(model or "")
    named = (families or {}).get(model, "")
    if model.startswith("copilot-"):
        return "Copilot"
    if named == "lab" or _LAB_MODELS.match(model) or family == "lab":
        return "Lab"
    if named == "gpt" or model.startswith("gpt-") or family == "gpt":
        return "ChatGPT plan"
    if account:
        return f"Claude, account {int(account)}"
    return "Claude"


def tokens_of(family: str, tokens: dict | None) -> dict | None:
    """One role's tokens as {input, cached, output}, input counting the
    cached part. A `spent` line's counts differ by family: GPT's input
    already holds its cache reads; the lab's and Claude's do not, and
    Claude's cache writes are input too. A review line's {input, output,
    cached} is already in that shape. None when nothing was recorded."""
    tokens = {k: v for k, v in (tokens or {}).items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
    if not tokens:
        return None
    if "cache_read" in tokens or "cache_write" in tokens:
        read, write = tokens.get("cache_read", 0), tokens.get("cache_write", 0)
        total = tokens.get("input", 0) if family == "gpt" else tokens.get("input", 0) + read + write
        return {"input": total, "cached": read, "output": tokens.get("output", 0)}
    return {"input": tokens.get("input", 0), "cached": tokens.get("cached", 0), "output": tokens.get("output", 0)}


def run_roles(run: int, spent: list[dict], reviews: list, writer: dict | None = None, families: dict | None = None) -> list[dict]:
    """The roles of one run: [{role, plan, model, tokens or None}]. `spent`:
    markers.spent_entries; `reviews`: markers.ReviewEntry lines; `writer`:
    {family, account, model, tokens} for the writer when the caller holds
    it already (the finish job), which wins over a spent line."""
    out = []
    mine = [s for s in spent if s.get("run") == run]
    if writer or mine:
        family = (writer or {}).get("family") or (mine[-1]["family"] if mine else "claude")
        account = (writer or {}).get("account") if writer else (mine[-1].get("account") if mine else None)
        raw = (writer or {}).get("tokens") or (mine[-1]["tokens"] if mine else None)
        out.append({"role": "Writer", "plan": plan_of(family, account, families=families), "model": (writer or {}).get("model") or "",
                    "tokens": tokens_of(family, raw)})
    seen = {}
    for entry in reviews:
        if getattr(entry, "run", 0) != run:
            continue
        role = ENGINE_ROLES.get(getattr(entry, "engine", "") or "")
        model = getattr(entry, "model", "") or ""
        if not role or not model:
            continue        # a check's or the tests' verdict: no model was asked
        tokens = tokens_of("", getattr(entry, "tokens", None))
        key = (role, model)
        if key in seen:
            if tokens:
                held = seen[key]["tokens"] or {"input": 0, "cached": 0, "output": 0}
                seen[key]["tokens"] = {k: held[k] + tokens[k] for k in held}
            continue
        seen[key] = {"role": role, "plan": plan_of("", (writer or {}).get("account") if role == "Reviewer (second)" else None, model, families),
                     "model": model, "tokens": tokens}
        out.append(seen[key])
    out.sort(key=lambda r: ROLE_ORDER.index(r["role"]) if r["role"] in ROLE_ORDER else len(ROLE_ORDER))
    return out


def ticket_total(repo: str, issue: int, spent: list[dict], reviews: list, extra: dict | None = None, subject: str = "") -> dict:
    """The ticket's running total over every run the ledgers hold:
    {runs, input, cached, output}. `extra`: {run: roles} for runs whose
    own lines are not in the ledgers read yet (added once, by run)."""
    total = {"input": 0, "cached": 0, "output": 0}
    runs = set()
    for s in spent:
        if s.get("repo") == repo and s.get("issue") == int(issue) and (bool(int(issue)) or (s.get("subject") or "") == subject):
            got = tokens_of(s.get("family", ""), s.get("tokens"))
            runs.add(s.get("run"))
            for k in total:
                total[k] += (got or {}).get(k, 0)
    for entry in reviews:
        if (getattr(entry, "repo", "") == repo and getattr(entry, "issue", 0) == int(issue) and getattr(entry, "model", "")
                and (bool(int(issue)) or (getattr(entry, "subject", "") or "") == subject)):
            got = tokens_of("", getattr(entry, "tokens", None))
            runs.add(getattr(entry, "run", 0))
            for k in total:
                total[k] += (got or {}).get(k, 0)
    for extra_run, roles in (extra or {}).items():
        if extra_run in runs:
            continue
        runs.add(extra_run)
        for role in roles:
            for k in total:
                total[k] += (role.get("tokens") or {}).get(k, 0)
    runs.discard(0)
    return {"runs": len(runs), **total}


def _n(value: int) -> str:
    return f"{int(value):,}"


def _tokens_words(tokens: dict | None) -> str:
    if not tokens:
        return "tokens not recorded"
    return f"{_n(tokens['input'])} in ({_n(tokens['cached'])} cached) · {_n(tokens['output'])} out"


def text(ghost: str, roles: list[dict], outcome: str, total: dict | None) -> str:
    """The block for the run's comment, plain markdown."""
    lines = ["### Who did this run and what it cost"]
    lines.append(f"- Ghost: {ghost or 'not recorded'}")
    for role in roles:
        model = f" · {role['model']}" if role.get("model") else ""
        lines.append(f"- {role['role']}: {role['plan']}{model} · {_tokens_words(role.get('tokens'))}")
    if not any(r["role"] == "Writer" for r in roles):
        lines.append("- Writer: tokens not recorded")
    if outcome:
        lines.append(f"- Outcome: {' '.join(str(outcome).split())[:600]}")
    if total and total.get("runs"):
        lines.append(f"- This ticket so far: {total['runs']} run(s) · {_n(total['input'])} in ({_n(total['cached'])} cached) · {_n(total['output'])} out")
    return "\n".join(lines)
