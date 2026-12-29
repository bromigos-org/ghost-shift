#!/usr/bin/env bash
# Every suite with the clock set forward, in containers (docs/clock-ahead.md):
#
#   tests/clock_ahead/suites.sh DAYS OUT [SUITE...]
#
# SUITE: queue lead tests broker copy sessions (all of them by default). OUT
# gets one log a suite and found.jsonl, one line a suite directory. Exit 0:
# no test fails for its date alone; 3: some do; 2: a suite could not be run.
# The same on the workstation and in .github/workflows/clock-ahead.yml. It
# needs docker and nothing else; nothing here reads a credential.
set -uo pipefail
days="${1:?days ahead}"; out="${2:?an output directory}"; shift 2
suites=("$@"); [ ${#suites[@]} -gt 0 ] || suites=(queue lead tests broker copy sessions)
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; root="$(cd "$here/../.." && pwd)"
mkdir -p "$out"; out="$(cd "$out" && pwd)"; rm -f "$out/found.jsonl"
tag="clock-ahead-$$"; worst=0
trap 'docker rm -f "$tag-db" "$tag-run" >/dev/null 2>&1; docker rmi "$tag" "$tag-db" >/dev/null 2>&1' EXIT
docker build -q -t "$tag" -f "$here/Dockerfile" "$here" >/dev/null || exit 2
for suite in "${suites[@]}"; do
  net=()
  if [ "$suite" = sessions ]; then
    # The store asks its database for the time, so the database is ahead too.
    docker build -q -t "$tag-db" -f "$here/db.Dockerfile" "$here" >/dev/null || exit 2
    docker run -d --rm --name "$tag-db" --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD=x -e DAYS="$days" "$tag-db" bash -c \
      'export LD_PRELOAD=/usr/local/lib/libahead.so CLOCK_AHEAD=$((DAYS * 86400)); exec docker-entrypoint.sh postgres' >/dev/null || exit 2
    for _ in $(seq 1 60); do docker exec "$tag-db" pg_isready -q -h 127.0.0.1 && break; sleep 1; done
    net=(--network "container:$tag-db")
  fi
  docker run --rm --name "$tag-run" --cpus "${CLOCK_CPUS:-8}" --memory "${CLOCK_MEMORY:-12g}" --user "$(id -u):$(id -g)" --tmpfs /tmp:exec,size=10g "${net[@]}" \
    -v "$root:/src:ro" -v "$out:/out" "$tag" bash /src/tests/clock_ahead/inside.sh "$days" "$suite" > "$out/$days-$suite.log" 2>&1
  code=$?
  grep -E "days ahead|^  (DATE|fails now too|ahead\.c breaks it|passes by itself|not sorted):" "$out/$days-$suite.log" || { echo "$suite could not be run $days days ahead (exit $code):"; tail -15 "$out/$days-$suite.log"; }
  case "$code" in 0) ;; 3) [ "$worst" = 2 ] || worst=3 ;; *) worst=2 ;; esac
  docker rm -f "$tag-db" >/dev/null 2>&1
done
exit "$worst"
