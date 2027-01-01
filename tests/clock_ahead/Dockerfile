# The test suites with the clock set forward (tests/clock_ahead/run.py; docs/clock-ahead.md).
# ahead.c moves the time of day of every process in the container, children included.
FROM python:3.13-bookworm
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends git jq nodejs openssl ripgrep zsh >/dev/null \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*' && git config --system user.name tests && git config --system user.email tests@example.invalid
COPY ahead.c /tmp/ahead.c
RUN gcc -O2 -Wall -Werror -shared -fPIC -o /usr/local/lib/libahead.so /tmp/ahead.c -ldl
WORKDIR /src
