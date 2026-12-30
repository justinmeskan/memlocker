#!/bin/sh
# Installs memlocker and sets it up: one command for macOS and Linux.
#   curl -LsSf https://raw.githubusercontent.com/justinmeskan/memlocker/main/install.sh | sh
# or, from a copy of this folder, ./install.sh. Options are passed on to `memlocker setup`,
# except --phone and --no-phone, which answer the question about your phone in advance.
set -eu

# A zip and not git+https, because a new Mac has no git.
ZIP=${MEMLOCKER_ZIP:-https://github.com/justinmeskan/memlocker/archive/refs/heads/main.zip}
SOURCE="memlocker @ $ZIP"
REMOTE="memlocker-remote @ $ZIP#subdirectory=remote"
folder=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ -f "$folder/pyproject.toml" ] && [ -d "$folder/src/memlocker" ]; then
    SOURCE=$folder
    REMOTE=$folder/remote
fi

phone=ask
for option do
    shift
    case $option in
        --phone) phone=yes ;;
        --no-phone) phone=no ;;
        --yes) [ "$phone" != ask ] || phone=no; set -- "$@" "$option" ;;
        *) set -- "$@" "$option" ;;
    esac
done

PATH="$HOME/.local/bin:$PATH"
if ! command -v uv > /dev/null; then
    echo "Installing uv, which brings its own Python (https://docs.astral.sh/uv)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi

echo "Installing memlocker..."
uv tool install --quiet --reinstall-package memlocker --python-preference managed "$SOURCE"
uv tool update-shell > /dev/null 2>&1 || true

# When this script is piped into sh, the questions must still reach the keyboard.
if [ ! -t 0 ] && (: < /dev/tty) 2> /dev/null; then
    exec < /dev/tty
fi
bin=$(uv tool dir --bin)
"$bin/memlocker" setup "$@"

if [ "$phone" = ask ] && [ -t 0 ]; then
    printf '\nUse these memories from Claude on your phone too? (new, experimental) [y/N] '
    read -r answer || answer=
    case $answer in [Yy]*) phone=yes ;; esac
fi
if [ "$phone" = yes ]; then
    echo "Installing the phone part..."
    # Naming memlocker's source here means it can never come from anywhere else.
    uv tool install --quiet --reinstall-package memlocker --reinstall-package memlocker-remote \
        --python-preference managed --with "$SOURCE" "$REMOTE"
    exec "$bin/memlocker-remote" setup
fi
