"""A comment or move whose key the account broker does not take never
arrives (docs/shift-doctor.md, `updates_refused`). Every key the engine
writes for a tracker update has the broker's shape, and one refused round
after round is the shift doctor's finding."""

import ast
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

import doctor as doctor_steps
import tickets_tick
from agentlib import doctor, trackers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "broker"))
import broker  # noqa: E402

NOW = datetime(2026, 12, 26, 21, 0, tzinfo=timezone.utc)
HOLE = "\0"           # what an f-string puts in: longest it may be is the broker's own limit of one part


def trees() -> list:
    """Each of the engine's modules, parsed: [(file name, tree)]."""
    out = []
    for folder, _dirs, files in os.walk(os.path.join(ROOT, "scripts")):
        for name in sorted(files):
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as file:
                    out.append((name, ast.parse(file.read())))
    return out


class Reader:
    """Every key passed to `trackers.update`, as the texts it can be: each value an f-string puts in is HOLE. A key made by a
    function or a constant of the engine's is followed there by its name."""

    def __init__(self, modules: list):
        self.modules, self.functions, self.constants, self.known, self.set_in = modules, {}, {}, {}, {}
        for name, tree in modules:
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    self.functions.setdefault(node.name, []).append((name[:-3], node))
            for node in tree.body:
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    self.constants.setdefault(node.targets[0].id, []).append(node.value)

    def called(self, func) -> list:
        """The functions this call may mean: the named module's own, else any of that name."""
        named = self.functions.get(func.id if isinstance(func, ast.Name) else func.attr) or []
        module = func.value.id.removesuffix("_mod") if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
        return [node for name, node in named if name == module] or [node for _name, node in named]

    def names(self, function) -> dict:
        """{a name set in this function: what it is set to}."""
        if function in self.set_in:
            return self.set_in[function]
        out = self.set_in[function] = {}
        for node in ast.walk(function) if function is not None else []:
            if isinstance(node, ast.NamedExpr):
                out.setdefault(node.target.id, []).append(node.value)
            for target in node.targets if isinstance(node, ast.Assign) else []:
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).append(node.value)
                for at, to in enumerate(target.elts if isinstance(target, ast.Tuple) else []):
                    if isinstance(to, ast.Name):
                        value = node.value.elts[at] if isinstance(node.value, ast.Tuple) else ast.Subscript(node.value, ast.Constant(at))
                        out.setdefault(to.id, []).append(value)
        return out

    def texts(self, node, names: dict, part=None, deep: int = 0) -> list:
        """What this expression can be; None for what is not text written in the engine. `part`: which of a tuple's."""
        if deep > 8:
            return [None]
        at = (node, id(names), part)
        if at not in self.known:
            self.known[at] = [None]                                 # one made of itself: not followed round
            self.known[at] = list(dict.fromkeys(self.read(node, names, part, deep)))
        return self.known[at]

    def read(self, node, names: dict, part, deep: int) -> list:
        again = lambda child, known=names, which=None: self.texts(child, known, which, deep + 1)
        if isinstance(node, ast.Tuple) and part is not None:
            return again(node.elts[part]) if part < len(node.elts) else [None]
        if isinstance(node, ast.Constant):
            return [] if node.value is None else [node.value if isinstance(node.value, str) else None]      # none at all is no update
        if isinstance(node, ast.JoinedStr):
            out = [""]
            for piece in node.values:
                found = [piece.value] if isinstance(piece, ast.Constant) else dict.fromkeys(HOLE if text is None else text for text in again(piece.value) or [None])
                out = [before + text for before in out for text in found]
            return out
        if isinstance(node, ast.IfExp):
            return again(node.body, names, part) + again(node.orelse, names, part)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return [(HOLE if one is None else one) + (HOLE if two is None else two) for one in again(node.left) for two in again(node.right)]
        if isinstance(node, ast.Subscript):                         # one of a tuple's, or f"..."[:120]
            index = node.slice.value if isinstance(node.slice, ast.Constant) else None
            return again(node.value, names, index if isinstance(index, int) else None) if isinstance(index, int) or isinstance(node.slice, ast.Slice) else [None]
        if isinstance(node, ast.Name) and node.id in names:
            return [text or None for value in names[node.id] for text in again(value, names, part)]      # one that starts empty is filled later
        if isinstance(node, (ast.Name, ast.Attribute)):
            return [text for value in self.constants.get(node.id if isinstance(node, ast.Name) else node.attr) or [None] for text in again(value, self.names(None))]
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            made = [(function, each.value) for function in self.called(node.func)
                    for each in ast.walk(function) if isinstance(each, ast.Return) and each.value is not None]
            return [text for function, value in made for text in again(value, self.names(function), part)] or [None]
        return [None]

    def keys(self) -> list:
        """[(file, line, the function, the key as one text or None)] of each call."""
        out = []
        for name, tree in self.modules:
            inside = {}
            for function in [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]:
                inside.update(dict.fromkeys(ast.walk(function), function))              # the innermost one: walked last
            for call in ast.walk(tree):
                if isinstance(call, ast.Call) and ast.unparse(call.func) in ("trackers.update", "trackers_mod.update"):
                    key = call.args[2] if len(call.args) > 2 else next(word.value for word in call.keywords if word.arg == "key")
                    function = inside.get(call)
                    out += [(name, call.lineno, function.name if function else "", text) for text in self.texts(key, self.names(function))]
        return out


