# Session store migrations: who holds which number

The session store's schema changes through numbered files in `sessions/migrations/` (`NNN_<name>.sql`; [sessions.md](sessions.md)). This is the registry of numbers. The rules are in [coordination.md](coordination.md#store-migrations); in short:

- **Reserve a number before writing the file.** Today the coordinator reserves it and adds the row here; a pull request that adds a migration names its number in its title or body, and the number must be in this table.
- **Store changes merge in number order.**
- **A number is never reused.** One given up stays here as "not used", saying where its work went.
- **A migration that rewrites a shared list of allowed values says so here.** Any later migration that rewrites the same list keeps every value the earlier ones added.
- **A store pin that carries a migration says so, and does not merge in the nightly dumps window** (11:25 to 12:05 UTC; [coordination.md](coordination.md#lab-image-pins)).

Whether a merged migration is live is whatever the lab's store pin says: the "State" column is what was known when the row was last written. The shift doctor's `pins` check finds a store build on `main` that is not pinned.

## Lists rewritten so far

| List | Rewritten by |
| --- | --- |
| session kinds and work origins | 016, 024, 026, 027, 061, 065 |
| `notice_priority_check` | 033 |

## The numbers

Numbers 001 to 025 were merged before this registry was kept; their files in `sessions/migrations/` are the record.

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
| 072 | a request's look items: `request.look` (up to 6 pictures, clips or pages a card asks someone to look at, by the store's own keys and ids; the related change) | request-look | reserved 2026-12-02 |
| 073 | the mailbox's Undo requests: `mail_undo` (an owner's Undo of one of the mail keeper's acts, kept until the broker runs its reverse; one an act); mail slice 3 | mail-store-kind | opened 2026-12-03 |
| 075 | the desk's start and stop requests (`desk_requests`) | desk-start-stop (agents #1236) | opened 2026-12-03 |
| 076 | the mailbox's filter proposals: `mail_proposal` (an owner's make or not now on the mail keeper's "Make this a filter?" card, kept until the broker takes it; one a proposal); mail slice 8 (moved from 075, which #1236 took; the coordinator's ruling) | mail-proposals | opened 2026-12-03 |
| 077 | the control repository's completed runs and their jobs (`run_record`, `run_jobs`) | run-records | reserved 2026-12-03 |
| 078 | the Progress pieces' highlights: `piece_highlight` (up to three plain-language highlights per larger piece of work, each citing its pull requests, written by the highlights schedule; one row a piece) | progress-highlights | opened 2026-12-03 |

| 066 | the engine's ledgers in the store: `ledger_line` (append-only lines, the Runs ledger first) and `ledger_check` (each comparison with the issue mirror); the ledgers' slice 1. 057 to 065 are held in the coordinator's list | this pull request | reserved 2026-12-02 |

| 069 | the Reviews and Accounts ledgers in the store: `ledger_line` and `ledger_check` take `reviews` and `accounts` (rewrites the two tables' `ledger` lists, which a later ledger's migration keeps), a line's `marker` may be empty (an Accounts line), and an index by when lines were written; the ledgers' slice 2 | #1187 | merged 2026-12-03 |

| 074 | every ledger in the store by its name: the two tables' `ledger` lists become a pattern (`^[a-z][a-z0-9_]{0,39}$`, the mirror's title in lower case), so a later ledger needs no migration; the ledgers' slice 3 | this pull request | reserved 2026-12-03 |

**Next free: 079** (072 is `request.look`, agents #1134; reserve in /tmp/example-workspace/build/MIGRATIONS.md before writing a file).
