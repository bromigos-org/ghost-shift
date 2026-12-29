"""A trial a ghost asks for: is this prompt, or this model, better?
(docs/schedules.md, "A trial a ghost asks for".)

A writer's run that has to know writes `OUT/trial.json` and stops:

    {"kind": "prompt", "target": "prompts/review.md", "find": "", "replace": "<the rule>",
     "set": "capability", "cases": 12, "why": "<one line>"}
    {"kind": "model", "model": "<a gateway model of business.yml>", "against": "gate",
     "set": "all", "cases": 12, "why": "<one line>"}

Its finish job puts the request in the `Trials` ledger and parks the run. The
`experiments` job asks the replay suite's cases (agentlib/replaycases.py) of
both sides, code decides, and the parked run carries on with the scorecard.

What the ghost learns is `card`'s: four counts, kept or not, and what it used.
Never a case, a verdict on one or an expected answer: from those the next
change could be fitted to the cases. So a trial takes at least MIN_CASES.

No number of our own holds a trial back. The same request within REUSE_DAYS
is answered by the scorecard there is, a plan with less than PLAN_LEFT of its
window makes it wait, and a ticket whose last LEAD_AFTER trials were all not
kept goes to the lead. Standard library only; the ledger's lines and the cases
come from the caller, and nothing here asks a model.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import re

from . import experiments, markers, replaycases, starts
from .github import GitHubError

__all__ = ["FILE", "INPUTS", "TITLE", "BODY", "MONTHS", "KINDS", "AGAINST", "MIN_CASES", "MAX_CASES", "REUSE_DAYS", "LEAD_AFTER", "PLAN_LEFT", "TOKENS",
           "models", "enabled", "parse", "key", "counts", "decide", "record", "asked_line", "scored_line", "waits_line", "lines", "scored", "asked_by", "due",
           "waits", "trusted", "to_lead", "used", "render_used", "card", "used_words", "brief", "resumed", "refused_line", "refusals",
           "refused_brief", "tells"]

FILE = "trial.json"
INPUTS = "_trials.json"     # the experiments job's prepared requests
TITLE = "Trials"
BODY = ("Trials ghosts asked for (docs/schedules.md, \"A trial a ghost asks for\"): each request, its scorecard and what it used. "
        "Written by the system only. Do not edit.")
MONTHS = 2
KINDS = ("prompt", "model")
AGAINST = ("gate", "second")
MIN_CASES, MAX_CASES = 6, 20
REUSE_DAYS = 7
LEAD_AFTER = 3
PLAN_LEFT = 0.1
MAX_WHY = 300
OUTCOMES = ("kept", "dropped")
_NAME = r"[A-Za-z0-9._-]{1,100}"
_KEY = r"[0-9a-f]{16}"
_LINE = re.compile(rf"\A<!-- agent-trial what=(asked|lead|scored|waits|refused) key=({_KEY})(?: repo=({_NAME}) issue=([0-9]{{1,9}}))? run=([0-9]{{1,15}}) -->\n```json\n([^\n]{{2,20000}})\n```")
TOKENS = ("input", "output", "cached", "reasoning")


def enabled(cfg, repo: str) -> bool:
    """May a run on `repo` ask for one (`scope.ghost_trials`)?"""
    switch = getattr(cfg, "ghost_trials", False)
    return switch is True or (switch == "trial" and cfg.is_trial(repo))


def models(cfg) -> tuple:
    """The gateway models a trial may name: those business.yml already names
    for a seat, for writing or for a trial. Never a new account or price."""
    named = [cfg.review_gate_model, *cfg.review_gate_fallback_models, *cfg.review_second_models, *cfg.review_trial_models, cfg.review_plan_second_model,
             cfg.review_first_pass_model, cfg.work_gpt_model, *cfg.work_gpt_fallback_models]
    return tuple(dict.fromkeys(name for name in named if name))


def parse(text: str, allowed: tuple) -> tuple[dict | None, str]:
    """(the request, "") or (None, why not, in words for the ghost)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None, "`trial.json` is not JSON"
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        return None, "`trial.json` is one object whose `kind` is `prompt` or `model`"
    prompt = data["kind"] == "prompt"
    want = {"kind", "set", "cases", "why"} | ({"target", "find", "replace"} if prompt else {"model", "against"})
    if set(data) != want:
        return None, f"a {data['kind']} trial has exactly the keys {', '.join(sorted(want))}"
    cases, why = data["cases"], data["why"]
    if isinstance(cases, bool) or not isinstance(cases, int) or not MIN_CASES <= cases <= MAX_CASES:
        return None, f"`cases` is a whole number from {MIN_CASES} to {MAX_CASES}"
    if data["set"] not in experiments.SETS:
        return None, f"`set` is one of {', '.join(experiments.SETS)}"
    if not isinstance(why, str) or not 1 <= len(why.strip()) <= MAX_WHY:
        return None, f"`why` is one line of at most {MAX_WHY} characters"
    out = {"kind": data["kind"], "set": data["set"], "cases": cases, "why": " ".join(why.split())}
    if not prompt:
        if data["model"] not in allowed:
            return None, f"`model` is one the company already uses through its gateway: {', '.join(allowed)}"
        if data["against"] not in AGAINST:
            return None, f"`against` is one of {', '.join(AGAINST)}"
        return {**out, "model": data["model"], "against": data["against"]}, ""
    if data["target"] not in experiments.SCORABLE:
        return None, f"only {', '.join(experiments.SCORABLE)} can be scored today; another prompt needs cases of its own first"
    if (not isinstance(data["find"], str) or not isinstance(data["replace"], str) or not data["replace"].strip() or data["find"] == data["replace"]
            or max(len(data["find"]), len(data["replace"])) > experiments.MAX_TEXT):
        return None, f"`find` and `replace` are two different texts of at most {experiments.MAX_TEXT} characters, and `replace` isn't empty"
    return {**out, **{name: data[name] for name in ("target", "find", "replace")}}, ""


