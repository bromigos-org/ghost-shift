# Company Files: every company's files in one place, grouped for you, the important ones tracked

The design for BRODEC's **Company Files** screen, phase 1 (8 Dec 2026). Three directions as pictures, the one recommended,
the data the index still lacks, and the build tickets of phase 2 (listed, not filed). The pictures are the design option
set [`design/options/2026-12-08-company-files`](../design/options/2026-12-08-company-files/brief.md); the design judge
(`design-pick`) picks one, and the Dossier "Company Files: the design" (`pages/company-files-design.json`) keeps the pick.

**The owner, 8 Dec 2026:** "a section that's pulling from the admin account's drive and stuff… files for different parts of
the company that's important that we need to keep track of and group and understand. We should be able to visualize and
view multiple drives and files and dossiers and all these things together for a company. I like the idea of auto grouping
or smart grouping."

**Before that:** "a place to see all of the documents, whether we've created it or it's connected in the cloud or backed
up in the cloud or stored in the Google Drive" (1 Dec), a Teams-style Files tab per channel, and
(2 Dec) the company's own agents may read every company document, legal and financial included, to categorise, explain
and archive; customers' personal data stays out; nothing is deleted or shared outside.

- **Real:** the four Google accounts the ask names (NORTHWIND's admin account and Nick's NORTHWIND account, Bromigos's company
  account and Nick's Bromigos account); the documents index and its fields (#918, #920); the channel Files read (#1014); the
  Claude import's folder and state (#2020, in review: no export yet); the 13 Dossiers in `pages/`; the session store's
  nightly encrypted copy (4:05 AM, 30 days, the lab's session store runbook); the company facts the owner gave (Bromigos
  Inc is a California S corp; the BRODEC and BROMIGOS trademark filings of 9 Oct; the Apple Developer approval of 5 Nov;
  the second CI node bought 7 Dec).
- **Assumed:** every Drive file's title, folder, count and date (no builder reads anyone's Drive), the groups' counts,
  the key dates shown on filings (examples, not legal advice), the ghost names (Job · Character placeholders: Files
  keeper · Iris, Finance keeper · Lena), and the tracker keys ticket 1879 and ticket 1890.
- **Generator:** the builders' `design-files/gen/` (`files.py` data and parts on the mail design's `mail.py` and the
  schedules design's `common.py`; `a.py`, `b.py`, `c.py`, `s.py` → `out/*.html`; `render.sh` → `shots/*.png`).

## What is there today

