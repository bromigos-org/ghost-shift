"""Acts a schedule asks for: things its business makes through its own
product, under a budget its founders set (docs/tools.md).

A schedule with the tool `admin-create` and `may_create` above 0 may ask
for acts. The model only writes them in its answer, in one fenced block
labelled `admin-acts`: a list of `{"act": "<name>", "arguments": {...},
"why": "one line"}`, the names and fields from `_admin.json`'s `acts`. The
file job checks their shape and the job's cap and writes them into the
digest as a request block (an HTML comment no rendered digest shows). The
tick takes a request only from a digest github-actions[bot] opened for a
run of that schedule, writes each act down in the `Acts <yyyy-mm>` ledger
once by its key, and its tracker step hands them to the broker (`POST
/v1/admin/act`), which checks every field against the act's own limits,
reserves under the budget, makes it, and settles what it cost. The Status
step then says on the digest what was made and what it cost
(`digest_note`). The model never calls a tool and never holds a credential.

An argument may be `@1.link` or `@1.id` (up to `@8`): the thing item 1 of
the same run made (a video, then its draft in the business's calendar).

Large fields (docs/tools.md, "Large fields"): a text argument may hold up to
MAX_TEXT_CHARS (32,000) characters, the broker's ceiling for an act's
`string` field (a whole draft). Every step here carries it whole, never cut:
the request block in the digest, the line in the Acts ledger, the request to
the broker. GitHub refuses an issue body or a comment over GITHUB_MAX_CHARS,
so a run's acts, as the request block writes them (JSON, every character
ASCII-escaped), hold at most MAX_BLOCK_CHARS; an act that would pass that is
not asked, and the digest says which act and which field (never the value).
Standard library only.
"""

from __future__ import annotations

import json
import math
import re

__all__ = ["extract", "check", "problem", "block", "requests", "key", "comment", "lines", "digest_note", "made_results", "spend_line", "TITLE", "BODY", "MONTHS",
           "MAX_PER_RUN", "MAX_PER_TICK", "RESULT_KIND", "MAX_TEXT_CHARS", "MAX_BLOCK_CHARS", "GITHUB_MAX_CHARS"]

TITLE = "Acts"
BODY = ("The things the system asked the business's own product to make, one line each, written by the tick before it sends them; what each "
        "cost is in the broker's spend ledger and on the digest that asked (docs/tools.md).")
MONTHS = 2
# A run's acts: at most its `may_create`, never more than this (schedules.py
# MAX_MAY_CREATE). A tick sends a run's acts together (a later one may use
# what an earlier one made), so a tick takes at least one whole run.
MAX_PER_RUN = 8
MAX_PER_TICK = 8
RESULT_KIND = "act"
# A text argument's most characters: the broker's ceiling for an act's
# `string` field (broker/admin.py MAX_TEXT_CHARS). The act's own `max` is
# the broker's to hold; this only keeps anything longer out of the digest.
MAX_TEXT_CHARS = 32000
# The most characters GitHub takes in an issue's body or a comment.
GITHUB_MAX_CHARS = 65536
# A run's acts as the request block writes them: room for one 32,000-character
# draft in its JSON escaping (an article's quotes add about a tenth) and the
# rest of the run's acts, with the digest's own text and footer beside it in
# one issue body (scripts/schedule.py `fit_issue`). Each act's line in the
# Acts ledger is smaller still.
MAX_BLOCK_CHARS = 48000
_FENCE = re.compile(r"```admin-acts\s*\n(.*?)\n```", re.S)
_BLOCK = re.compile(r"<!-- agent-act-request schedule=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15})\n(\[[^\n]{0,%d}\])\nagent-act-request -->"
                    % MAX_BLOCK_CHARS)