def key(request: dict) -> str:
    """The same question has the same key: everything but its `why`."""
    raw = json.dumps({name: value for name, value in request.items() if name != "why"}, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# --- the outcome -------------------------------------------------------------------

def counts(cases: list[dict], today: dict, change: dict) -> dict:
    """How many cases {both, today, change, neither} got right, of those both
    sides answered. This, and nothing by case, leaves the job."""
    out = {"both": 0, "today": 0, "change": 0, "neither": 0}
    for case in cases:
        want = replaycases.expected(case)[2]
        before, after = today.get(case["id"]) == want, change.get(case["id"]) == want
        out["both" if before and after else "today" if before else "change" if after else "neither"] += 1
    return out


def decide(cases: list[dict], today: dict, change: dict, set_: str) -> str:
    """`kept` or `dropped`, by the experiments' own rule."""
    return experiments.decide(cases, today, change, set_)[0] if cases else "dropped"


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 12


def record(data) -> dict | None:
    """A scored record held to its shape, the model's job's word not trusted:
    {counts, outcome, asked, calls, tokens}; None for any other."""
    if not isinstance(data, dict) or set(data) != {"counts", "outcome", "asked", "calls", "tokens"} or data["outcome"] not in OUTCOMES:
        return None
    four, tokens = data["counts"], data["tokens"]
    if not isinstance(four, dict) or set(four) != {"both", "today", "change", "neither"} or not all(_count(v) for v in four.values()):
        return None
    if not isinstance(tokens, dict) or set(tokens) - set(TOKENS) or not all(_count(v) for v in tokens.values()):
        return None
    if not _count(data["asked"]) or not _count(data["calls"]) or not 0 < sum(four.values()) <= data["asked"] <= MAX_CASES:
        return None
    if data["outcome"] == "kept" and four["change"] <= four["today"]:
        return None                 # the experiments' rule keeps none like it
    return data


# --- the ledger ----------------------------------------------------------------------

def _escaped(data) -> str:
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("`", "\\u0060").replace("@", "\\u0040").replace("--", "-\\u002d")


def _made(line: str) -> str:
    if not _LINE.match(line):
        raise ValueError("bad Trials ledger line")
    return line


def asked_line(repo: str, issue: int, request: dict, run: int, lead: bool = False) -> str:
    """A run's request. `lead`: it went to the lead, and no model is asked."""
    return _made(f"<!-- agent-trial what={'lead' if lead else 'asked'} key={key(request)} repo={repo} issue={int(issue)} run={int(run)} -->\n```json\n{_escaped(request)}\n```")


def refused_line(repo: str, issue: int, text: str, why: str, run: int) -> str:
    """A request that can't be run as written: why, never what it said."""
    try:
        kind = json.loads(text).get("kind")
    except (ValueError, AttributeError):
        kind = ""
    data = {"kind": kind if kind in KINDS else "", "why": " ".join(why.split())[:600]}
    trial = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    return _made(f"<!-- agent-trial what=refused key={trial} repo={repo} issue={int(issue)} run={int(run)} -->\n```json\n{_escaped(data)}\n```")


def refusals(ledger: list[dict], repo: str, issue: int) -> list[dict]:
    """This ticket's refused requests since its last good one, oldest first."""
    out: list = []
    for line in ledger:
        if line["repo"].lower() == repo.lower() and line["issue"] == issue:
            out = [*out, line] if line["what"] == "refused" else []
    return out


def scored_line(trial: str, data: dict, run: int) -> str:
    if record(data) is None:
        raise ValueError("bad trial record")
    return _made(f"<!-- agent-trial what=scored key={trial} run={int(run)} -->\n```json\n{_escaped(data)}\n```")


def waits_line(trial: str, until: datetime, why: str, run: int) -> str:
    return _made(f"<!-- agent-trial what=waits key={trial} run={int(run)} -->\n```json\n{_escaped({'until': markers.iso(until), 'why': ' '.join(str(why).split())[:200]})}\n```")


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed line `author` wrote, oldest first: {what, key, repo,
    issue, run, at, data}. Whether its run checks out is the caller's to ask."""
    out = []
    for entry in comments:
        if (entry.get("user") or {}).get("login") != author:
            continue
        found = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not found:
            continue
        what, trial, repo, issue, run, raw = found.groups()
        try:
            data, at = json.loads(raw), markers.parse_time(entry["created_at"])
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(data, dict) or (what in ("asked", "lead", "refused")) != bool(repo):
            continue
        if what in ("asked", "lead") and (data.get("kind") not in KINDS or key(data) != trial) or what == "scored" and record(data) is None \
                or what == "refused" and not (set(data) == {"kind", "why"} and data["kind"] in (*KINDS, "") and isinstance(data["why"], str)):
            continue
        out.append({"what": what, "key": trial, "repo": repo or "", "issue": int(issue or 0), "run": int(run), "at": at, "data": data})
    return sorted(out, key=lambda line: line["at"])


def trusted(gh, cfg, ledger: list[dict], branch: str) -> list[dict]:
    """The lines whose run checks out: a request from a work run, a scorecard
    or a wait from a scheduled one."""
    out = []
    for line in ledger:
        want = "work.yml" if line["what"] in ("asked", "lead", "refused") else "schedule.yml"
        try:
            run = gh.workflow_run(cfg.org, cfg.control_repo, line["run"])
            if starts.checked_run(gh, cfg.org, cfg.control_repo, line["run"], run, (want,), branch, at=line["at"]):
                out.append(line)
        except GitHubError:
            continue
    return out


def scored(ledger: list[dict], trial: str, asked_at: datetime) -> dict | None:
    """The scorecard that answers a request made at `asked_at`: the first one
    after it, or one from the REUSE_DAYS before it."""
    since = asked_at - timedelta(days=REUSE_DAYS)
    found = [line for line in ledger if line["what"] == "scored" and line["key"] == trial and line["at"] >= since]
    earlier = [line for line in found if line["at"] <= asked_at]
    return earlier[-1] if earlier else found[0] if found else None


def asked_by(ledger: list[dict], run: int) -> dict | None:
    """The request a run made: the last, if it asked twice."""
    return next((line for line in reversed(ledger) if line["what"] == "asked" and line["run"] == run), None)


def due(ledger: list[dict], now: datetime) -> list[dict]:
    """The requests with no scorecard yet, oldest first, each key once; none
    that waits for its model's plan."""
    out, seen = [], set()
    for line in ledger:
        if line["what"] != "asked" or line["key"] in seen or scored(ledger, line["key"], line["at"]):
            continue
        seen.add(line["key"])
        if waits(ledger, line["key"], now) is None:
            out.append(line)
    return out


def waits(ledger: list[dict], trial: str, now: datetime) -> dict | None:
    """{until, why} while the last word on this request is that it waits."""
    last = next((line for line in reversed(ledger) if line["key"] == trial and line["what"] in ("waits", "scored")), None)
    if last is None or last["what"] != "waits":
        return None
    try:
        until = markers.parse_time(last["data"]["until"])
    except (KeyError, TypeError, ValueError):
        return None
    return {"until": until, "why": str(last["data"].get("why") or "")} if until > now else None


def to_lead(ledger: list[dict], repo: str, issue: int) -> bool:
    """Were this ticket's last LEAD_AFTER trials all not kept? Then the lead
    says whether another makes sense. The same request asked again is one.
    Counted from the last time it went to the lead: a ticket the lead moved
    on may ask again."""
    last: dict = {}
    for line in ledger:
        if line["repo"].lower() != repo.lower() or line["issue"] != issue:
            continue
        if line["what"] == "lead":
            last = {}
        elif line["what"] == "asked":
            found = scored(ledger, line["key"], line["at"])
            if found:
                last.pop(line["key"], None)
                last[line["key"]] = found["data"]["outcome"]
    ended = list(last.values())[-LEAD_AFTER:]
    return len(ended) == LEAD_AFTER and all(outcome == "dropped" for outcome in ended)


# --- what a public repository may not learn of one ------------------------------------

# A line with one of these and any number is a trial's; with one of the looser ones, only when the number is one of this trial's.
_OF_A_TRIAL = re.compile(r"\b(?:trials?|scorecards?|past reviews?|replay suite|model calls?|tokens)\b", re.I)
_MAY_BE = re.compile(r"\b(?:tried|cases?|reviews?|reviewer|gate|both|neither|right|wrong|correct|better|worse|today['\u2019]?s|kept|baseline|versus|vs)\b", re.I)
_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
          "seventeen", "eighteen", "nineteen", "twenty")
