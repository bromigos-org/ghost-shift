# The lab's Postgres version with ahead.c, so the store's own now() is ahead too.
FROM python:3.13-bookworm AS ahead
COPY ahead.c /tmp/ahead.c
RUN gcc -O2 -Wall -Werror -shared -fPIC -o /libahead.so /tmp/ahead.c -ldl
FROM postgres:17-bookworm
COPY --from=ahead /libahead.so /usr/local/lib/libahead.so
