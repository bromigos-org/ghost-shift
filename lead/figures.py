"""Figures in a founder question (docs/lead.md, "Figures in a question").

A tracker item's title is written once and its figures age: an item titled in
July with the month's revenue and costs was still asked about in December with
July's numbers, though its own later comments said to refresh them and that
one cost had passed another mark. So, when the lead writes a question about
an item whose words quote figures (money, counts, percentages), by code:

  (a) a figure the business reads live (business.yml `figures`: the word the
      tickets use, the admin read that holds it now and the field of its
      answer) is read through the broker's lead read, and the question says
      "now X (was Y in the ticket)";
  (b) every other figure says where it came from and when ("from the ticket
      title, July 2026");
  (c) a newer figure for the same thing in the item's own comments (people's,
      newest first) wins over its title's or description's.

The words around a number name what it is: a word the business configured
(or one of its other words) near it, else an acronym right after or before
it, else the noun right after a count. A number without such a word is still
said with its source, never matched to another.

Standard library only: this file is beside lead.py in the lead's image.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

__all__ = ["Figure", "find", "facts", "reads_for", "live_values", "annotate", "checked_line", "for_model", "fmt", "check", "name_of",
           "unavailable", "NOT_YET", "retitle", "said_now", "stated", "not_had", "named_in"]

# What a business's figure may be called only when business.yml says it is
# that (`cost_of_revenue: true`): what serving the customers costs. Any
# other figure (spend on the business's own work, say) is never called so.
COST_TERMS_RE = re.compile(r"(?i)\b(?:COGS|cost of goods(?: sold)?|costs? of (?:service|services|serving(?: (?:customers|them))?|revenue|sales)"
                           r"|costs? to serve|cost-to-serve|serving costs?|gross margins?)\b")
# The words that put two figures against each other: a gap, a margin, a burn, a break-even. These say it
# wherever they are in a sentence that names both ...
_COMPARE_RE = re.compile(r"(?i)\b(?:gap|margins?|burn(?:s|ing|ed)?|break[- ]?even|profit(?:s|able)?|loss(?:es)?|shortfall|underwater|runway"
                         r"|(?:in|out of) the (?:red|black)|pays? for|paid for)\b")
# ... these only between the two names ("MRR against AI spend", "AI spend is more than MRR"): elsewhere they are
# about something else ("should Studio Max cost more than $29?").
_BETWEEN_RE = re.compile(r"(?i)\b(?:against|versus|vs\.?|minus|less|net|covers?|covered|exceeds?|outweighs?|short of|ratio|difference|compared?"
                         r"|than|over|above|below|under|beats?|tops?|eats?|swamps?|dwarfs?)\b|\s[-−÷<>]\s")
NOT_YET = "not available yet"

# A money amount (a currency sign before, or a code or word after), a
# percentage, or a plain number (a count when a noun follows it).
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_FIGURE_RE = re.compile(
    r"(?<![\w.$€£-])(?:(?P<sign>[$€£])\s?(?P<money>" + _NUMBER + r")(?P<mult>\s?[kKmM]\b)?"
    r"|(?P<plain>" + _NUMBER + r")(?:(?P<pct>\s?%)|(?P<pmult>\s?[kKmM]\b)?\s?(?P<code>USD|EUR|GBP|dollars)\b)?)(?![\w%-]|\.\d)")
_QUALIFIER_RE = re.compile(r"(?i)\b(above|over|more than|under|below|less than|about|around|almost|nearly|at least|at most|~)\s*$")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'&-]*")
_ACRONYM_RE = re.compile(r"[A-Z][A-Z0-9&]{1,7}")
_STOP = frozenset("""a an the and or of in on at to for from by with is are was were be been now still then than this that these those
our their its it we they us them per each every about around above over under below more less nearly almost least most only just
new old up down from was had has have said says say month months mo week weeks day days year years total some any no not
""".split())
_MONTHS = frozenset("""january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec""".split())
# What counts may count: a noun after the number. Ordinals ("3rd"), versions, dates and references are no figures.
_WINDOW_BEFORE, _WINDOW_AFTER = 6, 3
MAX_FIGURES = 12


class Figure(dict):
    """{raw, kind (money | percent | count), value, sign, label, qualifier,
    where (title | description | comment), at (ISO time or ''), start, end}."""


def _value(text: str) -> float:
    return float(text.replace(",", ""))


def _label(text: str, start: int, end: int, kind: str, words: dict) -> str:
    """What a figure at text[start:end] is, or ''."""
    sentence_start = max(text.rfind(c, 0, start) for c in ".!?;\n") + 1
    stops = [i for i in (text.find(c, end) for c in ".!?;\n") if i >= 0]
    sentence_end = min(stops) if stops else len(text)
    # Never past another number: its words are its own.
    digits = [m.end() for m in re.finditer(r"\d", text[:start])]
    sentence_start = max(sentence_start, digits[-1] if digits else 0)
    following = re.search(r"\d", text[end:sentence_end])
    sentence_end = end + following.start() if following else sentence_end
    before_text = text[sentence_start:start]
    # The words after it, up to a comma: "MRR $388, AI cost $675" names $388 MRR, never AI cost.
    after_text = re.split(r",\s", text[end:sentence_end], maxsplit=1)[0]
    before_spans = list(_WORD_RE.finditer(before_text))[-_WINDOW_BEFORE:]
    after_spans = list(_WORD_RE.finditer(after_text))[:_WINDOW_AFTER]
    before = [m.group(0) for m in before_spans]
    after = [m.group(0) for m in after_spans]
    known = {other.casefold(): name for name, others in words.items() for other in (name, *others)}
    # The nearest word that names it, by distance in characters, either side: "MRR ($388) below COGS ($675)"
    # names $388 MRR and $675 COGS. A name the business configured (one word or several) before an acronym
    # at the same distance, the word after before the word before.
    found = []
    low_after = after_text.casefold()
    low_before = before_text.casefold()
    for other, name in known.items():
        if " " in other or "-" in other:
            for m in re.finditer(r"(?<![a-z0-9])" + re.escape(other) + r"(?![a-z0-9])", low_after):
                if m.start() <= (after_spans[-1].end() if after_spans else 0):
                    found.append((m.start(), 0, 0, name))
            for m in re.finditer(r"(?<![a-z0-9])" + re.escape(other) + r"(?![a-z0-9])", low_before):
                if not before_spans or m.end() >= before_spans[0].start():
                    found.append((len(before_text) - m.end(), 0, 1, name))
    for side, spans in ((0, after_spans), (1, before_spans)):
        for m in spans:
            word = m.group(0)
            if word.casefold() in _STOP:
                continue
            distance = m.start() if side == 0 else len(before_text) - m.end()
            if word.casefold() in known:
                found.append((distance, 0, side, known[word.casefold()]))
            elif _ACRONYM_RE.fullmatch(word):
                found.append((distance, 1, side, word))
    if found:
        return min(found)[3]
    # Two-word names the business configured ("AI cost").
    span = " ".join(before + ["#"] + after).casefold()
    for other, name in known.items():
        if " " in other and other in span:
            return name
    if kind in ("count", "percent") and after and after[0].casefold() not in _STOP and after[0].casefold() not in _MONTHS and len(after[0]) >= 3:
        return after[0].lower()
    return ""


def find(text: str, where: str = "", at: str = "", words: dict | None = None) -> list:
    """The figures in a text, in order."""
    words = words or {}
    out = []
    for m in _FIGURE_RE.finditer(text or ""):
        if m.group("sign"):
            kind, number, mult = "money", m.group("money"), m.group("mult")
        elif m.group("pct"):
            kind, number, mult = "percent", m.group("plain"), None
        elif m.group("code"):
            kind, number, mult = "money", m.group("plain"), m.group("pmult")
        else:
            kind, number, mult = "count", m.group("plain"), None
            # A year, a date's part, a version or a lone digit is no count.
            after = text[m.end():m.end() + 12]
            if "." in number or re.match(r"(?:19|20)\d\d$", number) or re.match(r"\s?(?:st|nd|rd|th)\b|[-/:]\d", after) or re.search(r"[-/:]$", text[:m.start()]):
                continue
        value = _value(number) * {"k": 1e3, "m": 1e6}.get((mult or "").strip().lower(), 1)
        label = _label(text, m.start(), m.end(), kind, words)
        if kind == "count" and not label:
            continue
        qualifier = _QUALIFIER_RE.search(text[:m.start()])
        out.append(Figure(raw=m.group(0).strip(), kind=kind, value=value, sign=m.group("sign") or ("$" if m.group("code") in ("USD", "dollars") else ""),
                          label=label, qualifier=(qualifier.group(1).lower() if qualifier else ""), where=where, at=at, start=m.start(), end=m.end()))
    return out[:MAX_FIGURES * 2]


_MONTH_NUMBER = {name: i for i, names in enumerate((("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
                                                     ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"),
                                                     ("october", "oct"), ("november", "nov"), ("december", "dec")), 1) for name in names}
_MONTH_NAME = r"(?:" + "|".join(sorted(_MONTH_NUMBER, key=len, reverse=True)) + r")\.?"
# A date with its year in an item's own words: 2026-07-31, July 31, 2026, 31 July 2026, July 2026.
_DATE_RE = re.compile(r"(?i)\b(?:(?P<iy>(?:19|20)\d\d)-(?P<im>0[1-9]|1[0-2])(?:-(?P<id>[0-3]\d))?"
                      r"|(?P<m1>" + _MONTH_NAME + r")\s+(?:(?P<d1>[0-3]?\d)(?:st|nd|rd|th)?,?\s+)?(?P<y1>(?:19|20)\d\d)"
                      r"|(?P<d2>[0-3]?\d)\s+(?P<m2>" + _MONTH_NAME + r")\s+(?P<y2>(?:19|20)\d\d))\b")


def _dated(text: str, start: int, end: int) -> str:
    """The date the item's words give a figure at text[start:end] (ISO, noon
    UTC), or '': the nearest date with its year in the figure's own sentence
    (a row "2026-07-31: MRR $388.00", "MRR was $350.00 on 30 June 2026")."""
    bounds = [m.end() for m in re.finditer(r"[!?;](?=\s)|\.(?=\s)|\n", text[:start])]
    begin = bounds[-1] if bounds else 0
    after = re.search(r"[!?;](?=\s)|\.(?=\s)|\n", text[end:])
    stop = end + after.start() if after else len(text)
    best = None
    for m in _DATE_RE.finditer(text, begin, stop):
        if m.group("iy"):
            year, month, day = m.group("iy"), int(m.group("im")), int(m.group("id") or 1)
        else:
            year = m.group("y1") or m.group("y2")
            month = _MONTH_NUMBER[(m.group("m1") or m.group("m2")).rstrip(".").casefold()]
            day = int(m.group("d1") or m.group("d2") or 1)
        if not 1 <= day <= 31:
            continue
        distance = start - m.end() if m.end() <= start else m.start() - end
        if best is None or distance < best[0]:
            best = (distance, f"{year}-{month:02d}-{day:02d}T12:00:00Z")
    return best[1] if best else ""


def _key(figure: dict) -> tuple:
    return (figure["label"].casefold(), figure["kind"]) if figure["label"] else ("", figure["kind"], figure["raw"])


def facts(entry: dict, words: dict | None = None) -> list:
    """Each figure the item's title or description quotes, once: {was (the
    item's own figure), newer (the newest comment's figure for the same
    thing, or None), label}. Comments are read newest first."""
    words = words or {}
    own = find(entry.get("title") or "", "title", entry.get("created_at") or "", words)
    text = entry.get("text") or ""
    described = find(text, "description", entry.get("created_at") or "", words)
    for figure in described:
        figure["dated"] = _dated(text, figure["start"], figure["end"])
    # Several description values of one figure (ticket 7: a month's row and older ones): the newest dated one.
    newest: dict = {}
    for figure in described:
        held = newest.get(_key(figure))
        if held is None or (figure["dated"] and figure["dated"] > held["dated"]):
            newest[_key(figure)] = figure
    own += [figure for figure in described if newest[_key(figure)] is figure]
    comments = sorted((c for c in entry.get("comments") or [] if isinstance(c, dict) and isinstance(c.get("text"), str)),
                      key=lambda c: str(c.get("at") or ""), reverse=True)
    out, seen = [], set()
    for figure in own:
        key = _key(figure)
        if key in seen:
            continue
        seen.add(key)
        newer = None
        if figure["label"]:
            for comment in comments:
                found = [f for f in find(comment["text"], "comment", str(comment.get("at") or ""), words) if _key(f) == key]
                if found:
                    newer = found[-1]
                    break
        out.append({"label": figure["label"], "was": figure, "newer": newer})
        if len(out) >= MAX_FIGURES:
            break
    return out


def reads_for(found: list, figures: dict) -> list:
    """The admin reads that hold a found figure now (business.yml `figures`)."""
    names = []
    for fact in found:
        spec = figures.get(fact["label"])
        if spec and spec["read"] not in names:
            names.append(spec["read"])
    return names


def _at_path(data, path: str):
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data if isinstance(data, (int, float)) and not isinstance(data, bool) else None


def live_values(found: list, figures: dict, answer: dict | None, taken_at: str, also=(), missing: dict | None = None) -> dict:
    """{word: (value, read, taken_at)} from the broker's lead read answer,
    for each configured figure the item quotes (`found`) or names (`also`).
    `missing`, when given, gets {word: why} for each it could not have: the
    read's failure, or a field that holds no number (`null`: the admin
    system marks that part unavailable; `absent`; or the type it holds)."""
    results = (answer or {}).get("results") if isinstance(answer, dict) else None
    out = {}
    words = list(dict.fromkeys([fact["label"] for fact in found if fact["label"] in figures] + [w for w in also if w in figures]))
    for word in words:
        spec = figures[word]
        result = results.get(spec["read"]) if isinstance(results, dict) else None
        if not isinstance(result, dict) or result.get("status") != "ok":
            if missing is not None:
                missing[word] = f"read_{str((result or {}).get('status') or 'not_answered')[:20]}" + (
                    f":{str(result.get('why'))[:60]}" if isinstance(result, dict) and result.get("why") else "")
            continue
        value = _at_path(result.get("data"), spec["field"])
        if value is None:
            if missing is not None:
                missing[word] = f"no_number:{spec['field']}:{_what_is(result.get('data'), spec['field'])}"
            continue
        # `unit: cents`: the field holds hundredths of the figure's unit.
        out[word] = (float(value) / (100 if spec.get("unit") == "cents" else 1), spec["read"], taken_at)
    return out


def _what_is(data, path: str) -> str:
    """What a read holds at a path instead of a number, for the log: never a value."""
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return "absent"
        data = data[part]
    return "null" if data is None else type(data).__name__


def named_in(text: str, figures: dict | None) -> list:
    """The configured figures a text names by a word or its label, in order."""
    out = []
    for word, spec in (figures or {}).items():
        for name in (word, *(spec.get("words") or []), *([spec["label"]] if spec.get("label") else [])):
            m = re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", text or "", re.I)
            if m:
                out.append((m.start(), word))
                break
    return [word for _, word in sorted(out)]


def fmt(value: float, like: dict) -> str:
    """A value written as the figure it replaces is."""
    if like["kind"] == "percent":
        return f"{value:.1f}".rstrip("0").rstrip(".") + "%"
    number = f"{value:,.0f}" if float(value).is_integer() or like["kind"] == "count" else f"{value:,.2f}"
    return f"{like['sign']}{number}" if like["kind"] == "money" and like["sign"] else (f"{number} USD" if like["kind"] == "money" else number)


def _month(at: str) -> str:
    try:
        return datetime.fromisoformat(str(at).replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%B %Y")
    except ValueError:
        return ""


def _day(at: str) -> str:
    try:
        moment = datetime.fromisoformat(str(at).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return ""
    return f"{moment.day} {moment.strftime('%b %Y')}"


def _where(figure: dict) -> str:
    return {"title": "the ticket title", "description": "the ticket's description", "comment": "a ticket comment"}.get(figure["where"], "the ticket")


def _as_of(figure: dict) -> str:
    """When a figure was so: the date its own words give it, else when its
    words were written."""
    return figure.get("dated") or figure["at"]


def _source(figure: dict) -> str:
    when = _day(figure["at"]) if figure["where"] == "comment" else _month(_as_of(figure))
    return f"from {_where(figure)}, {when}" if when else f"from {_where(figure)}"


def _said(figure: dict) -> str:
    return f"{figure['qualifier']} {figure['raw']}".strip()


def name_of(label: str, figures: dict | None) -> str:
    """How a question names a figure: its business.yml `label`, word for
    word, else the word the item used."""
    spec = (figures or {}).get(label)
    return spec["label"] if spec and spec.get("label") else label


def unavailable(fact: dict, figures: dict | None) -> bool:
    """A figure the item quotes that the business has no source for and
    that only a configured figure may be: what serving customers costs
    (COGS and the like), unless one of `figures` is that
    (`cost_of_revenue: true`) under this word. Said as not available yet,
    never with the item's old number nor another figure in its place."""
    label = fact["label"]
    if not label or not COST_TERMS_RE.fullmatch(label):
        return False
    spec = (figures or {}).get(label)
    return not (spec and spec.get("cost_of_revenue"))


