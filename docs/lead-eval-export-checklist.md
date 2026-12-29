# Export review checklist: the lead's observe-mode evaluation set

What has to be recorded before any part of the lead's intake log becomes an evaluation set: where it comes from, who approved it, how each record is labelled for both of the lead's readings, how it is de-identified, and where it goes. It is filled in once per export, by the person or ghost preparing it, and read by the reviewer before the export is used (ticket 3057, narrowed by VECTOR on 2026-12-22; the runner that reads such an export is control#3466).

**Nothing is recorded yet.** No source or approval exists, and every field in [the record](#6-the-record) is empty. This page was written without opening the intake log, and it holds no intake data. A field that cannot be filled says why, never a guess.

The log in question is the lead's own (`/data/lead.log` on its volume, [lead.md](lead.md#what-it-is-and-what-it-cannot-do)): one `intake` line per message with its text (credential-shaped strings already redacted, nothing more) and an `outcome` line for what came of it. It holds the founders' own words, so it is company material under CR-16 and stays inside the company (CR-61).

## 1. Approved source

Tick each one before anything is read from the log.

| # | Needed | How to see it is there |
| --- | --- | --- |
| S1 | The business the log belongs to, by name | One business per export; a log is never merged with another company's |
| S2 | Which log: the lead's `log_path` for that business, and nothing beside it (not `ledger.jsonl`, not the sessions outbox) | Written as the setting's name and the business, not a host or volume address |
| S3 | The window: the first and last day of the intake lines taken | Two dates, `YYYY-MM-DD` |
| S4 | Which lines: `intake` lines and their `outcome` lines only; `resolution` lines (answers to requests) are left out | The count of each kind taken |
| S5 | Which provenances: by default only `owner_verified` and `owner_direction` | The list, and the count for each |
| S6 | A fixed copy: the export is cut from one read of the log, with that read's SHA-256 | The digest, so a second cut can be compared |

## 2. Approval reference

The log holds the founders' words, and sharing them beyond where they were said is a founder's decision (CR-16). A ghost, VECTOR or an answer to a ghost's own question does not approve it.

| # | Needed | How to see it is there |
| --- | --- | --- |
| A1 | Who approved: a founder of the business, by name | The name, as the store shows it |
| A2 | Where it is written, so a reviewer can open it: a Needs-you answer (`Q-n`), a tracker item with the founder's comment, or a decision record id | The reference itself; "asked in a call" without a record is not one |
| A3 | What it covers: the business, the window (S3) and the destination (section 5), as the founder approved them | All three appear in the approval's own words; a wider export needs a new approval |
| A4 | Until when it holds, if the founder said | A date, or "no end given" |

## 3. Labels for both intake readings

The lead reads each message twice, once with the local model and once with the frontier model ([lead.md](lead.md#in-the-lead)). The evaluation set labels both, against one label a person gives.

Intents: `request`, `question`, `statement`, `idea`, `order`.

Per record:

| Field | What goes in it |
| --- | --- |
| `expected.intent` | The person's label: one of the intents above |
| `expected.kind`, `expected.repo` | For a `request` only: the kind and repository the person reads in it; empty otherwise |
| `local.intent`, `frontier.intent` | What each reading said, copied from the outcome, or `none` when that reading gave no answer |
| `local.correct`, `frontier.correct` | `yes` or `no`: the reading's intent (and, for a request, kind and repository) against `expected` |
| `agreed` | `yes` when the two readings agreed on intent, kind and repository, `no` otherwise |
| `labelled_by` | Who gave `expected`; a model's label is not one |

| # | Check | How to see it holds |
| --- | --- | --- |
| L1 | Every record has both readings' fields, even when one is `none` | No record lacks `local.*` or `frontier.*` |
| L2 | Every `expected.intent` is one of the intents above | A count per intent |
| L3 | A second person labelled a sample on their own | The sample's size and how many labels differed |
| L4 | Test fixtures are not part of the set and are never counted as trust-baseline evidence | The export holds only records cut from the source in section 1 |

## 4. De-identification checks

The export carries no raw intake text: the runner refuses a record that does (control#3466). Where a record needs words, it carries a rewrite that keeps what decides the label and drops who said it and about whom.

| # | Check | How to see it holds |
| --- | --- | --- |
| D1 | No raw text: no `text` field from an `intake` line, and no quote longer than a few words from one | Each record's words are the rewrite; a search for each source line's text in the export finds nothing |
| D2 | No person's name, email address, phone number or account handle | A search for the business's people (`desk.yml` `people`, the founders) finds nothing |
| D3 | No customer's data (CR-61): no customer names, contacts, uploads or ids | Read by the person who rewrote the record, and by the second person in L3 |
| D4 | No identifiers from the log: `intake_id`, `request_id`, the bridge's `ref`, session or issue numbers are replaced by the export's own sequence numbers | The export's ids run 1, 2, 3, …; no id from the log appears |
| D5 | Times coarsened to the day | No time of day in any record |
| D6 | No lab internals: hostnames, addresses, secret-store paths, machine names | A search for the business's `data/public-words.txt` entries finds nothing |
| D7 | Nothing credential-shaped, even after the lead's own redaction | The lead's `redact` leaves every record unchanged |

## 5. Internal destination

| # | Needed | How to see it is there |
| --- | --- | --- |
| T1 | Where the export is kept: the company's own storage in the lab, walled to this business | Named so a member can open it; never a public repository (CR-8), and never this or any git repository |
| T2 | Who may read it: the business's own people and agents | The storage's access, as set |
| T3 | Nothing leaves the company (CR-16): no outside service, no shared link, no upload to a model provider's dataset or fine-tuning | Stated by the person preparing it |
| T4 | What the repository may hold: the export's manifest (version, approval reference, counts), never its records | The manifest's fields are only those in [the record](#6-the-record) |

## 6. The record

Copy this block for the export and fill every field. An empty field is not ready.

```text
Export review record
business:
log:
window:
lines taken:
provenances:
source sha256:
approved by:
approval reference:
approval covers:
approval holds until:
records:
labelled by:
second labeller and sample:
labels differing in sample:
de-identification checked by:
destination:
who may read:
manifest version:
```
