---
name: Review experiments
when: daily 10:45,16:45
skip_unchanged: true
tools: [github-read]
kind: experiments
may_file: 0
ghost_role: analyst
model: gateway
---
Replay proposed review rules against earlier changes in Example Labs' repositories.

## Experiment

```json
{"target":"prompts/review.md","find":"","replace":"For a refactor that replaces an interface or implementation, trace the affected callers and normal entry points. Request changes if the diff starts a migration but leaves a caller on the old path where the ticket requires the new one. Cite the remaining caller and the behavior it misses. Preserve compatibility paths the ticket requires.","set":"capability","should":"Catch a half-finished refactor that leaves a required caller on the old path while continuing to approve complete migrations."}
```