def _sentences(text: str) -> list:
    return [part for part in re.split(r"[.!?;\n]+", text or "") if part.strip()]


_NEGATION_RE = re.compile(r"(?i)\b(?:not|never|no|isn't|isnt|aren't|wasn't|without|nor)\b")
_MONTHLY = r"(?:\s*/\s*(?:mo|month)\b|\s+(?:a|per)\s+month\b)?"
# An amount said to be a cost term: "COGS ($675/mo)", "COGS is $675", "cost of service at $675", "$675 COGS", "$675/mo in COGS".
_AMOUNT = r"(?:[$€£]\s?\d[\d,]*(?:\.\d+)?(?:\s?[kKmM]\b)?|\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP|dollars)\b)"
_AFTER_TERM_RE = re.compile(r"^\s*(?:\(|:|=|~|\b(?:is|was|are|were|of|at|now|about|around|roughly|above|over|under|below|near|nearly|hit|hits|reached)\b|\s)*"
                            + _AMOUNT, re.I)
_BEFORE_TERM_RE = re.compile(_AMOUNT + _MONTHLY + r"\s*(?:\b(?:in|of|for)\b\s*)?(?:\b(?:monthly|customer|our|the)\b\s*)*$", re.I)


def _named_near(plain: str, start: int, end: int, figures: dict) -> bool:
    """A configured figure that is not a cost of revenue named right beside
    a cost term (within 40 characters, nothing that negates between): "AI
    spend is our COGS"."""
    for word, spec in figures.items():
        if spec.get("cost_of_revenue"):
            continue
        for name in (word, *(spec.get("words") or [])):
            for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", plain, re.I):
                between = plain[m.end():start] if m.end() <= start else plain[end:m.start()] if m.start() >= end else ""
                if (m.end() <= start or m.start() >= end) and len(between) <= 40 and not _NEGATION_RE.search(between) \
                        and not re.search(r"[,;(]|\band\b|\bor\b", between):
                    return True
    return False


