#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ACTION="${1:-install}"
if [[ $# -gt 0 ]]; then shift; fi

if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Python 3.9+ is required. Install python3 with your Linux package manager, then rerun this script.' >&2
    exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "Python 3.9+ is required")'

case "$ACTION" in
    install)
        exec python3 "$PROJECT_DIR/scripts/install.py" "$@"
        ;;
    run)
        exec python3 "$PROJECT_DIR/app/manager.py" "$@"
        ;;
    test)
        exec python3 -m unittest discover -s "$PROJECT_DIR/tests" -v "$@"
        ;;
    status|stop)
        exec python3 "$PROJECT_DIR/app/manager.py" "--$ACTION" "$@"
        ;;
    --help|-h|help)
        printf '%s\n' \
            'Usage: ./setup.sh [install|run|test|status|stop] [options]' \
            '  ./setup.sh                   Install for this user and open the app' \
            '  ./setup.sh install --no-start  Install without launching' \
            '  ./setup.sh run --no-open       Run from source without a browser' \
            '  ./setup.sh test                Run isolated tests (no OpenCode required)' \
            '  ./setup.sh status              Print the running app URL' \
            '  ./setup.sh stop                Stop the running app'
        ;;
    *)
        printf 'Unknown command: %s\nRun ./setup.sh --help for usage.\n' "$ACTION" >&2
        exit 2
        ;;
esac
