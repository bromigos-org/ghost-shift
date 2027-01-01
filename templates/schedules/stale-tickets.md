---
name: Stale tickets
purpose: Lists the tickets nobody touched in 14 days
category: keeper
# Cadence: tickets go stale over weeks; once a week is enough.
when: mon 09:05
tools: [github-read]
may_file: 0
model: local
skip_unchanged: true
---
List the open issues and pull requests nobody touched in 14 days, one table per repository: the item, who opened it, when it last moved, and one line on what would unstick it (an owner, a decision, a close). End with the three that matter most. Never close or relabel anything. Under 300 words.
