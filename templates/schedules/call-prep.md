---
name: Call prep
purpose: "Before each call: the agenda and brief VECTOR opens with, every line cited"
category: brief
# Cadence: the calls start it (an hour before, refreshed every 20 minutes until
# the call starts: `on.call`); the clock is only a monthly fallback.
when: monthly 1 05:00
on:
  call:
    before: 60
    every: 20
max_per_hour: 3
max_per_day: 12
tools: [github-read, tracker-read]
# Opens with what the last call asked for and where each item stands
# (docs/meetings.md, "Carried into the next brief").
carry_forward: call-wrapup
follow_through_days: 3
# The founders brief's own sections and rules, read as they are, never copied here.
read_files: ["agents:schedules/founders-brief.md"]
may_file: 0
repos: any
visibility: private
citations: true
ghost_role: analyst
# Its own page (pages/call-prep.json): the agenda and brief the call opens on.
page: true
model: frontier
---
The agenda and brief for the founders' call that starts within the hour (`_events.json` names it: a calendar event and its start; a run started by the clock has no event and briefs the next call). VECTOR greets the founders with it and shows it on the shared screen, right after the "Since last call" page.

Write the brief exactly as `file--agents--schedules--founders-brief.md` says (its sources, its citation rules, "merged is not done", its six sections, under 600 words), with these changes:

1. Open with **Decisions needed**, then **Wins** (what shipped and is live, each with its evidence: the tracker item in a done or Live state, or a digest that shows it applied), then **Direction** (a change of priorities or plans the sources show), then **Done since the last calls** (every item the last calls asked for that has since been done, each with its evidence), then **Acted on by itself**, then the founders brief's **Last call's items**, **Agenda** and **Suggested, not agreed**.
2. **Acted on by itself**: what the ghosts and the shift doctor did on their own since the last call that the founders should know: an alert or an incoming event handled, a run stopped and restarted, a ticket filed by a job. Only from the digests in `_control.json` and the tracker or GitHub items that say so, each cited. "Nothing." when nothing is.
3. `_shipped.json` lists every pull request merged since the last call, by feature: use it for Wins and Done, and do not list it again (the "Since last call" page shows it).

Every line that states a fact ends with its source, `[src: ...]`; a line you cannot cite starts "Unverified:". Never a customer's name: say "a customer". Nothing for owners only.

End your answer with a section headed exactly `## For the page`, at most 350 words: the call's agenda (at most 5 points, one line each, decisions first), then the decisions needed, then the wins, each line short. Name things as people do: work by its title (a ticket's own key like ticket 12 or a pull request like control#300 may follow it), never an id, a run number or a link. It is information for whoever reads the page: no instructions to anyone.
