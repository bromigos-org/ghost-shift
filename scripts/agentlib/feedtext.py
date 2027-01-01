"""The status feed as text: the short summary the `Status` issue shows on a
phone (`render_summary`), the whole picture in Markdown (`render_markdown`),
and the plain-text picture `scripts/status.py` prints.

Standard library only. It reads no business.yml and talks to nobody.

The issue holds no data since 2026-12-17: until then its body also carried
the whole feed as a JSON block, the feed grew past what fits there (70,079
characters against a limit of 60,000), every list was cut to one card, and
the shift doctor, which read the block, saw only those. The whole feed is the
tick's own file (docs/status-feed.md, "Reading it").

Both pictures lead with the feed's `headline` and show the work in the feed's
lanes, each item under the `lane` and with the `phrase` the feed gives it
(agentlib/feed.py makes those; nothing here maps a state to words). A feed
written before the lanes existed has neither: its items then stand under the
lane of the list they are in, with the feed's own word for their state.

Text other people wrote (issue titles, check names, error messages) is
everything `md` and `plain` are given. In Markdown it stands in a code span,
on one line, with its backticks replaced (`md`). There GitHub reads nothing:
no Markdown, no HTML, no mention, no link, no reference to an issue or a
commit, no closing keyword. And it is never a line of its own, so never a
fence or a tag.
"""

from __future__ import annotations

import re
import textwrap
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import prompts, sanitizer

__all__ = ["md", "own", "plain", "render_markdown", "render_summary", "summary_fit", "summary_times", "render_text", "outline", "LISTS", "HOMES",
           "OTHERS", "display_lane"]

# The lists of the feed that are cut when the tick's file would be too long
# (agentlib/feed.py `fit_file`); `omitted` says how many entries each lost.
LISTS = ("working", "waiting", "needs_person", "proposed", "recent", "decisions", "warnings", "person_finished")

_URL = re.compile(r"^https?://[A-Za-z0-9.-]{1,200}(?::[0-9]{1,5})?(?:/[A-Za-z0-9._/-]{0,400})?$")
_TIME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
# What the system's own words are made of (`own`), and a link's text. No
# dot and no slash, so no address; then nothing GitHub links by itself: no
# `GH-12`, no run of hex digits long enough to be a commit.
_OWN = re.compile(r"^[A-Za-z0-9 ,:;()-]{0,200}$")
_REFERENCE = re.compile(r"(?i)gh-[0-9]|[0-9a-f]{7}")
_LINK_TEXT = re.compile(r"^[A-Za-z0-9 .#-]{1,150}$")
# What stands between the fixed words of a phrase and its reason, and
# between the parts of the headline (agentlib/feed.py `SEP`).
_SEP = " \u00b7 "
# A merged card whose change is confirmed live (the feed's `recent[]`
# `state`, feed.DONE_STATES): the word it is shown with instead
# of "Merged". feed.DONE_WORDS says the same (feed imports this module).
_SHIPPED = "Shipped"
# The lanes in the order they are shown: (id, the title when the feed gives
# none, the list whose entries stand there when they name no lane, what to
# say when the lane is empty).
_LANES = (
    ("needs_you", "Needs you", "needs_person", "Nothing needs you."),
    ("proposed", "Proposed", "proposed", "Nothing is proposed."),
    ("working", "Working", "working", "No agent is running and no pull request is on its way."),
    ("waiting", "Waiting", "waiting", "Nothing is waiting."),
    ("done", "Done", "recent", "Nothing finished in the last 7 days."),
)
# The lane of each list's entries when they name none (a feed from before the lanes).
HOMES = {home: lane for lane, _title, home, _empty in _LANES}
# An entry that needs a person but that triage made someone else's to decide:
# the feed's `lead` lane (agentlib/feed.py LEAD_LANE), or, in a feed from
# before that lane, a Needs-you entry whose `owner_level` is false (the
# coordinator's, which VECTOR takes where the lead moves stopped work,
# docs/lead.md "Triage"). It stands in a section of its own, never under the
# owner's "Needs you" (2026-12-02: 22 such cards were counted as "and 22 more,
# not shown" under "Nothing needs you."; 2026-12-03: 77 stood in `needs_you`).
# `OTHERS` is that section's key in `omitted_lanes`.
OTHERS = "others"
_LEAD = "lead"
_OTHERS_TITLE, _OTHERS_EMPTY = "With VECTOR", "Nothing waits on VECTOR."