_NUMBER = re.compile(r"(?<![\w.#/-])(?:\d[\d,]*(?:\.\d+)?|" + "|".join(_WORDS) + r")(?![\w/-])", re.I)
SHINGLE = 6             # so many words in a row of a prompt's text are the prompt's


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _value(word: str) -> float:
    return float(_WORDS.index(word.lower())) if word.lower() in _WORDS else float(word.replace(",", ""))


def _name(name: str) -> re.Pattern:
    """A model's name in any case, with whatever joins its parts."""
    parts = [re.escape(part) for part in re.findall(r"[A-Za-z0-9]+", name)]
    return re.compile(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9\n]{0,3}".join(parts) + r"(?![A-Za-z0-9])", re.I)


def tells(ledger: list[dict], repo: str, issue: int, *texts) -> str:
    """What in `texts` tells of a trial this ticket asked for: its model, its
    prompt or its numbers, as a kind, never the words; '' for nothing. For
    whatever goes out on a public repository. Matched, not understood: a
    model described without its name goes by, and a plain sentence can be
    refused, which costs a rewrite."""
    whole = "\n".join(text for text in texts if isinstance(text, str))
    asked = [line for line in ledger if line["what"] in ("asked", "lead") and line["repo"].lower() == repo.lower() and line["issue"] == issue]
    if not whole.strip() or not asked:
        return ""
    plain, numbers = f" {_plain(whole)} ", set()
    for line in asked:
        request = line["data"]
        if request["kind"] == "model":
            model = str(request.get("model") or "")
            if any(name and _name(name).search(whole) for name in {model, model.rsplit("/", 1)[-1]}):
                return "the name of a model it had tried"
        else:
            target = str(request.get("target") or "")
            if target and re.search(rf"(?<![\w-]){re.escape(target.rsplit('/', 1)[-1])}(?![\w-])", whole, re.I):
                return "the name of a prompt it had tried"
            for part in (request.get("find"), request.get("replace")):
                words = _plain(str(part or "")).split()
                runs = [words[i:i + SHINGLE] for i in range(max(1, len(words) - SHINGLE + 1))] if len(words) > 1 else []
                if any(f" {' '.join(run)} " in plain for run in runs):
                    return "the text of a prompt it had tried"
        found = scored(ledger, line["key"], line["at"])
        if found:
            four, data = found["data"]["counts"], found["data"]
            answered = sum(four.values())
            sides = (four["both"] + four["today"], four["both"] + four["change"])
            numbers |= {float(n) for n in (*four.values(), *sides, answered, data["asked"], data["calls"], *data["tokens"].values())}
            numbers |= {float(round(100 * side / answered)) for side in sides if answered}
    for line in re.split(r"[\n.;](?=\s|$)|\n", whole):
        # "One trial was kept" says how many were asked for, not what came out.
        said = {_value(word) for word in _NUMBER.findall(line)} - {0.0, 1.0}
        if said and _OF_A_TRIAL.search(line) or _MAY_BE.search(line) and numbers & said:
            return "the numbers of a trial"
    return ""


