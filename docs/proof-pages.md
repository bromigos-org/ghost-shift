# Proof pages: what they hold and who may do what

A **proof page** shows one finished piece of ghost work and the files its run kept to prove it: before and after pictures, a loop, a demo, a clip, a diff. This page says what proof pages hold, and who is a **Viewer**, who **Can comment** and who **Can steer** on each kind. It also says what an outside copy is. Each claim names the code it rests on. The routes are in [sessions.md](sessions.md#proof-editions-slice-2b) and [pages.md](pages.md#a-tickets-own-page).

There are two kinds of proof pages, and each can have an outside copy:

| Kind | What it is | Made by |
|---|---|---|
| A ticket's own page | One members' page for each ticket: what was done and its proof | `scripts/agentlib/workpage.py`, sent through the run's session grant ([pages.md](pages.md#a-tickets-own-page)) |
| A proof edition | A cut of one session's stored files, for an audience a person picks, with an expiry | a person, from the people's API ([sessions.md](sessions.md#proof-editions-slice-2b)) |
| An outside copy | A read-only copy of either one, off the lab, with an expiry | the edition publisher (`sessions/publisher.py`), when a person asks ([Outside copies](#outside-copies)) |

**The three roles are names for access the store already checks.** The store has no field called Viewer, Can comment or Can steer. It keeps each person's role in the company (`owner`, `member` or `viewer`, [sessions.md](sessions.md)), a page's audience, and an edition's audience. Each role below names the check behind it. The company role `viewer` is not the same as a Viewer of a proof page: a company viewer sees only the title of a members' page in lists, and opening the page answers 404 (`sessions/pages.py` `may_read`).

## What a proof page holds

### A ticket's own page

`workpage.body(ticket, pull, proof)` builds the page. Its proof comes from `scripts/agentlib/proof.py`.

- **One page per ticket.** Its name is `work-<repo>-<number>`, the same every time. It lives in the ticket's own session. Its audience is always `members`, and it names no maker. Sending the same work again answers `duplicate` with no new version. New proof or a changed pull request writes the next version of the same page.
- **What was done** (a note): the pull request's title and summary (the receipt's plain words), and its link, with the merge date or "not merged yet".
- **The work** (a table): the ticket (with its tracker key, such as ticket 12), the pull request, when it merged (to the second, in UTC, or "Not yet"), a one-line summary of the proof, and a fingerprint of this revision of the title, summary and proof.
- **Proof** (a table): one row for each file the run stored. The rows are each before and after pair, the pictures, one loop, a narrated demo, a vertical cut and videos. Each row gives what the file is, what it shows (its caption), its file name, and its checksum. The checksum is all 256 bits, written as sixteen pronounceable words. When the run stored nothing, the widget is a note: "This work stored no pictures or clips."
- **Never on it:** a storage key or a raw id. Words shaped like ids are taken out of titles, captions and summaries (CR-132).
- **Not running yet:** the builder exists, and `tests/test_workpage.py` and `sessions/tests/test_work_page.py` test it. No step calls it after a merge yet.

### A proof edition

A person cuts an edition from one session's stored files (`check_edition`, `create_edition` in `sessions/sessions.py`):

- **Items:** 1 to 20 of the files that session stored. Each item can be a clip (`{from_ms, to_ms}`) or a diff hunk (`{file, from, to}`).
- **Audience:** the roles it is for (`owner`, `member`, or both), and up to 20 named accounts (`subs`). A named account does not have to belong to the company: it gets that edition's routes and nothing else.
- **Expiry:** 30 days unless the person sets another. It can be at most 90 days.
- **A note:** one line, at most 300 characters.
- **Its life:** a draft, then a preview (`GET …/preview?as=` shows exactly what one recipient would see), then sealed. Sealing fixes the edition with `sealed_sha256`, a checksum over its items, audience and expiry. A sealed edition never changes: a new cut gets a new number. `revoke` withdraws it for the whole audience at once.
- **What a recipient reads:** the edition's number, its session (`GS-n`), its note and expiry, and each item's name, kind, size, checksum, clip or hunk, and a link to stream it. A recipient never sees the audience, who made it, or the public link. Only a person who manages the edition sees those (`_edition_view`).
- **The board's proof shelf:** the Lab board and the BRODEC bridge get the metadata of sealed, unexpired editions. They never get an item, an audience or a link ([sessions.md](sessions.md)).

## Who may do what

| | A ticket's own page | A proof edition | An outside copy |
|---|---|---|---|
| **Viewer** | owners, members, the company's ghosts, and the board and bridge | the people in its audience once sealed, plus whoever manages it | anyone holding the link, until it ends |
| **Can comment** | owners and members, VECTOR and the company's ghosts | nobody | nobody |
| **Can steer** | an owner, signed in as themselves, whose comment asks VECTOR | nobody | nobody |

### Viewer

On proof pages, a **Viewer** reads the page and does nothing else.

- **A ticket's own page:** whoever may open a members' page. That is owners, members, and the company's ghosts (`may_read`). The Lab board and the BRODEC bridge read it too, on their own port (8094). A company `viewer` cannot open it: they see its title in lists, and opening it answers 404.
- **A proof edition:** its audience, once it is sealed. That is an owner or member whose role the edition names, or an account it names in `subs` (`edition_access`). The person who cut it and every owner manage it: they also read the draft. A revoked edition answers its audience `410` "This edition was withdrawn", and an expired one answers `410` "This edition has expired". Anyone else gets 404, whether they belong to the company or not.
- **An outside copy:** anyone who has the link, until the link ends ([Outside copies](#outside-copies)).

### Can comment

On proof pages, someone who **Can comment** writes on the page and answers others there. Commenting is not editing ([pages.md](pages.md#who-may-edit)).

- **A ticket's own page:** owners and members who may open it, with the `ghosts:send` scope (`POST /v1/t/{tenant}/pages/{pg_…}/comments`). VECTOR and the company's ghosts comment through their session grant (`/v1/ghost/page/comment`). A comment is on one widget or on the whole page, and starts a thread. Owners and members resolve threads. VECTOR resolves only threads that asked it, and a ghost resolves none. A company `viewer` is refused `403` "a viewer does not comment" (`sessions/pages.py` `add_comment`). How comments work is in [pages.md](pages.md#comments).
- **A proof edition:** nobody. An edition has no comment route. Its routes serve its items and nothing else (`_editions`).
- **An outside copy:** nobody. It is plain HTML with no script and no form.

### Can steer

On proof pages, someone who **Can steer** tells VECTOR what to do from the page, and VECTOR acts on it as that person's direction.

- **A ticket's own page:** an owner, signed in as themselves (a token with the `ghosts:answer` scope; a personal access token never carries it). The owner writes a new comment, not a reply, marked "Ask VECTOR" (`to_vector`). That comment is also the owner's direction to the lead, and policy acts on it (`sessions/sessions.py`, the comments route, and `add_comment`). A member's "Ask VECTOR" never directs. It waits until VECTOR next opens the page, like any member's note. VECTOR and ghosts cannot mark a comment "Ask VECTOR".
- **The work itself is steered on its session, not on its proof page.** Owners and members send a steer to a ghost's work where the company turned steering on. Only an owner can use the direct Steer and Stop ([sessions.md](sessions.md#a-note-to-a-running-ghost), [Direct Steer and Stop](sessions.md#direct-steer-and-stop)). A proof page shows finished work. Once the work has merged, its session has ended, and a steer to it is kept but nothing reads it unless the work starts again.
- **A proof edition:** nobody. A shared link never grants control of anything (`_editions`).
- **An outside copy:** nobody.

**Managing an edition** is not one of the three roles. The person who cut an edition, and every owner, preview it, seal it, revoke it and publish it (`edition_access` answers `manage`; these routes need the `ghosts:share` scope). Only an owner or a member can cut one: a company `viewer` reads only. On a ticket's own page, the page's rights decide who may edit or delete it ([pages.md](pages.md#who-may-edit)).

## Outside copies

An outside copy is a read-only copy for people outside the company. It has an expiry, and it never opens a door into the lab.

- **A published edition.** A manager publishes a sealed edition with `publish {"expires_at"}`. The expiry is at most 30 days away, and never after the edition's own expiry (`publish_edition`). The store picks a random 128-bit path and returns its `public_url` at once. The edition publisher (`sessions/publisher.py`) then copies each item, checked against the seal, to the public bucket, with a static page and a manifest. The page is plain HTML with no script and no form. Its Content-Security-Policy loads only the files beside it, it says `noindex`, and it sends no referrer: it makes no request to the lab. At the expiry, the edition's own expiry, or a revoke, the publisher deletes everything under the path. The bucket's own rule removes any object after 30 days, whatever happens. The link is never written to the log. When the lab is not set up to publish, the answer is `409 not_enabled`.
- **A page shared outside.** This is off until an owner turns it on for the company. An owners' page, or a page with a source that can describe people, never goes outside. The copy is drawn once to plain HTML and SVG (`sessions/sealed.py`): no script, no source, no link back, `noindex`, and a stamp saying it is a frozen copy that reads nothing. Each invitee gets their own link, and the sharer can revoke each one. A link lapses after the company's `lapse_days` (30 by default) when nobody opens it. All of this is in [pages.md](pages.md#sharing).
- **What an outside copy cannot do:** sign anyone in, take a comment, steer anything, or reach back into the lab. A revoke or an expiry removes the copy. A file someone downloaded before then cannot be recalled.
