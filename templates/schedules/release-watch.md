---
name: Release watch
purpose: New releases of the tools we depend on
category: watcher
# Cadence: releases land on weekdays; one look each morning.
when: weekdays 07:50
tools: [web]
may_file: 0
model: local
citations: true
---
Look for new releases of the languages, frameworks and services our repositories depend on since the last run. For each: the version, what changed that could break us or help us, and its source. Say plainly when nothing relevant was released. Under 300 words.
