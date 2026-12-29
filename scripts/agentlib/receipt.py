"""The receipt: what one agent run delivered, and how anyone can tell.

Every pull request an agent opens, and every run record the finish job
leaves on the issue (or, for a fix, on the pull request), carries one, in
these sections:

    What was delivered · Why · Tried and rejected · Verification ·
    Not verified · Check it yourself · Decisions made · Found but not fixed

Two authors, kept apart:

  * The agent writes its parts into OUT/receipt.json (`AGENT_KEYS`). That
    file is a model's output and hostile wherever it is read: one JSON
    object, at most MAX_BYTES, no key twice, no key this module does not
    know, every value of its type, every list and string capped. One that
    breaks any of that is dropped whole and the receipt says so. Every
    string is cleaned like the pull request text (no invisible characters,
    mentions, HTML comments, workflow commands or closing keywords) and
    shown to the reviewer exactly as it would be published.
  * The system writes Verification itself, from the checks that actually
    ran in this run (`CHECKS`: the verify job's, the reviewers', the
    publishing job's), and adds its own lines to Not verified. Nothing the
    agent says about its own test runs is ever listed as verified.

The sections and the "check it yourself" and "decide, record, continue"
ideas come from Orwa Mahmoud's nightshift (`templates/receipt-item.md`,
`templates/parking-lot.md`; MIT, THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import json
import re

from . import proof as proof_mod, prompts, sanitizer

__all__ = ["FILE", "CHECK_FALLBACK", "MEDIA_FILE", "MAX_BYTES", "CHECKS", "parse_agent", "parse_media", "agent_text", "verification_output", "read_verification", "render",
           "decisions", "format_fallback_reason"]

FILE = "receipt.json"
# Under "Check it yourself" when the agent wrote nothing there: the system's
# words, marked "(the system)" like its lines of Not verified, and worded as
# a statement, never as an instruction to whoever reads it. A reviewer once
# read the earlier wording ("Read the change in the pull request's Files tab")
# as the author directing the review (sandbox-work#11, 2 Dec 2026).
CHECK_FALLBACK = ("The author gave no steps of its own. The change is in the pull request's Files tab, and the repository's checks "
                  "show whether its tests pass.")
# What the run stored with the media kit (docs/media.md): written by the kit
# into OUT, so as hostile as the rest of it. Only entries of exactly the
# kit's shape, under this run's own prefix, are listed.
MEDIA_FILE = "media.json"
MAX_MEDIA_BYTES = 32 * 1024
MAX_MEDIA_ITEMS = 40
MEDIA_KINDS = ("video", "loop", "thumbnail", "captions", "chapters", "image", "audio", "file", "render", "screenshot")
# A render's place in a before/after pair, and its one-line caption (`media render`).
MEDIA_STATES = ("before", "after", "other")
MAX_MEDIA_CAPTION = 120
_MEDIA_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){1,2}$")
_MEDIA_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_MEDIA_BUSINESS = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_BYTES = 32 * 1024
MAX_TEXT = 2000
MAX_ITEM = 400
MAX_ITEMS = 10
MAX_RENDERED = 16000

# key: (kind, limit). Kinds: text, list of text, list of objects with these keys.
AGENT_KEYS = {
    "delivered": ("text", MAX_TEXT),
    "why": ("text", MAX_TEXT),
    "tried_and_rejected": ("list", MAX_ITEM),
    "not_verified": (("what", "why"), MAX_ITEM),
    "check_it_yourself": ("text", 800),
    "decisions": (("what", "why", "undo"), MAX_ITEM),
    "found_not_fixed": ("list", MAX_ITEM),
    # Other cards this change settles too (docs/lead.md, "Also settles"):
    # `repo#n` or a tracker item's number, at most three. A claim: the tick
    # checks each after the merge (agentlib/keeper.py `settles_check`).
    "also_settles": ("list", 120),
}
_SETTLES_REF = re.compile(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9}")

# What the system checked, in the order the checks run. The words are the
# system's; nothing an author chose is ever one of them.
CHECKS = {
    "bundle": "The handed-over commits are a valid git bundle on top of the commit the run started from",
    "history": "The branch was not rewritten, and every new commit descends from the starting commit",
    "identity": "Every new commit is authored and committed as the agents' bot",
    "messages": "No commit message asks GitHub to skip CI or holds a credential-shaped string",
    "public_terms": "Public repository: no commit message, branch name, file name or added line holds a private term of the business's",
    "fork_point": "The point where the branch left the default branch was found, so the whole change was shown",
    "paths": "No workflow file, symbolic link, submodule or .gitattributes changed; file names are plain; binary files are small",
    "read_only": "Existing tests, test configuration and agent-steering files are unchanged unless the task opened them",
    "file_count": "The number of changed files is within the limit",
    "lead_scope": "The change stays inside the paths and the size the lead's ticket declared",
    "diff_secrets": "The change adds no credential-shaped string",
    "task": "The issue still reads as it did when the planner handed it over",
    "text_secrets": "No credential-shaped string in the pull request text, the notes or this receipt",
    "public_text": "Public repository: no private term of the business's in the pull request text, the notes or this receipt",
    "size": "The change is within the size limit for one task",
    "gate": "The gate reviewer (a model in a fresh context, no tools) approved with low risk",
    "second": "The second reviewer (high-risk paths) approved with low risk",
    "recheck": "Every check ran again in the publishing job, on the very commit the reviewer saw",
    "round": "This fix round's commits sit on top of the commits the reviewer saw last round",
    # The receipt's claims (agentlib/claims.py): what the receipt says passed, against the writer's own session.
    "claims": "No check the author's receipt says passed failed the last time it ran in the author's session",
}
OUTCOMES = ("passed", "failed")
_KEY = re.compile(r"^[a-z_]{1,20}$")


def _clean(text: str, limit: int) -> str:
    """Agent text on its way to GitHub: what work.py's `clean_text` does to
    the pull request text, on one line or keeping its lines."""
    text = sanitizer.strip_invisible_characters(text.replace("\r\n", "\n").replace("\r", "\n"))
    return prompts.clip(prompts.neutralise(text).strip(), limit)


def _one_line(text: str, limit: int) -> str:
    return " ".join(_clean(text, limit * 2).split())[:limit]


class _Repeated(ValueError):
    pass


def _pairs(pairs: list) -> dict:
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise _Repeated(key)
        seen[key] = value
    return seen


def parse_agent(raw) -> tuple[dict | None, str]:
    """(the agent's parts, cleaned and capped, or None; why it was dropped,
    or ''). '' raw is no receipt at all: (None, '')."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    if not isinstance(raw, str) or len(raw.encode("utf-8", "replace")) > MAX_BYTES:
        return None, f"the agent's receipt is larger than {MAX_BYTES // 1024} KB"
    try:
        value = json.loads(raw, object_pairs_hook=_pairs)
    except _Repeated:
        return None, "the agent's receipt repeats a key"
    except (ValueError, RecursionError):
        return None, "the agent's receipt is not JSON"
    if not isinstance(value, dict):
        return None, "the agent's receipt is not one JSON object"
    unknown = sorted(set(value) - set(AGENT_KEYS))
    if unknown:
        return None, "the agent's receipt has a key that is not one of its sections"
    out: dict = {}
    for key, (kind, limit) in AGENT_KEYS.items():
        if key not in value:
            continue
        item = value[key]
        if kind == "text":
            if not isinstance(item, str):
                return None, f"`{key}` in the agent's receipt is not text"
            out[key] = _clean(item, limit)
        elif kind == "list":
            if not isinstance(item, list) or not all(isinstance(x, str) for x in item):
                return None, f"`{key}` in the agent's receipt is not a list of text"
            out[key] = [t for t in (_one_line(x, limit) for x in item[:MAX_ITEMS]) if t]
            if key == "also_settles":
                out[key] = list(dict.fromkeys(t.strip() for t in out[key] if _SETTLES_REF.fullmatch(t.strip())))[:3]
        else:
            if not isinstance(item, list) or not all(isinstance(x, dict) and set(x) == set(kind) and all(isinstance(x[k], str) for k in kind) for x in item):
                return None, f"`{key}` in the agent's receipt is not a list of objects with exactly the keys {', '.join(kind)}"
            entries = [{k: _one_line(x[k], limit) for k in kind} for x in item[:MAX_ITEMS]]
            out[key] = [e for e in entries if e[kind[0]]]
    return out, ""


