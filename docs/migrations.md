# Session store migrations: who holds which number

The session store's schema changes through numbered files in `sessions/migrations/` (`NNN_<name>.sql`; [sessions.md](sessions.md)). This is what is known of them beyond the files. The rules are in [coordination.md](coordination.md#store-migrations); in short:

- **The pull request that adds the file takes the number**: the next after the highest on `main` and in the open pull requests. Nobody is asked, and no row is needed here (since 2026-12-22; [coordination.md](coordination.md#store-migrations) says why). A test refuses two files with one number.
- **A migration that relies on one not merged yet waits for it.**
- **A number is never reused.** One given up stays here as "not used", saying where its work went.
- **A migration that rewrites a shared list of allowed values says so here.** Any later migration that rewrites the same list keeps every value the earlier ones added.
- **A store pin that carries a migration says so, and does not merge in the nightly dumps window** (11:25 to 12:05 UTC; [coordination.md](coordination.md#lab-image-pins)).

Whether a merged migration is live is whatever the lab's store pin says: the "State" column is what was known when the row was last written. The shift doctor's `pins` check finds a store build on `main` that is not pinned.

**111 landed after 112** (2026-12-22, #4993). The rule is there because a later table may rely on an earlier one; `ticket_origin` and `forge_text` don't touch each other, and the store applies every number it is missing. No precedent for tables that do depend on each other.

## Lists rewritten so far

| List | Rewritten by |
| --- | --- |
| session kinds and work origins | 016, 024, 026, 027, 061, 065 |
| `notice_priority_check` | 033 |

## The numbers

The files in `sessions/migrations/` are the record. The rows below are what was written down while numbers were given out by hand; a "not used" row still counts, and a new one is added when a number is given up after others have seen it.

| Number | What | Pull request | State (as recorded) |
|---|---|---|---|
| 026 | keeper | #344 | merged, live |
| 027 | pages | #357 | merged, live |
| 028 | page items (links) | #385 | merged, live |
| 029 | page about, topics, checkpoint, set-aside | #386 | merged, live |
| 030 | page groups | #387 | merged, live |
| 031, 032 | not used (renumbered to 034 and 035) | | |
| 033 | notices out: `tag.made`, two notice priorities (rewrites `notice_priority_check`), outbox | #394 | merged, live |
| 034 | page item owners (assignment, hand-overs) | #401 | merged, live |
| 035 | tracker link on a page | #403 | merged, live |
| 036 | names a company's owners marked as their own (the screen's allow list) | #424 | merged |
| 037 | "as shown" readings for a page version | #430 | merged |
| 038 | page comments | #436 | merged |
| 039 | page lifecycle columns (delete, restore, review-by) | #444 | merged |
| 040 | not used (lifecycle moved to 039) | | |
| 041 | a session's audience and kept schedule digests (owners-only schedule output) | #445 | merged |
| 042 | not used (the Linear reference needed no migration, #432) | | |
| 043 | per-ticket model choice in the ticket record (was 039) | not opened yet | reserved |
| 044 | who may edit, delete or change the audience of a page (one column on the page table) | #446 | merged, live |
| 045 | not used (the note lease moved to 048 so it merges after sharing) | | |
| 046 | sharing a page inside and outside (a link's life, last opened, revoked) | #457 | merged, live |
| 047 | keep-until on a schedule's digest, with a purge function that removes only expired rows | #453 | merged |
| 048 | one editor at a time on a note (a small lease table; was 045) | #467 | merged |
| 049 | when each person was last seen, kept past a day (the company's people list) | #478 | merged, live |
| 050 | members of a line of work and each line's audience | #481 | merged, live |
| 051 | a card says when its outside notice was not delivered | #471 | merged |
| 052 | per-connection notice results kept across a broker restart (failure count, last good and last refused send) | #503 | merged |
| 053 | a member's order request and the signed order record on a choice | #553 | merged |
| 054 | `ticket_text`: the ticket's text as the ghost was given it, one row per run, sensitive, for the lead's answers | #588 | merged |
| 055 | must-see company notices: which kinds a company has on or off, and the outbox rows for money, stuck work and alerts | #619 | merged 2026-12-02 |
| 056 | (was reserved for the store's `mail` kind; 065 already names `mail` in the kinds and origins lists, so the mailbox needs no rewrite of them, and its one table is 073) | | |
| 063 | the ghosts' work as posts in the channels (thread, kind, to, links, work record, capped state on `line_post`) and the cards' edges (`card_edge`) | channel-work-store | reserved 2026-12-02 |
| 065 | the documents index: `document_index` and the `documents` session kind and origin; rewrites the kinds and origins lists (keeps every value, and names `mail` for 059), so 059 and any later rewrite must keep `documents` | this pull request | opened 2026-12-02 |
| 068 | the link graph on `card_edge`: an edge whose own end is any node (`from_kind`, `from_ref`), the link kinds, more node kinds, `person` linkers and `removed_by` | dossier-links | reserved 2026-12-02 |
| 070 | page templates: `page.template_for` (`{line}` or `{series}`), a page kept as the starting point for a line of work or a call series | page-templates | reserved 2026-12-02 |
| 071 | the company's icon: `company_icon` (one PNG, WebP or JPEG per company, its sha256, who set it) | company-icon | reserved 2026-12-02 |
| 072 | a request's look items: `request.look` (up to 6 pictures, clips or pages a card asks someone to look at, by the store's own keys and ids) | request-look | reserved 2026-12-02 |
| 073 | the mailbox's Undo requests: `mail_undo` (an owner's Undo of one of the mail keeper's acts, kept until the broker runs its reverse; one an act); mail slice 3 | mail-store-kind | opened 2026-12-03 |
| 075 | the desk's start and stop requests (`desk_requests`) | desk-start-stop (agents #1236) | opened 2026-12-03 |
| 076 | the mailbox's filter proposals: `mail_proposal` (an owner's make or not now on the mail keeper's "Make this a filter?" card, kept until the broker takes it; one a proposal); mail slice 8 (moved from 075, which #1236 took; the coordinator's ruling) | mail-proposals | opened 2026-12-03 |
| 077 | the control repository's completed runs and their jobs (`run_record`, `run_jobs`) | run-records | reserved 2026-12-03 |
| 078 | the Progress pieces' highlights: `piece_highlight` (up to three plain-language highlights per larger piece of work, each citing its pull requests, written by the highlights schedule; one row a piece) | progress-highlights | opened 2026-12-03 |

| 066 | the engine's ledgers in the store: `ledger_line` (append-only lines, the Runs ledger first) and `ledger_check` (each comparison with the issue mirror); the ledgers' slice 1. 057 to 065 are held in the coordinator's list | this pull request | reserved 2026-12-02 |

| 069 | the Reviews and Accounts ledgers in the store: `ledger_line` and `ledger_check` take `reviews` and `accounts` (rewrites the two tables' `ledger` lists, which a later ledger's migration keeps), a line's `marker` may be empty (an Accounts line), and an index by when lines were written; the ledgers' slice 2 | #1187 | merged 2026-12-03 |

| 074 | every ledger in the store by its name: the two tables' `ledger` lists become a pattern (`^[a-z][a-z0-9_]{0,39}$`, the mirror's title in lower case), so a later ledger needs no migration; the ledgers' slice 3 | this pull request | reserved 2026-12-03 |

| 091 | meeting links in the graph: `card_edge` takes the node kinds `meeting` and `file` and the link kinds `agenda` and `outcome` (rewrites the three lists, keeping every value) | ticket 2133 | opened 2026-12-17 |
| 098 | standing approvals: `outward_yes` (an owner's yes for one outward act, given to one ticket, job, ghost, the mail keeper or, apart, the whole lab) and `outward_want` (who goes outside, for the list and a job's card); two tables | ticket 3312 | opened 2026-12-17 |
| 101 | page-source access holds and owners-only overrides: `access_hold` (one row per company, membership and source a new member is held from until an owner answers; a question still waiting from before it that named no readable source keeps one row with no source, so its person stays held) and `access_override` (one row per company and source an owner made owners-only), backfilled from the `audience` review requests; additive, no list rewritten | ticket 1779 (control#4125) | opened 2026-12-18 |

| 097 | VECTOR's builders: `builder` (a builder session asked for on a card, one open per card) and `builder_ask` (its start, steer, stop and queue_pr asks for the builder host); two tables, no shared list. | #3596 | opened 2026-12-17 |
| 105 | how an ask for a builder came: `builder_ask` gains `via` (only `brodec-dm`) and `evidence`, and `builder` gains `tracker`, now part of its one-open-per-card index; three columns, no shared list | #3737 | opened 2026-12-16 |
| 106 | the owner's VECTOR asks for a builder from a verified device: `builder_vouch` (the BRODEC bridge's word for one message, kept ten minutes, and the one ask it was used for), and `builder_ask.via` also takes `vector-verified`; one table, one check rewritten | #4064 | opened 2026-12-17 |
| 107 | the owner's own ghost asks for a builder: `ghost_owner_key` (one row per company and computer key the owner's `ghost login` registered) and `ghost_owner_use` (each signed call's one use, kept an hour); `builder.by`, `builder_ask.by` and `builder_ask.via` also take `ghost-owner`; two tables, three checks rewritten | #4815 | opened 2026-12-21 |
| 109 | the ledgers' writers and intervals (moved from 108, which `108_schedule_run_github.sql` took): `ledger_line.writer_workflow` also takes work.yml, review.yml, schedule.yml, desk.yml and desk-finish.yml; `ledger_source` (one row per company, ledger and interval the tick opened, append-only); one table, one check rewritten (066's writers) | ticket 4555 slice b | opened 2026-12-22 |
| 110 | not used (the leads' typed facts moved to 125, as 111 to 124 landed first) | #5039 | |
| 111 | who wrote a ticket before its repository moved to the lab forge: `ticket_origin` (one row a ticket opened again, one last row a repository; accounts, times, labels and digests; append-only); one table | this pull request | opened 2026-12-22 |
| 112 | who changed a text on the lab forge: `forge_text` (one row per opening, edit or unseen change of a ticket's, pull request's or comment's text, as digests with who and when; append-only); one table | this pull request | opened 2026-12-22 |
| 114 | whose run number a ledger line's writer has: `writer_place` (`github`, as every row until now, or `forge`) on `ledger_line`, `ledger_check` and `ledger_source`; three columns, and `ledger_check`'s key takes it too, no shared list (110 to 113 are others') | ticket 4555 | opened 2026-12-22 |
| 115 | a ghost's run on the lab forge as a chain of runs: `run_chain`, `run_chain_step`, `run_chain_run` (what a run was started for; append-only), `run_chain_object`, `run_chain_file` and `run_chain_grant`; six new tables, nothing existing changed (their keys to `tenant` hold that table's writes for the moment the migration takes). | this pull request | opened 2026-12-22 |
| 116 | a ledger line taken back: `ledger_revoke` (which line, who, why and when; one a line, append-only), and `edits` on `ledger_check`, the months whose comments were read with their edit times; one new table and one column | opened 2026-12-22 |
| 118 | which control repository a ledger line is of: `writer_repo` on `ledger_line` (null: the company's own, as every row until now; else another one on the lab forge). Rewrites `ledger_line_writer_workflow_check`: a later one that rewrites it keeps `work-finish.yml`, `review-report.yml`, `schedule-file.yml` and `schedule-report.yml`, for `writer_place = 'forge'` alone (113 and 115 to 117 are others') | ticket 4555 | opened 2026-12-22 |
| 122 | how a ticket on the lab forge read: `forge_words` (the words of a ticket's or pull request's own text by their digest, the newest eight of each; class `sensitive`); one table | this pull request | opened 2026-12-22 |
| 124 | the notes of a session that were refused: `message_refused`, a partial index on `message`; no table, no data changed | this pull request | opened 2026-12-23 |
| 125 | one company's lead asks another's for a typed fact: `lead_facts` (one row per company, its lead's newest fact sheet), `lead_question_allow` (what an owner of the answering company allows, one row a change; append-only) and `lead_question` (each question on both sides, with the facts that were given); three tables, no shared list | #5039 | opened 2026-12-23 |
| 131 | the head VECTOR read when it sent a builder's pull request in: `builder_ask` gains `sha` (a `queue_pr`'s, null otherwise); one column, no shared list | ticket 6460 | opened 2026-12-26 |

The next free number is the one after the highest in `sessions/migrations/` and in the open pull requests.