def check(text: str, figures: dict | None) -> str:
    """'' when a question's words keep the business's rules for its figures,
    else what they break (docs/lead.md, "Figures in a question"):

    - `cost`: an amount is said to be COGS or a cost of serving customers
      (COST_TERMS_RE), or one of the business's other figures is called
      that, though none of `figures` is one (`cost_of_revenue`). Naming
      the idea is not: "priced below COGS", "customer COGS isn't tracked
      yet", "COGS: not available yet", "not the cost of serving customers";
    - `compared`: a sentence puts two figures one of them says
      `never_compare_with` side by side as a gap, margin, burn or
      break-even (any of _COMPARE_RE's words).

    A configured label is the business's own words and is read as a name."""
    figures = figures or {}
    costed = any(spec.get("cost_of_revenue") for spec in figures.values())
    for sentence in _sentences(text):
        # Each label read as the figure's word, so its own words ("not the cost of serving customers") are no claim.
        plain = sentence
        for word, spec in figures.items():
            if spec.get("label"):
                plain = re.sub(re.escape(spec["label"]), f" {word} ", plain, flags=re.I)
        if not costed:
            for m in COST_TERMS_RE.finditer(plain):
                before = plain[:m.start()]
                if _NEGATION_RE.search(" ".join(before.split()[-3:])):
                    continue
                if _AFTER_TERM_RE.search(plain[m.end():]) or _BEFORE_TERM_RE.search(before) or _named_near(plain, m.start(), m.end(), figures):
                    return "cost"
        for word, spec in figures.items():
            for other in spec.get("never_compare_with") or []:
                if other in figures and _compared(plain, word, spec, other, figures[other]):
                    return "compared"
    return ""