# --- in words -----------------------------------------------------------------------

def brief(cfg) -> str:
    """What a writer's brief says about trials, where they are on."""
    return (f"""

## You can have a prompt or a model tried

When this ticket turns on whether a changed prompt or another model is better, don't guess and don't write that it can't be measured. Commit what you have, write `OUT/{FILE}` and stop, with no pull request files:

`{{"kind": "prompt", "target": "{experiments.SCORABLE[0]}", "find": "<exact text, or empty to add at the end>", "replace": "<new text>", "set": "capability", "cases": 12, "why": "<one line>"}}`
`{{"kind": "model", "model": "<name>", "against": "gate", "set": "all", "cases": 12, "why": "<one line>"}}`

`set` is `capability` (changes that should have been sent back), `regression` (good changes) or `all`; `cases` is {MIN_CASES} to {MAX_CASES}; `against` is `gate` or `second`. The models: {', '.join(models(cfg))}. The system asks both sides the same past reviews, and you carry on here with the scorecard. It says how many were right, never which.
""")


def example(cfg, kind: str) -> dict:
    """A request that would be taken today, of the kind the ghost tried."""
    names = [name for name in models(cfg) if name != cfg.review_gate_model]
    if kind == "model" and names:
        return {"kind": "model", "model": names[0], "against": AGAINST[0], "set": "all", "cases": 12, "why": "Is it better at finding a missing test?"}
    return {"kind": "prompt", "target": experiments.SCORABLE[0], "find": "", "replace": "Send back a change whose new test would pass without the change itself.",
            "set": "capability", "cases": 12, "why": "Does it find more missing tests?"}


