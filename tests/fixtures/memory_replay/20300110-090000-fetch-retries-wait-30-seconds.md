# 20300110-090000 — A failed fetch retries after a fixed 30 seconds
Status: superseded by 20300320-090000 (the maintainer, 2030-03-20)
Applies to: paths engine/fetch/**

[c1] A failed fetch waits 30 seconds and tries again, at most 5 times. The wait never changes.
