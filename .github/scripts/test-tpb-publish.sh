#!/usr/bin/env bash
# Exercise publication control flow with fake clients. No registry or API calls.
set -euo pipefail
scratch=$(mktemp -d)
trap 'rm -f "$scratch/log" "$scratch/output"; rmdir "$scratch"' EXIT
export GITHUB_OUTPUT="$scratch/output" GITHUB_SHA=abc GITHUB_REPOSITORY=example/test
export IMAGE=fixture HEAD_SHA=abc PULL_RESULT=missing
export CALLS="$scratch/log"
docker() {
    echo "$*" >> "$CALLS"
    case "$1" in
        pull)
            case "$PULL_RESULT" in
                missing) echo 'manifest unknown'; return 1 ;;
                denied) echo 'permission denied'; return 1 ;;
            esac ;;
        image) echo abc ;;
    esac
}
gh() { echo "$HEAD_SHA"; }
export -f docker gh
publish() {
    : > "$CALLS"
    : > "$GITHUB_OUTPUT"
    bash .github/scripts/tpb-publish.sh
}
publish
grep -Fxq 'push fixture:sha-abc' "$CALLS"
grep -Fxq 'push fixture:dev' "$CALLS"
grep -Fxq 'promoted=true' "$GITHUB_OUTPUT"
HEAD_SHA=newer publish
if grep -q ':dev' "$CALLS" || [[ -s "$GITHUB_OUTPUT" ]]; then exit 1; fi
PULL_RESULT=exists publish
if grep -Fxq 'push fixture:sha-abc' "$CALLS"; then exit 1; fi
grep -Fxq 'push fixture:dev' "$CALLS"
if PULL_RESULT=denied publish 2>/dev/null || grep -q 'push ' "$CALLS"; then exit 1; fi
echo 'Publication checks passed'
