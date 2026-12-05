"""A scheduled job's `when` for people (docs/sessions.md, "The Schedules
screen"): the file's own words (`daily 06:35,10:35`, `mon,wed,fri 08:20`,
`monthly 1 09:00`, `hourly :20`; docs/schedules.md) as a structure, as a
sentence ("Every day at 6:35 AM and 10:35 AM"), and as the next runs, in the
job's time zone or the viewer's. Never cron.

The session store carries this file in its image (as it carries
sessionids.py and scrub.py), so the screens, the store and the tick say the
same words. Standard library only; it imports nothing else of agentlib.

The grammar is agentlib/schedules.py's: days (`daily`, `weekdays`,
`weekends`, or a comma list of `mon`..`sun`) and 1 to 8 times `HH:MM` in
order, at least an hour apart; `monthly D HH:MM` with D 1 to 28; `hourly :MM`
for a doctor only. The time zone is the business's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["When", "DAYS", "MAX_TIMES", "parse_file", "to_file", "from_structured", "structured", "words", "next_runs", "occurrences",
           "runs_per_week", "problems", "zone", "time_words", "clock_minutes", "parse_words", "Parsed", "Unsure", "Invalid"]

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
GROUPS = {"daily": frozenset(range(7)), "weekdays": frozenset(range(5)), "weekends": frozenset((5, 6))}
MAX_TIMES = 8
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_WHEN = re.compile(rf"(\S+)\s+({_TIME}(?:,{_TIME})*)")
_HOURLY = re.compile(r"hourly\s+:([0-5][0-9])")
_MONTHLY = re.compile(r"monthly\s+([1-9]|1[0-9]|2[0-8])\s+([01][0-9]|2[0-3]):([0-5][0-9])")
_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


@dataclass(frozen=True)
class When:
    """`kind` is `days` (on `days`, 0 Monday to 6 Sunday, at each of
    `times`), `monthly` (on `day_of_month` at `times[0]`) or `hourly` (every
    hour at `minute`)."""
    kind: str
    days: frozenset = frozenset()
    times: tuple = ()
    day_of_month: int = 0
    minute: int = 0


def zone(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def parse_file(when) -> When | None:
    """The file's `when` as a When, or None when it would not load (the
    loader's grammar: in order, at least an hour apart, at most 8)."""
    if not isinstance(when, str):
        return None
    text = " ".join(when.split()).lower()
    match = _HOURLY.fullmatch(text)
    if match:
        return When("hourly", GROUPS["daily"], (), 0, int(match.group(1)))
    match = _MONTHLY.fullmatch(text)
    if match:
        return When("monthly", frozenset(), ((int(match.group(2)), int(match.group(3))),), int(match.group(1)))
    match = _WHEN.fullmatch(text)
    if not match:
        return None
    slots = tuple((int(t[:2]), int(t[3:])) for t in match.group(2).split(","))
    if len(slots) > MAX_TIMES or any(b[0] * 60 + b[1] - a[0] * 60 - a[1] < 60 for a, b in zip(slots, slots[1:])):
        return None
    spec = match.group(1)
    if spec in GROUPS:
        days = GROUPS[spec]
    else:
        names = spec.split(",")
        if any(n not in DAYS for n in names) or len(set(names)) != len(names):
            return None
        days = frozenset(DAYS.index(n) for n in names)
    return When("days", days, slots)


def to_file(when: When) -> str:
    """The canonical file words: `daily`, `weekdays`, `weekends` when the
    days are exactly those, else the days in week order."""
    if when.kind == "hourly":
        return f"hourly :{when.minute:02d}"
    if when.kind == "monthly":
        h, m = when.times[0]
        return f"monthly {when.day_of_month} {h:02d}:{m:02d}"
    spec = next((name for name, days in GROUPS.items() if days == when.days), None) or ",".join(DAYS[d] for d in sorted(when.days))
    return f"{spec} " + ",".join(f"{h:02d}:{m:02d}" for h, m in when.times)