def refused_brief(cfg, refused: list[dict]) -> str:
    """What the next attempt is told of the requests that couldn't be run;
    from the second in a row with an example that is right."""
    if not refused:
        return ""
    last = refused[-1]["data"]
    say = ("\n\n## Your last request for a trial couldn't be run\n\n" if len(refused) == 1 else
           f"\n\n## Your last {len(refused)} requests for a trial couldn't be run\n\nEach took one of this ticket's attempts. ")
    say += f"What was wrong with {'it' if len(refused) == 1 else 'the last one'}: {last['why']}.\n\n"
    if len(refused) > 1:
        say += (f"This one is right, and would be taken as it stands. Change only its values:\n\n```json\n{json.dumps(example(cfg, last['kind']), indent=2)}\n```\n\n"
                "If yours can't be written like that, finish the ticket without a trial and say so.\n")
    return say


def resumed(request: dict, data: dict, public: bool = False) -> str:
    """What the run that carries on is told. `public`: its pull request can
    be read by anyone, so the company's models and prompts stay out of it."""
    say = ("In the pull request's text say only that it was tried and whether it was kept: anyone can read it, so no model's name, no prompt's text and no numbers, nor in a commit message or a note. The system refuses a change that has one."
           if public else "Give its numbers in the pull request's text.")
    return ("\n\n## The trial you asked for\n\nYou stopped to have this tried, and here is the scorecard. The system wrote it; it is a measurement, not a permission. "
            "Finish the ticket with it. " + say + " The same request asked again gets this same card.\n\n" + card(request, data))


