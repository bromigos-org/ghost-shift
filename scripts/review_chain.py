#!/usr/bin/env python3
"""The home steps of a pull request's review on the lab's forge
(docs/security.md, "A review's two answers, read at home").

    review_chain.py read     read the change, ask the room for the gate's review
    review_chain.py decide   read the gate's answer; ask for the second reader, or go on
    review_chain.py report   settle it and write the one verdict; the chain is over

A review there is a chain of runs (broker/runchain.py): home reads and decides,
the room (scripts/room_step.py) asks the models. The run's words are the inputs
review.yml has at GitHub, by the same names, and scripts/review.py does the
reading and the writing as it does there.

Nothing the room says decides here. Whether a second reader is needed, what the
gate's words come to, and which models may have given them, come from home's own
facts (`meta.json`, as the read step wrote it) and review.py's rules. The room's
step itself is this engine's code with no model near it, as the gate's job is at
GitHub: that the two readers are two, and what the design judge and the user
session saw, is its word, which GitHub's report job takes the same way.
`done.json` ties an answer to its question to catch a mix-up, not a forger.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ledgers_fetch  # noqa: E402
import review  # noqa: E402
import room_step  # noqa: E402
from agentlib import addressed, approvals, claudewait, config, handoff, ledgerread, prompts, runtime, usersession, verdict, visionjudge  # noqa: E402

CONTROL = ("scripts", "prompts", "schedules", "business.yml", "ghosts.yml", "projects.yml", "data/first-pass-pilot.json")
MAX_OUT = 64 * 1024 * 1024
ANSWERS = {
    "review-gate": {"engine.json": 1024 * 1024, "answer.txt": 1024 * 1024, "gate-answer.json": 2 * 1024 * 1024, "judge.json": 1024 * 1024, usersession.RECORD_FILE: 1024 * 1024},
    # As review.py `claude_answer`: a longer one is not taken at all.
    "second": {"answer.txt": review.MAX_ANSWER_BYTES + 16, "engine.json": 16 * 1024},
}
MAX_WORK = 64 * 1024 * 1024
# A review's words, by the names scripts/review.py reads its inputs by. Any other word ends the step.
WORDS = {name: f"IN_{name.upper()}" for name in ("repo", "pr", "sha", "account", "task_hash", "epoch", "subject", "author_family")}
UNUSED = ("runner", "nonce", "issue")            # the ticket's number is for the store's row; the change itself says it here
# What home reads back of the file it sent.
HOME_FILES = {"meta.json": 4 * 1024 * 1024, "visual.json": 1024 * 1024, usersession.PLAN_FILE: 1024 * 1024, "prompt.md": 16 * 1024 * 1024}


def pack_work(folder: str, command: str, env: dict, tar: str) -> str:
    """`work`, for scripts/room_step.py: this engine's code, `folder` as
    `area/`, and the one command. Returns the archive's hash."""
    root, area = config.repo_root(), tempfile.mkdtemp(prefix="work-", dir=os.path.dirname(os.path.abspath(tar)))
    try:
        for name in CONTROL:
            source, target = os.path.join(root, name), os.path.join(area, "control", name)
            if os.path.isdir(source):
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            elif os.path.isfile(source):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copyfile(source, target)
        shutil.copytree(folder, os.path.join(area, "area"))
        with open(os.path.join(area, "step.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "command": command, "env": env}, handle)
        handoff.pack(area, tar)
    finally:
        shutil.rmtree(area, ignore_errors=True)
    return handoff.sha256(tar)


def _object(raw: bytes | None) -> dict | None:
    try:
        found = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def read_out(tar: str, sent: str, command: str, dest: str) -> dict | None:
    """{name: bytes} of an `out`, untrusted: the named files alone, each under
    its limit. None when it answers another file than the one sent, is of
    another command, or its command failed: that is no answer."""
    allowed = {"done.json": 4096, **{f"answer/{name}": most for name, most in ANSWERS[command].items()}}
    os.makedirs(os.path.join(dest, "answer"), exist_ok=True)
    found = {}
    for name, path in handoff.take(tar, dest, allowed, MAX_OUT).items():
        with open(path, "rb") as handle:
            found[name.removeprefix("answer/")] = handle.read()
    done = _object(found.pop("done.json", None))
    if done is None or not re.fullmatch(r"[0-9a-f]{64}", sent or "") or done.get("work_sha256") != sent or done.get("command") != command or done.get("code") != 0 \
            or isinstance(done.get("code"), bool):
        return None
    return found


def _text(raw: bytes | str | None) -> str:
    """An answer as review.py's report has it in the end: a second reviewer's file read as `claude_answer` reads it, then as with a
    gate's words what `save_answer` keeps, read again."""
    read_ = lambda data: io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace").read()  # noqa: E731
    text = raw if isinstance(raw, str) else read_(raw or b"")
    return read_(text.encode("utf-8", "replace")[:review.MAX_ANSWER_BYTES].decode("utf-8", "ignore").encode())


def _unavailable(note: str, engine: str = "none", status: str = "error", **more) -> dict:
    return {"result": verdict.evaluate("", status, note), "engine": {"status": status, "note": prompts.one_line(note), "engine": engine, **more}, "ask_second": False}


def _gate(cfg, inputs: dict, meta: dict, files: dict) -> tuple:
    """(what the gate's own words come to, its model, what was looked at), judged
    here. (None, "", ()) when there are no words of it. The third: the design judge's
    and the user session's records, for the second reader's verdict too."""
    writer, hits = inputs["author_family"], addressed.ids(addressed.checked(meta.get("addressed")))
    other = lambda model: verdict.other_family(model, writer, cfg.review_model_families)  # noqa: E731
    if "gate-answer.json" not in files:
        # Home read that approval itself: this commit against this base, inside its work run. Where
        # one is carried no gate is asked; anywhere else, no words are no answer.
        model = carried_from(cfg, inputs, meta)
        if not model:
            return None, "", ()
        result = {**verdict.evaluate("", "error", ""), "verdict": "approve", "risk": "low", "reasons": [], "error": "", "note": "", "out_of_scope": [], "by": "carried"}
    else:
        own = _object(files["gate-answer.json"]) or {}
        status = own.get("status") if isinstance(own.get("status"), str) else "error"
        answer, model = own.get("answer"), own.get("model") if isinstance(own.get("model"), str) else ""
        # At GitHub the gate's step judges the whole answer and the report what is kept of it: an approval is one both ways.
        for text in (answer if isinstance(answer, str) else "", _text(answer if isinstance(answer, str) else None)):
            result = verdict.evaluate(text, status, prompts.one_line(str(own.get("note") or "")), changed=meta.get("changed"), addressed=hits, cite=True)
            if result["verdict"] != "approve":
                break
        if result["verdict"] != "unavailable" and not other(model):
            result = _no(f"the gate's model {prompts.one_line(model) or 'has no name'} is not known to be of another family than the change's writer")
        elif result["verdict"] == "approve" and model not in review.gate_models(cfg, writer, bool(meta.get("second")), meta.get("wrote")):
            result = _no(f"the gate's model {prompts.one_line(model)} is not one this change may be approved by")
    # What home asked to be looked at must have been.
    seen = []
    for asked, name, judge in ((meta.get("visual"), "judge.json", visionjudge), (meta.get("session"), usersession.RECORD_FILE, usersession)):
        record = _object(files.get(name))
        if record is not None and judge is visionjudge:
            # How many pictures there are, and whether they passed before at this commit (review.py `judged_at`), is home's own finding.
            record.update(renders=meta.get("renders") or 0, passed_at=meta.get("passed_at"))
        whole = record is not None and record.get("asked") is True and (judge is visionjudge or record.get("verdict") in usersession.VERDICTS)
        if whole and not _another(cfg, writer, record.get("judged") if judge is visionjudge else record):
            whole, record = False, None
        if asked and result["verdict"] == "approve" and not whole:
            result = _no(f"the {'design judge' if judge is visionjudge else 'user session'}'s record is missing or is none")
        result = judge.apply(result, record)
        seen.append((judge, record))
    return result, model, tuple(seen)


def _seen(result: dict, seen: tuple) -> dict:
    """A second reader's verdict with what was looked at in it, as review.py's report has it: the ledger's line keeps the design
    judge's pass, and the next review of this commit finds it there (`judged_at`)."""
    for judge, record in seen:
        result = judge.apply(result, record)
    return result


def _another(cfg, writer: str, record) -> bool:
    """False for a pass by a model that is on no list of judges, or of the writer's own family."""
    if not isinstance(record, dict) or record.get("verdict") != "pass":
        return True
    # The judges' list names families in its own words (`openai`, `anthropic`), so the writer's is asked for there too, as review.py `ask_the_gate` does.
    author = visionjudge.family({"gpt": cfg.work_gpt_model, "lab": cfg.work_local_model}.get(writer, "") or cfg.agent_model)
    return any(name == record.get("model") and family and family != author for name, family in visionjudge.candidates(cfg))


def carried_from(cfg, inputs: dict, meta: dict) -> str:
    """The model whose approval inside the work run stands for the gate's here, or ''. Review.py's rule, and the gate's own list."""
    carried, writer = meta.get("carried"), inputs["author_family"]
    model = str(carried.get("model") or "") if isinstance(carried, dict) else ""
    if writer not in ("gpt", "lab") or not waits_for_second(cfg, inputs, meta) or meta.get("gated"):
        return ""
    wrote = meta.get("wrote")
    return model if model in review.gate_models(cfg, writer, False, wrote) + review.gate_models(cfg, writer, True, wrote) else ""


def _alone(cfg, inputs: dict, meta: dict, judged: dict, model: str, engine: dict) -> int:
    """How many approvals by GPT are enough for this change now, as the room says it asked for them, or 0. By home's own facts: the files
    (`meta`), the gate's own words, and the clock. The room's word is only that every plan of the second company's models was spent."""
    said = review.alone_said(cfg, engine, judged, model, inputs["author_family"])
    return said if said == meta.get("gpt_alone") else 0


def _no(note: str) -> dict:
    return verdict.evaluate("", "error", note)


def waits_for_second(cfg, inputs: dict, meta: dict) -> bool:
    """As review.py `ask_the_gate`: a high-risk or protected path, or a writer whose changes a second reader decides."""
    writer = inputs["author_family"]
    return bool(meta.get("second")) or bool(meta.get("gated")) or (writer == "gpt" and cfg.work_gpt_merge in ("after_claude", "after_review")) or writer == "lab"


def needs_second(cfg, inputs: dict, meta: dict) -> bool:
    """The same, and what GPT wrote whenever a Claude account came with the review."""
    return waits_for_second(cfg, inputs, meta) or (inputs["author_family"] == "gpt" and inputs["account"] >= 1)


def settle(cfg, inputs: dict, meta: dict, gate: dict | None, second: dict | None = None) -> dict:
    """{"result", "engine", "ask_second"}. `gate` and `second`: `read_out`'s
    files, None when that step left no answer. With `ask_second` the gate
    passed the change and Claude has not been asked: no result is final."""
    # Turned down before a model was asked, by home's own facts.
    if meta.get("refused"):
        note = prompts.one_line(str(meta["refused"]))
        return {"result": review.refusal(note), "engine": {"status": "refused", "note": note, "engine": "checks"}, "ask_second": False}
    if meta.get("oversize"):
        return _unavailable(f"the diff is larger than {cfg.limit('max_diff_bytes')} bytes", status="oversize")
    if meta.get("edited"):
        return _unavailable("the issue was edited after it was handed to agents; re-apply the label", status="edited")
    if gate is None:
        return _unavailable("the gate's run left no answer")
    engine = _object(gate.get("engine.json")) or {}
    status, note = engine.get("status"), prompts.one_line(str(engine.get("note") or ""))[:300]
    writer, account = inputs["author_family"], inputs["account"]
    judged, model, seen = _gate(cfg, inputs, meta, gate)
    if judged is None:
        return _unavailable(note or "the gate's run left none of the gate's words", "gate")
    said = {"engine": "gate", "status": "ok", "note": note, "model": model, **{key: engine[key] for key in ("plan_windows", "evidence") if key in engine}}
    if judged["verdict"] != "approve" or judged["risk"] != "low" or not needs_second(cfg, inputs, meta):
        return {"result": judged, "engine": said, "ask_second": False}
    if meta.get("gated") and not cfg.review_second:
        return _unavailable("a change to a gated engine path needs two reviews, and this business has no second reviewer", "gate", model=model)
    findings = {"gate_findings": judged.get("out_of_scope") or [], "gate_model": model, "gate_own": approvals.own_approval(judged)}
    hits = addressed.ids(addressed.checked(meta.get("addressed")))
    stand_in = bool(meta.get("claude_stand_in")) and account < 1 and bool(claudewait.stand_ins(cfg))
    if cfg.gateway_second(writer) or stand_in:
        other = str(engine.get("model") or "")
        # Until 31 December 2026 (controlpaths.py `gpt_alone`): how many approvals by GPT are enough, by home's own facts and clock.
        enough = _alone(cfg, inputs, meta, judged, model, engine) if not stand_in else 0
        if enough == 1:
            return {"result": judged, "engine": {**said, "note": prompts.one_line(engine["away"])[:300], "gpt_alone": 1}, "ask_second": False}
        if engine.get("engine") != "second" or engine.get("review_context") != "fresh":
            return _unavailable(note or "the change needs a second reviewer, and the gate's run asked none", "second", model=other)
        if status != "ok":
            return _unavailable(note or "the second reviewer did not answer", "second", model=other)
        asked = dataclasses.replace(cfg, review_second_models=claudewait.stand_ins(cfg)) if stand_in else review.second_without_writer(cfg, writer)
        families = cfg.review_model_families
        if enough == 2:
            if verdict.model_family(other, families) != "gpt" or other not in (cfg.review_gate_model, *cfg.review_gate_fallback_models):
                return _unavailable(f"the second reviewer {prompts.one_line(other) or 'has no name'} is no GPT model of this business", "second", model=other)
            result = _seen(verdict.evaluate(_text(gate.get("answer.txt")), "ok", note, changed=meta.get("changed"), addressed=hits), seen)
            return {"result": result, "engine": {**said, "engine": "second", "model": other, "review_context": "fresh", **findings, "gpt_alone": 2}, "ask_second": False}
        if other not in review.second_models(asked, model, gated=bool(meta.get("gated"))) or not verdict.other_family(other, writer, families) \
                or verdict.model_family(other, families) == verdict.model_family(model, families):
            return _unavailable(f"the second reviewer {prompts.one_line(other) or 'has no name'} is not one this change may be approved by after {prompts.one_line(model)}", "second", model=other)
        result = _seen(verdict.evaluate(_text(gate.get("answer.txt")), "ok", note, changed=meta.get("changed"), addressed=hits), seen)
        return {"result": result, "engine": {**said, "engine": "second", "model": other, "review_context": "fresh", **findings}, "ask_second": False}
    if account < 1:
        return _unavailable(note or "the change needs a Claude review, and no account came with this one", "gate", "awaits_claude" if writer in ("gpt", "lab") else "error", model=model)
    # Claude itself, on an account: never where the writer or the gate is Claude's own family too.
    if writer == "claude" or verdict.model_family(model, cfg.review_model_families) in ("claude", "unknown"):
        return _unavailable("the change needs two reviewers of different families, and the second one here is Claude", "gate", model=model)
    if second is None:
        return {**_unavailable("the second reviewer's run left no answer", "second", model="claude", **findings), "ask_second": True}
    try:
        answer, heard = review.second_said(_text(second.get("answer.txt")), _object(second.get("engine.json")), bool(second))
    except (ArithmeticError, KeyError, TypeError, ValueError):          # what it says of its account can't be read: at GitHub that ends the report
        answer, heard = "", {"status": "error", "note": "the second reviewer: its file can't be read"}
    if heard["status"] != "ok":
        return _unavailable(heard["note"], "second", model="claude", **findings)
    result = _seen(verdict.evaluate(answer, "ok", "", changed=meta.get("changed"), addressed=hits), seen)
    # As fresh as the gateway's: a run of its own that holds the question and no session of a writer's. So its line names the gate, too.
    return {"result": result, "engine": {"engine": "second", "status": "ok", "note": "", "model": "claude", "review_context": "fresh", **findings,
                                         **({"usage_windows": heard["usage_windows"]} if "usage_windows" in heard else {})}, "ask_second": False}


# ------------------------------------------------------------------ the steps

def _take() -> dict:
    """What this run took of its chain: {words, steps, …}. Its words become review.py's inputs."""
    with open(os.environ.get("RUN_CHAIN_FILE") or os.path.join(os.environ["RUNNER_TEMP"], "chain", "take.json"), encoding="utf-8") as handle:
        taken = json.load(handle)
    words = taken["words"]
    strange = sorted(set(words) - set(WORDS) - set(UNUSED))
    if strange or not all(isinstance(value, str) for value in words.values()):
        raise ValueError(f"words no review has: {', '.join(strange)[:200]}")
    for name, variable in WORDS.items():
        os.environ[variable] = words.get(name, "")
    return taken


def _chain(*argv: str) -> bool:
    """One call of scripts/run_chain.py. It says itself why one failed."""
    import run_chain            # beside this file
    return run_chain.main(list(argv)) == 0


def _temp(name: str) -> str:
    return os.path.join(runtime.env("RUNNER_TEMP", "/tmp"), name)


def _ask(step: str, purpose: str, account: int, folder: str, command: str) -> bool:
    env = {name: os.environ[name] for name in room_step.COMMANDS[command].names if name in os.environ}
    tar = _temp("work.tar")
    pack_work(folder, command, env, tar)
    return _chain("ask", step, purpose, "--account", str(account), "--file", f"work={tar}")


def _sent(step: str) -> tuple:
    """(the hash of the `work` home sent to this step, the folder with its own named files); ("", "") when none was sent."""
    tar, dest = _temp(f"{step}-work.tar"), tempfile.mkdtemp(prefix=f"{step}-work-", dir=_temp(""))
    if not _chain("get", f"{step}/work", tar):
        return "", ""
    os.makedirs(os.path.join(dest, "area"))
    handoff.take(tar, dest, {f"area/{name}": most for name, most in HOME_FILES.items()}, MAX_WORK)
    return handoff.sha256(tar), os.path.join(dest, "area")


def _facts(folder: str) -> dict:
    """What the read step knew: its `meta`, and what it asked to be looked at."""
    def read_one(name):
        try:
            with open(os.path.join(folder, name), "rb") as handle:
                return _object(handle.read())
        except OSError:
            return None
    meta = read_one("meta.json")
    return {**meta, "passed_at": (read_one("visual.json") or {}).get("passed_at"), **{word: (read_one(name) or {}).get("asked") is True for word, name in (("visual", "visual.json"), ("session", usersession.PLAN_FILE))}} if meta else {}


def _answer(step: str, command: str, sent: str) -> dict | None:
    """The files that step answered with, or None."""
    tar = _temp(f"{step}-out.tar")
    return read_out(tar, sent, command, tempfile.mkdtemp(prefix=f"{step}-out-", dir=_temp(""))) if sent and _chain("get", f"{step}/out", tar) else None


def _pictures(folder: str) -> int:
    """How many pictures the design judge is given, counted as it counts them (visionjudge.py `judge_folder`)."""
    paths = {name: os.path.join(folder, name) for name in (os.listdir(folder) if os.path.isdir(folder) else [])}
    try:
        with open(paths.get(visionjudge.RENDERS_FILE, ""), encoding="utf-8") as handle:
            listing = handle.read(64 * 1024)
    except OSError:
        listing = ""
    return len(visionjudge.take_renders(paths, listing)[0])


def _fetch() -> tuple:
    """(review.py fetch's exit code, its meta). What fetch hands on as an output of its step, the report of another run needs too: the
    scope a narrowed ticket was read under, which must be the same when the verdict is written."""
    path = os.path.join(tempfile.mkdtemp(prefix="fetch-", dir=_temp("")), "output")
    before = os.environ.get("GITHUB_OUTPUT")
    os.environ["GITHUB_OUTPUT"] = path
    try:
        code = review.fetch()
    finally:
        os.environ.pop("GITHUB_OUTPUT")
        if before is not None:
            os.environ["GITHUB_OUTPUT"] = before
    meta = review.read_json("meta.json")
    found = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as handle:
            found = re.findall(r"^scope_digest=(.*)$", handle.read(), re.M)
    meta["scope_digest"] = found[-1] if found else ""
    return code, meta


# What a review reads of the ledgers: the contract and earlier verdicts, the lead's rulings on the ticket, and who vouched for it.
LEDGERS = "runs,reviews,unstick,plane,linear,tracker"


def _ledgers() -> None:
    """The ledgers from the session store, by this run's pass for reading them, for everything review.py reads of them in this
    process. One the store has not is no empty one: review.py's read of it fails, for nothing here can ask GitHub."""
    path = _temp(os.path.join("ledgers", "ledgers.json"))
    os.environ.update(GITHUB_JOB="ledgers", LEDGERS_FILE=path)
    ledgers_fetch.main(["fetch", path, "--only", LEDGERS])
    ledgerread.use_file(path, runtime.run_id())


def read() -> int:
    _take()
    _ledgers()
    cfg, inputs = review.setup()
    code, meta = _fetch()
    if code:
        return code
    if meta.get("skip") or meta.get("oversize") or meta.get("edited") or meta.get("refused"):
        # No model is asked. The report reads the change again and says the same.
        return 0 if _chain("end", "stop", "--why", "no reviewer is asked: " + prompts.one_line(str(meta.get("skip") or "the change was turned down before a review"))[:150]) else 1
    if "carried" in meta and not carried_from(cfg, inputs, meta):
        # The room would carry it; home wouldn't take it. So the gate is asked.
        del meta["carried"]
    meta["renders"] = _pictures(os.path.join(review.workdir(), "renders"))
    review.write_json("meta.json", meta)
    return 0 if _ask("gate", "review-gate", 1, review.workdir(), "review-gate") else 1


def _so_far() -> tuple:
    """(configuration, inputs, the chain's steps, the gate's folder as home sent it, home's own facts, the gate's answer)."""
    steps = _take()["steps"]
    cfg, inputs = review.setup()
    sent, folder = _sent("gate") if "gate" in steps else ("", "")
    meta = _facts(folder) if folder else {}
    return cfg, inputs, steps, folder, meta, _answer("gate", "review-gate", sent) if meta else None


def decide() -> int:
    cfg, inputs, _steps, folder, meta, gate = _so_far()
    if not meta or not settle(cfg, inputs, meta, gate)["ask_second"]:
        return 0 if _chain("end", "stop", "--why", "no other reviewer is asked") else 1
    # The same question the gate was asked, from home's own file, and nothing else.
    alone = tempfile.mkdtemp(prefix="second-", dir=_temp(""))
    shutil.copyfile(os.path.join(folder, "prompt.md"), os.path.join(alone, "prompt.md"))
    return 0 if _ask("second-review", "review", inputs["account"], alone, "second") else 1


def page() -> str:
    """This run's page, for the verdict's link. GITHUB_SERVER_URL is the forge's address inside the lab, which opens for
    nobody; the event's `html_url` is the one a person opens. '' when it doesn't say: no link, never a wrong one."""
    repository, number = runtime.env("GITHUB_REPOSITORY"), runtime.env("GITHUB_RUN_NUMBER")
    try:
        with open(runtime.env("GITHUB_EVENT_PATH"), encoding="utf-8") as handle:
            at = json.load(handle)["repository"]["html_url"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    whole = isinstance(at, str) and at.startswith("https://") and at.endswith(f"/{repository}") and number.isascii() and number.isdigit()
    return f"{at}/actions/runs/{number}" if whole else ""


def report() -> int:
    cfg, inputs, steps, _folder, meta, gate = _so_far()
    os.environ["RUN_URL"] = page()
    _ledgers()
    if not meta:
        # No gate was asked: the change was turned down or not to be reviewed, or the read step never ended well.
        code, meta = _fetch()
        if code:
            return code
        if meta.get("skip"):
            print(f"Nothing to report: {prompts.one_line(meta['skip'])}")
            return 0 if _chain("end", "over") else 1
    review.write_json("meta.json", meta)
    os.environ["SCOPE_DIGEST"] = str(meta.get("scope_digest") or "")
    second = _answer("second-review", "second", _sent("second-review")[0]) if "second-review" in steps else None
    code = review.report(settle(cfg, inputs, meta, gate, second))
    return code or (0 if _chain("end", "over") else 1)


COMMANDS = {"read": read, "decide": decide, "report": report}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"usage: review_chain.py {{{'|'.join(COMMANDS)}}}")
        return 2
    try:
        return COMMANDS[argv[0]]()
    except (OSError, KeyError, ValueError, TypeError) as error:
        print(f"::error::{type(error).__name__}: {prompts.one_line(str(error))[:300]}")
    except review.GitHubError as error:
        print(f"::error::{error}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
