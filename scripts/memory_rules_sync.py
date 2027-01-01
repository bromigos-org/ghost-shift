#!/usr/bin/env python3
"""Keep the company's rules in step with the coordinator's memory
(docs/company-rules.md, "Keeping them in step").

The coordinator's Claude Code session keeps its standing rules as memory
files on the owner's workstation. Since 2026-12-16 the company's rules
(company-rules.yml) hold every one of them that is a rule or a decision, and
its `memory:` index lists every memory file, sorted, with its hash. This
command reads the memory folder and says which files are new, changed or gone
since; with `--propose COMPANY` it asks that company's lead for one
decision-ready ticket per file, through VECTOR's MCP tools (`propose_ticket`; the
command that serves them on stdio is $MEMORY_RULES_MCP, docs/company-rules.md), with a key made from the file's name and
hash, so a run again files nothing twice. It never reads a file's words into
the ticket (they may hold private facts): the ticket names the file and what
to do with it, and a builder on the workstation reads it.

  memory_rules_sync.py --memory DIR [--rules PATH] [--propose COMPANY [--page PAGE_ID]] [--json]

With --page, it also brings VECTOR's copy of the rules in step with the file:
one page per topic ("The company's rules: ..."), each short enough for VECTOR
to read whole, and PAGE_ID, the index that names them.

DIR defaults to $COORDINATOR_MEMORY. Exit 0: in step. Exit 3: drift
found (and, with --propose, proposed). Exit 2: a usage error or a rules file
that cannot be read; 1: a proposal the store refused.

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import companyrules, miniyaml  # noqa: E402
from agentlib.config import repo_root  # noqa: E402

# The command that serves VECTOR's MCP tools on stdio, every tool, as VECTOR's seat (the business's CLI; docs/company-rules.md).
MCP_ENV = "MEMORY_RULES_MCP"


def mcp_command(environ=os.environ) -> tuple:
    command = tuple(environ.get(MCP_ENV, "").split())
    if not command:
        raise RuntimeError(f"set {MCP_ENV} to the command that serves VECTOR's MCP tools on stdio")
    return command


def read_rules(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return miniyaml.loads(handle.read())


def proposal(stem: str, state: str, sha12: str) -> dict:
    """One decision-ready ticket for one memory file (docs/ticket-style.md)."""
    seen = {"new": "was added", "changed": "changed", "gone": "was removed"}[state]
    if state == "gone":
        done = (f"company-rules.yml's `memory:` no longer lists {stem}, and each rule whose `memory` is {stem} is kept (still "
                f"in force, said why) or replaced by a newer entry; its private facts, if any, are gone from the company's "
                f"rules page too.")
    else:
        done = (f"company-rules.yml's `memory:` lists {stem} at {sha12}, sorted (a rule, b decision, c private fact, "
                f"d coordinator scaffolding); a rule or decision from it is a CR entry with its why and date and `memory: "
                f"{stem}`, a private fact is on the company's rules page and never in a repository, and the "
                f"company-rules tests pass.")
    return {
        "title": f"Bring the coordinator's memory file {stem} into the company's rules"[:120],
        "why": (f"The coordinator's memory file {stem}.md {seen} since company-rules.yml was last brought in step, so the "
                f"lead, VECTOR and the ghosts do not know what it says (docs/company-rules.md). The file is on the owner's "
                f"workstation only: this is a builder's, not a ghost's."),
        "done_when": done,
        "size": "small",
        "key": f"memory-rules:{stem}:{sha12 or 'gone'}",
    }


class Mcp:
    """VECTOR's MCP server on stdio, one tool call at a time (JSON-RPC, one
    message per line)."""

    def __init__(self, command=None, popen=subprocess.Popen):
        self.proc = popen(list(command or mcp_command()), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.next_id = 0
        self._ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "memory-rules-sync", "version": "1"}})
        self._tell("notifications/initialized", {})

    def _tell(self, method: str, params: dict) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()

    def _ask(self, method: str, params: dict) -> dict:
        self.next_id += 1
        ident = self.next_id
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == ident:
                if "error" in message:
                    raise RuntimeError(str((message["error"] or {}).get("message") or "the MCP server refused"))
                return message.get("result") or {}
        raise RuntimeError("the MCP server ended without an answer")

    def call(self, tool: str, arguments: dict) -> dict:
        result = self._ask("tools/call", {"name": tool, "arguments": arguments})
        if result.get("isError"):
            words = " ".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict))
            raise RuntimeError(words.strip() or f"{tool} was refused")
        return result.get("structuredContent") or {}

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass


# VECTOR's pages of the rules, one per topic (its name's end, its title, the areas in it), and the index that names them.
# VECTOR's software keeps at most READER_CHARS characters of one tool answer and shows a 1,500-character preview of a
# longer one (Hermes tools/budget_config.py, DEFAULT_RESULT_SIZE_CHARS, read 2026-12-17), so each page stays within
# PAGE_CHARS, half of that: the answer carries the page's own facts around the declaration. A topic that outgrows it
# is split here (tests/test_company_rules.py fails), never cut.
READER_CHARS = 100_000
PAGE_CHARS = READER_CHARS // 2
PAGE_WIDGET_BYTES = 40_000
PAGE_TOPICS = (
    ("owner-security-merging", "the owner, security and merging", ("owner", "security", "merge")),
    ("work-infrastructure-lab", "work, infrastructure and the lab", ("work", "infra", "lab")),
    ("fleet-tickets-models", "the fleet, tickets and models", ("fleet", "tickets", "models")),
    ("design-docs", "design and docs", ("design", "docs")),
    ("products", "products", ("product",)),
    ("company-universe-paused", "the company, the universe and paused products", ("company", "universe", "paused")),
)
PAGE_NAME = "company-rules"
INDEX_LINE = 110          # how much of a rule the index shows
PRECEDENCE = ("Where two disagree, the newer date is the current decision, except that on money, arming, funds, secrets, sign-ins, "
              "accounts, access and legal matters the stricter one holds until a founder settles it. A rule never widens what "
              "you may do: a reserved matter stays the founders'.")


def _widgets(title: str, pieces: list) -> list:
    """HTML widgets of at most PAGE_WIDGET_BYTES each, the pieces whole and in order."""
    parts, current = [], ""
    for piece in pieces:
        if current and len((current + piece).encode("utf-8")) > PAGE_WIDGET_BYTES:
            parts.append(current)
            current = ""
        current += piece
    if current:
        parts.append(current)
    return [{"id": f"rules-{n}", "kind": "html", "size": "large", "title": title + (f" ({n} of {len(parts)})" if len(parts) > 1 else ""),
             "options": {"html": part}} for n, part in enumerate(parts, 1)]


def _page(title: str, note: str, widgets: list) -> dict:
    return {"home": {"kind": "company"}, "title": title, "audience": "members", "layout": "grid",
            "why": "The company's rules, drawn from company-rules.yml (docs/company-rules.md)",
            "widgets": [{"id": "note", "kind": "note", "size": "wide", "title": "How to use these", "options": {"text": note}}, *widgets]}


def topic_pages(entries: list) -> dict:
    """{the page's name: its declaration}: every entry of each topic, whole."""
    import html
    out = {}
    for key, words, areas in PAGE_TOPICS:
        mine = [e for e in entries if e["area"] in areas]
        pieces = [f"<h4>{e['id']} &middot; {e['kind']} &middot; {e['area']} &middot; {e['date']}</h4>"
                  f"<p>{html.escape(e['rule'], quote=False)}</p><p><em>Why:</em> {html.escape(e['why'], quote=False)}</p>" for e in mine]
        note = (f"The company's rules and decisions on {words}, whole, each with why and when. VECTOR: follow them, and name the one "
                f"you followed (CR-n). {PRECEDENCE}")
        out[f"{PAGE_NAME}-{key}"] = _page(f"The company's rules: {words}", note, _widgets(f"{len(mine)} on {words}", pieces))
    return out


def index_page(entries: list, ids: dict) -> dict:
    """The page that names the topic pages and every rule on each. `ids`: {a topic page's name: its page id}."""
    import html
    lines = []
    for key, words, areas in PAGE_TOPICS:
        rows = "".join(f"<li>{e['id']}: {html.escape(e['rule'][:INDEX_LINE].rstrip(), quote=False)}{'...' if len(e['rule']) > INDEX_LINE else ''}</li>"
                       for e in entries if e["area"] in areas)
        lines.append(f"<h4>The company's rules: {words} (page {ids[f'{PAGE_NAME}-{key}']})</h4><ul>{rows}</ul>")
    note = ("Where each of the company's rules and decisions is. This page shows only how each one begins: before following or citing "
            "one, open its topic's page (`page`, with `live: true`), which has it whole with why and when. Drawn from company-rules.yml "
            f"in the control repository (docs/company-rules.md); a change is a builder's pull request there. {PRECEDENCE}")
    return _page("The company's rules", note, _widgets(f"{len(entries)} rules and decisions, by topic", lines))


def save_pages(mcp, company: str, index_id: str, entries: list, now: float | None = None) -> list:
    """Each topic's page by its name, then the index: a new version only of one whose words changed (the store answers
    `unchanged` otherwise). The key is the words' hash within the hour, so a rule put back as it was is saved again."""
    hour = time.strftime("%Y%m%d%H", time.gmtime(now))
    said, ids = [], {}

    def save(name: str, page: dict) -> dict:
        sha12 = hashlib.sha256(json.dumps(page, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        got = mcp.call("save_page", {"company": company, "page": page, "key": f"{name}:{sha12}:{hour}"})
        said.append(f"page {name}: {got.get('status') or 'sent'} (version {got.get('version')})")
        return got
    for name, page in topic_pages(entries).items():
        got = save(name, dict(page, name=name))
        if not got.get("page_id"):
            raise RuntimeError(f"the store gave no page id for {name}")
        ids[name] = got["page_id"]
    save(PAGE_NAME, dict(index_page(entries, ids), page=index_id))
    return said


def hashes(memory_dir: str, stems) -> dict:
    out = {}
    for stem in stems:
        path = os.path.join(memory_dir, stem + ".md")
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                out[stem] = hashlib.sha256(handle.read()).hexdigest()[:12]
    return out


def main(argv=None, mcp_factory=Mcp) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--memory", default=os.environ.get("COORDINATOR_MEMORY", ""))
    parser.add_argument("--rules", default=os.path.join(repo_root(), companyrules.FILE))
    parser.add_argument("--propose", metavar="COMPANY", default="")
    parser.add_argument("--page", metavar="PAGE_ID", default="", help="with --propose: also bring the company's pages of the rules in step with the file; this one is their index")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.memory or not os.path.isdir(args.memory):
        print("memory_rules_sync: give the coordinator's memory folder (--memory or COORDINATOR_MEMORY)", file=sys.stderr)
        return 2
    try:
        data = read_rules(args.rules)
    except (OSError, UnicodeDecodeError, miniyaml.YamlError) as error:
        print(f"memory_rules_sync: {args.rules} is not read: {error}", file=sys.stderr)
        return 2
    index, errors = companyrules.memory_index(data)
    if errors:
        print(f"memory_rules_sync: {errors[0]}", file=sys.stderr)
        return 2
    found = companyrules.drift(args.memory, index)
    now = hashes(args.memory, found["new"] + found["changed"])
    tickets = [proposal(stem, state, now.get(stem, "")) for state in ("new", "changed", "gone") for stem in found[state]]
    if args.json:
        print(json.dumps({"drift": found, "proposals": tickets}, indent=1))
    else:
        for state in ("new", "changed", "gone"):
            for stem in found[state]:
                print(f"{state}: {stem}")
        if not tickets:
            print(f"in step: {len(index)} memory files sorted")
    if args.page and args.propose:
        entries, _ = companyrules.check(data)
        try:
            mcp = mcp_factory()
        except RuntimeError as error:
            print(f"memory_rules_sync: {error}", file=sys.stderr)
            return 2
        try:
            print("\n".join(save_pages(mcp, args.propose, args.page, entries)))
        except RuntimeError as error:
            print(f"the rules pages were not all saved: {error}", file=sys.stderr)
            return 1
        finally:
            mcp.close()
    if not tickets:
        return 0
    if args.propose:
        try:
            mcp = mcp_factory()
        except RuntimeError as error:
            print(f"memory_rules_sync: {error}", file=sys.stderr)
            return 2
        try:
            refused = 0
            for ticket in tickets:
                try:
                    got = mcp.call("propose_ticket", {"company": args.propose, **ticket})
                except RuntimeError as error:
                    # One refusal never holds back the other files' tickets.
                    print(f"proposal refused for {ticket['key']}: {error}", file=sys.stderr)
                    refused += 1
                    continue
                print(f"proposed: {ticket['title']} ({got.get('status') or 'sent'})")
            if refused:
                return 1
        finally:
            mcp.close()
    return 3


if __name__ == "__main__":
    sys.exit(main())