| Where | What |
| --- | --- |
| agents #918, the store | `document_index` (migration 065): one row per company, account and Drive file, the newest 500 per account; title (none for customer data), kind, size, changed, link, on a shared drive or not, who sees it (the default account every member, a founder's own account the owners). `GET /v1/documents` across every company the reader belongs to, filters by company and account, a title search. Never a word of a file ([sessions.md](sessions.md#documents)). |
| agents #920, the broker | The documents reporter: every 15 minutes, each indexed account's files changed since its last pass (first pass: 30 days), at most 100 a pass; never a folder, never an owner's address ([google.md](google.md#the-documents-index)). Off unless a business turns it on; another company's accounts wait for its founders' word. |
| agents #1014, the store | A line's channel's shared items for its Files tab: pages posted, the tickets, pull requests, calls and pages its work links, the addresses people's messages carry ([sessions.md](sessions.md#a-channels-shared-items)). |
| agents #2020 (in review) | A founder's Claude Team export becomes Google Docs in a "Claude conversations" folder, matched to its call; the Claude intake job proposes tickets and keeps its Dossier. No export has come yet. |
| agents #1999 | Every Meet call wrapped up within minutes: decisions, tickets, the call's page. Gemini's notes and the transcript sit in the organiser's Drive (Meet Recordings). |
| The session store | Dossiers and pages, every version kept, copied nightly (encrypted, 30 days). |
| brodec #594, desktop | **Documents** (Ctrl+K only; off the rail, "waits for its place in the groups"): one flat list newest first, company and account filters, title search, Owners only marks, customer files withheld, the count's words, opens a file on Google's own page; reads only. |
| brodec, desktop | A channel's **Files** tab (All, Dossiers, Tickets, Pull requests, Calls, Links), `docs/images/desktop/company-files.webp`. |
| Mail and meetings designs (#2019, meetings) | The **Chain** (origin → event → ticket → ghost → pull request → result) in four densities, and the meeting page's linked documents with source chips (Dossier, Google Docs, Page, Claude). |

Nothing groups files, nothing says which ones matter or when something comes due, nothing joins Drive files with
Dossiers, call notes, channel shares and Claude imports, and nothing says whether a copy exists outside Google.

## How others group files, and what we take (research, 8 Dec)

Each row from the product's own pages, opened on 8 Dec.

| Product | What it does | Take |
| --- | --- | --- |
| Google Drive | Priority ranks files that need you; Workspaces are suggested sets of files that stay where they are ([blog](https://workspaceupdates.googleblog.com/2019/03/priority-page-drive.html)); labels with fields, searchable by field ([help](https://support.google.com/drive/answer/13495216?hl=en)); "Catch me up" marks what changed since you looked ([blog](https://workspaceupdates.googleblog.com/2025/06/catch-me-up-in-google-drive.html)); shared drives keep files when a person leaves ([help](https://support.google.com/a/users/answer/7212025?hl=en)) | groups point at files, never move them; a key date is a field; NEW since you looked; always say whose drive |
| Dropbox | Dash Stacks: suggested from activity, keep or dismiss, pinned on top, admins pin for the team ([help](https://help.dropbox.com/organize/using-stacks)); automated folders: rules per folder, pause, undo, opt in for files already there ([help](https://help.dropbox.com/organize/dropbox-automations)) | Keep / Dismiss on every proposal; pinned groups; "Try the rule" before it applies to what is there |
| Notion | Views group by any property, with sub-groups ([help](https://www.notion.com/help/views-filters-and-sorts)); AI Autofill fills a property, and can fill only when empty ([help](https://www.notion.com/help/autofill)); verified pages with an owner and an expiry that notifies ([help](https://notion.com/help/wikis-and-verified-pages)) | a group is a saved view; the ghost fills only what a person left empty; important files have an owner and a re-check date |
| Box | Extract agents fill a contract's metadata, editable in the preview ([help](https://support.box.com/hc/en-us/articles/48036968223507-About-Box-Extract)); one classification label per file ([docs](https://docs.box.com/en/box-shield/shield-classification-labels-and-policies/classification-labels)); Collections never move a file ([help](https://support.box.com/hc/en-us/articles/360049489913-Collections-FAQ)); Hubs show one file in many places ([help](https://support.box.com/hc/en-us/articles/47411198368147-Getting-Started-with-Box-Hubs)) | key dates arrive as Suggested, kept or edited by a person; a file in several groups without copies |
| Microsoft 365 | Channel files live in the team's SharePoint, chat files in the sender's OneDrive ([help](https://support.microsoft.com/office/file-storage-in-teams-df5cc0a5-d1bb-414c-8870-46c6eb76686a)); OneDrive's For you, People and **Meetings** views, files for coming meetings too ([blog](https://techcommunity.microsoft.com/blog/onedriveblog/experience-the-new-onedrive-fast-organized-and-personalized/3804985)); autofill columns classify by a prompt ([docs](https://learn.microsoft.com/microsoft-365/syntex/autofill-overview)); retention by event such as a contract's end ([docs](https://learn.microsoft.com/en-us/purview/retention)) | group by meeting, coming ones included; say where a shared file really lives; dates drive reminders |
| Smart folders | macOS Smart Folders are saved searches you can open and edit ([help](https://support.apple.com/guide/mac-help/mchlp2804/mac)); Gmail labels, many per message ([help](https://support.google.com/mail/answer/118708?hl=en)); Photos Memories corrected with "feature less" and reset ([help](https://support.apple.com/guide/photos/pht165ab8150/mac)); Google Photos sorts documents into albums and turns one into a reminder ([blog](https://blog.google/products/photos/google-photos-organization-updates-november-2023/)); DEVONthink's Classify ranks where a file belongs ([help](https://download.devontechnologies.com/download/devonthink/3.8.2/DEVONthink.help/Contents/Resources/pgs/inspectors-seealso.html)) | the rule is visible and editable; a file wears several groups; corrections are Keep, Dismiss, Take out, Pin |
| Ironclad | Renewals tracked by fields: auto-renew, the notice date, the end worked out from the term; 30/60/90-day views and reminders ([help](https://support.ironcladapp.com/hc/en-us/articles/12270977389207-Manage-Renewals-in-Ironclad)) | the Important register with its dates and reminders 30 and 7 days before |

None of the file products opened shows **what links to a file**. We already hold the links (tickets, calls, Dossiers,
channels, mail threads), so "Where it came from and what it led to" is ours to show.

## The three directions

Each has a desktop screen, a second desktop screen and the narrow (phone) layout, dark, 1440x960 and 412x892 at 2x.
Shared spec: `shots/s1-files-spec.png` (the file in three densities, where files live and their backup, how groups are
made and corrected, what Important means, the Chain for a file, and what the index lacks).

### A · Library (groups first, a list you fold)
`a1-library-desktop.png`, `a2-groups-desktop.png`, `a3-library-narrow.png`
- A side list: Everything, Important 12, Pinned, New this week; **Where it lives** (every Drive by name with its count,
  Dossiers and pages, Meeting notes, Shared in channels, Claude imports); **Smart groups**.
- All companies by default (All 1,196 · Bromigos 372 · NORTHWIND 824); group by part of the company, project or goal,
  meeting, place, or newest first.
- The **Important** bar on top: the next dates as cards (the Harborview proposal's reply today, the MS-A2 tomorrow, the
  voice contract's end, the S corp return), and "Open the register".
- Groups as the schedules design's **Fold**: Legal & formation open (rows with kind, company dot, source chip, place and
  folder, who changed it when, the next date, backup, chain pips; Show 33 more), the rest folded with a one-line summary.
- The detail pane: dates to keep (Suggested by the files keeper, Keep · Edit), where it lives, who sees it, backup, its
  groups (Add), and the Chain as a story.
- **Smart groups** (a2): the files keeper's proposals with their reasons (a new group, a merge, a move: Keep, Rename,
  Merge into…, Dismiss; "nothing moves in Drive"), every group with its company split, state and reason, and one group's
  rule: the reasons with their counts, what people changed (always here, never here) and Try the rule on every file.

### B · Atlas (see it as a map)
`b1-atlas-desktop.png`, `b2-atlas-zoom-desktop.png`, `b3-atlas-narrow.png`
- Every place a file lives as a card across the top: count, storage used, last synced, who sees it, backup.
- The map: each company a region, each group a cluster sized by its files, important files as glowing pins, meetings as
  nodes with dashed lines to the groups their files went to. The picked cluster's pane: why, Rename, Merge, Pin, inside
  (folders), important here, where they live.
- Zoom in (never spiderfied): Legal & formation opens into sub-clusters, Trademarks into its files, and the picked file's
  chain is drawn as lines to the mail, the ticket, the ghost, the meeting and the key date.
- Narrow: the places as a grid and the groups as bars split by company, with their pins.

### C · Register (what to keep track of first)
`c1-register-desktop.png`, `c2-file-desktop.png`, `c3-register-narrow.png`
- VECTOR's word since you looked (63 sorted, 3 to look at, 1 waits today, 5 dates in 100 days, 9 important files only in
  Google) with chips; the dates on a timeline from today to April.
- The register: every important file with its next date, days left, where it lives, backup and chain; records kept for
  good below; everything else as group tiles. VECTOR answers about any file beside it.
- A file's page: the next date in large type with who keeps it, the full Chain (year end → ticket → Finance keeper ·
  Lena → this folder → to the accountant), what is in it (14 of 17), linked from, where it lives, history.

## Recommendation

**Build A as the base**, with:
- **C's register and timeline** as the Important view (A's "Open the register"), **C's file page** as the full page of
  any file, and C's one line from VECTOR at the top;
- **B's places strip** as the Where it lives view, and the channel Files tab drawing A's row;
- **B's map** later, as a Map view, once the groups have settled.

Why: A is the plain path. It reads like every file app, grows out of the Documents screen and the Files tab that ship
today, keeps every company at once, and its Folds take the 1,196 files without a wall. C answers "important that we need
to keep track of" best and gives dates a home, but a register alone hides everything that is not important. B answers
"visualize" and is the most striking, but it is the slowest to find one file in, the hardest to build in GTK, and its
cluster sizes mean little until the groups are right.

## Every Documents and Files tab feature, and where it lives

| Today | In the recommended design |
| --- | --- |
| One list across companies, newest first (Documents) | Everything, grouped; "Newest" in Group by keeps the flat list |
| Company filter, account filter | The company switch on top; Where it lives in the side list (one account = one row) |
| Title search | Search, now over titles, groups and places |
| Owners only on a founder's own account's files | The Owners only chip and the side list's "who sees it"; counts per reader |
| Customer file, title withheld, never found by search | Unchanged; never grouped by its words, it goes to Not sorted yet or its folder's group |
| The count's words, "nothing indexed yet", "comes with your lab's next store" | Kept under the list; Claude imports says "waits for the first export" |
| Opens on Google's own page; nothing moves or shares | Open in Drive; groups never move a file |
| A channel's Files tab (All, Dossiers, Tickets, Pull requests, Calls, Links) | Unchanged filters, A's row, and the same detail pane |

## The data it needs

The store keeps names, kinds, sizes, times, links and the facts below. Never a word of a file: a key date is a date and a
label from a fixed list. Who sees a row stays the store's rule; a group's counts are counted per reader, so a member never
learns of an owners-only file.

| Field | Today | Needed | From |
| --- | --- | --- | --- |
| Folder path | none: folders are skipped | each file's folders by name (a folder index: id, name, parent) | Drive `files.parents`, folders listed once |
| Shared drive name | a yes/no | its name | `drives.get` |
| Owner and last editor | none (never an address) | display names only | `owners[].displayName`, `lastModifyingUser.displayName` |
| Made | none | when the file was made | `createdTime` |
| Drive labels | only "customer data" | the company's labels and their date fields | `labelInfo` (Drive Labels API) |
| Old files | the newest 500 per account; the first pass reads 30 days | a one-time listing of every file (metadata only), then changes; important and pinned files kept past the cap | `files.list`, then `changes.list` |
| Moves, renames, trash | never seen: rows stay | a trashed file leaves; a move updates its place | `changes.list` with a page token |
| Other sources | `source` is only `google_drive` | `dossier`, `page`, `call` (notes, transcript, wrap-up), `channel`, `claude`, each with its own ref | the store holds them; one read joins them |
| Links | none | what links to a file: tickets, Dossiers and pages, calls, channel posts, mail threads (`file_link`) | URLs in pages, call records, channel posts, ticket refs |
| Groups | none | `file_group` (kind part, project, meeting; name; state proposed, kept, pinned; its reasons) and `file_group_member` (why: folder, title, label, link, person) | the files keeper's proposals and people's changes |
| Important | none | `file_mark`: kind (contract, filing, renewal, deadline, proposal, asset, record), key dates with a label, suggested or kept, who | the files keeper reads the file; a person keeps or edits |
| Backup | none | Google only, the lab's nightly copy, or both; when last copied | the store's pages, and a new nightly copy of important Drive files |

**Reads** (sketch): `GET /v1/files?companies=&group_by=part|project|meeting|place|newest&q=` across every source;
`GET /v1/files/groups` with proposals; `POST /v1/t/{t}/files/groups` (rename, merge, pin, move in, take out, dismiss;
owners and members); `GET /v1/t/{t}/files/{ref}` (dates, place, backup, groups, linked from). A file is an origin of
the mail design's chain read: `file/<source>/<account>/<id>`, parsed and never shown.

**Rules kept:** NORTHWIND's own Drive accounts are indexed only on NORTHWIND's founders' word, asked through NORTHWIND's session
(google.md: another company's accounts wait for its founders); customers' personal data stays out; a ghost reads company
documents to sort them and suggest dates, and never deletes, shares outside, signs, pays, files or sends.

## Phase 2: the build tickets (listed, not filed)

| # | Repository | Ticket | Size |
| --- | --- | --- | --- |
| 1 | agents (broker) | The documents reporter reads Drive's changes (moves, renames, trash), lists every file once (metadata), and sends folders, shared drive names, owners' and editors' display names, made, labels | M |
| 2 | agents (store) | `document_index` gains folder path, shared drive name, names, made, labels; a folder index; important and pinned rows kept past the cap (migration) | S |
| 3 | agents (store) | One files read across Drive, Dossiers and pages, call notes and wrap-ups, channel items and Claude imports, each with its place and backup (`GET /v1/files`) | M |
| 4 | agents (store) | `file_link`: what links to a file, from pages, call records, channel posts, tickets and mail chains; the chain read accepts a file's ref | M |
| 5 | agents (engine + store) | The files keeper (`schedules/files-keeper.md`, lab model, daily): groups by part, project and meeting from folders, titles, labels and links, rules first; proposals and people's changes as `file_group` events (migration) | L |
| 6 | agents (engine + store) | Important: the keeper suggests the kind and key dates from a fixed label list; people keep or edit; reminders 30 and 7 days before on `GET /v1/calendar` and in the brief (`file_mark`, migration) | M |
| 7 | the lab's IaC + agents (broker) | A nightly encrypted copy of important Drive files in the lab's storage, behind a company switch | M |
| 8 | brodec (desktop) | Files on the rail, direction A: replaces Documents and keeps every feature in the table above; groups as Folds, the Important bar, the detail pane, Smart groups with proposals and Try the rule | L |
| 9 | brodec (desktop) | The Important register with its timeline and a file's page (C), VECTOR's line on top | M |
| 10 | brodec (desktop) | Where it lives (B's places strip); the channel Files tab draws the same row and pane | S |
| 11 | brodec (phone) | Files: the narrow layout, the Important strip, groups as Folds | M |
| 12 | bromigOS | `bromigos files` (list, important, groups: rename, merge, pin) and Files on the Lab board | M |
| 13 | brodec (desktop) | Later: the Map view (B), clusters that open as you zoom | M |
| 14 | — | Ask NORTHWIND's session for its founders' word to index NORTHWIND's admin account and Nick's NORTHWIND account | S |

Order: 1 and 2, then 3 and 4 (the reads every screen needs), 5 and 6 (groups and dates), then the desktop screen 8 with
9 and 10, the phone and the CLI, and the copy 7 beside them. About five builder-weeks across four repositories.