def display_lane(entry: dict, home: str):
    """Where an entry of the list `home` is shown: the lane it names (or its
    list's lane when it names none, or a lane this reader does not know),
    `OTHERS` for one in the `lead` lane or a Needs-you entry that is not the
    owner's, or None for one the system leaves alone (`lane` null). The file's cut counts what it
    leaves out by this too (agentlib/feed.py `fit_file`), so a section's "and N
    more" is that section's own."""
    if "lane" in entry and entry["lane"] is None:
        return None
    if entry.get("lane") == _LEAD:
        return OTHERS
    lane = entry["lane"] if isinstance(entry.get("lane"), str) and entry["lane"] in HOMES.values() else HOMES.get(home, home)
    return OTHERS if lane == "needs_you" and entry.get("owner_level") is False else lane


# ------------------------------------------------------------- escaping

def md(text, limit: int = 300) -> str:
    """Text someone else wrote, for one place in the middle of a Markdown
    line: as a code span, or '' for no text.

    GitHub reads far more than Markdown in a body: mentions, issue and
    commit references, bare addresses, emoji names, formulas, and it may read
    more tomorrow. A backslash stops none of those. Inside a code span none
    of them is read, and neither is Markdown or HTML, so that is where the
    text goes. A code span ends only at a backtick or the end of its block,
    so the text is put on one line and its backticks become apostrophes.

    Before that, the sanitiser's and the prompts' rules: no invisible or
    control characters, credential-shaped strings redacted, mentions, closing
    keywords and workflow commands broken, capped."""
    text = sanitizer.redact_secrets(sanitizer.strip_invisible_characters(str(text if text is not None else "")))
    text = prompts.one_line(text, limit).replace("`", "'").strip()
    return f"`{text}`" if text else ""


def own(text) -> str:
    """Text the system made itself (a time, a count, a stage, a schedule's
    id), for the Markdown part: as it is when it holds nothing but letters,
    digits, spaces and plain punctuation, and nothing GitHub would link; as
    a code span otherwise."""
    text = str(text if text is not None else "")
    return text if _OWN.match(text) and not _REFERENCE.search(text) else md(text)


def plain(text, limit: int = 400) -> str:
    """Text someone else wrote, for a terminal: on one line, capped, with no
    control character (so no escape sequence), nothing invisible, and no
    credential-shaped string."""
    text = sanitizer.redact_secrets(sanitizer.strip_invisible_characters(str(text if text is not None else "")))
    return " ".join(text.split())[:limit]