_KEY = re.compile(r"schedule/[a-z0-9][a-z0-9-]{0,48}/[0-9]{1,15}/[1-9]")
_LINE = re.compile(r"\A<!-- agent-act key=(\S{1,120}) run=([0-9]{1,15}) -->\n```json\n(\{[^\n]{1,%d}\})\n```" % MAX_BLOCK_CHARS)
_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _value_problem(value) -> str:
    """'' for a plain value an act's argument may be, else what is wrong
    with it (never the value)."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int):
        return "" if 0 <= value <= 10**9 else "a whole number from 0 to 10^9"
    if isinstance(value, str):
        if len(value) > MAX_TEXT_CHARS:
            return f"longer than {MAX_TEXT_CHARS} characters"
        return "not plain text" if _CONTROL.search(value) or "<!--" in value or "-->" in value else ""
    if isinstance(value, list):
        ok = len(value) <= 50 and all(isinstance(v, str) and not _value_problem(v) and len(v) <= 200 for v in value)
        return "" if ok else "a list of at most 50 texts of at most 200 characters"
    return "not a plain value"


def problem(entry) -> str:
    """'' when one act is of the shape the file job takes, else what is
    wrong, naming the field and never its value."""
    if not isinstance(entry, dict) or set(entry) - {"act", "arguments", "why"} or not isinstance(entry.get("arguments"), dict):
        return "not {act, arguments, why}"
    if not isinstance(entry.get("act"), str) or not _NAME.fullmatch(entry["act"]):
        return "not an act's name"
    arguments = entry["arguments"]
    if len(arguments) > 20:
        return "more than 20 arguments"
    for name, value in arguments.items():
        if not isinstance(name, str) or not _FIELD.fullmatch(name):
            return "an argument without a field's name"
        wrong = _value_problem(value)
        if wrong:
            return f"`{name}`: {wrong}"
    why = entry.get("why", "")
    if not isinstance(why, str) or len(why) > 300 or _CONTROL.search(why) or "<!--" in why or "-->" in why:
        return "`why`: not one line of at most 300 characters"
    return ""


def check(entry) -> dict | None:
    """One act as the file job takes it: {"act": "<name>", "arguments":
    {...}, "why": "..."}, the arguments plain values. The broker checks each
    field against the act's real limits."""
    if problem(entry):
        return None
    return {"act": entry["act"], "arguments": entry["arguments"], "why": " ".join(entry.get("why", "").split())}


def _payload(made) -> str:
    """How a request block and a ledger line write acts: JSON, every
    character ASCII-escaped, and no `--` (an HTML comment holds it)."""
    return json.dumps(made, separators=(",", ":"), ensure_ascii=True).replace("--", "-\\u002d")


def _largest(entry: dict) -> str:
    sizes = {name: len(_payload(value)) for name, value in entry["arguments"].items()}
    return max(sizes, key=sizes.get) if sizes else "why"


def extract(answer: str, cap: int) -> tuple[str, list, list[str]]:
    """(the answer without its `admin-acts` block, the checked acts, at most
    `cap`, notes)."""
    notes: list[str] = []
    found = list(_FENCE.finditer(answer or ""))
    if not found:
        return answer or "", [], notes
    match = found[-1]
    text = (answer[:match.start()] + answer[match.end():]).strip()
    try:
        raw = json.loads(match.group(1))
    except ValueError:
        return text, [], ["the admin-acts block was not JSON"]
    if not isinstance(raw, list):
        return text, [], ["the admin-acts block was not a list"]
    out = []
    for number, entry in enumerate(raw, 1):
        made = check(entry)
        if made is None:
            wrong = problem(entry)
            name = entry.get("act") if isinstance(entry, dict) and isinstance(entry.get("act"), str) and _NAME.fullmatch(entry["act"]) else ""
            notes.append(f"dropped act {number}" + (f" ({name})" if name else "") + f" of another shape: {wrong}")
        elif len(out) >= min(cap, MAX_PER_RUN):
            notes.append(f"dropped an act over this job's {min(cap, MAX_PER_RUN)}")
        elif len(_payload(out + [made])) > MAX_BLOCK_CHARS:
            # Whole or not at all: GitHub refuses a longer issue body, and an
            # argument is never cut. Said by the act and its largest field.
            notes.append(f"did not ask act {number} ({made['act']}): with the acts before it, its arguments (the largest `{_largest(made)}`) "
                         f"pass the {MAX_BLOCK_CHARS} characters a digest holds for a run's acts")
        else:
            out.append(made)
    return text, out, notes


