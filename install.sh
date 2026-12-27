#!/bin/sh
# Installs memlocker and sets it up: one command for macOS and Linux.
#   curl -LsSf https://raw.githubusercontent.com/justinmeskan/memlocker/main/install.sh | sh
# or, from a copy of this folder, ./install.sh. Options are passed on to `memlocker setup`.
set -eu

# A zip and not git+https, because a new Mac has no git.
SOURCE="memlocker @ https://github.com/justinmeskan/memlocker/archive/refs/heads/main.zip"
folder=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ -f "$folder/pyproject.toml" ] && [ -d "$folder/src/memlocker" ]; then
    SOURCE=$folder
fi

PATH="$HOME/.local/bin:$PATH"
if ! command -v uv > /dev/null; then
    echo "Installing uv, which brings its own Python (https://docs.astral.sh/uv)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi

echo "Installing memlocker..."
uv tool install --quiet --reinstall-package memlocker --python-preference managed "$SOURCE"
uv tool update-shell > /dev/null 2>&1 || true

memlocker="$(uv tool dir --bin)/memlocker"
# When this script is piped into sh, the questions must still reach the keyboard.
if [ -t 0 ] || ! (: < /dev/tty) 2> /dev/null; then
    exec "$memlocker" setup "$@"
fi
exec "$memlocker" setup "$@" < /dev/tty