def structured(when: When) -> dict:
    """What a screen's chips hold: {days, times} (days `daily`, `weekdays`,
    `weekends` or a list of `mon`..`sun`; or {monthly: D}), or {hourly: MM}."""
    if when.kind == "hourly":
        return {"hourly": when.minute}
    if when.kind == "monthly":
        return {"days": {"monthly": when.day_of_month}, "times": [f"{when.times[0][0]:02d}:{when.times[0][1]:02d}"]}
    spec = next((name for name, days in GROUPS.items() if days == when.days), None)
    return {"days": spec or [DAYS[d] for d in sorted(when.days)], "times": [f"{h:02d}:{m:02d}" for h, m in when.times]}


class Invalid(ValueError):
    """A structure that is not a `when`; the message is a plain reason."""


def from_structured(data) -> When:
    """A screen's {days, times} (or {hourly: MM}) as a When. Times are put in
    order and repeats dropped; what the loader would refuse raises Invalid
    with a plain reason (`problems` gives the rest)."""
    if not isinstance(data, dict):
        raise Invalid("say which days and which times")
    if set(data) == {"hourly"}:
        minute = data["hourly"]
        if isinstance(minute, bool) or not isinstance(minute, int) or not 0 <= minute <= 59:
            raise Invalid("an hourly time is a minute, 0 to 59")
        return When("hourly", GROUPS["daily"], (), 0, minute)
    if set(data) != {"days", "times"}:
        raise Invalid("say which days and which times")
    times = data["times"]
    if not isinstance(times, list) or not times or not all(isinstance(t, str) and _HHMM.fullmatch(t) for t in times):
        raise Invalid("times are HH:MM on a 24-hour clock")
    slots = tuple(sorted({(int(t[:2]), int(t[3:])) for t in times}))
    days = data["days"]
    if isinstance(days, dict):
        day = days.get("monthly")
        if set(days) != {"monthly"} or isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 28:
            raise Invalid("a monthly job runs on a day from the 1st to the 28th, so every month has it")
        if len(slots) != 1:
            raise Invalid("a monthly job runs once on its day")
        return When("monthly", frozenset(), slots, day)
    if isinstance(days, str) and days in GROUPS:
        chosen = GROUPS[days]
    elif isinstance(days, list) and days and all(isinstance(d, str) and d in DAYS for d in days):
        chosen = frozenset(DAYS.index(d) for d in days)
    else:
        raise Invalid("days are daily, weekdays, weekends or a list of mon to sun")
    return When("days", chosen, slots)


def problems(when: When, doctor: bool = False) -> list:
    """What the engine refuses, in plain words (empty: it loads)."""
    out = []
    if when.kind == "hourly" and not doctor:
        out.append("Only a doctor runs every hour.")
    if len(when.times) > MAX_TIMES:
        out.append(f"At most {MAX_TIMES} times a day.")
    if any(b[0] * 60 + b[1] - a[0] * 60 - a[1] < 60 for a, b in zip(when.times, when.times[1:])):
        out.append("Times must be at least an hour apart.")
    if when.kind == "days" and not when.days:
        out.append("Pick at least one day.")
    return out


# ------------------------------------------------------------------ words

def time_words(hour: int, minute: int) -> str:
    """6:35 AM, 12:00 PM, 12:05 AM."""
    return f"{(hour % 12) or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _join(parts: list) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _days_words(days: frozenset) -> str:
    if days == GROUPS["daily"]:
        return "Every day"
    if days == GROUPS["weekdays"]:
        return "Every weekday"
    if days == GROUPS["weekends"]:
        return "Saturdays and Sundays"
    if len(days) == 1:
        return f"Every {DAY_NAMES[next(iter(days))]}"
    if len(days) == 6:
        return "Every day but " + DAY_NAMES[next(iter(GROUPS["daily"] - days))]
    return _join([DAY_SHORT[d] for d in sorted(days)])