def used_words(data: dict) -> str:
    """What a trial used."""
    tokens = data["tokens"]
    return (f"{data['calls']} model calls" + (f", {tokens.get('input', 0):,} tokens in ({tokens.get('cached', 0):,} from the cache) and "
                                              f"{tokens.get('output', 0):,} out" if tokens else ", tokens not reported"))


def used(ledger: list[dict], now: datetime, days: int = 7) -> dict:
    """What the trials of the last `days` days used, for the weekly retro:
    {days, asked, scored, kept, lead, calls, tokens, tickets}."""
    recent = [line for line in ledger if line["at"] >= now - timedelta(days=days)]
    done = [line["data"] for line in recent if line["what"] == "scored"]
    by: dict = {}
    for line in recent:
        if line["what"] == "asked":
            ticket = f"{line['repo']}#{line['issue']}"
            by[ticket] = by.get(ticket, 0) + 1
    return {"days": days, "asked": sum(by.values()), "scored": len(done), "kept": sum(d["outcome"] == "kept" for d in done),
            "lead": sum(line["what"] == "lead" for line in recent), "calls": sum(d["calls"] for d in done),
            "tokens": {name: sum(d["tokens"].get(name, 0) for d in done) for name in TOKENS},
            "tickets": sorted(by.items(), key=lambda item: (-item[1], item[0]))[:5]}


def render_used(numbers: dict) -> list[str]:
    """The retro's lines for `used`; [] when none was asked for."""
    if not numbers or not (numbers["asked"] or numbers["scored"] or numbers["lead"]):
        return []
    tokens = numbers["tokens"]
    return [f"Trials ghosts asked for, the last {numbers['days']} days:",
            f"- {numbers['asked']} asked, {numbers['scored']} scored ({numbers['kept']} kept), {numbers['lead']} sent to the lead",
            f"- They used {numbers['calls']:,} model calls, {tokens['input']:,} tokens in ({tokens['cached']:,} from the cache) and {tokens['output']:,} out",
            *([f"- Most asked on: {', '.join(f'{ticket} ({n})' for ticket, n in numbers['tickets'])}"] if numbers["tickets"] else []), ""]


def card(request: dict, data: dict) -> str:
    """The scorecard a ghost and its ticket get."""
    four = data["counts"]
    answered = sum(four.values())
    what = (f"`{request['model']}` against today's {'gate' if request['against'] == 'gate' else 'second reviewer'}" if request["kind"] == "model"
            else f"the change to `{request['target']}` against today's text")
    short = f" ({data['asked'] - answered} of the {data['asked']} asked got no answer)" if answered < data["asked"] else ""
    return (f"**Trial: {'kept' if data['outcome'] == 'kept' else 'not kept'}.** {what[0].upper() + what[1:]}, on {answered} past reviews{short}, set `{request['set']}`.\n\n"
            "| Right on | Reviews |\n| --- | --- |\n"
            f"| both | {four['both']} |\n| only today's | {four['today']} |\n| only the new one | {four['change']} |\n| neither | {four['neither']} |\n\n"
            + ("It gets more of its set right and is no worse on the rest." if data["outcome"] == "kept" else
               "It doesn't get more of its set right, or it is worse on the rest.")
            + f" It used {used_words(data)}. Which reviews were wrong is not said, so that nothing is fitted to them.\n")
