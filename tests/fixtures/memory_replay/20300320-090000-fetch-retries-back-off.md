# 20300320-090000 — A failed fetch backs off, doubling from 5 seconds to at most 10 minutes
Status: accepted (the maintainer, 2030-03-20)
Applies to: paths engine/fetch/**

Supersedes: 20300110-090000

[c1] A fixed wait hammered a host that was already down. A failed fetch now waits 5 seconds, then doubles the wait each time, up to 10 minutes, at most 8 attempts.
