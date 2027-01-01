# The company's rules

How the system works and what the company has decided, in one file the system reads: `company-rules.yml` in the control repository. The lead, VECTOR and the ghosts load it; a test fails if one of them stops.

**Why.** A person-run coordinator session learns a company's rules first, and keeps them in its own memory on a workstation, where the lab, VECTOR and the lead never see them. Until 2026-12-16 that was the only place they were.

## What is in it

Each entry, `CR-<n>`:

| Field | What |
|---|---|
| `kind` | `rule` (how the system works: merge order, IaC only, never the owner's sign-in, what reaches the owner, done means live) or `decision` (a product or design decision) |
| `area` | what it is about: owner, security, merge, work, infra, lab, fleet, tickets, models, docs, design, product, company, universe, paused (a paused product) |
| `for` | who loads it: `lead`, `vector`, `ghosts` (below) |
| `rule` | the rule, in plain words |
| `why` | why it exists: the owner's words, the incident |
| `date` | when it was decided |
| `source` | where it was decided |
| `memory` | the coordinator memory file it came from |

`memory:` at the end lists every coordinator memory file by name, as it was sorted, with the first 12 hex digits of its sha256:

- `a`: a rule for how the system works, an entry here;
- `b`: a product or design decision, an entry here;
- `c`: a private fact about the owner, his lab or his accounts. Never in a repository: it is on the company's private page "The owner's facts for the system" (members only), which VECTOR reads;
- `d`: the coordinator's own scaffolding (its chat's tools, handoff notes, index files), which stays in its memory.

Where two entries disagree, the newer date is the current decision, except that on money, arming, funds, secrets, sign-ins, accounts, access and legal matters the stricter one holds until a founder settles it. A rule never widens what a reader may do: a reserved matter stays the founders' whatever a rule says. The lead and the ghosts are told both with the rules.

## Who reads it

- **The tick** reads the file into the status feed's `rules` (`agentlib/feed.py` `rules`, mirror only, like `standing`). An entry that breaks the shape is left out and named in the feed's warnings, never half used.
- **The lead** reads `rules` from the feed (at most every 10 minutes, `RULES_SECONDS`) and puts the rules `for: lead` after the instructions of its frontier calls that write, plan, answer, decide, unstick or triage work: the brief, the work request and a handed-off session's ticket (`lead.py`), the plan (`sizing.py`), the answer and the decision on a ghost's question (`answering.py`), the unstick readings (`unsticking.py`), triage (`triaging.py`) and a founder's question (`asking.py`), each through `Lead.ruled`. The lab models' readings beside them do not carry the rules (their windows are small), so where a rule bears on a choice the two readings can only disagree, and nothing then happens alone. VECTOR's moves in the engine (its answers, rulings and unsticks) are these calls.
- **The ghosts**: every work run (new, fix, parked, rebase and review rounds) carries the rules `for: ghosts` beside the house rules (`agentlib/prompts.py` `company_rules`, `scripts/work.py`).
- **VECTOR** reads them on the company's pages, through its MCP tools (`page`), and its persona (the lab's) tells it to: "The company's rules" is the index, which shows how each rule begins and names the topic pages ("The company's rules: the owner, security and merging", and so on), which have them whole. VECTOR's software keeps at most 100,000 characters of one answer and shows only a preview of a longer one, so each page stays within half of that, and a test fails when a topic outgrows it: split it in `PAGE_TOPICS`. The pages are drawn from the file (`scripts/memory_rules_sync.py --page`, `topic_pages` and `index_page`), a new version only of a page whose words changed. Their words pass the store's name screen, which takes out a few words it reads as names; the file is the rule, the pages its copy.

`tests/test_company_rules.py` proves the file is whole, every memory file is sorted and every rule or decision has its entry, no address is in it, the tick carries every rule, every ghost work run carries the ghosts' rules, and the lead's image carries the reader. A business that keeps no file has nothing to load, and those tests skip. `lead/tests/test_company_rules_lead.py` proves the lead's brief carries every rule for the lead and no other, and that each of those call sites asks with `ruled`.

## Citing a memory in a ticket brief

Name a rule ID (`CR-12`) or its exact memory stem in the request. Under **What is known**, the lead adds the ID, stem, original `why` (including the owner's words) and `rule` (the preference). Repeated references give one citation. A topic match or a model's suggestion does not select a memory. This does not change which standing instructions the lead or ghosts receive.

The tick checks the memory index against the entry's kind (`a` for a rule, `b` for a decision). A bad link loses its citation, not its standing instruction. The lead checks the feed again and requires both `lead` and `ghosts` in `for`. A duplicate ID cannot be cited; a shared stem needs the specific ID. Use the spelling and case in the file, as a whole word including any hyphens.

The lead reserves the labels `Memory record` and `Applicable owner preference` for these citations. It rejects a model draft that supplies those labels itself. It skips a record if the words are not printable single lines, would need redaction or escaping, or do not fit whole after reserving room for the ordinary brief. To exercise the path from a fixture through the filed issue text, run `python3 -m unittest discover -s lead/tests -p test_brief_memory.py`.

## Changing a rule

A person merges every change to the file (`controlpaths.INSTRUCTS`): the rules ghosts work under never change on a ghost's word. A ghost may write the change when its ticket opens the file (since 2026-12-22): a new decision is a new entry (`CR-<next>`); a rule the owner changes is edited with the new date and why, or replaced by a new entry. Keep the meaning exact, and never weaken a security rule.

## Keeping it in step with the coordinator's memory

While the coordinator chat still runs, a rule it learns lands in its memory folder first. `scripts/memory_rules_sync.py` compares that folder with `memory:` and lists each file that is new, changed or gone since. With `--propose <company>` it asks the lead, through VECTOR's MCP tools (`propose_ticket`), for one decision-ready ticket per file, with a key made from the file's name and hash, so a run again files nothing twice. The ticket names the file, never its words (a memory may hold private facts); a builder on the workstation sorts it, adds the entry or the fact, and updates `memory:`.

```sh
COORDINATOR_MEMORY=<the memory folder> \
MEMORY_RULES_MCP='<the command that serves VECTOR's MCP tools on stdio>' \
  python3 scripts/memory_rules_sync.py --propose <company> --page <the index page>
```

Exit 0: in step; 3: drift found (and proposed); 2: a usage error or a rules file it cannot read; 1: a proposal or the page was refused (the other files' tickets are still filed). It runs on the workstation, the one place the memory folder is: a user timer, hourly, on an up-to-date checkout of this repository's default branch, so a rule counts as missing until its entry is merged.

Once no coordinator session keeps a memory, this file is the only home of the rules.
