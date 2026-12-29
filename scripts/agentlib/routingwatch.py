"""Which model for which job, measured weekly (the Dossier "Which model for
which job (16 Dec)"; the shift doctor's `routing_evidence` check).

The engine's routing (business.yml `writers`, `review`, `work_gpt`,
`work_local`) was set from public benchmarks and judgement. Our own ledgers
say how each choice does here, and they beat any benchmark. Once a week this
reads the Runs ledger (who wrote each ticket, its fix rounds, its merge) and
the Reviews ledger (each verdict, its seat, its model, its tokens), and names
each routing choice the numbers clearly beat:

- `same_family`  a review seat answered by a model of the writer's own family;
- `lab_gate`     the lab's model gating another family's change, whose
                 approvals the second seat then sends back often;
- `writer_merge` one writer family merging clearly fewer of its tickets;
- `writer_rounds` one writer family needing clearly more fix rounds;
- `specialist`   a specialist whose first family does worse at its real tickets
                 than the other (business.yml `writers.specialists`), or one
                 with no entry there whose families clearly differ;
- `effort`       the specialists' own effort taking more of the plan a run than
                 the doubling their entries were costed with;
- `cache`        a frontier reviewer whose prompt cache never hits;
- `trial_won`, `trial_over`  a model on trial that clearly beat a review seat,
                 or that has had its trial and beat none (agentlib/modeltrial.py);
- `plan_blind_spot`, `plan_reviewer`  plans the plan reviewer passed whose tickets
                 then went badly, against another family's word (agentlib/planwatch.py).

Standard library only; pure functions over the ledgers' parsed lines
(agentlib/markers.py `run_entries`, `merged_entries`, `ledger_entries`). The
thresholds are this module's: "clearly" means enough of each side to judge
and a gap no week's noise makes.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from . import modeltrial, planwatch

# How far back a week's measure reads.
WINDOW_DAYS = 14
# Too few to judge below these.
MIN_TICKETS = 30        # a writer family's tickets, for its merge share and fix rounds
MIN_REVIEWS = 10        # a seat's reviews of one writer family
MIN_SAME_FAMILY = 3     # reviews by the writer's own family before it is named
MIN_CACHE_INPUT = 1_000_000  # a reviewer model's input tokens before its cache is judged
# What "clearly beaten" means.
MERGE_GAP = 0.15        # merged share of tickets, one family under another by this much
ROUNDS_RATIO = 1.5      # fix rounds a ticket, one family over another by this factor (and at least 0.3 apart)
ROUNDS_GAP = 0.3
LAB_GATE_SHARE = 0.3    # the lab's model gave at least this share of a family's gate verdicts ...
SECOND_REJECTS = 0.4    # ... and the second seat sent back at least this share of what it approved
CACHE_FLOOR = 0.05      # cached share of input tokens under this: the cache is not hitting
SEATS = ("gate", "second")


def family_of(model: str, families: dict) -> str:
    """A gateway model's family: business.yml `review.model_families` first,
    then its name; '' when neither says (never counted as anyone's)."""
    from agentlib import verdict
    found = verdict.model_family(model or "", families or {})
    return "" if found == "unknown" else found


def measure(runs: list[dict], merged: list[dict], reviews: list, families: dict, now: datetime, days: int = WINDOW_DAYS) -> dict:
    """The window's numbers. `runs`: markers.run_entries lines; `merged`:
    markers.merged_entries lines; `reviews`: markers.ledger_entries. A
    ticket belongs to the family of its first start in the window; a review
    to the family that wrote the attempt it reviewed (the latest start,
    hand-over or round before it).

    A gate that approved and passed the change on has no line of its own: the
    ledger keeps one line a review, the second seat's, which names the gate's
    model (`gatemodel=`). Each such line is counted as that gate's approval
    too. Without it the lab's gate read as approving 37% of GPT-written
    changes over 2026-12-08..16; it approved 84%."""
    since = now - timedelta(days=days)
    writer_lines: dict = {}
    first: dict = {}
    rounds: dict = {}
    for line in sorted((l for l in runs if l.get("at")), key=lambda l: l["at"]):
        key = (line.get("repo", ""), int(line.get("issue") or 0))
        if line.get("kind") in ("start", "handover", "round"):
            writer_lines.setdefault(key, []).append((line["at"], line.get("family") or "claude"))
        if line["at"] < since:
            continue
        if line.get("kind") == "start" and key not in first:
            first[key] = line.get("family") or "claude"
        if line.get("kind") == "round":
            rounds[key] = rounds.get(key, 0) + 1
    merged_keys = {(m.get("repo", ""), int(m.get("issue") or 0)) for m in merged if m.get("at") and m["at"] >= since}
    writers: dict = {}
    for key, family in first.items():
        side = writers.setdefault(family, {"tickets": 0, "merged": 0, "rounds": 0})
        side["tickets"] += 1
        side["merged"] += key in merged_keys
        side["rounds"] += rounds.get(key, 0)
    for side in writers.values():
        side["merged_share"] = side["merged"] / side["tickets"] if side["tickets"] else 0.0
        side["rounds_per_ticket"] = side["rounds"] / side["tickets"] if side["tickets"] else 0.0

    def writer_at(key, at) -> str:
        found = ""
        for when, family in writer_lines.get(key, []):
            if when <= at:
                found = family
        return found

    seats: dict = {}
    cache: dict = {}
    same: dict = {}
    for entry in reviews:
        if entry.at is None or entry.at < since or entry.engine not in SEATS:
            continue
        writer = writer_at((entry.repo, entry.issue), entry.at)
        if not writer:
            continue
        model = entry.model or ""
        reviewer = family_of(model, families)
        if entry.engine == "second" and entry.gate_model:
            # The gate approved it, or there would be no second review.
            passed = family_of(entry.gate_model, families)
            gate = seats.setdefault(f"gate:{writer}", {"reviews": 0, "approve": 0, "request_changes": 0, "by_family": {}, "lab_approved": 0})
            gate["reviews"] += 1
            gate["approve"] += 1
            gave = gate["by_family"].setdefault(passed or "unknown", {"reviews": 0, "approve": 0})
            gave["reviews"] += 1
            gave["approve"] += 1
            if passed == "lab":
                gate["lab_approved"] += 1
            if passed and passed == writer:
                item = same.setdefault(f"gate:{writer}:{entry.gate_model}", {"seat": "gate", "writer": writer, "model": entry.gate_model, "reviews": 0})
                item["reviews"] += 1
        seat = seats.setdefault(f"{entry.engine}:{writer}", {"reviews": 0, "approve": 0, "request_changes": 0, "by_family": {}, "lab_approved": 0})
        seat["reviews"] += 1
        if entry.verdict in ("approve", "request_changes"):
            seat[entry.verdict] += 1
        by = seat["by_family"].setdefault(reviewer or "unknown", {"reviews": 0, "approve": 0})
        by["reviews"] += 1
        by["approve"] += entry.verdict == "approve"
        if entry.engine == "gate" and reviewer == "lab" and entry.verdict == "approve":
            seat["lab_approved"] += 1
        if reviewer and reviewer == writer:
            item = same.setdefault(f"{entry.engine}:{writer}:{model}", {"seat": entry.engine, "writer": writer, "model": model, "reviews": 0})
            item["reviews"] += 1
        tokens = entry.tokens or {}
        if model and tokens.get("input"):
            spent = cache.setdefault(model, {"input": 0, "cached": 0, "reviews": 0})
            spent["input"] += int(tokens.get("input") or 0)
            spent["cached"] += int(tokens.get("cached") or 0)
            spent["reviews"] += 1
    # What the second seat did with the approvals the lab's gate gave: the
    # second verdicts on writers whose gate was mostly the lab's.
    for name, seat in seats.items():
        engine, writer = name.split(":", 1)
        if engine != "gate":
            continue
        second = seats.get(f"second:{writer}") or {}
        seat["second_rejects"] = (second.get("request_changes", 0) / second["reviews"]) if second.get("reviews") else None
    return {"days": days, "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "writers": writers, "seats": seats,
            "same_family": sorted(same.values(), key=lambda i: -i["reviews"]), "cache": cache}


SETTLED = timedelta(days=3)   # a ticket this old that has not merged counts as not merged
MIN_GHOST_TICKETS = 12        # of one ghost's, by one family, before the two are compared
MIN_EFFORT_RUNS = 20          # on each side before what more effort takes is judged
EFFORT_TIMES = 2.0            # what `writers.specialists` was costed with (2026-12-17): a guess nobody had measured


def specialists(runs: list[dict], merged: list[dict], reviews: list, table: dict, now: datetime) -> list[dict]:
    """Each specialist's real work by the family that wrote it, over every
    ledger line given (the last two months'): [{ghost, first, families: {family:
    {tickets, merged, rounds, passed_first}}}]. `table`: the first family of
    each entry of business.yml `writers.specialists`; a ghost without one is
    counted too (`first` is ''), which is how it can earn one. The Builder
    is `measure`'s own numbers. The test a family was chosen on can be narrower than
    the job: the Designer's and Artist's was screens built in one try with no
    tools (2026-12-16), so what merged, after how many fix rounds, is read here
    before and after the change."""
    merged_keys = {(m.get("repo", ""), int(m.get("issue") or 0)) for m in merged}
    first: dict = {}
    rounds: dict = {}
    for line in sorted((l for l in runs if l.get("at")), key=lambda l: l["at"]):
        key, ghost = (line.get("repo", ""), int(line.get("issue") or 0)), line.get("ghost")
        if line.get("kind") == "start" and key not in first:
            first[key] = ((ghost.get("id") if isinstance(ghost, dict) else ghost) or "", line.get("family") or "claude", line["at"])
        rounds[key] = rounds.get(key, 0) + (line.get("kind") == "round")
    opening: dict = {}
    for entry in sorted((e for e in reviews if e.at is not None and e.engine in SEATS and e.verdict in ("approve", "request_changes")), key=lambda e: e.at):
        opening.setdefault((entry.repo, entry.issue), entry.verdict)
    out: dict = {}
    for key, (ghost, family, at) in first.items():
        if ghost in ("", "builder") or (key not in merged_keys and now - at < SETTLED):
            continue
        side = out.setdefault(ghost, {}).setdefault(family, {"tickets": 0, "merged": 0, "rounds": 0, "passed_first": 0})
        side["tickets"] += 1
        side["merged"] += key in merged_keys
        side["rounds"] += rounds.get(key, 0)
        side["passed_first"] += opening.get(key) == "approve"
    return [{"ghost": ghost, "first": table.get(ghost, ""), "families": out[ghost]} for ghost in sorted(out)]


def worse_specialists(rows: list[dict]) -> list[dict]:
    """The specialists whose first family does clearly worse at the real work
    than the other, with enough tickets of each."""
    out = []
    for row in rows:
        if not row["first"]:
            out += _entry_earned(row)
            continue
        mine = row["families"].get(row["first"])
        for family, other in sorted(row["families"].items()):
            if family == row["first"] or not mine or min(mine["tickets"], other["tickets"]) < MIN_GHOST_TICKETS:
                continue
            share, theirs = mine["merged"] / mine["tickets"], other["merged"] / other["tickets"]
            each, their_each = mine["rounds"] / mine["tickets"], other["rounds"] / other["tickets"]
            if theirs - share >= MERGE_GAP or (each >= ROUNDS_RATIO * their_each and each - their_each >= ROUNDS_GAP):
                out.append({"kind": "specialist", "said": f"{row['ghost']}'s tickets written by {row['first']}, its first choice, do worse than by {family}: "
                            f"{share:.0%} merged against {theirs:.0%}, {each:.2f} fix rounds a ticket against {their_each:.2f}",
                            "fix": f"business.yml `writers.specialists.{row['ghost']}.families`"})
    return out


def _entry_earned(row: dict) -> list[dict]:
    """A specialist with no entry of its own whose two families clearly differ."""
    for family, other in (("claude", "gpt"), ("gpt", "claude")):
        a, b = row["families"].get(family), row["families"].get(other)
        if a and b and min(a["tickets"], b["tickets"]) >= MIN_GHOST_TICKETS and a["merged"] / a["tickets"] - b["merged"] / b["tickets"] >= MERGE_GAP:
            return [{"kind": "specialist", "said": f"{row['ghost']} has no writers of its own, and its tickets do better by {family} than by {other}: "
                     f"{a['merged'] / a['tickets']:.0%} merged against {b['merged'] / b['tickets']:.0%}", "fix": f"an entry `writers.specialists.{row['ghost']}` in business.yml"}]
    return []


def effort_use(runs: list[dict], spent: list[dict], prices: dict, table: dict) -> dict | None:
    """What a GPT run of a specialist takes of the ChatGPT plan on its own
    effort (a start with `pick=specialist`) against before: {own, before:
    {runs, credits}, times}. Each ghost is compared with itself, so a ghost
    with bigger tickets does not move the number. `spent`:
    markers.spent_entries; `prices`: data/routing-costs.json's credits a
    million tokens, [input, cached, output]. None with nothing to compare."""
    starts: dict = {}
    for line in sorted((l for l in runs if l.get("kind") == "start" and l.get("at")), key=lambda l: l["at"]):
        starts.setdefault((line.get("repo", ""), int(line.get("issue") or 0)), []).append(line)
    sides: dict = {}
    for entry in spent:
        if entry.get("family") != "gpt" or entry.get("at") is None or entry.get("subject"):
            continue
        start = next((l for l in reversed(starts.get((entry["repo"], entry["issue"]), [])) if l["at"] <= entry["at"]), None)
        ghost = (start or {}).get("ghost")
        ghost = (ghost.get("id") if isinstance(ghost, dict) else ghost) or ""
        if ghost not in table:
            continue
        plain, cached, output = prices.get((start.get("model") or ""), prices.get("gpt-6.2-sol", (0, 0, 0)))
        used, hit = entry["tokens"].get("input", 0), entry["tokens"].get("cache_read", 0)
        credits = (max(0, used - hit) * plain + hit * cached + entry["tokens"].get("output", 0) * output) / 1e6
        side = sides.setdefault(ghost, {}).setdefault("own" if start.get("pick") == "specialist" else "before", [])
        side.append(credits)
    both = [side for side in sides.values() if side.get("own") and side.get("before")]
    if not both:
        return None
    own, expected = sum(sum(s["own"]) for s in both), sum(len(s["own"]) * sum(s["before"]) / len(s["before"]) for s in both)
    count = {name: sum(len(s[name]) for s in both) for name in ("own", "before")}
    return {"own": {"runs": count["own"], "credits": round(own, 1)}, "before": {"runs": count["before"], "credits": round(sum(sum(s["before"]) for s in both), 1)},
            "times": round(own / expected, 2) if expected else None}


def effort_lines(found: dict | None) -> list[str]:
    if not found or found.get("times") is None:
        return []
    few = "" if min(found["own"]["runs"], found["before"]["runs"]) >= MIN_EFFORT_RUNS else "; too few to judge yet"
    return [f"The specialists' own effort: a GPT run took {found['times']:g} times the ChatGPT credits it took before, each ghost against itself "
            f"({found['own']['runs']} run(s) against {found['before']['runs']}{few}); it was costed at up to {EFFORT_TIMES:g} times"]


def costly_effort(found: dict | None) -> list[dict]:
    if not found or (found.get("times") or 0) <= EFFORT_TIMES or min(found["own"]["runs"], found["before"]["runs"]) < MIN_EFFORT_RUNS:
        return []
    return [{"kind": "effort", "said": effort_lines(found)[0], "fix": "the efforts in business.yml `writers.specialists`, or their row in data/routing-costs.json"}]


def specialist_lines(rows: list[dict]) -> list[str]:
    return [f"{row['ghost']} ({'first choice ' + row['first'] if row['first'] else 'no writers of its own'}): " + "; ".join(
        f"{family} {side['tickets']} ticket(s), {side['merged'] / side['tickets']:.0%} merged, {side['rounds'] / side['tickets']:.2f} fix rounds, "
        f"{side['passed_first'] / side['tickets']:.0%} passed the first review" for family, side in sorted(row["families"].items())) for row in rows]


def beaten(found: dict) -> list[dict]:
    """The routing choices the numbers clearly beat: [{kind, said, fix}].
    `fix` names the setting to look at; the ticket's reader decides."""
    out = []
    for item in found.get("same_family") or []:
        if item["reviews"] >= MIN_SAME_FAMILY:
            out.append({"kind": "same_family", "said": f"The {item['seat']} seat reviewed {item['reviews']} {item['writer']}-written change(s) with "
                        f"{item['model']}, the writer's own family", "fix": "business.yml `review.second_not_writer: true`, and the seat's model list "
                        "(`review.second_models` or `review.gate_fallback_models`)"})
    seats = found.get("seats") or {}
    for name, seat in sorted(seats.items()):
        engine, writer = name.split(":", 1)
        if engine != "gate" or writer == "lab" or seat["reviews"] < MIN_REVIEWS:
            continue
        lab = (seat.get("by_family") or {}).get("lab") or {}
        share = lab.get("reviews", 0) / seat["reviews"]
        rejects = seat.get("second_rejects")
        if share >= LAB_GATE_SHARE and rejects is not None and rejects >= SECOND_REJECTS and (seats.get(f"second:{writer}") or {}).get("reviews", 0) >= MIN_REVIEWS:
            out.append({"kind": "lab_gate", "said": f"The lab's model gave {share:.0%} of the gate verdicts on {writer}-written changes, approving "
                        f"{lab.get('approve', 0)} of {lab.get('reviews', 0)}, and the second seat then sent back {rejects:.0%} of what reached it",
                        "fix": "business.yml `review.gpt_gate: frontier_first` (a GPT writer), or a frontier model of another family earlier in "
                        "`review.gate_fallback_models`"})
    writers = {k: v for k, v in (found.get("writers") or {}).items() if v.get("tickets", 0) >= MIN_TICKETS}
    for a, side in sorted(writers.items()):
        for b, other in sorted(writers.items()):
            if a == b:
                continue
            if other["merged_share"] - side["merged_share"] >= MERGE_GAP:
                out.append({"kind": "writer_merge", "said": f"{a}-written tickets merged {side['merged_share']:.0%} ({side['merged']} of {side['tickets']}), "
                            f"{b}-written {other['merged_share']:.0%} ({other['merged']} of {other['tickets']})",
                            "fix": "business.yml `writers.weights` and `writers.lanes` (move work toward the family that merges), "
                            "or `work_local` / routing.yml `lab_routes` for the lab"})
            if (side["rounds_per_ticket"] >= ROUNDS_RATIO * max(other["rounds_per_ticket"], 0.01)
                    and side["rounds_per_ticket"] - other["rounds_per_ticket"] >= ROUNDS_GAP):
                out.append({"kind": "writer_rounds", "said": f"{a}-written tickets took {side['rounds_per_ticket']:.2f} fix rounds each, "
                            f"{b}-written {other['rounds_per_ticket']:.2f}", "fix": "business.yml `writers.weights`, `agent_model` or `work_gpt.model`"})
    out += modeltrial.decided(found.get("trials") or [])
    out += planwatch.beaten(found.get("plans") or {})
    for model, spent in sorted((found.get("cache") or {}).items()):
        if spent["input"] >= MIN_CACHE_INPUT and spent["cached"] / spent["input"] < CACHE_FLOOR:
            out.append({"kind": "cache", "said": f"{model} read {spent['input']:,} input tokens over {spent['reviews']} review(s), "
                        f"{spent['cached'] / spent['input']:.1%} of them from its prompt cache",
                        "fix": "the gate prompt's stable prefix (review.py `stable_prefix`) and the gateway route's cache key; "
                        "the subscription's allowance goes further with cached input"})
    out += worse_specialists(found.get("specialists") or [])
    out += costly_effort(found.get("effort"))
    return out


def summary_lines(found: dict) -> list[str]:
    """The week's numbers, a line each, for the finding's evidence."""
    lines = []
    for family, side in sorted((found.get("writers") or {}).items()):
        lines.append(f"Writer {family}: {side['tickets']} ticket(s), {side['merged']} merged ({side['merged_share']:.0%}), "
                     f"{side['rounds_per_ticket']:.2f} fix rounds a ticket")
    for name, seat in sorted((found.get("seats") or {}).items()):
        engine, writer = name.split(":", 1)
        by = ", ".join(f"{fam} {v['approve']}/{v['reviews']}" for fam, v in sorted((seat.get("by_family") or {}).items()))
        lines.append(f"{engine.capitalize()} seat on {writer}-written changes: {seat['reviews']} review(s), {seat['approve']} approved; "
                     f"approvals by reviewer family: {by}")
    for model, spent in sorted((found.get("cache") or {}).items()):
        share = spent["cached"] / spent["input"] if spent["input"] else 0.0
        lines.append(f"Reviewer {model}: {spent['input']:,} input tokens, {share:.1%} cached, {spent['reviews']} review(s)")
    lines += [f"On trial: {modeltrial.words(row)} ({row['outcome']})" for row in found.get("trials") or []]
    lines += planwatch.summary(found["plans"]) if found.get("plans") is not None else []
    lines += specialist_lines(found.get("specialists") or [])
    lines += effort_lines(found.get("effort"))
    return lines
