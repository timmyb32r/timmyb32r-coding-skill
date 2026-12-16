#!/bin/sh
# Usage: TRY01_MAX_USED=80 sh benchmark/try01/repeat.sh
set -eu
umask 077
: "${TRY01_MAX_USED:?Set the maximum weekly usage percentage before running}"
case "$TRY01_MAX_USED" in
    *[!0-9]*|0) echo "Expected a percentage 1-100" >&2; exit 2 ;;
esac
test "$TRY01_MAX_USED" -le 100 || exit 2
if [ "$#" -gt 0 ]; then
    experiment=$(cd "$1" && pwd -P)
else
    experiment=$(mktemp -d)
fi
cd "$(dirname "$0")"
echo "Private run directory: $experiment"
python3 -IB run.py "$experiment" prepare
python3 -IB run.py "$experiment" preflight
for stage in pilot first handoff grade review pairs reverse report; do
    echo "Stage $stage"
    python3 -IB run.py "$experiment" "$stage"
done
echo "Local report: $experiment/report"