def parse_media(raw: str, run_id: str) -> tuple[str, list[dict]]:
    """(bucket, items) from the kit's media.json: only what this run (by its
    workflow run id) stored, each key exactly `<business>/<run>-<attempt>/
    <name>`. Anything else, or a file of the wrong shape, gives nothing."""
    if not raw or len(raw.encode("utf-8")) > MAX_MEDIA_BYTES or not re.fullmatch(r"[0-9]{1,20}", run_id or ""):
        return "", []
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return "", []
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("store") != "broker":
        return "", []
    bucket, items = data.get("bucket"), data.get("items")
    if not isinstance(bucket, str) or not _MEDIA_BUCKET.match(bucket) or not isinstance(items, list):
        return "", []
    out, seen = [], set()
    for item in items[:MAX_MEDIA_ITEMS]:
        if not isinstance(item, dict):
            continue
        name, key, size, digest, kind = item.get("name"), item.get("key"), item.get("bytes"), item.get("sha256"), item.get("kind", "file")
        if not isinstance(name, str) or not _MEDIA_NAME.match(name) or not isinstance(key, str) or key in seen:
            continue
        parts = key.split("/")
        if len(parts) != 3 or not _MEDIA_BUSINESS.match(parts[0]) or not re.fullmatch(rf"{run_id}-[0-9]{{1,3}}", parts[1]) or parts[2] != name:
            continue
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= 1 << 31 or not isinstance(digest, str) or not _SHA256.match(digest):
            continue
        seen.add(key)
        entry = {"name": name, "key": key, "bytes": size, "sha256": digest, "kind": kind if kind in MEDIA_KINDS else "file"}
        if item.get("state") in MEDIA_STATES:
            entry["state"] = item["state"]
        caption = " ".join(re.sub(r"[\x00-\x1f\x7f<>`]", " ", item.get("caption") if isinstance(item.get("caption"), str) else "").split())
        if caption:
            entry["caption"] = caption[:MAX_MEDIA_CAPTION]
        out.append(entry)
    return (bucket, out) if out else ("", [])


