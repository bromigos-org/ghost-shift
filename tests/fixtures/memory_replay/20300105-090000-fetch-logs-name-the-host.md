# 20300105-090000 — A failed fetch is logged with its host and status code
Status: accepted (the maintainer, 2030-01-05)
Applies to: paths engine/fetch/**

[c1] Every failed fetch writes one log line: the host, the status code and the attempt number. Never the body.