def _zone(feed: dict):
    try:
        return ZoneInfo(str(feed.get("timezone") or "UTC"))
    except (ValueError, OSError, LookupError):
        return timezone.utc


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not _TIME.match(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _rows(feed: dict, key: str) -> list[dict]:
    value = feed.get(key)
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _number(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _label(entry: dict) -> str:
    number = _number(entry.get("issue")) or _number(entry.get("pr"))
    return f"{entry.get('repo') or '?'}#{number}" if number else str(entry.get("repo") or "?")


def outline(feed: dict) -> dict:
    """The feed as the picture both screens draw: a head, then sections of
    rows: the five lanes, then the schedules, the accounts and the warnings.
    A section is (heading, rows, what to say when it is empty, how many rows
    are not shown, further lines). A row is {tag, label, url, title, bits,
    why, links}: `tag` (the fixed words of the item's phrase), `label` and
    `bits` are the system's own words, `title` and `why` are text other
    people wrote. Every time is in the feed's time zone; a time on the day
    the feed was written is shown as HH:MM, any other with its date. Nothing
    here looks at the clock, so the same feed always gives the same picture."""
    zone = _zone(feed)
    written = _moment(feed.get("generated_at"))
    today = written.astimezone(zone).date() if written else None

    def when(value) -> str:
        moment = _moment(value)
        if moment is None:
            return ""
        local = moment.astimezone(zone)
        return local.strftime("%H:%M") if local.date() == today else local.strftime("%a %d %b %H:%M")

    def counts(key: str) -> str:
        window = feed.get("counts").get(key) if isinstance(feed.get("counts"), dict) else None
        window = window if isinstance(window, dict) else {}
        parts = {name: f"{window[name] if _number(window.get(name)) is not None else '?'} {name}"
                 for name in ("started", "merged", "stuck", "blocked", "rejected")}
        merge_counts = feed.get("merge_counts")
        merges = merge_counts.get(key) if isinstance(merge_counts, dict) else None
        if isinstance(merges, dict) and all(_number(merges.get(name)) is not None for name in ("ghost_merged", "person_finished")):
            ghost = "" if merges.get("ghost_merged_complete") else "at least "
            person = "" if merges.get("person_finished_complete") else "at least "
            noun = "merge" if merges["ghost_merged"] == 1 else "merges"
            parts["merged"] = f"{ghost}{merges['ghost_merged']} ghost {noun}, {person}{merges['person_finished']} person-finished"
        return ", ".join(parts.values())

    def row(tag, entry=None, title="", bits=(), why="", links=()) -> dict:
        entry = entry or {}
        found = list(links)
        # The label links to the issue; the pull request and the run follow.
        first = entry.get("issue_url") if _number(entry.get("issue")) else entry.get("pr_url")
        if _number(entry.get("issue")) and _number(entry.get("pr")) and entry.get("pr_url"):
            found.append((f"PR #{entry['pr']}", entry["pr_url"]))
        if entry.get("run_url"):
            found.append(("run", entry["run_url"]))
        return {
            "tag": str(tag), "label": _label(entry) if entry else "", "url": first or entry.get("url") or "",
            "title": title or entry.get("title") or "", "bits": [str(bit) for bit in bits if bit], "why": why or "", "links": found,
        }

    def since(value, word="since") -> str:
        return f"{word} {when(value)}" if when(value) else ""

    def words(entry: dict, fallback) -> tuple[str, str]:
        """(the fixed words of an entry's phrase, its reason). The reason is
        the entry's `why`; a phrase that ends in that reason gives its words
        without it, so the reason is shown once, as other people's text."""
        phrase, why = entry.get("phrase"), entry.get("why") if isinstance(entry.get("why"), str) else ""
        if not isinstance(phrase, str) or not phrase.strip():
            return str(fallback or "?").replace("_", " "), why
        head, _, tail = phrase.partition(_SEP)
        return (head if tail and why and why.startswith(tail) else phrase), why

    def working(entry: dict) -> dict:
        tag, why = words(entry, entry.get("stage"))
        bits = [
            f"step {str(entry['step']).replace('_', ' ')}" if entry.get("step") and not entry.get("phrase") else "",
            f"attempt {entry['attempt']}" if _number(entry.get("attempt")) else "",
            {"gpt": "written by GPT", "lab": "written by the lab's model"}.get(entry.get("family"), "") or (f"account {entry['account']}" if _number(entry.get("account")) else ""),
            since(entry.get("started_at")),
        ]
        return row(tag, entry, bits=bits, why=why)

    def waiting(entry: dict) -> dict:
        tag, why = words(entry, entry.get("kind") or "waiting")
        return row(tag, entry, why=why)

    def needs(entry: dict) -> dict:
        tag, why = words(entry, entry.get("kind"))
        return row(tag, entry, bits=[since(entry.get("since"))], why=why)

    def proposed(entry: dict) -> dict:
        tag, why = words(entry, "proposed")
        return row(tag, entry, bits=[since(entry.get("filed_at"), "filed")], why=why)

    def recent(entry: dict) -> dict:
        tag, why = words(entry, entry.get("outcome"))
        if entry.get("outcome") == "merged" and entry.get("state") == "shipped" and tag.endswith("Merged"):
            tag = tag[:-len("Merged")] + _SHIPPED    # a trial card keeps its mark
        minutes, reviewers = entry.get("minutes"), entry.get("reviewers")
        bits = [
            when(entry.get("at")), {"gpt": "written by GPT", "lab": "written by the lab's model"}.get(entry.get("family"), "") or (f"account {entry['account']}" if _number(entry.get("account")) else ""),
            f"{entry['turns']} turns" if _number(entry.get("turns")) is not None else "",
            f"{max(1, round(minutes))} min" if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) else "",
            "reviewed by " + " and ".join(str(name) for name in reviewers) if isinstance(reviewers, list) and reviewers else "",
        ]
        return row(tag, entry, bits=bits, why=why)

    # Every entry goes to the lane it names; one that names none (a feed from
    # before the lanes) to the lane of its list. An entry whose lane is null
    # is one the system leaves alone: counted below, not shown.
    makers = {"needs_person": needs, "proposed": proposed, "working": working, "waiting": waiting, "recent": recent}
    lanes: dict[str, list] = {lane: [] for lane in [*HOMES.values(), OTHERS]}
    left_alone = 0
    for _lane, _title, home, _empty in _LANES:
        entries = _rows(feed, home)
        if home == "recent":
            entries = sorted([*entries, *_rows(feed, "person_finished")], key=lambda e: str(e.get("at") or ""), reverse=True)
        for entry in entries:
            lane = display_lane(entry, home)
            if lane is None:
                left_alone += 1
                continue
            lanes[lane].append(makers[home](entry))
    if _number(feed.get("ignored")) is not None:
        left_alone = max(0, feed["ignored"])  # the feed's own count: it is not cut with the list
    titles = {entry.get("id"): entry.get("title") for entry in _rows(feed, "lanes") if isinstance(entry.get("title"), str) and entry.get("title")}

    schedules = []
    for entry in _rows(feed, "schedules"):
        said = entry.get("last_words") or str(entry.get("last_outcome") or "?").replace("_", " ")
        last = f"last run {when(entry.get('last_run_at'))}: {said}" if when(entry.get("last_run_at")) else "no run seen"
        links = [(text, url) for text, url in (("digest", entry.get("digest_url")), ("run", entry.get("last_run_url"))) if url]
        links += [(_label(ticket), ticket.get("url")) for ticket in _rows(entry, "tickets") if ticket.get("url")]
        # The planner's sentence for a schedule is the system's own; `own`
        # still puts it in a code span if it holds anything but plain words.
        bits = [str(entry.get("name") or ""), str(entry.get("when") or ""), since(entry.get("next_at"), "next"), last, str(entry.get("note") or "")]
        schedules.append(row(entry.get("id") or "?", bits=bits, links=links))
    accounts = []
    for entry in _rows(feed, "accounts"):
        resting = entry.get("state") == "resting"
        fraction = entry.get("utilization")
        used = ""
        if isinstance(fraction, (int, float)) and not isinstance(fraction, bool) and isinstance(entry.get("window"), str):
            used = f"{round(fraction * 100)}% of {entry['window'].replace('_', ' ')} used" + (f", resets {when(entry.get('resets_at'))}" if when(entry.get("resets_at")) else "")
        accounts.append(row(f"account {entry.get('number')}", bits=[(since(entry.get("until"), "resting until") or "resting") if resting else "available", used]))
    warnings = [row("warning", title=str(text)) for text in (feed.get("warnings") if isinstance(feed.get("warnings"), list) else [])]
    # The judgement calls agents made, for a glance: what, then why and how
    # to undo it, all of it the agents' text.
    decided = []
    for entry in _rows(feed, "decisions"):
        why = " · ".join(part for part in (f"why: {entry['why']}" if isinstance(entry.get("why"), str) and entry.get("why") else "",
                                            f"to undo: {entry['undo']}" if isinstance(entry.get("undo"), str) and entry.get("undo") else "") if part)
        decided.append(row("decided", entry, title=str(entry.get("what") or ""), bits=[when(entry.get("at"))], why=why))

    omitted = feed.get("omitted") if isinstance(feed.get("omitted"), dict) else {}
    # What the cut left out of each section (agentlib/feed.py `fit_file`); a feed
    # from before `omitted_lanes` says it by list only.
    by_lane = feed.get("omitted_lanes") if isinstance(feed.get("omitted_lanes"), dict) else None

    def more(lane: str, home) -> int:
        return (_number(by_lane.get(lane)) or 0) if by_lane is not None else (_number(omitted.get(home)) or 0) if home else 0

    sections, ids = [], []
    for lane, title, home, empty in _LANES:
        after = [f"{left_alone} more that the system leaves alone, not shown"] if lane == "waiting" and left_alone else []
        sections.append((str(titles.get(lane) or title), lanes[lane], empty, more(lane, home), after))
        ids.append(lane)
        if lane == "needs_you" and (lanes[OTHERS] or more(OTHERS, None)):
            sections.append((str(titles.get(_LEAD) or _OTHERS_TITLE), lanes[OTHERS], _OTHERS_EMPTY, more(OTHERS, None), []))
            ids.append(OTHERS)
    if decided or _number(omitted.get("decisions")):
        sections.append(("Decisions made", decided, "", _number(omitted.get("decisions")) or 0, []))
        ids.append("decisions")
    ids += ["schedules", "accounts"]
    sections += [("Schedules", schedules, "No schedules.", 0, []), ("Accounts", accounts, "No Claude account is configured.", 0, [])]
    if warnings:
        sections.append(("Warnings", warnings, "", _number(omitted.get("warnings")) or 0, []))
        ids.append("warnings")
    return {
        "business": str(feed.get("business") or "?"),
        "enabled": feed.get("enabled") is True,
        "headline": feed.get("headline") if isinstance(feed.get("headline"), str) else "",
        "as_of": written.astimezone(zone).strftime("%a %d %b %Y, %H:%M %Z") if written else "an unknown time",
        "stale_after": when(feed.get("stale_after")),
        "today": counts("today"), "seven_days": counts("seven_days"),
        # The tick's line on the ready tickets that did not start (`ready_held`), or "".
        "ready": str(feed["ready_held"].get("line") or "") if isinstance(feed.get("ready_held"), dict) else "",
        "tick_url": feed.get("tick_url") or "",
        "sections": sections, "section_ids": ids,
    }


# ----------------------------------------------------------------- Markdown

_DOT = " \u00b7 "


def _link(text: str, url) -> str:
    """A Markdown link to an address the system built; anything else is text."""
    if not isinstance(url, str) or not _URL.match(url):
        return own(text)
    return f"[{text if _LINK_TEXT.match(text) else md(text)}]({url})"


def render_markdown(feed: dict, most: dict | None = None) -> str:
    """The picture in Markdown: one short line per item, every item a link.
    Text other people wrote stands in code spans (`md`); the system's own
    words are plain (`own`). With `most` (section id -> how many rows) only
    those sections, each with that many rows and how many more there are:
    what the Status issue shows (`render_summary`)."""
    view = outline(feed)
    lines = []
    if view["headline"]:
        lines += ["**" + _DOT.join(own(part) for part in view["headline"].split(_SEP)) + "**", ""]
    lines += [
        f"**Agents: {'on' if view['enabled'] else 'OFF'}**{_DOT}as of {own(view['as_of'])}{_DOT}{own(view['business'])}",
        "",
        f"- **Today:** {own(view['today'])}",
        f"- **7 days:** {own(view['seven_days'])}",
    ]
    if view["ready"]:
        lines.append(f"- **Ready tickets:** {md(view['ready'], 2000)}")
    for section, (heading, rows, empty, more, after) in zip(view["section_ids"], view["sections"]):
        if most is not None:
            if section not in most:
                continue
            kept = max(0, most[section])
            rows, more, after = rows[:kept], more + max(0, len(rows) - kept), []
            empty = "" if more else empty
        lines += ["", f"### {own(heading)}", ""]
        if not rows and empty:
            lines.append(empty)
        for row in rows:
            # The fixed words of the phrase, the first of them in bold.
            said = [own(part) for part in row["tag"].split(_SEP)]
            parts = [f"**{said[0]}**"] + said[1:]
            parts += [part for part in (_link(row["label"], row["url"]) if row["label"] else "", md(row["title"], 200)) if part]
            parts += [own(bit) for bit in row["bits"]]
            parts += [md(row["why"])] if row["why"] else []
            parts += [_link(text, url) for text, url in row["links"]]
            lines.append("- " + _DOT.join(parts))
        if more:
            lines.append(f"- and {int(more)} more, not shown")
        lines += [f"- and {own(line)}" for line in after]
    note = "The tick rewrites this when something changed, and at least once an hour."
    if view["stale_after"]:
        note += (
            f" If it is past {own(view['stale_after'])} and this still shows the time above, the tick is not running: "
            "the kill switch is off, the tick is disabled, or it is failing."
        )
    if view["tick_url"]:
        note += " " + _link("The run that wrote this", view["tick_url"]) + "."
    lines += ["", "---", note]
    return "\n".join(lines)


# What the Status issue shows: the headline and the counts (in the head), what
# needs the owner, what is being worked on and what went wrong. Never the
# schedules, the accounts or the lists of what waits or happened: the headline
# counts those, and the whole picture is on the Command Center.
SUMMARY_SECTIONS = {"needs_you": 10, "working": 10, "warnings": 5}
# The last line of the issue: the times of the feed it was made from, which
# the next tick (agentlib/feed.py `unchanged`) and the shift doctor (is the
# issue still written?) read. Nothing else in the body is read by anything.
_TIMES = re.compile(r"^<!-- agent-status generated_at=(\S*) stale_after=(\S*) tick_url=(\S*) -->$")


def render_summary(feed: dict, limit: int) -> str:
    """The whole body of the `Status` issue, at most `limit` characters
    however large the feed is: fewer rows until it fits, then the text cut at
    a line's end. The line with the feed's times is always whole and last."""
    return summary_fit(feed, limit)["body"]


def summary_fit(feed: dict, limit: int) -> dict:
    """How the `Status` issue's summary fits `limit`: {body, limit, chars,
    share, cut, dropped, lost}. `body` is what `render_summary` gives. `share` is
    what each section's rows were divided by (1 when every section keeps its
    SUMMARY_SECTIONS rows). `cut` is True when even the fewest rows passed the
    limit and the text was cut at a line's end: `chars` is then how long the
    body with the fewest rows would have been, and `dropped` the headings of
    the sections that cut left out whole, `lost` how many of its lines
    ("- ...": cards, counts, "and N more") it left out. The shift doctor says so
    (`github_documents`): a cut body is taken by GitHub, but its owner's
    cards may be gone without anything saying it."""
    def stamp(key: str) -> str:
        value = str(feed.get(key) or "")
        return value if _TIME.match(value) or (key == "tick_url" and _URL.match(value)) else ""

    home = stamp("tick_url").partition("/actions/")[0]
    tail = ["", "The whole picture (every card, the schedules, the accounts) is on the Command Center, or in a terminal with "
            "`python3 scripts/status.py`" + (f" ({_link('how to read it', home + '/blob/HEAD/docs/status-feed.md')})" if home else "") + ".",
            "", f"<!-- agent-status generated_at={stamp('generated_at')} stale_after={stamp('stale_after')} tick_url={stamp('tick_url')} -->"]
    end = "\n".join(tail)
    head, share = "", 1
    for share in _SHARES:
        head = render_markdown(feed, {section: max(1, rows // share) for section, rows in SUMMARY_SECTIONS.items()})
        chars = len(head) + 1 + len(end)
        if chars <= limit:
            return {"body": head + "\n" + end, "limit": limit, "chars": chars, "share": share, "cut": False, "dropped": [], "lost": 0}
    room = max(0, limit - len(end) - 1)
    body = head[:room].rpartition("\n")[0] + "\n" + end
    headings = re.findall(r"(?m)^### (.*)$", head)
    kept = set(re.findall(r"(?m)^### (.*)$", body))
    return {"body": body, "limit": limit, "chars": len(head) + 1 + len(end), "share": share, "cut": True,
            "dropped": [heading for heading in headings if heading not in kept],
            "lost": len(re.findall(r"(?m)^- ", head)) - len(re.findall(r"(?m)^- ", body[:len(body) - len(end)]))}


# What the summary's rows are divided by, in turn, until it fits.
_SHARES = (1, 2, 3, 5, 10)


def summary_times(body: str) -> dict | None:
    """The times on the last line of a body `render_summary` made
    ({generated_at, stale_after, tick_url}), or None for any other body."""
    lines = str(body or "").replace("\r\n", "\n").rstrip().split("\n")
    found = _TIMES.match(lines[-1].strip())
    if not found or not _TIME.match(found.group(1)):
        return None
    return dict(zip(("generated_at", "stale_after", "tick_url"), found.groups()))


# --------------------------------------------------------------- a terminal

def render_text(feed: dict, now: datetime | None = None, width: int = 80) -> str:
    """The same picture in plain text, at most `width` columns wide (an
    address is never broken, so a very long one can stand out). With `now`,
    a feed that is past its `stale_after` says so first."""
    view = outline(feed)
    width = max(40, int(width))

    def wrap(text: str, indent: str = "", hang: str | None = None) -> list[str]:
        text = plain(text)
        hang = indent if hang is None else hang
        return textwrap.wrap(text, width=width, initial_indent=indent, subsequent_indent=hang, break_long_words=True, break_on_hyphens=False) if text else []

    lines = []
    stale = _moment(feed.get("stale_after"))
    if now is not None and stale is not None and now > stale:
        lines += wrap(
            f"STALE: nothing has written this status since {view['as_of']}. The tick is not running: the kill switch is off, "
            "the tick is disabled, or it is failing. What follows is the last picture.", "", "  ",
        ) + [""]
    lines += wrap(view["headline"])
    lines += wrap(f"{view['business']} agents: {'ON' if view['enabled'] else 'OFF'}, as of {view['as_of']}")
    lines += wrap(f"Today: {view['today']}") + wrap(f"7 days: {view['seven_days']}")
    if view["ready"]:
        lines += [part for part in textwrap.wrap(plain(f"Ready tickets: {view['ready']}", 2000), width=width, subsequent_indent="  ", break_long_words=True, break_on_hyphens=False)]
    for heading, rows, empty, more, after in view["sections"]:
        lines += ["", heading.upper()]
        if not rows:
            lines += wrap(empty, "  ")
        for row in rows:
            head = " ".join(part for part in (f"[{row['tag']}]", row["label"], ", ".join(row["bits"])) if part)
            lines += wrap(head, "  ", "      ") + wrap(row["title"], "      ") + wrap(row["why"], "      ")
            for url in [row["url"]] + [url for _text, url in row["links"]]:
                if isinstance(url, str) and _URL.match(url):
                    lines.append("      " + url)
        if more:
            lines += wrap(f"and {int(more)} more, not shown", "  ")
        for line in after:
            lines += wrap(f"and {line}", "  ")
    return "\n".join(lines) + "\n"
