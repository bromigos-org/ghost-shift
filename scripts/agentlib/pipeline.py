"""A business's sales pipeline as counts (docs/admin.md, "The sales pipeline").

Three of a business's admin reads answer it, as counts only: `sales_counts`
(open prospects by stage now and a week ago, won and lost over the last 7
days against the 7 before), `reply_counts` (replies by kind and class) and
`send_health` (sends, bounces, complaints, replies, DMARC). This module reads
them out of a run's admin numbers (`_admin.json`, or the observe job's output)
and renders the digest's pipeline section from them, by code: no model
writes a number of it.

The admin system shows a count of 1 or 2 as the string "<3", and a change
that would reveal one as null: both are kept as they are ("<3", None), never
guessed at. A value of any other shape is None.

Standard library only, and nothing else of the engine's: the goal keeper and
the lead may take it as it is.
"""

from __future__ import annotations

import base64
import json
import re

READS = ("sales_counts", "reply_counts", "send_health")
# The open stages, in the order the admin system keeps them (its won and lost
# are `closed`, never a stage).
STAGES = ("researched", "contacting", "replied", "meeting", "qualified", "pilot", "proposal")
SMALL = "<3"

_TIME = re.compile(r"20[0-9]{2}-[01][0-9]-[0-3][0-9](?:[T ][0-2][0-9]:[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{1,6})?)?(?:Z|[+-][0-2][0-9]:?[0-5][0-9])?)?")
_URL = re.compile(r"https://[A-Za-z0-9.-]{1,100}(?:/[A-Za-z0-9._~/?&=%-]{0,200})?")
_CODE = re.compile(r"[a-z][a-zA-Z0-9_]{0,39}")
_KINDS = (("positive", "positive"), ("negative", "negative"), ("neutral", "neutral"), ("outOfOffice", "out of office"), ("optOut", "opt-out"))