def block(schedule_id: str, run: int, made: list) -> str:
    payload = _payload(made)
    if len(payload) > MAX_BLOCK_CHARS:
        # `extract` keeps a run's acts within it; never a block the tick would not read.
        raise ValueError("a run's acts pass MAX_BLOCK_CHARS")
    return f"<!-- agent-act-request schedule={schedule_id} run={int(run)}\n{payload}\nagent-act-request -->"


def requests(body: str) -> list:
    """[(schedule id, run, [act])] of a digest's request blocks."""
    out = []
    for match in _BLOCK.finditer(body or ""):
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        if isinstance(data, list):
            out.append((match.group(1), int(match.group(2)), [made for made in map(check, data[:MAX_PER_RUN]) if made]))
    return out


def key(schedule_id: str, run: int, number: int) -> str:
    return f"schedule/{schedule_id}/{int(run)}/{int(number)}"


def comment(made_key: str, run: int, entry: dict, note: str) -> str:
    if not _KEY.fullmatch(made_key) or check(entry) is None:
        raise ValueError("bad Acts ledger line")
    payload = _payload(entry)
    if len(payload) > MAX_BLOCK_CHARS:
        # Never a comment GitHub refuses or `lines` cannot read back: one
        # act from a request block is never this long.
        raise ValueError("an Acts ledger line passes MAX_BLOCK_CHARS")
    return f"<!-- agent-act key={made_key} run={int(run)} -->\n```json\n{payload}\n```\n{' '.join(note.split())[:300]}"


def lines(comments: list, author: str) -> list:
    out = []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        match = _LINE.match(item.get("body") or "")
        if not match or not _KEY.fullmatch(match.group(1)):
            continue
        try:
            entry = check(json.loads(match.group(3)))
        except ValueError:
            continue
        if entry is not None:
            out.append({"key": match.group(1), "run": int(match.group(2)), "act": entry})
    return out


