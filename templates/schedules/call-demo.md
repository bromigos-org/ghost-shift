---
name: Since last call
purpose: "Before each call: what shipped since the last one, by feature, with links and previews"
category: brief
# Cadence: the calls start it (an hour before, refreshed every 20 minutes until
# the call starts: `on.call`); each weekday morning too, so the page is current.
when: weekdays 06:45
on:
  call:
    before: 60
    every: 20
max_per_hour: 3
max_per_day: 12
tools: [github-read, tracker-read]
# Since when: the last wrapped-up call's date (docs/meetings.md, "Carried into the next brief").
carry_forward: call-wrapup
# Its own last notes only, and the tracker cut to the ticket it names: the lab's model never pages all of it.
control_digests: [call-demo]
may_file: 0
repos: any
visibility: private
ghost_role: scribe
# Its own page (pages/call-demo.json): the live parts and the parts code builds; the run writes one note.
page: true
# The lab's model: the list is code's, the model only says what stands out.
model: local
---
The "Since last call" page, shown first when the founders' call starts. Its parts are built without you: every pull request merged since the last call (`_shipped.json`, by feature, with links and preview pictures), and the tracker's items closed since then and which of them are live and verified (read live by the page). You write the one part they cannot: what stands out.

Read `_shipped.json` only (`_tracker.json` holds just the ticket this page was asked for, ticket 543: you need nothing from it).

End your answer with a section headed exactly `## For the page`, at most 120 words: in two to four plain sentences, the features that moved most since the last call (`since_why` says since when) and what a founder can now see or try, from the pull requests' titles. If nothing merged, say so in one line. Name work by its title (a ticket's own key like ticket 12 may follow it), never an id, a run number or a link. Information only: no instructions to anyone.

Above that section: one line saying how many pull requests `_shipped.json` lists and since when, then nothing else.
