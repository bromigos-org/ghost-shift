#!/usr/bin/env bash
# One unit-test suite as CI runs it: `tests/run_suite.sh <dir>`.
#
# Since 2026-12-02 the suite has crashed now and then with exit 139 (a
# segmentation fault in the interpreter) on CI's runners, in a different test
# each time, and passed when run again. Two things until the cause is known:
#   - faulthandler is on, so a crash prints every thread's Python stack to
#     the log: where it happened, instead of a bare "Segmentation fault";
#   - a crash, and only a crash, runs the suite once more, and the job's
#     summary and a warning say so. A failed test (exit 1) is never retried.
#
# Since 2026-12-10 the suite's modules are spread over a few worker processes
# on the runner (tests/run_suite.py; SUITE_WORKERS sets how many): the same
# tests as `python3 -m unittest discover -s <dir> -v`, in a quarter of the time.
# One suite took 21 minutes on another business's runners and the copy job's two passed
# its 25-minute limit there.
set -uo pipefail
# The lab forge's runners set this for each job's checkout. No test may see it: one that
# plays a run on the forge would ask the real forge, and fail there alone (2026-12-22).
unset FORGE_INTERNAL_URL
dir="${1:?a test directory}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 -VV
run() { python3 -X faulthandler "$here/run_suite.py" "$dir"; }
run
code=$?
if [ "$code" -eq 139 ]; then
  echo "::warning::The suite in ${dir} crashed (exit 139, a segmentation fault; the stacks are above). Running it once more."
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    printf '%s\n' "**The suite in \`${dir}\` crashed (exit 139, a segmentation fault) and was run once more.** Its stacks are in the log, above the second run. A second crash fails the job." >> "$GITHUB_STEP_SUMMARY"
  fi
  run
  code=$?
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    printf '%s\n' "The second run ended with exit ${code}." >> "$GITHUB_STEP_SUMMARY"
  fi
fi
exit "$code"
