#!/bin/sh
# Run from a fresh checkout. The result directory belongs to the caller.
set -eu
cd "$(dirname "$0")"
mode=
report=
for option in "$@"; do
    case "$option" in
        --legacy) mode=--legacy ;;
        --contributions) report=--contributions ;;
        *) echo "Usage: public189.sh [--legacy] [--contributions]" >&2; exit 2 ;;
    esac
done
work=$(mktemp -d)
work=$(cd "$work" && pwd -P)
printf 'Replay directory %s\n' "$work"
export TIMMY_SCB_SOURCE="$work/scb"
unset TIMMY_SCB_CLARIFICATIONS TIMMY_SCB_PILOT_NATIVE TIMMY_SCB_IMAGE TIMMY_CLIENT
mkdir -p "$TIMMY_SCB_SOURCE/upstream"
python3 -m venv "$TIMMY_SCB_SOURCE/.venv"
PATH="$TIMMY_SCB_SOURCE/.venv/bin:$PATH"
export PATH
python3 -m pip install --disable-pip-version-check pyyaml==6.0.3 ruff==0.15.20

revision=$(python3 -B -c 'import slop; print(slop.REVISION)')
curl -fsSL --retry 3 "https://codeload.github.com/gabeorlanski/scb-problems/tar.gz/$revision" \
    -o "$TIMMY_SCB_SOURCE/upstream.tgz"
python3 -B - <<'PY'
import hashlib
import slop

with (slop.SOURCE / "upstream.tgz").open("rb") as stream:
    if hashlib.file_digest(stream, "sha256").hexdigest() != slop.ARCHIVE_SHA256:
        raise SystemExit("Unexpected SlopCodeBench archive")
PY
tar -xzf "$TIMMY_SCB_SOURCE/upstream.tgz" --strip-components=1 -C "$TIMMY_SCB_SOURCE/upstream"
docker build -f Dockerfile --target full -t timmy-scb-diagnostic:20261217 .
docker build -f Dockerfile --target dynamic -t timmy-scb-dynamic:20261217 .
python3 -B gate_replay.py --register-public ${mode:+"$mode"} --plan "$work/plan.json" --jobs 4
python3 -B gate_replay.py --plan "$work/plan.json" --output "$work/results" --capture-only
python3 -B public189.py --summarize "$work/results" ${report:+"$report"}
python3 -B public189.py --jobs 4 --compare-groups