# Where the key is handed on from: a Messages line's own (`ghostmessages.key`, which the ledger checks), and what `decide_questions` made.
HANDED_ON = {("planner.py", "send_message"), ("planner.py", "finish_questions")}


class Keys(unittest.TestCase):
    takes = staticmethod(lambda text: broker._PLANE_KEY_RE.fullmatch(text.replace(HOLE, "x")) is not None)

    def test_every_key_the_engine_writes_is_one_the_broker_takes(self):
        found = Reader(trees()).keys()
        written = [each for each in found if each[3] is not None and not each[3].startswith(HOLE)]
        self.assertGreater(len(written), 100, "the calls are found")
        self.assertEqual([(file, line, text.replace(HOLE, "{}")) for file, line, _in, text in written if not self.takes(text)], [],
                         "the broker refuses such an update every round (broker.py `_PLANE_KEY_RE`): the first word has at most 12 letters")
        self.assertEqual(sorted({(file, function) for file, _line, function, text in found if (file, _line, function, text) not in written}), sorted(HANDED_ON),
                         "a key this can't follow: write it where the update is made")

    def test_the_kinds_that_never_arrived_are_found(self):
        for key in ("partscancelled/{x}", "private-reading/{x}", "never-ran/{x}"):
            made = Reader([("a.py", ast.parse(f"def a(x):\n    trackers.update(1, 2, f'{key}'[:120], 'words')"))]).keys()
            self.assertEqual([(text, self.takes(text)) for *_where, text in made], [(key.replace("{x}", HOLE), False)])


class TheNote(unittest.TestCase):
    def report(self, refused=()) -> list:
        """The notes of a report step whose broker refuses the updates with these keys."""
        updates = [{"project": "ACME", "item": f"ref:ACME-{n}", "key": key, "text": "x", "links": [], "state": ""} for n, key in enumerate(("closed/app/1", "too-long-a-word/x"))]

        def call(_broker, _path, body, _most):
            sent = json.loads(body).get("updates") or []
            return (400, {"error": "bad request"}) if any(u["key"] in refused for u in sent) else (200, {"results": []})

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            plan = os.path.join(folder, "plan.json")
            with open(plan, "w", encoding="utf-8") as file:
                json.dump({"plane_updates": updates}, file)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda *_a: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()), mock.patch.object(tickets_tick, "_keep_choice_results", lambda *_a: None), redirect_stdout(out):
                tickets_tick.report(trackers.PLANE, plan, os.path.join(folder, "r.json"))
        start = f"::notice title={doctor.REFUSED_NOTE}::"
        return [json.loads(line[len(start):]) for line in out.getvalue().splitlines() if line.startswith(start)]

    def test_each_refused_update_is_in_the_note_and_a_round_with_none_says_so(self):
        self.assertEqual(self.report(["too-long-a-word/x"]),
                         [{"tracker": "Plane", "count": 1, "rows": [{"key": "too-long-a-word/x", "item": "ref:ACME-1", "why": "bad request"}]}])
        self.assertEqual(self.report(), [{"tracker": "Plane", "count": 0, "rows": []}])


class TheDoctor(unittest.TestCase):
    ROW = {"key": "too-long-a-word/x", "item": "ref:ACME-1", "why": "bad request"}

    def collected(self, said: dict) -> dict | None:
        """What is collected of ticks `said` ({hours ago: the note's rows, or None for a tick that told nothing})."""
        ticks = [{"id": n, "url": f"https://example.org/run/{n}", "created_at": doctor.iso(NOW - timedelta(hours=ago)), "status": "completed", "conclusion": "success"}
                 for n, ago in enumerate(said, 1)]
        rows = dict(enumerate(said.values(), 1))
        notes = lambda n: [{"title": "", "message": "x"}] + ([] if rows[n] is None else [{"title": doctor.REFUSED_NOTE, "message": json.dumps({"count": len(rows[n]), "rows": rows[n]})}])
        one = mock.Mock(control_repo="agent-control", run_jobs=lambda _repo, run, **_k: [{"id": run["id"]}], said=lambda _repo, _run, job, *_a: {"notes": notes(job["id"])})
        return doctor_steps.Collector.updates_refused(one, ticks)

    def found(self, said: dict) -> list:
        return doctor.check_updates_refused({"control_repo": "agent-control", "updates_refused": self.collected(said)})

    def test_refused_now_and_six_hours_ago_is_one_ticket_that_names_it(self):
        (finding,) = self.found({0.2: None, 0.5: [self.ROW], 3: [], 6.8: None, 7: [self.ROW]})
        self.assertEqual((finding.check, finding.action, finding.repo), ("updates_refused", "ticket", "agent-control"))
        self.assertIn("`too-long-a-word/x` for item ref:ACME-1: bad request", finding.ticket_body)
        self.assertIn("https://example.org/run/5", finding.ticket_body)

    def test_once_or_for_another_reason_is_nothing_yet(self):
        self.assertEqual(self.found({0.5: [self.ROW], 7: []}), [])
        self.assertEqual(self.found({0.5: [], 7: [self.ROW]}), [], "it gets through now")
        self.assertEqual(self.found({0.5: [self.ROW], 7: [dict(self.ROW, why="another")]}), [])
        self.assertEqual(self.found({0.5: [self.ROW]}), [], "no round old enough was read")
        self.assertEqual(doctor.check_updates_refused({}), [])


if __name__ == "__main__":
    unittest.main()