def _shifted(when: When, job_tz: str | None, viewer_tz: str | None, on: date) -> When | None:
    """The same runs on the viewer's clock, from the week of `on`; None when
    its times land on different days there (then the job's own clock is
    said, with its zone)."""
    if not viewer_tz or zone(viewer_tz) == zone(job_tz) or when.kind == "hourly":
        return when
    src, dst = zone(job_tz), zone(viewer_tz)
    shifts, times = set(), []
    for h, m in when.times:
        local = datetime.combine(on, time(h, m), tzinfo=src).astimezone(dst)
        shifts.add((local.date() - on).days)
        times.append((local.hour, local.minute))
    if len(shifts) != 1:
        return None
    shift = shifts.pop()
    if when.kind == "monthly":
        if shift:
            return None
        return When("monthly", frozenset(), tuple(times), when.day_of_month)
    ordered = tuple(sorted(times))
    return When("days", frozenset((d + shift) % 7 for d in when.days), ordered)


def words(when, job_tz: str | None = None, viewer_tz: str | None = None, now: datetime | None = None) -> str | None:
    """The schedule as one sentence on the viewer's clock (the job's when no
    viewer is given): "Every day at 6:35 AM, 10:35 AM, 2:35 PM and 6:35 PM",
    "Mon, Wed and Fri at 8:20 AM", "Every hour at :20", "On the 1st of every
    month at 9:00 AM". `when` may be the file's words. None when it does not
    load."""
    if isinstance(when, str):
        when = parse_file(when)
    if when is None:
        return None
    if when.kind == "hourly":
        return f"Every hour at :{when.minute:02d}"
    on = (now or datetime.now(timezone.utc)).astimezone(zone(job_tz)).date()
    shown, suffix = _shifted(when, job_tz, viewer_tz, on), ""
    if shown is None:
        shown, suffix = when, f" ({job_tz or 'UTC'} time)"
    at = _join([time_words(h, m) for h, m in shown.times])
    if shown.kind == "monthly":
        return f"On the {_ordinal(shown.day_of_month)} of every month at {at}{suffix}"
    return f"{_days_words(shown.days)} at {at}{suffix}"


# ------------------------------------------------------------- the runs

def occurrences(when, tz_name: str | None, start: datetime, end: datetime) -> list:
    """Every time `when` comes round in [start, end), in UTC, on the local
    clock of `tz_name`: a time the spring change skips comes right after
    the jump, a time the autumn change repeats comes once (the tick's due
    rule, and the store's calendar)."""
    if isinstance(when, str):
        when = parse_file(when)
    if when is None or end <= start:
        return []
    tz = zone(tz_name)
    out = set()
    day = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date() + timedelta(days=1)
    while day <= last:
        if when.kind == "hourly":
            slots = [(h, when.minute) for h in range(24)]
        elif when.kind == "monthly":
            slots = list(when.times) if day.day == when.day_of_month else []
        else:
            slots = list(when.times) if day.weekday() in when.days else []
        for h, m in slots:
            moment = datetime.combine(day, time(h, m), tzinfo=tz).astimezone(timezone.utc)
            if start <= moment < end:
                out.add(moment)
        day += timedelta(days=1)
    return sorted(out)


def next_runs(when, tz_name: str | None, now: datetime, count: int = 5) -> list:
    """The next `count` runs from `now` (UTC times)."""
    if isinstance(when, str):
        when = parse_file(when)
    if when is None:
        return []
    horizon = timedelta(days=2 if when.kind == "hourly" else (70 if when.kind == "monthly" else 15) * max(1, count))
    return occurrences(when, tz_name, now, now + horizon)[:count]


def runs_per_week(when) -> float:
    """How many runs a week `when` plans, on average."""
    if isinstance(when, str):
        when = parse_file(when)
    if when is None:
        return 0.0
    if when.kind == "hourly":
        return 168.0
    if when.kind == "monthly":
        return round(12 / 52.18, 3)
    return float(len(when.days) * len(when.times))