def _spans(text: str, word: str, spec: dict) -> list:
    out = []
    for name in (word, *(spec.get("words") or [])):
        out += [(m.start(), m.end()) for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", text, re.I)]
    return out


def _compared(plain: str, word: str, spec: dict, other: str, other_spec: dict) -> bool:
    """Two figures named in one sentence and put against each other: a gap,
    margin, burn or break-even word anywhere in it, or a word that weighs one
    against the other between their names. Named side by side ("MRR is $612
    and AI spend $1,043") is not."""
    ones, others = _spans(plain, word, spec), _spans(plain, other, other_spec)
    if not ones or not others:
        return False
    if _COMPARE_RE.search(plain):
        return True
    for a in ones:
        for b in others:
            first, second = sorted((a, b))
            if first[1] <= second[0] and _BETWEEN_RE.search(plain[first[1]:second[0]]):
                return True
    return False


def stated(fact: dict, figures: dict | None) -> bool:
    """Whether a figure the item quotes is said at all: only one the
    business configured (`figures`), or one only a configured figure may be
    (`unavailable`: COGS). Every other number of the item (an unlabelled
    one, a July plan row's) is never stated as a figure."""
    return bool(fact["label"]) and (fact["label"] in (figures or {}) or unavailable(fact, figures))


def _once(found: list, figures: dict | None) -> list:
    """The figures stated (`stated`), each name once: ticket 7's description
    quoted COGS as an amount, a count of weeks and weekly rows, and its
    figures line said "COGS: not available yet" three times. Of one name's
    several, its money figure when it has one, else the first."""
    kept: dict = {}
    for fact in found:
        if not stated(fact, figures):
            continue
        name = name_of(fact["label"], figures).casefold()
        held = kept.get(name)
        if held is None or (held["was"]["kind"] != "money" and fact["was"]["kind"] == "money"):
            kept[name] = fact
    return list(kept.values())


def not_had(fact: dict, live: dict, figures: dict | None) -> bool:
    """Said "not available yet": a cost of serving customers with no
    source, or a configured figure its live read did not give (`unread`)."""
    return unavailable(fact, figures) or (fact["label"] in (figures or {}) and fact.get("unread") is True and fact["label"] not in live)


def said_now(found: list, live: dict, figures: dict | None) -> str:
    """The item's figures as they are now, each in a sentence of its own
    (never one against another), for the fixed words: "MRR is now $612."
    for one read live, the label word for word; "COGS is not available
    yet." for one the business has no source for. '' when none moved."""
    out = []
    for fact in _once(found, figures):
        name = fact["label"]
        if not_had(fact, live, figures):
            out.append(f"{name_of(name, figures)} is {NOT_YET}.")
        elif name in live:
            out.append(f"{name_of(name, figures)} is now {fmt(live[name][0], fact['was'])}.")
    return " ".join(dict.fromkeys(out))


# A title that speaks of two figures against each other, or of a break-even, a margin, a burn or a gap, is
# never templated from: it is said in a neutral form (`retitle`).
_TITLE_WEIGHS_RE = re.compile(r"(?i)\b(?:break[- ]?even|breakeven|margins?|burn(?:s|ing|ed)?|gap|profit(?:s|able)?|loss(?:es)?|shortfall"
                              r"|underwater|runway|pays? for|cover(?:s|ed)?)\b")


def _as_money(value: float, spec: dict) -> str:
    like = {"kind": "money", "sign": "$"} if spec.get("unit") == "cents" else {"kind": "count", "sign": ""}
    return fmt(value, like)


_NEUTRAL_RE = re.compile(r"(?:(?P<subject>.+?) )?[Ee]conomics: (?P<parts>.+)")
_PART_RE = re.compile(r"(?P<name>.+?) (?:" + re.escape(NOT_YET) + r"|[$€£]?\d[\d,]*(?:\.\d+)?)")


def _names(word: str, spec: dict) -> tuple:
    return (word, *(spec.get("words") or []), *([spec["label"]] if spec.get("label") else []))


def _neutral(title: str, figures: dict) -> str | None:
    """The subject of a title in the neutral form `retitle` writes ("Studio
    Max economics: MRR not available yet; COGS not available yet"): each
    part a configured figure's name or a cost term, then its amount or "not
    available yet". None for any other title."""
    m = _NEUTRAL_RE.fullmatch(title)
    if not m:
        return None
    for part in m.group("parts").split("; "):
        p = _PART_RE.fullmatch(part.strip())
        name = p.group("name").casefold() if p else ""
        if not name or not (COST_TERMS_RE.fullmatch(name)
                            or any(name == n.casefold() for word, spec in figures.items() for n in _names(word, spec))):
            return None
    return m.group("subject") or ""


def retitle(title: str, found: list, live: dict, figures: dict | None, words: dict | None = None, own=()) -> str:
    """The item's title with its figures as they are now, or '' when there
    is nothing to change or the result would still break the business's
    rules (`check`).

    A title that sets one figure against another (two figures with a word
    that weighs one against the other between them) or speaks of a
    break-even, a margin, a burn or a gap is not templated from: it becomes
    "<its own name> economics: MRR $612; COGS not available yet", each
    figure it names as it is now, apart. Any other title keeps its words:
    a configured figure read live says its value now, one a newer comment
    moved on says that, and one the business has no source for (COGS with
    none configured) or whose live read did not answer says "not available
    yet" in place of its amount. A number that is no configured figure is
    left as it is.

    A title the system already wrote is refreshed the same way: one in the
    neutral form keeps its subject and says each figure as it is now (ticket 7,
    2026-12-11: "Studio Max economics: MRR not available yet; COGS not
    available yet" stayed so on a revision that read MRR live at $265), and
    a configured figure an earlier rewrite said "not available yet" of says
    its value once it is read live."""
    if not title:
        return ""
    figures = figures or {}
    subject = _neutral(title, figures)
    weighs = subject is not None or bool(_TITLE_WEIGHS_RE.search(title))
    if not weighs:
        # Two figures in it, a weighing word between them ("MRR ($388) below COGS ($675)").
        marks = sorted([(f["start"], f["end"]) for f in find(title, words=words)] + [m.span() for m in COST_TERMS_RE.finditer(title)]
                       + [span for word in named_in(title, figures) for span in _spans(title, word, figures[word])])
        weighs = any(_BETWEEN_RE.search(title[a[1]:b[0]]) for a, b in zip(marks, marks[1:]) if a[1] <= b[0] and title[a[1]:b[0]].strip(" ()$"))
    if weighs:
        parts = []
        for word in named_in(title, figures):
            spec = figures[word]
            parts.append(f"{name_of(word, figures)} {_as_money(live[word][0], spec)}" if word in live else f"{name_of(word, figures)} {NOT_YET}")
        for m in COST_TERMS_RE.finditer(title):
            term = " ".join(m.group(0).split())
            if not any(spec.get("cost_of_revenue") for spec in figures.values()) and all(term.casefold() not in p.casefold() for p in parts):
                parts.append(f"{term} {NOT_YET}")
        if not parts:
            return ""
        if subject is None:
            lowered = title.casefold()
            subject = next((name for name in sorted(own, key=lambda n: lowered.find(n.casefold())) if name.casefold() in lowered), "")
        new = f"{subject + ' economics' if subject else 'Economics'}: " + "; ".join(parts)
    else:
        by_key = {_key(fact["was"]): fact for fact in found}
        new = title
        for figure in reversed(find(title, words=words)):
            fact = by_key.get(_key(figure))
            if fact is None or not stated(fact, figures):
                continue
            name = fact["label"]
            if not_had(fact, live, figures):
                tail = re.match(_MONTHLY, new[figure["end"]:])
                end = figure["end"] + (tail.end() if tail else 0)
                new = new[:figure["start"]] + NOT_YET + new[end:]
            elif name in live:
                new = new[:figure["start"]] + fmt(live[name][0], fact["was"]) + new[figure["end"]:]
            elif fact["newer"] is not None:
                q = _QUALIFIER_RE.search(new[:figure["start"]])
                begin = q.start() if q else figure["start"]
                new = new[:begin] + _said(fact["newer"]) + new[figure["end"]:]
        # A configured figure an earlier rewrite said "not available yet" of ("MRR (not available yet) ..."), read live now.
        for word in named_in(new, figures):
            if word not in live:
                continue
            like = next((fact["was"] for fact in found if fact["label"] == word and fact["was"]["kind"] == "money"), None)
            value = fmt(live[word][0], like) if like else _as_money(live[word][0], figures[word])
            for name in sorted(_names(word, figures[word]), key=len, reverse=True):
                new, done = re.subn(r"(?i)((?<![A-Za-z0-9])" + re.escape(name) + r"\s*(?:[:(]\s*)?)" + re.escape(NOT_YET),
                                    lambda m: m.group(1) + value, new, count=1)
                if done:
                    break
    new = " ".join(new.split())
    if new == " ".join(title.split()) or len(new) > 255 or check(new, figures) or _TITLE_WEIGHS_RE.search(new):
        return ""
    return new


def checked_line(found: list, live: dict, limit: int = 300, figures: dict | None = None) -> str:
    """Where each figure came from, in one line for the card's "checked":
    the ones that moved first, as many whole ones as fit in `limit`. Each
    named as business.yml labels it; one the business has no source for
    and may not be guessed at (`unavailable`) is said not available yet."""
    moved, kept = [], []
    for fact in _once(found, figures):
        was, newer, name = fact["was"], fact["newer"], fact["label"]
        if not_had(fact, live, figures):
            kept.append(f"{name_of(name, figures)}: {NOT_YET}")
            continue
        head = f"{name_of(name, figures)}: " if ((figures or {}).get(name) or {}).get("label") else (f"{name} " if name else "")
        said = f"{_where(was)} said {was['raw']}" + (f", {_month(_as_of(was))}" if _month(_as_of(was)) else "")
        if name in live:
            value, read, taken = live[name]
            moved.append(f"{head}now {fmt(value, was)} (read live, {_day(taken) or 'now'}; {said})")
        elif newer is not None:
            moved.append(f"{head}{_said(newer)} ({_source(newer)}; {said})")
        else:
            kept.append(f"{head}{was['raw']} ({_source(was)})")
    parts = moved + kept
    while parts and len("Figures: " + "; ".join(parts) + ".") > limit:
        parts.pop()
    return ("Figures: " + "; ".join(parts) + ".") if parts else ""


def for_model(found: list, live: dict, figures: dict | None = None) -> list:
    """The figures as the model is given them beside the item: what each is
    now and from where, named as business.yml labels it, with the figures
    it must never be put against."""
    out = []
    for fact in _once(found, figures):
        was, newer, name = fact["was"], fact["newer"], fact["label"]
        if not_had(fact, live, figures):
            out.append({"figure": name_of(name, figures), "now": NOT_YET, "source": "the business has no source for it yet", "ticket_said": ""})
            continue
        spec = (figures or {}).get(name) or {}
        apart = [name_of(other, figures) for other in spec.get("never_compare_with") or []]
        rule = {"never_compare_with": apart} if apart else {}
        if name in live:
            out.append({"figure": name_of(name, figures) or was["raw"], "now": fmt(live[name][0], was), "source": f"read live ({live[name][1]})",
                        "ticket_said": was["raw"], **rule})
        elif newer is not None:
            out.append({"figure": name_of(name, figures), "now": _said(newer), "source": _source(newer), "ticket_said": was["raw"], **rule})
        else:
            out.append({"figure": name_of(name, figures) or was["raw"], "now": was["raw"], "source": _source(was), "ticket_said": was["raw"], **rule})
    return out


def annotate(text: str, found: list, live: dict, limit: int, words: dict | None = None) -> str:
    """The text with each stale figure the item quoted said as it is now:
    "now X (was Y in the ticket)" for one read live, the comment's newer
    figure for one a comment moved on. A figure is matched by its kind and
    value (and its word, when it has one). Kept within `limit` characters:
    the shorter "now X" when the long form does not fit, else unchanged."""
    if not text:
        return text
    for fact in found:
        was, newer, name = fact["was"], fact["newer"], fact["label"]
        if fact.get("unavailable"):
            continue
        if name in live:
            long, short = f"now {fmt(live[name][0], was)} (was {was['raw']} in the ticket)", f"now {fmt(live[name][0], was)}"
        elif newer is not None:
            long = short = _said(newer)
        else:
            continue
        for candidate in (long, short):
            changed, done = text, False
            for figure in reversed(find(text, words=words)):
                if figure["kind"] == was["kind"] and abs(figure["value"] - was["value"]) < 1e-9 and (not figure["label"] or not name
                                                                                                      or figure["label"].casefold() == name.casefold()):
                    begin = figure["start"]
                    q = _QUALIFIER_RE.search(changed[:begin])
                    if q and newer is not None and name not in live:
                        begin = q.start()
                    changed, done = changed[:begin] + candidate + changed[figure["end"]:], True
            if done and len(" ".join(changed.split())) <= limit:
                text = changed
                break
    return text
