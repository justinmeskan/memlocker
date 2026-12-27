#!/usr/bin/env bash
# Proves that the Python and the Kotlin vault understand each other.
#   interop.sh            exchange records in both directions
#   interop.sh fixture    also rewrite the fixture that the Kotlin unit tests read
set -euo pipefail
cd "$(dirname "$0")"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export MEMLOCKER_HOME="$work/home" MEMLOCKER_PASSPHRASE="correct horse battery staple"
memlocker() { uv run --quiet --project .. memlocker "$@"; }

memlocker init > /dev/null
if [ "${1:-}" = fixture ]; then
    memlocker add "Fixture from Python: café 東京 ☕" --space work --tag one --tag two --pin
    target=core/src/test/resources/vault
    rm -rf "$target" && mkdir -p "$target"
    memlocker sync "$target"
    rm -rf "$MEMLOCKER_HOME"
    memlocker init > /dev/null
fi

mkdir "$work/shared"
memlocker add "edit me" > /dev/null
memlocker add "delete me" > /dev/null
memlocker sync "$work/shared"
MEMLOCKER_INTEROP="$work/shared" ${GRADLE:-./gradlew} --quiet :core:test --tests '*live exchange*'
memlocker sync
memlocker list | tee "$work/result"

grep -qF 'edited in Kotlin 🔑 / "quoted"' "$work/result"
grep -qF '[home, #k, pinned]' "$work/result"
grep -qF 'born in Kotlin' "$work/result"
if grep -q 'delete me' "$work/result"; then
    echo "A deletion did not arrive." >&2
    exit 1
fi
echo "Python and Kotlin agree."
