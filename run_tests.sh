#!/bin/bash
# Run the tests on the invisible desktop. Examples:
#   ./run_tests.sh                          everything
#   ./run_tests.sh tests.test_extension     one file
cd "$(dirname "$0")" || exit 1
args=("$@"); [ $# -eq 0 ] && args=(discover -s tests -t .)
exec python3 -W "ignore::DeprecationWarning:gi.events" -m unittest "${args[@]}"
