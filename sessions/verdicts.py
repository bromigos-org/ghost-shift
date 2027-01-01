"""A review's verdict on the lab forge, kept here and nowhere else, and what a
commit's reviews say (docs/sessions.md, "A verdict from the lab forge").

On GitHub a review run writes its verdict as a comment, and every reader looks
the run up there: was it started for this very change? A run on the forge has a
row here that says so (`run_chain_run`, migration 115), written by the account
broker when it started the run. So the verdict is made here, from that row and
the few words the reviewer's run may choose. The run says what it found: the
verdict, the risk, the model, the reasons. It never says about which repository,
pull request, commit or ticket, who wrote the change, or which run it is.

A work run's last step keeps what its own gate said too. Its ticket is the row's,
but its commit is made in the run, so it says that itself, and nobody here can
check it: such a verdict is on record and can refuse, and never approves
(`_state`). The commit still gets a review of its own.

  * `keep` writes one line of the Reviews ledger, once an engine and commit a run: the same
    again is `duplicate`, other words are `differs`. No other way in takes a
    verdict of a run on the forge (sessions.py `check_ledger_lines`).
  * `read` gives every line about a change's commits and its ticket, those taken
    back, who was started to write it, and the ticket's own past: all of it, or
    an error. A reader decides; nothing here does.
  * `state` is the short answer about one commit of one pull request.

Each inside the caller's transaction, as the one company it is for, of the
one control repository the broker names. Part of the session store's image.
Standard library only (the database is the caller's).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

__all__ = ["FILES", "check_keep", "check_read", "keep", "read", "MOST_BYTES"]

SCHEMA = 1
# {a file whose runs give verdicts on the forge: the kind of chain it is of}.
FILES = {"review-report.yml": "review", "work-finish.yml": "work"}
# Who gave it: a reviewer (`gate`, `second`: nobody else approves); our own checks, which only refuse (`tests`, `checks`, the stand-in check `standins`,
# the page reader `page`, the private-code check `copied`); or nobody (`none`: all were away).
ENGINES = {"gate": ("approve", "request_changes", "unavailable"), "second": ("approve", "request_changes", "unavailable"), "tests": ("request_changes",),
           "checks": ("request_changes",), "none": ("unavailable",), "standins": ("request_changes",), "page": ("request_changes",), "copied": ("request_changes",)}
RISKS = ("low", "medium", "high", "unknown")
# Which of our own rules may have made a verdict of an answer (the engine's agentlib/verdict.py).
RULES = ("round_rule", "read_only", "unchanged_rule", "citation_rule", "claim_rule", "test_review")
FAMILIES = ("claude", "gpt", "lab")                      # who may have written a change (the engine's agentlib/approvals.py FAMILIES)
MOVED_FROM = 100001             # a repository that moved to the forge numbers its tickets from here
AUTHOR = "github-actions[bot]"  # the engine, as every direct line names it
MOST_BYTES = 200 * 1024         # of an ask to keep one: its words may be any letters, each written as \uXXXX
MOST_WORDS = 24000
MOST_LINE = 62 * 1024           # bytes; the table takes 64 KiB
MOST_SHAS, MOST_LINES = 250, 1000
ANSWER_BYTES = 900 * 1024       # the broker takes 1 MiB
_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
_REPO_RE, _FULL_RE = re.compile(_NAME), re.compile(rf"[A-Za-z0-9][A-Za-z0-9_.-]{{0,99}}/{_NAME}")
_SHA_RE, _SCOPE_RE = re.compile(r"[0-9a-f]{40}"), re.compile(r"none|[0-9a-f]{64}")
_MODEL_RE, _ERROR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"), re.compile(r"[a-z_]{1,20}")
_SUBJECT_RE = re.compile(r"plane:[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_KEY_RE = re.compile(rf"forge:({_NAME})!([1-9][0-9]{{0,8}})")
_RUN_NAME_RE = re.compile(rf"review ({_NAME})#([1-9][0-9]{{0,8}}) ([0-9a-f]{{40}})")
# As the engine names one (`markers.work_run_name`; tests/test_ledger_verdict.py holds the two together).
_WORK_NAME_RE = re.compile(rf"work ({_NAME})#[0-9]{{1,9}}(?: {_SUBJECT_RE.pattern})? (?:new|fix) a[0-9]{{1,3}}")
_COVERAGE, _TOKENS = ("reviewed", "omitted", "changed"), ("input", "output", "cached", "chars", "prefix")


def _whole(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _said(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _iso(at) -> str | None:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if at is not None else None


# ------------------------------------------------------------------ to keep one

def _numbers(value, names: tuple, most: int, more=lambda key, item: False) -> bool:
    return isinstance(value, dict) and all((key in names and _whole(item, 0, most)) or more(key, item) for key, item in value.items())


def _fits(said, kind: str) -> bool:
    # A work run's commit, and its pull request when there is one yet, by its own word.
    own = ({"sha"} | (set(said) & {"pull"}) if kind == "work" else set()) if isinstance(said, dict) else set()
    if not isinstance(said, dict) or not own <= set(said) or set(said) - own - {"error", "by", "gate", "round", "scope", "base", "coverage", "tokens", "records", "inputs"} != {"schema", "engine", "verdict", "risk", "model", "words"}:
        return False
    if (said["schema"] != SCHEMA or not isinstance(said["engine"], str) or said["verdict"] not in ENGINES.get(said["engine"], ()) or said["risk"] not in RISKS or not isinstance(said["words"], str)
            or len(said["words"]) > MOST_WORDS or "\x00" in said["words"] or re.search("[\ud800-\udfff]", said["words"])):
        return False
    away = said["verdict"] == "unavailable"
    # An approval names the model that gave it and has no error. A reviewer that was away says why, its risk is `unknown`, and no rule of ours made a verdict of nothing.
    approves = said["verdict"] == "approve"
    if (not (_said(_MODEL_RE, said["model"]) or not approves and said["model"] == "") or away and "error" not in said or approves and "error" in said
            or away and "by" in said or said["risk"] == "unknown" and not away):
        return False
    checks = {"sha": lambda v: _said(_SHA_RE, v), "pull": lambda v: _whole(v, 1, 10 ** 9 - 1), "error": lambda v: _said(_ERROR_RE, v), "by": lambda v: v in RULES, "round": lambda v: _whole(v, 1, 99), "scope": lambda v: _said(_SCOPE_RE, v),
              "base": lambda v: _said(_SHA_RE, v), "tokens": lambda v: _numbers(v, _TOKENS, 10 ** 10 - 1), "records": lambda v: _whole(v, 0, 9999), "inputs": lambda v: _whole(v, 1, 9999),
              "coverage": lambda v: _numbers(v, _COVERAGE, 10 ** 6, lambda key, item: key == "complete" and isinstance(item, bool)),
              # The gate's own approval, as the second reviewer's line records it.
              "gate": lambda v: said["engine"] == "second" and isinstance(v, dict) and set(v) == {"model", "own"} and _said(_MODEL_RE, v["model"]) and isinstance(v["own"], bool)}
    return all(good(said[name]) for name, good in checks.items() if name in said)


def check_keep(data) -> dict | None:
    """{"schema", "writer": {"workflow", "run", "place": "forge", "repository"} (the broker's word, from the identity token it verified: null for
    the company's own control repository), "said": {"schema", "engine", "verdict", "risk", "model", "words", and what `_fits` knows}}, or None. A work run says its commit (`sha`) and `pull` too; a review run may not."""
    if not isinstance(data, dict) or set(data) != {"schema", "writer", "said"} or data["schema"] != SCHEMA:
        return None
    writer = data["writer"]
    if (not isinstance(writer, dict) or set(writer) != {"workflow", "run", "place", "repository"} or writer["place"] != "forge" or not isinstance(writer["workflow"], str)
            or writer["workflow"] not in FILES or not _whole(writer["run"], 1, 10 ** 18 - 1) or not (writer["repository"] is None or _said(_FULL_RE, writer["repository"]))):
        return None
    if not _fits(data["said"], FILES[writer["workflow"]]):
        return None
    return {"writer": dict(writer, repository=writer["repository"] and writer["repository"].lower()), "said": dict(data["said"])}


def _started_for(conn, tenant_id: str, writer: dict, said: dict) -> dict | None:
    """What the store itself knows this run was started for: {repo, pull, sha, issue, subject, family}. None when it does not, or when
    what the chain began with and the run's name don't agree."""
    row = conn.execute("SELECT r.name, r.about, r.repository, c.words, c.kind FROM run_chain_run r JOIN run_chain c USING (tenant_id, start_key) "
                       "WHERE r.tenant_id = %s AND r.run_id = %s AND r.workflow = %s", (tenant_id, str(writer["run"]), writer["workflow"])).fetchone()
    if row is None or row[4] != FILES[writer["workflow"]] or (writer["repository"] is not None and row[2].lower() != writer["repository"]):
        return None
    work = row[4] == "work"
    name, about, words = (_WORK_NAME_RE if work else _RUN_NAME_RE).fullmatch(row[0] or ""), row[1], row[3]
    if name is None or not isinstance(about, dict) or not isinstance(words, dict):
        return None
    issue, subject, family = str(about.get("issue") or "0"), about.get("subject") or "", words.get("author_family") or ("" if work else "claude")
    if about.get("repo") != name[1] or not re.fullmatch(r"0|[1-9][0-9]{0,8}", issue) or subject and issue != "0" or family not in FAMILIES + (("",) if work else ()):
        return None
    if subject and not _said(_SUBJECT_RE, subject):
        return None
    if work:
        return {"repo": name[1], "pull": said.get("pull", 0), "sha": said["sha"], "issue": int(issue), "subject": subject, "family": family} if subject or issue != "0" else None
    if any(str(words[key]) != said for key, said in (("pr", name[2]), ("sha", name[3])) if key in words):
        return None
    return {"repo": name[1], "pull": int(name[2]), "sha": name[3], "issue": int(issue), "subject": subject, "family": family}


def _plain(text: str) -> str:
    """The reviewer's words as they may stand in a ledger line: no hidden line of ours, and no field some reader looks for in any row."""
    return re.sub(r"\b(run|posted)=", r"\1:", text.replace("<!--", "< !--").replace("-->", "-- >").replace("\r", ""))


def line_of(said: dict, about: dict, run: int) -> str:
    """The line, in the shape every reader of the Reviews ledger takes (the engine's `markers.review_marker` and `verdict.render_ledger_comment`)."""
    pairs = [("repo", about["repo"]), ("issue", about["issue"])] + ([("subject", about["subject"])] if about["subject"] else [])
    pairs += [("verdict", said["verdict"]), ("risk", said["risk"]), ("sha", about["sha"])]
    pairs += [(name, said[name]) for name in ("scope", "base", "error") if name in said] + [("run", run)] + ([("round", said["round"])] if "round" in said else [])
    pairs += [(name, said[name]) for name in ("model", "by") if said.get(name)] + ([("inputs", said["inputs"])] if said.get("inputs", 1) > 1 else [])
    pairs += [("records", said["records"])] if "records" in said else []
    coverage, tokens = said.get("coverage") or {}, said.get("tokens") or {}
    pairs += [(name, coverage[name]) for name in _COVERAGE if name in coverage] + ([("complete", "yes" if coverage["complete"] else "no")] if "complete" in coverage else [])
    pairs += [(name, tokens[name]) for name in _TOKENS if name in tokens] + ([("writer", about["family"])] if about["family"] else [])
    if "gate" in said:
        pairs += [("context", "fresh"), ("gatemodel", said["gate"]["model"])] + ([("gateown", "yes")] if said["gate"]["own"] else [])
    what = {"approve": f"Approved, risk {said['risk']}", "request_changes": f"Changes requested, risk {said['risk']}", "unavailable": "Reviewer unavailable"}[said["verdict"]]
    head = f"{about['repo']}, {about['subject'] or 'issue #' + str(about['issue'])}, commit {about['sha'][:12]}: {what} (engine {said['engine']})"
    return "\n".join(["<!-- agent-review " + " ".join(f"{key}={value}" for key, value in pairs) + " -->", head] + ([_plain(said["words"])] if said["words"].strip() else []))


def keep(conn, tenant_id: str, ask: dict, *, spans, key_of, clean, now: datetime | None = None) -> dict:
    """{"result": "kept" | "duplicate" | "differs", "key": "forge:<repo>!<n>", "sha", "line": {"key", "seq", "at"}}, or a refusal: `not_started`
    (nobody here knows a run of that number as a review's) or `not_here` (the Reviews ledger is still written as comments).
    `spans(ledger, other)`: its intervals; `key_of(other, key)`: a line's key; `clean(text)`: the text without what looks like a credential."""
    from psycopg.types.json import Jsonb

    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    writer, said, other = ask["writer"], ask["said"], ask["writer"]["repository"]
    conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext(%s))", (f"ledger_source:{tenant_id}:reviews",))
    about = _started_for(conn, tenant_id, writer, said)
    if about is None:
        return {"schema": SCHEMA, "result": "not_started"}
    found = spans("reviews", other)
    if not found or found[-1]["source"] == "github":
        return {"schema": SCHEMA, "result": "not_here"}
    body = line_of(said, about, writer["run"])
    if len(body.encode("utf-8")) > MOST_LINE:
        body = line_of(dict(said, words=said["words"].encode("utf-8")[:MOST_LINE * 3 // 4].decode("utf-8", "ignore") + "\n(Cut here: the reviewer said more.)"), about, writer["run"])
    if clean(body) != body:         # never the verdict lost for what its words quote
        body = line_of(dict(said, words="- (The reviewer's words are left out: they held what looks like a credential.)"), about, writer["run"])
    began = _time(found[-1]["from"])
    at = max(now, began) if began else now
    key = key_of(other, "st-" + hashlib.sha256(f"verdict {writer['run']} {said['engine']} {about['sha']}".encode()).hexdigest()[:32])
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    fields = dict(pair.split("=", 1) for pair in body.split("\n", 1)[0][len("<!-- agent-review "):-len(" -->")].split(" "))
    row = conn.execute("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, repo, issue, run_id, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, "
                       "writer_repo, kept_at) VALUES (%s, 'reviews', %s, %s, 'agent-review', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'forge', %s, %s) ON CONFLICT (tenant_id, ledger, line_key) DO NOTHING RETURNING seq",
                       (tenant_id, key, at.strftime("%Y-%m"), Jsonb(fields), about["repo"], about["issue"], writer["run"], body, digest, AUTHOR, at, writer["workflow"], writer["run"], other, now)).fetchone()
    result = "kept"
    if row is None:
        held = conn.execute("SELECT seq, body_sha256, written_at FROM ledger_line WHERE tenant_id = %s AND ledger = 'reviews' AND line_key = %s AND writer_repo IS NOT DISTINCT FROM %s",
                            (tenant_id, key, other)).fetchone()
        if held is None or held[1] != digest:
            return {"schema": SCHEMA, "result": "differs"}
        result, row, at = "duplicate", held, held[2]
    return {"schema": SCHEMA, "result": result, "key": f"forge:{about['repo']}!{about['pull']}" if about["pull"] else None, "sha": about["sha"], "line": {"key": key, "seq": row[0], "at": _iso(at)}}


def _time(text) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if isinstance(text, str) else None


# ---------------------------------------------------------------------- to read

def check_read(data) -> dict | None:
    """Of one control repository (`repository`: the broker's word, null the company's own). Short: {"schema", "repository", "key": "forge:<repo>!<n>",
    "sha"}. Long: {"schema", "repository", "shas": [1 to 250], "repo", and one of "issue", "subject", "pull"}. None when off."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not {"schema", "repository"} <= set(data):
        return None
    if not (data["repository"] is None or _said(_FULL_RE, data["repository"])):
        return None
    other, asked = data["repository"] and data["repository"].lower(), set(data) - {"schema", "repository"}
    if asked == {"key", "sha"}:
        found = _KEY_RE.fullmatch(data["key"]) if isinstance(data["key"], str) else None
        return {"other": other, "repo": found[1], "pull": int(found[2]), "shas": [data["sha"]], "short": True} if found and _said(_SHA_RE, data["sha"]) else None
    about = asked - {"shas", "repo"}
    if len(about) != 1 or not {"shas", "repo"} <= asked or not about <= {"issue", "subject", "pull"} or not _said(_REPO_RE, data["repo"]):
        return None
    shas, name = data["shas"], about.pop()
    if not isinstance(shas, list) or not 1 <= len(shas) <= MOST_SHAS or not all(_said(_SHA_RE, sha) for sha in shas) or len(set(shas)) != len(shas):
        return None
    if not (_said(_SUBJECT_RE, data[name]) if name == "subject" else _whole(data[name], 1, 10 ** 9 - 1)):
        return None
    return {"other": other, "repo": data["repo"], "shas": list(shas), name: data[name], "short": False}


_LINE = ("SELECT l.seq, l.line_key, l.body, l.body_sha256, l.fields, l.written_at, l.writer_place, l.writer_workflow, l.writer_run, r.name FROM ledger_line l "
         "LEFT JOIN run_chain_run r ON l.writer_place = 'forge' AND r.tenant_id = l.tenant_id AND r.run_id = l.writer_run::text AND r.workflow = l.writer_workflow "
         "WHERE l.tenant_id = %(tenant)s AND l.ledger = %(ledger)s AND l.writer_repo IS NOT DISTINCT FROM %(other)s AND l.marker = %(marker)s AND ")


def _lines(conn, tenant_id: str, ask: dict, ledger: str, marker: str, where: str, **values) -> list:
    """The lines `where` takes, oldest first, a comment and its twin once, as the twin (`twins`: the comment's key)."""
    rows = conn.execute(_LINE + f"({where}) ORDER BY l.seq LIMIT {MOST_LINES + 1}",
                        {"tenant": tenant_id, "ledger": ledger, "other": ask["other"], "marker": marker, "repo": ask["repo"], **values}).fetchall()
    if len(rows) > MOST_LINES:
        raise TooMuch()
    twins = {_twin(row[1]): row[1] for row in rows if row[1].startswith("gh-")}
    here = {row[1] for row in rows}
    return [{"key": row[1], "seq": row[0], "at": _iso(row[5]), "body": row[2], "fields": row[4], "intact": hashlib.sha256(row[2].encode("utf-8")).hexdigest() == row[3],
             "copied": row[1].startswith("gh-"), "twin": twins.get(row[1]), "writer": {"place": row[6], "workflow": row[7], "run": row[8], **({"started": row[9]} if row[9] else {})}}
            for row in rows if not (row[1].startswith("gh-") and _twin(row[1]) in here)]


def _twin(key: str) -> str:
    """The direct line's key of a comment's copy (the engine's agentlib/ledgerdirect.py `direct_key`)."""
    return "st-" + hashlib.sha256(f"direct:{key}".encode("ascii")).hexdigest()[:32]


class TooMuch(Exception):
    """More than one answer holds: a part of it would be read as the whole."""


def _since(found: list) -> datetime | None:
    """Since when every line of the ledger has been written here first, without a break: its last stretch out of `github`."""
    began = None
    for span in found:
        began = None if span["source"] == "github" else began or _time(span["from"])
    return began


def _covers(conn, tenant_id: str, since: datetime | None) -> datetime | None:
    """How far back the Runs ledger is here whole: from `since`, or from the first of the months before it that were each compared with their
    comments, every one of them here as it is there, after no comment could be added any more."""
    if since is None:
        return None
    whole = {month for months, in conn.execute("SELECT months FROM ledger_check WHERE tenant_id = %s AND ledger = 'runs' AND checked_at >= %s AND failed = 0 AND differs = 0 AND extra = 0",
                                               (tenant_id, since)).fetchall() for month in months}
    at, year, month = since, since.year, since.month
    while f"{year:04d}-{month:02d}" in whole:
        at = min(at, datetime(year, month, 1, tzinfo=timezone.utc))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return at


def _ticket(conn, tenant_id: str, repo: str, number: int) -> dict | None:
    """{"made", "was"}: when the ticket was made and the number GitHub had given it, if its repository moved; both null when it is certain that it
    never did; None when nobody can tell (no row, and the move's end is not here, or says it was made twice)."""
    end = conn.execute("SELECT origin FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number = 0", (tenant_id, repo)).fetchone()
    row = conn.execute("SELECT old, origin ->> 'created_at' FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number = %s", (tenant_id, repo, number)).fetchone()
    if end is not None and number in (end[0].get("twice") or []):
        return None
    if row is not None:
        return {"made": row[1], "was": row[0]}
    return {"made": None, "was": None} if end is not None or number < MOVED_FROM else None


def read(conn, tenant_id: str, ask: dict, *, spans) -> dict:
    """The answer, whole, or `{"result": "too_much"}`."""
    try:
        answer = _state(conn, tenant_id, ask) if ask["short"] else _all(conn, tenant_id, ask, spans)
    except TooMuch:
        return {"schema": SCHEMA, "result": "too_much"}
    return answer if len(json.dumps(answer, separators=(",", ":"))) <= ANSWER_BYTES else {"schema": SCHEMA, "result": "too_much"}


_OF_COMMIT = ("(l.repo = %(repo)s AND l.fields ->> 'sha' = ANY(%(shas)s)) "
              # One whose first line can't be read as plain fields, and names the commit: the reader must see it, for it may be a refusal.
              "OR (l.fields = '{}'::jsonb AND l.body LIKE ANY(%(spelled)s))")


def _revokes(conn, tenant_id: str, lines: list) -> list:
    """Those of these lines that were taken back, by the key each is given under."""
    under = {key: line["key"] for line in lines for key in (line["key"], line["twin"]) if key}
    return [{"key": under[key], "seq": seq, "by": by, "who": who, "why": why, "at": _iso(at)} for key, seq, by, who, why, at in conn.execute(
        "SELECT line_key, seq, by_kind, by_who, why, revoked_at FROM ledger_revoke WHERE tenant_id = %s AND ledger = 'reviews' AND line_key = ANY(%s) ORDER BY seq", (tenant_id, list(under))).fetchall()]


def _given(lines: list) -> list:
    return [{key: value for key, value in line.items() if key != "twin"} for line in lines]


def _state(conn, tenant_id: str, ask: dict) -> dict:
    """What the newest run that gave a verdict on this commit says, started for this very pull request: `approved` (every verdict it gave
    approves with low risk), `changes` (one of them does not, whichever was written first), `revoked` (one of its approvals was taken back) or `none`.
    A refusal taken back still refuses: a new commit is the answer to it. A reviewer that was away gave none. A work run's refusal of the commit
    counts among them, its approval never.

    `approved` says that nobody in that run refused, not that enough approved: `approvals` names each reviewer's engine and model, and `writer`
    the family that wrote the change. Whether one approval is enough for this change is the reader's to know (approvals.py, for a gated path)."""
    lines = [line for line in _lines(conn, tenant_id, ask, "reviews", "agent-review", "l.repo = %(repo)s AND l.fields ->> 'sha' = %(sha)s AND (r.name = %(name)s OR l.writer_workflow = 'work-finish.yml' AND r.name LIKE 'work %%' AND l.fields ->> 'verdict' = 'request_changes')",
                                     sha=ask["shas"][0], name=f"review {ask['repo']}#{ask['pull']} {ask['shas'][0]}") if line["fields"].get("verdict") in ("approve", "request_changes")]
    said = {"schema": SCHEMA, "key": f"forge:{ask['repo']}!{ask['pull']}", "sha": ask["shas"][0]}
    if not lines:
        return {**said, "verdict": "none", "line": None, "approvals": [], "writer": None}
    run = [line for line in lines if line["writer"]["run"] == lines[-1]["writer"]["run"]]
    refused = [line for line in run if not (line["fields"]["verdict"] == "approve" and line["fields"].get("risk") == "low" and "error" not in line["fields"] and line["intact"])]
    gone = {entry["key"] for entry in _revokes(conn, tenant_id, run)}
    back = [line for line in run if line["key"] in gone and line not in refused]
    last = (refused or back or run)[-1]
    return {**said, "verdict": "changes" if refused else "revoked" if back else "approved",
            "line": {"key": last["key"], "seq": last["seq"], "at": last["at"], "workflow": last["writer"]["workflow"], "run": last["writer"]["run"]},
            "approvals": _approvals(run, refused + back), "writer": last["fields"].get("writer")}


def _approvals(run: list, less: list) -> list:
    """[{"engine", "model"}] of one run's lines but those in `less`. A review with two reviewers writes one line, the second's: the gate's approval
    is in it, and counts where that line says it was the gate's own (approvals.py `pair` reads it so too) and the gate has no line there itself."""
    found, alone = [], all(_engine(line) != "gate" for line in run)
    for line in run:
        said, engine = line["fields"], _engine(line)
        if line in less:
            continue
        if alone and engine == "second" and said.get("context") == "fresh" and said.get("gateown") == "yes" and said.get("gatemodel"):
            found.append({"engine": "gate", "model": said["gatemodel"]})
        found.append({"engine": engine, "model": said.get("model", "")})
    return found


def _engine(line: dict) -> str:
    """Which reviewer a line of ours is of: its headline's word (`line_of`)."""
    found = re.search(r"\(engine ([a-z]{1,16})\)$", line["body"].split("\n")[1]) if "\n" in line["body"] else None
    return found[1] if found else ""


def _all(conn, tenant_id: str, ask: dict, spans) -> dict:
    shas, numbers, about = ask["shas"], [], {"spelled": [f"%{sha}%" for sha in ask["shas"]], "shas": ask["shas"]}
    ticket = {"made": None, "was": None}
    if "issue" in ask:
        ticket = _ticket(conn, tenant_id, ask["repo"], ask["issue"])
        numbers = [ask["issue"]] + ([ticket["was"]] if ticket and ticket["was"] else [])
    mine = ("l.repo = %(repo)s AND l.issue = ANY(%(numbers)s)" if "issue" in ask else "l.repo = %(repo)s AND l.fields ->> 'subject' = %(subject)s" if "subject" in ask
            else "l.repo = %(repo)s AND r.name LIKE %(pull)s")
    values = {**about, "numbers": numbers, "subject": ask.get("subject"), "pull": f"review {ask['repo'].replace('_', chr(92) + '_')}#{ask.get('pull')} %"}
    lines = _lines(conn, tenant_id, ask, "reviews", "agent-review", f"{_OF_COMMIT} OR ({mine})", **values)
    guards = conn.execute("SELECT has_table_privilege('ledger_line', 'UPDATE'), has_table_privilege('ledger_line', 'DELETE'), has_table_privilege('ledger_line', 'TRUNCATE')").fetchone()
    last = conn.execute("SELECT max(seq) FROM ledger_line WHERE tenant_id = %s AND writer_repo IS NOT DISTINCT FROM %s", (tenant_id, ask["other"])).fetchone()[0]
    answer = {"schema": SCHEMA, "lines": _given(lines), "count": len(lines), "since": _iso(_since(spans("reviews", ask["other"]))), "last_seq": last or 0,
              "revokes": _revokes(conn, tenant_id, lines), "guards": dict(zip(("update", "delete", "truncate"), guards))}
    if "pull" in ask:
        return answer
    # Everyone who was started to write for this ticket, under any number it had.
    starts = _lines(conn, tenant_id, ask, "runs", "agent-run", f"({mine}) OR (l.fields = '{{}}'::jsonb AND l.body LIKE %(named)s)", **values,
                    named="% repo=" + ask["repo"].replace("_", "\\_") + (f" issue={ask['issue']} %" if "issue" in ask else f"% subject={ask.get('subject')} %"))
    since = _since(spans("runs", ask["other"]))
    covers = _covers(conn, tenant_id, since) if ask["other"] is None else since
    answer["starts"] = {"lines": _given(starts), "count": len(starts), "since": _iso(since), "covers": _iso(covers)}
    # What the change was to do, in the words its first run kept, oldest first. The lines name no subject.
    answer["contracts"] = _given(_lines(conn, tenant_id, ask, "reviews", "agent-contract", mine, **values)) if "issue" in ask else []
    if ticket is not None:
        answer["ticket"] = ticket
    return answer