def clock_minutes(when) -> set:
    """The minutes of the day (0 to 1439, the job's clock) it starts on: an
    hourly job every hour's; for the rule that no two jobs share a minute."""
    if isinstance(when, str):
        when = parse_file(when)
    if when is None:
        return set()
    if when.kind == "hourly":
        return {h * 60 + when.minute for h in range(24)}
    return {h * 60 + m for h, m in when.times}


# --------------------------------------------------- words to a schedule
#
# The words box on the Schedules screen ("weekdays at 7, noon and 5, a few
# minutes past"; "every Monday at 9"; "every 2 hours from 6"): a small fixed
# grammar, in code. What it cannot read it says so, with one question, and
# the store may ask a model (sessions/schedpreview.py), whose answer is held
# to the same structure and the same rules. Nothing here guesses a day or a
# time that was not said, except a bare hour's AM or PM (6 to 11 in the
# morning, 12 noon, 1 to 5 in the afternoon, and later times in a list after
# earlier ones) and "morning", "lunch", "after lunch", "afternoon", "evening",
# "end of the day" and "night", which are said back in the answer.

_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
              "twelve": 12, "a": 1, "an": 1, "every": 1}
_DAY_WORDS = {
    "monday": 0, "mondays": 0, "mon": 0, "tuesday": 1, "tuesdays": 1, "tue": 1, "tues": 1, "wednesday": 2, "wednesdays": 2, "wed": 2, "weds": 2,
    "thursday": 3, "thursdays": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fridays": 4, "fri": 4, "saturday": 5, "saturdays": 5, "sat": 5,
    "sunday": 6, "sundays": 6, "sun": 6,
}
_DAY_ALTERNATION = "|".join(sorted(_DAY_WORDS, key=len, reverse=True))
# Named times of day, and what they are taken to mean.
_NAMED = [
    (r"after lunch|after lunchtime", (13, 0)), (r"lunch ?time|lunch|midday|noon|mid-day", (12, 0)), (r"midnight", (0, 0)),
    (r"first thing|start of (?:the )?(?:work ?)?day", (8, 0)), (r"end of (?:the )?(?:work ?)?day|close of business|eod", (17, 0)),
    (r"(?:in the )?early morning", (6, 0)), (r"(?:in the |each |every )?morning", (7, 0)), (r"(?:in the |each |every )?afternoon", (15, 0)),
    (r"(?:in the |each |every )?evening", (18, 0)), (r"(?:at |each |every )?night|tonight|bedtime", (21, 0)),
]
_TIME_TOKEN = re.compile(
    r"(?P<named>" + "|".join(p for p, _t in _NAMED) + r")"
    r"|(?P<half>half past|quarter past|quarter to)\s+(?P<hh>\d{1,2}|" + "|".join(k for k in _NUM_WORDS if k not in ("a", "an", "every")) + r")"
    r"(?:\s*(?P<hhap>a\.?m\.?|p\.?m\.?))?"
    r"|(?P<h>\d{1,2})(?:[:.h](?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?|o'?clock)?"
    r"|(?P<word>" + "|".join(k for k in _NUM_WORDS if k not in ("a", "an", "every")) + r")(?:\s+(?P<wap>a\.?m\.?|p\.?m\.?|o'?clock))?",
    re.I)


@dataclass(frozen=True)
class Parsed:
    """What the words box understood: the schedule, the file's words, and
    `assumed`: the readings it chose that the person did not spell out
    (said back on the screen)."""
    when: When
    file: str
    assumed: tuple = ()


@dataclass(frozen=True)
class Unsure:
    """It could not read the words as a schedule: one question to ask."""
    ask: str


