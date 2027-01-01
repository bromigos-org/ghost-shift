"""Writes the made-up recordings beside it (python3 -I make.py tests/fixtures/reread_replay):

synthetic runs in the CLIs own message shapes (Claude Code stream-json, OpenCode
`--format json`; agentlib/rereadwatch.py cites where each shape is defined), not
real runs. Two confirmed loops after a compaction and two completed runs, one of
which rereads four files after its compaction to find its place (a false alarm)."""
import json, os, sys
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
FILES = {f"/repo/src/m{i}.py": f"     1\tdef f{i}():\n     2\t    return {i}\n" for i in range(6)}

class Claude:
    def __init__(self): self.n, self.lines = 0, []
    def call(self, name, args, result):
        self.n += 1
        self.lines.append({"type": "assistant", "message": {"id": f"msg_{self.n}", "role": "assistant", "content": [{"type": "tool_use", "id": f"toolu_{self.n}", "name": name, "input": args}]}, "session_id": "s1"})
        self.lines.append({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_{self.n}", "content": result}]}, "session_id": "s1"})
    def read(self, p): self.call("Read", {"file_path": p}, FILES[p])
    def edit(self, p): self.call("Edit", {"file_path": p, "old_string": "return", "new_string": "return 1 +"}, f"The file {p} has been updated.")
    def bash(self, c, o): self.call("Bash", {"command": c}, o)
    def compact(self): self.lines.append({"type": "system", "subtype": "compact_boundary", "session_id": "s1", "uuid": f"u{self.n}", "compact_metadata": {"trigger": "auto", "pre_tokens": 160000}})
    def end(self, sub): self.lines.append({"type": "result", "subtype": sub, "is_error": sub != "success", "num_turns": self.n, "session_id": "s1"})
    def save(self, name):
        with open(os.path.join(out, name), "w") as h:
            for l in self.lines: h.write(json.dumps(l) + "\n")

class OpenCode(Claude):
    def call(self, name, args, result):
        self.n += 1
        self.lines.append({"type": "tool_use", "part": {"id": f"prt_{self.n}", "callID": f"call_{self.n}", "tool": name.lower(), "state": {"status": "completed", "input": args, "output": result}}})
        self.lines.append({"type": "step_finish", "part": {"id": f"step_{self.n}", "type": "step-finish"}})
    def read(self, p): self.call("read", {"filePath": p}, FILES[p])
    def edit(self, p): self.call("edit", {"filePath": p, "oldString": "return", "newString": "return 1 +"}, "Edit applied successfully.")
    def compact(self): self.lines.append({"type": "compaction", "part": {"id": f"prt_c{self.n}", "type": "compaction", "auto": True}})
    def end(self, sub): pass

paths = list(FILES)
# A confirmed loop: reads, one edit, then compaction and the same six files read round and round.
c = Claude()
for p in paths: c.read(p)
c.edit(paths[0]); FILES[paths[0]] = FILES[paths[0]].replace("return", "return 1 +")
c.bash("python3 -m unittest", "FAILED (failures=1)")
c.compact()
for i in range(60): c.read(paths[i % 6])
c.save("loop-claude.jsonl")
# The same in OpenCode's shape.
FILES[paths[0]] = FILES[paths[0]].replace("return 1 +", "return")
o = OpenCode()
for p in paths[:4]: o.read(p)
o.compact()
for i in range(32): o.read(paths[i % 4])
o.save("loop-opencode.jsonl")
# Completed: after the compaction it rereads two files, then edits and finishes.
c = Claude()
for p in paths[:3]: c.read(p)
c.compact()
c.read(paths[0]); c.read(paths[1])
c.edit(paths[1]); c.bash("python3 -m unittest", "OK")
c.end("success")
c.save("completed-clean.jsonl")
# Completed, a false alarm: after the compaction it rereads four files to find its place, then edits and finishes.
c = Claude()
for p in paths[:4]: c.read(p)
c.compact()
for p in paths[:4]: c.read(p)
c.edit(paths[2]); c.bash("python3 -m unittest", "Ran 4 tests\nOK")
c.end("success")
c.save("completed-reorient.jsonl")
json.dump({"cases": [
  {"id": "loop-claude", "outcome": "loop", "stream": "loop-claude.jsonl"},
  {"id": "loop-opencode", "outcome": "loop", "stream": "loop-opencode.jsonl"},
  {"id": "completed-clean", "outcome": "completed", "stream": "completed-clean.jsonl"},
  {"id": "completed-reorient", "outcome": "completed", "stream": "completed-reorient.jsonl"}]}, open(os.path.join(out, "cases.json"), "w"), indent=2)
open(os.path.join(out, "cases.json"), "a").write("\n")