def count(value):
    """A count as the admin system gave it: a whole number, "<3", or None."""
    if value == SMALL:
        return SMALL
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def change(value):
    """A change in a count: a whole number (negative when it fell), or None
    (hidden because it would reveal a count under 3, or not given)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _pct(value):
    return round(float(value), 1) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100 else None


def _time(value):
    return value if isinstance(value, str) and _TIME.fullmatch(value) else None


def unpack(text: str):
    """The observe job's output (base64 JSON) as a dict, or None."""
    try:
        data = json.loads(base64.b64decode((text or "").encode("ascii"), validate=True).decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def _data(admin, name: str):
    """The answer of one read, when it answered `ok`; else None. `admin` is a
    run's admin numbers (`{"results": {...}}`, as `_admin.json` holds them)."""
    results = admin.get("results") if isinstance(admin, dict) else None
    entry = results.get(name) if isinstance(results, dict) else None
    if isinstance(entry, dict) and entry.get("status") == "ok" and isinstance(entry.get("data"), dict):
        return entry["data"]
    return None


def _unavailable(data) -> list:
    out = []
    for entry in data.get("unavailable") if isinstance(data.get("unavailable"), list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("section"), str) and _CODE.fullmatch(entry["section"]):
            code = entry.get("reasonCode")
            out.append({"section": entry["section"], "reason": code if isinstance(code, str) and _CODE.fullmatch(code) else None})
    return out


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def sales_pipeline(admin):
    """The pipeline from a run's admin numbers, or None when `sales_counts`
    did not answer this run:

        {"stages": [{"stage", "now", "week_ago", "change"}],   # open, in STAGES order
         "total": {"now", "week_ago", "change"},                # open, all stages
         "won": {"last_7_days", "previous_7_days", "change"},
         "lost": {"last_7_days", "previous_7_days", "change"},
         "unavailable": [{"section", "reason"}], "as_of", "url"}

    Each count is a whole number, "<3" or None; each change a whole number or
    None. A stage the answer does not list is left out. The goal keeper's
    reader for a conversion goal (with `stage_count`)."""
    data = _data(admin, "sales_counts")
    if data is None:
        return None
    opened, closed = _dict(data.get("open")), _dict(data.get("closed"))
    found = {}
    for entry in opened.get("stages") if isinstance(opened.get("stages"), list) else []:
        if isinstance(entry, dict) and entry.get("stage") in STAGES and entry["stage"] not in found:
            found[entry["stage"]] = {"stage": entry["stage"], "now": count(entry.get("now")), "week_ago": count(entry.get("weekAgo")),
                                     "change": change(entry.get("change"))}
    total = _dict(opened.get("total"))

    def closed_of(name):
        part = _dict(closed.get(name))
        return {"last_7_days": count(part.get("last7Days")), "previous_7_days": count(part.get("previous7Days")), "change": change(part.get("change"))}
    url = data.get("url")
    return {"stages": [found[s] for s in STAGES if s in found],
            "total": {"now": count(total.get("now")), "week_ago": count(total.get("weekAgo")), "change": change(total.get("change"))},
            "won": closed_of("won"), "lost": closed_of("lost"), "unavailable": _unavailable(data), "as_of": _time(data.get("asOf")),
            "url": url if isinstance(url, str) and _URL.fullmatch(url) else None}


def stage_count(pipeline, stage: str):
    """One open stage's count now (a whole number, "<3", or None)."""
    for entry in (pipeline or {}).get("stages") or []:
        if entry["stage"] == stage:
            return entry["now"]
    return None


def replies(admin):
    """`reply_counts` as {"days", "total", "by_kind", "by_class", "unavailable",
    "as_of"}, or None when it did not answer."""
    data = _data(admin, "reply_counts")
    if data is None:
        return None
    window = _dict(data.get("window"))
    days = window.get("days") if isinstance(window.get("days"), int) and not isinstance(window.get("days"), bool) else None
    return {"days": days, "total": count(data.get("total")),
            "by_kind": {k: count(v) for k, v in _dict(data.get("byKind")).items() if isinstance(k, str) and _CODE.fullmatch(k)},
            "by_class": {k: count(v) for k, v in _dict(data.get("byClass")).items() if isinstance(k, str) and _CODE.fullmatch(k)},
            "unavailable": _unavailable(data), "as_of": _time(data.get("asOf"))}


def sends(admin):
    """`send_health` as {"days", "sent", "bounced", "bounce_rate_pct",
    "complained", "complaint_rate_pct", "replied", "reply_rate_pct", "dmarc",
    "unavailable", "as_of"}, `dmarc` None before the first report; or None
    when it did not answer."""
    data = _data(admin, "send_health")
    if data is None:
        return None
    window, out, dmarc = _dict(data.get("window")), _dict(data.get("sends")), _dict(data.get("dmarc"))
    days = window.get("days") if isinstance(window.get("days"), int) and not isinstance(window.get("days"), bool) else None
    report = None
    if count(dmarc.get("reports")) not in (None, 0):
        report = {"reports": count(dmarc.get("reports")), "messages": count(dmarc.get("messages")), "pass_rate_pct": _pct(dmarc.get("passRatePct")),
                  "last_report_at": _time(dmarc.get("lastReportAt"))}
    return {"days": days, "sent": count(out.get("sent")), "bounced": count(out.get("bounced")), "bounce_rate_pct": _pct(out.get("bounceRatePct")),
            "complained": count(out.get("complained")), "complaint_rate_pct": _pct(out.get("complaintRatePct")),
            "replied": count(out.get("replied")), "reply_rate_pct": _pct(out.get("replyRatePct")), "dmarc": report,
            "unavailable": _unavailable(data), "as_of": _time(data.get("asOf"))}


# ------------------------------------------------------------------ the section

def _n(value) -> str:
    return "?" if value is None else str(value)


def _d(value) -> str:
    return "–" if value is None else (f"+{value}" if value > 0 else str(value))


def _rate(pct, n) -> str:
    said = f"{pct:g}%" if pct is not None else "?"
    return f"{said} ({_n(n)})" if n is not None else said


def _status(admin, name: str) -> str:
    results = admin.get("results") if isinstance(admin, dict) else None
    entry = results.get(name) if isinstance(results, dict) else None
    status = entry.get("status") if isinstance(entry, dict) else None
    return status if isinstance(status, str) and _CODE.fullmatch(status) else "not answered"


def _missing(unavailable) -> str:
    return ", ".join(f"{u['section']}{' (' + u['reason'] + ')' if u['reason'] else ''}" for u in unavailable)


def section(admin, business: str, reads=READS) -> str:
    """The digest's pipeline section, in Markdown, from a run's admin numbers
    (`reads`: the job's own `admin_reads`; only those of READS are drawn).
    '' when the job does not read `sales_counts`."""
    if "sales_counts" not in reads:
        return ""
    title = f"## {business} pipeline\n\n"
    pipe = sales_pipeline(admin)
    if pipe is None:
        return (title + f"*The pipeline was not read this run (sales_counts: {_status(admin, 'sales_counts')}): "
                "nothing here comes from the admin system.*\n\n")
    lines = [title.rstrip("\n"), "",
             f"*Counts from the admin system{', as of ' + pipe['as_of'] if pipe['as_of'] else ''}, written by the script, not a model. "
             "Prospects only. A count of 1 or 2 shows as <3, and a change that would reveal one shows as –.*", ""]
    if pipe["stages"] or pipe["total"]["now"] is not None:
        lines += ["| Open, by stage | Now | A week ago | Change |", "| --- | ---: | ---: | ---: |"]
        lines += [f"| {s['stage'].capitalize()} | {_n(s['now'])} | {_n(s['week_ago'])} | {_d(s['change'])} |" for s in pipe["stages"]]
        t = pipe["total"]
        lines += [f"| **All open** | **{_n(t['now'])}** | **{_n(t['week_ago'])}** | **{_d(t['change'])}** |", ""]
    won, lost = pipe["won"], pipe["lost"]
    if any(v is not None for part in (won, lost) for v in (part["last_7_days"], part["previous_7_days"])):
        lines += ["| Closed | Last 7 days | The 7 before | Change |", "| --- | ---: | ---: | ---: |",
                  f"| Won | {_n(won['last_7_days'])} | {_n(won['previous_7_days'])} | {_d(won['change'])} |",
                  f"| Lost | {_n(lost['last_7_days'])} | {_n(lost['previous_7_days'])} | {_d(lost['change'])} |", ""]
    if "reply_counts" in reads:
        got = replies(admin)
        if got is None:
            lines.append(f"Replies: not read this run (reply_counts: {_status(admin, 'reply_counts')}).")
        elif got["total"] is not None or got["by_kind"]:
            kinds = ", ".join(f"{said} {_n(got['by_kind'][key])}" for key, said in _KINDS if key in got["by_kind"])
            lines.append(f"Replies{', last ' + str(got['days']) + ' days' if got['days'] else ''}: {_n(got['total'])}{' (' + kinds + ')' if kinds else ''}.")
        if got and got["unavailable"]:
            lines.append(f"Replies not available: {_missing(got['unavailable'])}.")
    if "send_health" in reads:
        got = sends(admin)
        if got is None:
            lines.append(f"Sending: not read this run (send_health: {_status(admin, 'send_health')}).")
        else:
            if got["sent"] is not None:
                lines.append(f"Sending{', last ' + str(got['days']) + ' days' if got['days'] else ''}: {_n(got['sent'])} sent; "
                             f"bounces {_rate(got['bounce_rate_pct'], got['bounced'])}, complaints {_rate(got['complaint_rate_pct'], got['complained'])}, "
                             f"replies {_rate(got['reply_rate_pct'], got['replied'])}.")
            dmarc = got["dmarc"]
            if dmarc:
                lines.append(f"DMARC: {_rate(dmarc['pass_rate_pct'], None)} of {_n(dmarc['messages'])} messages passed, in {_n(dmarc['reports'])} reports"
                             f"{' (the last ' + dmarc['last_report_at'] + ')' if dmarc['last_report_at'] else ''}.")
            elif got["sent"] is not None:
                lines.append("DMARC: no report yet.")
            if got["unavailable"]:
                lines.append(f"Sending not available: {_missing(got['unavailable'])}.")
    if pipe["unavailable"]:
        lines.append(f"Pipeline not available: {_missing(pipe['unavailable'])}.")
    if pipe["url"]:
        lines.append(f"[Sales in the admin console]({pipe['url']})")
    return "\n".join(lines).rstrip("\n") + "\n\n"


# ------------------------------------------------------------- the chat line

MAX_LINE = 600
NOT_FOR_THE_LEAD = "not_for_the_lead"


def answer(admin) -> str:
    """One line, at most MAX_LINE characters, for a founder who asked VECTOR
    about the pipeline in their own chat (the lead, docs/lead.md, "The
    pipeline in a founder's chat"): the same counts the brief's section
    shows, by code, "<3" as "<3". What did not answer is said, never filled
    in; parts that do not fit are left out whole, from the end."""
    pipe = sales_pipeline(admin)
    if pipe is None:
        status = _status(admin, "sales_counts")
        if status == NOT_FOR_THE_LEAD:
            return "I can't read the pipeline yet: the lab has not opened sales_counts to me."
        return f"I couldn't read the pipeline just now (sales_counts: {status}). Nothing here is a guess; ask me again in a few minutes."

    def with_change(value, delta):
        return f"{_n(value)}{' (' + _d(delta) + ')' if delta is not None else ''}"
    parts = []
    total, stages = pipe["total"], pipe["stages"]
    head = f"Pipeline{', as of ' + pipe['as_of'] if pipe['as_of'] else ''}: "
    if total["now"] is not None or stages:
        head += f"{_n(total['now'])} open{' (' + _d(total['change']) + ' on a week ago)' if total['change'] is not None else ''}"
        head += (": " + ", ".join(f"{s['stage']} {with_change(s['now'], s['change'])}" for s in stages) + ".") if stages else "."
    else:
        head += "the open stages did not answer."
    parts.append(head)
    won, lost = pipe["won"], pipe["lost"]
    if won["last_7_days"] is not None or lost["last_7_days"] is not None:
        parts.append(f"Last 7 days: won {with_change(won['last_7_days'], won['change'])}, lost {with_change(lost['last_7_days'], lost['change'])}.")
    got = replies(admin)
    if got and got["total"] is not None:
        positive = got["by_kind"].get("positive")
        parts.append(f"Replies{', last ' + str(got['days']) + ' days' if got['days'] else ''}: {_n(got['total'])}"
                     f"{' (' + _n(positive) + ' positive)' if positive is not None else ''}.")
    got = sends(admin)
    if got and got["sent"] is not None:
        parts.append(f"Sending{', last ' + str(got['days']) + ' days' if got['days'] else ''}: {_n(got['sent'])} sent; bounces "
                     f"{_rate(got['bounce_rate_pct'], None)}, complaints {_rate(got['complaint_rate_pct'], None)}, replies {_rate(got['reply_rate_pct'], None)}.")
    if pipe["unavailable"]:
        parts.append(f"Not available: {_missing(pipe['unavailable'])}.")
    parts.append("<3 is a count of 1 or 2.")
    line = ""
    for part in parts:
        if len(line) + len(part) + 1 > MAX_LINE:
            break
        line = f"{line} {part}".strip()
    return line