def _clean(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[!?;]", " ", text)
    return " ".join(text.split())


def _days_of(text: str) -> tuple:
    """(days or None, monthly day or 0, the text with the days taken out)."""
    found = re.search(r"\b(?:on the |every month on the |each month on the |the )?(\d{1,2})(?:st|nd|rd|th)?(?: day)? of (?:every|each|the) month\b"
                      r"|\b(?:monthly|every month|each month) on the (\d{1,2})(?:st|nd|rd|th)?\b|\bfirst of (?:the|every|each) month\b", text)
    if found:
        day = int(found.group(1) or found.group(2) or 1)
        return None, day, text.replace(found.group(0), " ")
    if re.search(r"\b(?:monthly|every month|each month|once a month)\b", text):
        return None, -1, text
    if re.search(r"\b(?:every other day|every second day|fortnightly|every two weeks|biweekly|bi-weekly)\b", text):
        return "unsupported", 0, text
    days = set()
    rest = text
    for pattern, chosen in ((r"\b(?:every ?day|each day|daily|7 days a week|seven days a week|every single day|all week)\b", GROUPS["daily"]),
                            (r"\b(?:week ?days?|work ?days?|business days?|working days?|monday (?:to|through|thru|-) friday|mon ?- ?fri)\b",
                             GROUPS["weekdays"]),
                            (r"\b(?:week ?ends|every weekend|on the weekend|saturdays? and sundays?)\b", GROUPS["weekends"])):
        hit = re.search(pattern, rest)
        if hit:
            days |= chosen
            rest = rest.replace(hit.group(0), " ")
    for hit in re.finditer(rf"\b({_DAY_ALTERNATION})\s*(?:-|to|through|thru|till|until)\s*({_DAY_ALTERNATION})\b", rest):
        a, b = _DAY_WORDS[hit.group(1)], _DAY_WORDS[hit.group(2)]
        days |= set(range(a, b + 1)) if a <= b else set(range(a, 7)) | set(range(0, b + 1))
        rest = rest.replace(hit.group(0), " ")
    for hit in re.finditer(rf"\b({_DAY_ALTERNATION})\b", rest):
        days.add(_DAY_WORDS[hit.group(1)])
    rest = re.sub(rf"\b({_DAY_ALTERNATION})\b", " ", rest)
    if re.search(r"\bexcept\b|\bbut not\b", text) and days == GROUPS["daily"]:
        excluded = {_DAY_WORDS[w] for w in re.findall(rf"\b({_DAY_ALTERNATION})\b", text.split("except")[-1].split("but not")[-1])}
        days -= excluded
    return (frozenset(days) if days else None), 0, rest


def _ap(word: str | None) -> str | None:
    if not word:
        return None
    word = word.replace(".", "")
    return "am" if word.startswith("a") else ("pm" if word.startswith("p") else None)


def _times_of(text: str) -> tuple:
    """([(hour, minute, sure)], assumed words, hourly minute or None,
    every-N-hours (n, start, end) or None)."""
    assumed = []
    every = re.search(r"\bevery (\d|two|three|four|five|six) hours?(?: from (\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?(?: (?:to|until|till) (\d{1,2})(?:[:.]\d{2})?\s*(am|pm)?)?)?",
                      text)
    if every:
        n = int(every.group(1)) if every.group(1).isdigit() else _NUM_WORDS[every.group(1)]
        start = int(every.group(2)) if every.group(2) else 6
        if every.group(4) == "pm" and start < 12:
            start += 12
        minute = int(every.group(3)) if every.group(3) else 0
        end = int(every.group(5)) if every.group(5) else 22
        if (every.group(6) == "pm" or (every.group(5) and int(every.group(5)) < start)) and end < 12:
            end += 12
        if not every.group(2):
            assumed.append("from 6:00 AM")
        return [], assumed, None, (n, start, minute, end)
    hourly = re.search(r"\b(?:every hour|hourly|each hour|once an hour)\b(?:\s*(?:at|on)?\s*(?::(\d{2})|(\d{1,2}) (?:minutes )?past(?: the hour)?|"
                       r"(?:the )?(?:top|start) of the hour|half past(?: the hour)?|quarter past(?: the hour)?))?", text)
    if hourly:
        tail = hourly.group(0)
        minute = int(hourly.group(1) or hourly.group(2) or (30 if "half past" in tail else 15 if "quarter past" in tail else 0))
        return [], assumed, minute, None
    times = []
    for hit in _TIME_TOKEN.finditer(text):
        if hit.group("named"):
            word = hit.group("named")
            value = next(t for p, t in _NAMED if re.fullmatch(p, word))
            times.append((value[0], value[1], False if word not in ("noon", "midnight", "midday", "mid-day") else True, word))
            continue
        if hit.group("half"):
            raw = hit.group("hh")
            hour = int(raw) if raw.isdigit() else _NUM_WORDS[raw]
            kind = hit.group("half")
            minute = 30 if kind == "half past" else (15 if kind == "quarter past" else 45)
            if kind == "quarter to":
                hour = (hour - 1) % 12 or 12
            times.append(_hour(hour, minute, _ap(hit.group("hhap"))))
            continue
        if hit.group("h") is not None:
            hour, minute = int(hit.group("h")), int(hit.group("m") or 0)
            ap = _ap(hit.group("ap"))
            before = text[max(0, hit.start() - 12):hit.start()]
            after = text[hit.end():hit.end() + 12]
            # A number that is a count, a minute or a day, not a time.
            if re.search(r"(every|each|up to|for)\s*$", before) and not hit.group("m") and not ap:
                continue
            if re.match(r"\s*(?:minutes?|mins?|hours?|times|days?|weeks?|months?|st\b|nd\b|rd\b|th\b|tickets?|runs?|x\b)", after):
                continue
            if hit.group("m") is None and hour > 23:
                continue
            if hour > 24 or minute > 59:
                continue
            if hit.group("m") and len(hit.group("h")) == 2 and not ap:
                times.append((hour % 24, minute, True, None))
            elif hour > 12:
                times.append((hour % 24, minute, True, None))
            else:
                times.append(_hour(hour, minute, ap))
            continue
        if hit.group("word"):
            before = text[max(0, hit.start() - 12):hit.start()]
            after = text[hit.end():hit.end() + 12]
            if not re.search(r"(?:at|and|,|&|then|or)\s*$", before) or re.match(r"\s*(?:times|minutes?|hours?|days?|a day|tickets?)", after):
                continue
            times.append(_hour(_NUM_WORDS[hit.group("word")], 0, _ap(hit.group("wap"))))
    # "every evening at 7": the part of the day says which 7, and is not a
    # time of its own when a time is given.
    periods = {"morning": "am", "afternoon": "pm", "evening": "pm", "night": "pm"}
    if any(word is None for _h, _m, _s, word in times):
        context = next((ap for _h, _m, _s, word in times if word for name, ap in periods.items() if name in word and "lunch" not in word), None)
        times = [t for t in times if not (t[3] and any(name in t[3] for name in periods) and not t[3].startswith(("first", "end", "early")))]
        if context == "pm":
            times = [(h + 12, m, True, w) if (w is None and not sure and h < 12) else (h, m, sure, w) for h, m, sure, w in times]
        elif context == "am":
            times = [(h - 12, m, True, w) if (w is None and not sure and 12 < h < 18) else (h, m, sure, w) for h, m, sure, w in times]
    # Bare hours in a list after an earlier one: later in the day
    # ("6:35, 10:35, 2:35 and 6:35" is 06:35, 10:35, 14:35, 18:35).
    out, last = [], -1
    for hour, minute, sure, word in times:
        if not sure and word is None and hour < 12 and hour * 60 + minute <= last and (hour + 12) * 60 + minute > last:
            hour += 12
        if word:
            assumed.append(f"{word} as {time_words(hour, minute)}")
        out.append((hour, minute))
        last = hour * 60 + minute
    return out, assumed, None, None


def _hour(hour: int, minute: int, ap: str | None) -> tuple:
    """A 12-hour clock's hour: AM or PM as said, else 6 to 11 in the
    morning, 12 noon, 1 to 5 in the afternoon (said back as assumed)."""
    if ap == "am":
        return (0 if hour == 12 else hour, minute, True, None)
    if ap == "pm":
        return (hour if hour == 12 else hour + 12, minute, True, None)
    if hour == 0 or hour == 24:
        return (0, minute, True, None)
    if hour == 12:
        return (12, minute, True, None)
    if 1 <= hour <= 5:
        return (hour + 12, minute, False, None)
    return (hour, minute, False, None)


def parse_words(text) -> Parsed | Unsure:
    """A person's words as a schedule ("every weekday at 7 and again after
    lunch" → weekdays 07:00,13:00), or one question to ask. The structure
    is held to the engine's rules by `problems` (and the store's preview)."""
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        return Unsure("Say when it should run, for example \"every weekday at 7:05 AM\".")
    clean = _clean(text)
    file = parse_file(clean)
    if file is not None:
        return Parsed(file, to_file(file))
    days, monthly, rest = _days_of(clean)
    if days == "unsupported":
        return Unsure("Every other day isn't a schedule the engine runs. Pick days of the week, for example \"Mon, Wed and Fri\".")
    times, assumed, hourly, every = _times_of(rest)
    few = re.search(r"\b(?:a (?:few|couple of) minutes (?:past|after)|just after|a little after|few minutes past|some minutes past)\b", clean)
    if hourly is not None:
        return Parsed(When("hourly", GROUPS["daily"], (), 0, hourly), f"hourly :{hourly:02d}", tuple(assumed))
    if every is not None:
        n, start, minute, end = every
        times = [(h, minute) for h in range(start, min(end, 23) + 1, n)][:MAX_TIMES]
        if len(times) < 2:
            return Unsure("How often, and between which hours? For example \"every 2 hours from 6 AM to 8 PM\".")
    if re.search(r"\b(?:twice|two times|three times|3 times|four times|4 times|several times|a few times)\b", clean) and not times:
        return Unsure("At which times? For example \"at 7 AM, 1 PM and 6 PM\".")
    if re.search(r"\b(?:every|each) (?:\d+|few|couple of|half(?: an)?|30|15|20) min", clean) or re.search(r"\bhalf[- ]hourly\b|every half hour", clean):
        return Unsure("At most once an hour: pick up to 8 times a day, an hour apart, or every hour for a doctor.")
    if monthly == -1:
        return Unsure("On which day of the month? Say for example \"on the 1st of every month at 9\".")
    if not times:
        if days is None and not monthly:
            return Unsure("When should it run? For example \"every weekday at 7:05 AM\" or \"Mon and Thu at 8:45\".")
        return Unsure("At what time? For example \"at 7:05 AM\".")
    if few:
        times = [(h, m + 5 if m == 0 else m) for h, m in times]
        assumed.append("a few minutes past as five past")
    slots = tuple(sorted(set(times)))
    if monthly:
        if monthly == -1:
            return Unsure("On which day of the month? Say for example \"on the 1st of every month at 9\".")
        if not 1 <= monthly <= 28:
            return Unsure("A monthly job runs on a day from the 1st to the 28th, so every month has it. Which day?")
        if len(slots) != 1:
            return Unsure("A monthly job runs once on its day. At which time?")
        when = When("monthly", frozenset(), slots, monthly)
        return Parsed(when, to_file(when), tuple(assumed))
    if days is None:
        days = GROUPS["daily"]
        if not re.search(r"\b(?:every|each) (?:morning|afternoon|evening|night)\b|\bnightly\b", clean):
            assumed.append("every day")
    when = When("days", days, slots)
    return Parsed(when, to_file(when) if len(slots) <= MAX_TIMES else "", tuple(assumed))
