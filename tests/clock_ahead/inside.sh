#!/usr/bin/env bash
# In the container of suites.sh: one suite, DAYS ahead, on a copy of the
# repository. Dependencies are installed first, with the real clock.
set -u
days="$1"; suite="$2"
export HOME=/tmp/home; mkdir -p "$HOME"
cp -a /src /tmp/w && cd /tmp/w || exit 2
want=(scripts/mcp-requirements.txt)
case "$suite" in tests|copy) want=(broker/requirements.txt scripts/test-requirements.txt "${want[@]}") ;; queue) want+=(mergequeue/requirements.txt) ;; broker) want=(broker/requirements.txt) ;; sessions) want=(sessions/requirements.txt) ;; esac
python -m venv /tmp/v || exit 2
for file in "${want[@]}"; do /tmp/v/bin/pip install -q --disable-pip-version-check --require-hashes --only-binary=:all: -r "$file" || exit 2; done
export PATH="/tmp/v/bin:$PATH"
worst=0
sweep() {
  python tests/clock_ahead/run.py --days "$days" --json /out/found.jsonl --dir "$1" -- "${@:2}"
  case $? in 0) ;; 3) [ "$worst" = 2 ] || worst=3 ;; *) worst=2 ;; esac
}
case "$suite" in
  tests) sweep tests bash tests/run_suite.sh tests ;;
  lead) sweep lead/tests bash tests/run_suite.sh lead/tests ;;
  queue) sweep mergequeue/tests bash tests/run_suite.sh mergequeue/tests ;;
  broker) sweep broker/tests python -m unittest discover -s broker/tests -v ;;
  sessions) export SESSIONS_TEST_DSN="host=127.0.0.1 port=5432 user=postgres password=x dbname=postgres"
            sweep sessions/tests python -m unittest discover -s sessions/tests -v ;;
  copy) python tests/make_copy.py /tmp/copy >/dev/null && cp -r tests/clock_ahead /tmp/copy/tests/ && cd /tmp/copy || exit 2
        sweep tests bash tests/run_suite.sh tests; sweep lead/tests bash tests/run_suite.sh lead/tests ;;
  *) echo "no such suite: $suite" >&2; exit 2 ;;
esac
exit "$worst"