def _amount(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "?"
    return f"{value:g}"


_LINK = re.compile(r"https://[A-Za-z0-9.-]{1,200}(/[A-Za-z0-9._~/%-]{0,300})?")


def digest_note(results: list) -> str:
    """What a run's acts made and what each cost, for its digest: from the
    broker's results (shaped by the broker: an id, a link on the business's
    own hosts, a status, the cost and the period's total). Plain lines; a
    link is shown only when it is a plain https address."""
    shown = []
    for result in results:
        act = result.get("act") if isinstance(result.get("act"), str) and _NAME.fullmatch(result["act"]) else "an act"
        unit = result.get("unit") if isinstance(result.get("unit"), str) and re.fullmatch(r"credits|[a-z]{3}", result["unit"]) else ""
        made = result.get("made") if isinstance(result.get("made"), dict) else {}
        word = result.get("result")
        why = str(result.get("why") or "")[:80]
        why = re.sub(r"[^A-Za-z0-9 _.:$\[\]-]", "", why)
        if word in ("made", "present"):
            ident = made.get("id") if isinstance(made.get("id"), str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", made["id"]) else "?"
            link = made.get("link") if isinstance(made.get("link"), str) and _LINK.fullmatch(made["link"]) else ""
            line = f"- Made {act} `{ident}`" + (f" ({link})" if link else "") + f": {_amount(result.get('cost'))} {unit}"
            if word == "present":
                line += " (made earlier; not made again)"
            elif why and why != "ok":
                line += f" ({why})"
        elif word == "unknown":
            line = f"- {act}: no answer after it was sent; counted at {_amount(result.get('cost'))} {unit} until the product's own bill says otherwise"
        else:
            line = f"- {act}: {word or 'refused'} ({why or 'no reason'})" + (f", {_amount(result.get('cost'))} {unit} counted" if result.get("cost") else "")
        shown.append(line)
    if not shown:
        return ""
    last = results[-1]
    total = ""
    if last.get("budget") is not None:
        total = (f"\n\nSpent {_amount(last.get('spent'))} of {_amount(last.get('budget'))} {last.get('unit') or ''} this period "
                 f"({last.get('period') or '?'}), {_amount(last.get('left'))} left.")
    return "**Made with the business's own tools** (docs/tools.md):\n\n" + "\n".join(shown) + total + _made_marker(results)


# The digest note's hidden line: each act's key, name, result, cost and unit
# as the broker settled them, for the jobs channel (agentlib/jobposts.py),
# which says what a run made and what it cost beside the run. An HTML
# comment no rendered digest shows; never an id, a link or an argument.
_MADE = re.compile(r"^<!-- agent-acts-made (\[[^\n]{0,8000}\]) -->$", re.MULTILINE)
_UNIT = re.compile(r"credits|[a-z]{3}")
MADE_RESULTS = ("made", "present")


def _made_entry(result) -> dict | None:
    """One act's result as the hidden line keeps it, or None when it is of
    another shape (a bad key, name or unit; a cost that is not a plain
    amount of at least 0)."""
    if not isinstance(result, dict):
        return None
    made_key, act, unit, cost = result.get("key"), result.get("act"), result.get("unit"), result.get("cost")
    if not (isinstance(made_key, str) and _KEY.fullmatch(made_key) and isinstance(act, str) and _NAME.fullmatch(act)):
        return None
    if not isinstance(result.get("result"), str) or not re.fullmatch(r"[a-z_]{1,20}", result["result"]):
        return None
    if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or not 0 <= cost <= 10**9):
        return None
    return {"key": made_key, "act": act, "result": result["result"], "cost": cost,
            "unit": unit if isinstance(unit, str) and _UNIT.fullmatch(unit) else None}


def _made_marker(results: list) -> str:
    kept = [entry for entry in map(_made_entry, results[:MAX_PER_TICK]) if entry]
    return f"\n\n<!-- agent-acts-made {_payload(kept)} -->" if kept else ""


def made_results(comments: list, author: str) -> list | None:
    """What a digest's acts came to, read back from the Status step's notes
    on it (`digest_note`'s hidden line), only those `author` wrote: a list of
    {key, act, result, cost, unit}, one per act key. A confirmed outcome
    survives a later replay that does not confirm what was made.
    None when no such note is there yet."""
    found = None
    for item in comments or []:
        if not isinstance(item, dict) or (item.get("user") or {}).get("login") != author:
            continue
        for match in _MADE.finditer(item.get("body") or ""):
            try:
                data = json.loads(match.group(1))
            except ValueError:
                continue
            if isinstance(data, list):
                found = found if found is not None else {}
                for entry in map(_made_entry, data[:MAX_PER_TICK]):
                    if entry:
                        previous = found.get(entry["key"])
                        if previous and previous["result"] in MADE_RESULTS and entry["result"] not in MADE_RESULTS:
                            continue
                        found.pop(entry["key"], None)
                        found[entry["key"]] = entry
    return None if found is None else list(found.values())


def spend_line(totals: list) -> str:
    """One line for the weekly recap or the retro: spend against budget per
    connection (the broker's totals, `/v1/admin/spend` or `_admin.json`)."""
    parts = []
    for item in totals or []:
        if not isinstance(item, dict) or not isinstance(item.get("connection"), str):
            continue
        part = (f"{item['connection']}: {_amount(item.get('spent'))} of {_amount(item.get('budget'))} {item.get('unit') or ''} this "
                f"{item.get('period') or 'period'} ({item.get('acts') or 0} made")
        if item.get("refused_for_budget_24h"):
            part += f", {item['refused_for_budget_24h']} refused for the budget today"
        if item.get("held"):
            part += f", held: {', '.join(str(h) for h in item['held'][:5])}"
        if item.get("switch") == "off":
            part += ", switched off"
        parts.append(part + ")")
    return ("Spend: " + "; ".join(parts) + ".") if parts else ""
