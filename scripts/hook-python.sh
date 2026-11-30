#!/usr/bin/env bash
# Print the Python the pre-push hook runs the tests with.
#
# Order: this checkout's .venv, then the main checkout's .venv (a linked
# worktree shares it), then python3 on PATH. The first one found must import
# aioesphomeapi; otherwise this fails rather than trying the next, so a stale
# .venv is reported instead of silently bypassed.
set -euo pipefail

root="$(git rev-parse --show-toplevel)"
main_root="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")"

python=""
for candidate in "$root/.venv/bin/python" "$main_root/.venv/bin/python"; do
    if [ -x "$candidate" ]; then
        python="$candidate"
        break
    fi
done
if [ -z "$python" ]; then
    python="$(command -v python3 || true)"
fi

if [ -z "$python" ] || ! "$python" -c "import aioesphomeapi" >/dev/null 2>&1; then
    {
        echo "No Python with aioesphomeapi for the tests (tried: ${python:-none})."
        echo "Build the .venv described in docs/developers/contributing.md in $main_root."
    } >&2
    exit 1
fi

echo "$python"
