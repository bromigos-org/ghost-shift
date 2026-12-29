---
name: Goals page
purpose: "Keeps the pinned Dossier \"Goals\": this quarter's objectives and their checks, a draft not measured yet"
category: keeper
when: daily 06:30
# The goals file only: no tracker, no repositories' snapshot, and no other job's digests.
tools: [goals-read]
control_digests: [own]
may_file: 0
visibility: private
ghost_role: scribe
# Its own page (pages/goals-page.json): the objectives' table and the note are fixed in the file; the model writes neither.
page: true
# The lab's model.
model: local
---
The pinned Goals Dossier uses the fixed note and table in its page file.

The digest's sole source is `_goals.json`. The digest has two lines:

- The quarter, the goals file's status (draft or approved), and the objective count. If the goals file is unavailable, this line states that it is unavailable.
- "No objective is measured on the Goals page yet."