def _size(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MiB" if size >= 1024 * 1024 else f"{max(1, size // 1024)} KiB"


def agent_text(agent: dict | None) -> str:
    """The agent's parts as plain text: what the reviewer is shown, and
    what is scanned for credential shapes."""
    if not agent:
        return ""
    lines = []
    for key, (kind, _limit) in AGENT_KEYS.items():
        if key not in agent:
            continue
        lines.append(f"{key}:")
        if kind == "text":
            lines.append(agent[key])
        elif kind == "list":
            lines += [f"- {item}" for item in agent[key]]
        else:
            lines += ["- " + " | ".join(f"{k}: {entry[k]}" for k in kind) for entry in agent[key]]
    return "\n".join(lines)


def verification_output(ran: list) -> str:
    """The verify job's output: [[check, outcome, detail], ...] as one line
    of JSON. `detail` is the system's reason for a check that failed."""
    out = []
    for key, outcome, *detail in ran:
        if key in CHECKS and outcome in OUTCOMES:
            out.append([key, outcome, prompts.one_line(detail[0], 300) if detail and detail[0] else ""])
    return json.dumps(out, separators=(",", ":"), ensure_ascii=True)


def read_verification(text: str) -> list[list]:
    """The verify job's output, read strictly: entries of a known check, a
    known outcome and a short detail, else nothing."""
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    if not isinstance(value, list) or len(value) > 3 * len(CHECKS):
        return []
    out = []
    for entry in value:
        if (isinstance(entry, list) and len(entry) == 3 and entry[0] in CHECKS and entry[1] in OUTCOMES and isinstance(entry[2], str)
                and len(entry[2]) <= 300):
            out.append([entry[0], entry[1], prompts.one_line(entry[2], 300)])
    return out


def _escape_line(text: str) -> str:
    """One line of agent text that cannot start a heading, a quote, a list
    or a fence of its own."""
    text = text.replace("`", "'")
    return "\\" + text if re.match(r"^\s*(?:#|>|[-*+]\s|\d+[.)]\s|=|\||~~~|<)", text) else text


def _quote(text: str) -> list[str]:
    return ["> " + _escape_line(line) if line.strip() else ">" for line in text.splitlines()] or ["> (empty)"]


def format_fallback_reason(why: object) -> str:
    """Explain a fallback from the start record's `why` code.

    The planner records `plan_room` when the preferred family has no room
    and another family takes the run (routing.yml, writer_rules). Return
    an empty string when the code does not establish a fallback.
    """
    if isinstance(why, str) and why == "plan_room":
        return "The preferred writer family had no room, so another family took the run."
    return ""


def shift_footer(callsign: str) -> str:
    """The receipt's last line: who wore the run ("Builder · Max", docs/ghosts.md),
    from the cast, never from anything the agent wrote."""
    if not callsign or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .'·-]{0,39}", callsign):
        return ""
    return f"_{callsign} on the shift._"


ROUND_WORDS = {
    "approved": "the reviewer approved with low risk",
    "changes": "the reviewer asked for changes",
    "checks": "the system's checks refused the commits",
    "unavailable": "the reviewer could not give a verdict",
}
_ROUND_SHA = re.compile(r"^[0-9a-f]{12}$")


def round_lines(rounds) -> list[str]:
    """The Review rounds section (docs/how-it-works.md, "Fix rounds"): one
    line per review of this attempt, in the system's words only. `rounds`
    are (round, short commit, ROUND_WORDS key), oldest first; anything else
    is left out. Empty when there was one review or none."""
    lines = []
    for number, sha, word in rounds or ():
        if isinstance(number, int) and 1 <= number <= 99 and _ROUND_SHA.match(str(sha)) and word in ROUND_WORDS:
            what = "First review" if number == 1 else f"Fix round {number - 1}"
            lines.append(f"- {what}, commit `{sha}`: {ROUND_WORDS[word]}")
    if not lines or (len(lines) == 1 and lines[0].startswith("- First review")):
        return []
    return ["**Review rounds** (by the system)"] + lines + [""]


def render(agent: dict | None, problem: str, verification: list, not_verified: list[str], check_fallback: str, full: bool = True,
           media: tuple[str, list[dict]] = ("", []), ghost: str = "", tickets=(), rounds=()) -> str:
    """The receipt in Markdown. Agent text stands in quotes or one-line
    bullets and cannot fake a heading; Verification and the system's lines
    of Not verified are the system's own words. With `full` false (nothing
    was published), only those two sections (and Review rounds). `tickets`
    are the titles of the tickets the author proposed that the reviewers
    let through (agentlib/ghosttickets.py): the tick files them as
    proposals. Without a publication that is only ever a CI workflow
    change, still listed. `rounds`: the reviews of this attempt's fix
    rounds (`round_lines`)."""
    agent = agent or {}
    missing = "_The agent wrote nothing here._"
    if not full:
        lines = ["### Receipt", "", "_Nothing was published, so only the system's part is shown._", "", "**Verification** (by the system)"]
        lines += [f"- {'Passed' if outcome == 'passed' else 'FAILED'}: {CHECKS[key]}" + (f" ({detail})" if outcome == "failed" and detail else "")
                  for key, outcome, detail in verification] or ["- No check of the system's ran on this run's commits."]
        if round_lines(rounds):
            lines += [""] + round_lines(rounds)[:-1]
        lines += ["", "**Not verified**"] + ([f"- {line}" for line in not_verified] or ["_Nothing listed._"])
        if tickets:
            # Only a CI workflow change the reviewers saw (work.py finish):
            # filed for a person even though nothing was published.
            lines += ["", "**Proposed as tickets** (the system files these for a person within a tick; the reviewer saw them)"]
            lines += [f"- {_escape_line(prompts.one_line(title, 200))}" for title in list(tickets)[:5]]
        if shift_footer(ghost):
            lines += ["", shift_footer(ghost)]
        return "\n".join(lines)
    lines = ["### Receipt", ""]
    if problem:
        lines += [f"_The agent's part of this receipt was dropped: {prompts.one_line(problem, 200)}._", ""]
    lines += ["_Every section but Verification is the agent's own account, shown as it wrote it. Verification is written by the system "
              "from the checks that ran in this run._", ""]

    def text(title: str, key: str):
        lines.append(f"**{title}**")
        lines.extend(_quote(agent[key]) if agent.get(key) else [missing])
        lines.append("")

    def items(title: str, key: str, render_one, empty: str = missing):
        lines.append(f"**{title}**")
        found = agent.get(key) or []
        if found:
            lines.extend(f"- {render_one(item)}" for item in found)
        else:
            lines.append(empty)
        lines.append("")

    text("What was delivered", "delivered")
    text("Why", "why")
    items("Tried and rejected", "tried_and_rejected", _escape_line, "_Nothing recorded._")
    lines.append("**Verification** (by the system)")
    if verification:
        for key, outcome, detail in verification:
            lines.append(f"- {'Passed' if outcome == 'passed' else 'FAILED'}: {CHECKS[key]}" + (f" ({detail})" if outcome == "failed" and detail else ""))
    else:
        lines.append("- No check of the system's ran on this run's commits.")
    lines.append("")
    lines += round_lines(rounds)
    lines.append("**Not verified**")
    lines += [f"- {line} (the system)" for line in not_verified]
    lines += [f"- {_escape_line(entry['what'])}" + (f": {_escape_line(entry['why'])}" if entry["why"] else "") for entry in agent.get("not_verified") or []]
    if not not_verified and not agent.get("not_verified"):
        lines.append("_Nothing listed._")
    lines.append("")
    lines.append("**Check it yourself**")
    lines.extend(_quote(agent["check_it_yourself"]) if agent.get("check_it_yourself") else [f"{check_fallback} (the system)"])
    lines.append("")
    bucket, stored = media
    if stored:
        # Names and keys only, checked against this run's prefix: no host
        # name of the lab (a public repository's receipt is public).
        lines.append(f"**Media** (drafts the run stored in company storage, bucket `{bucket}`; nothing was published)")
        held = proof_mod.summary(proof_mod.build(bucket, stored))
        if held:
            # The proof (agentlib/proof.py): the same files, read as before/after pairs, loops and demos.
            lines.append(f"Proof: {held}.")
        lines += [f"- `{item['name']}` ({item['kind']}" + (f", {item['state']}" if item.get("state") else "") + f", {_size(item['bytes'])}): `{item['key']}`"
                  + (f" · {_escape_line(item['caption'])}" if item.get("caption") else "") for item in stored]
        lines.append("")
    items("Decisions made", "decisions",
          lambda d: _escape_line(d["what"]) + (f" · why: {_escape_line(d['why'])}" if d["why"] else "") + (f" · to undo: {_escape_line(d['undo'])}" if d["undo"] else ""),
          "_None._")
    items("Found but not fixed", "found_not_fixed", _escape_line, "_Nothing._")
    if agent.get("also_settles"):
        # Each checked by its shape at parsing; the tick checks the claim after the merge.
        lines += [f"**Also settles:** {', '.join(agent['also_settles'])}", ""]
    if tickets:
        lines.append("**Proposed as tickets** (the system files these for a person within a tick; the reviewer saw them)")
        lines += [f"- {_escape_line(prompts.one_line(title, 200))}" for title in list(tickets)[:5]]
        lines.append("")
    out = "\n".join(lines).rstrip()
    footer = shift_footer(ghost)
    room = MAX_RENDERED - (len(footer) + 2 if footer else 0)
    if len(out) > room:
        out = out[:room].rsplit("\n", 1)[0] + "\n\n_(The receipt was cut to fit.)_"
    return out + (f"\n\n{footer}" if footer else "")


def decisions(agent: dict | None) -> list[dict]:
    """The decisions the agent recorded, as {what, why, undo}."""
    return list((agent or {}).get("decisions") or [])
