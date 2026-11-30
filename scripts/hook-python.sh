#!/usr/bin/env bash
# Print the Python the pre-push hook runs the Python tools with.
#
# Order: this checkout's .venv, then the main checkout's .venv (used by a linked
# worktree without its own), then python3 on PATH. The first one found must
# import aioesphomeapi; otherwise this fails rather than trying the next, so a
# stale .venv is reported instead of silently bypassed.
#
# Usage:
#   bash scripts/hook-python.sh      # prints the interpreter path on stdout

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
        echo "No Python with aioesphomeapi for the pre-push Python checks (tried: ${python:-none})."
        case "$python" in
            */.venv/bin/python)
                echo "Rebuild $(dirname "$(dirname "$python")") as described in docs/developers/contributing.md (\"Clone and set up\")." ;;
            *)
                echo "Build the .venv described in docs/developers/contributing.md (\"Clone and set up\") in $main_root." ;;
        esac
    } >&2
    exit 1
fi

echo "$python"
