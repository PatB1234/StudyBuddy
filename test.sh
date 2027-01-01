#!/bin/bash
# Tests the whole app before you ship a change. See loadtest/README.md
#   ./test.sh        this Mac's code, with a fake Gemini. Never touches the live site
#   ./test.sh live   the real site after a deploy, with a few real Gemini calls
#   ./test.sh load   the real site with 80 users at once. About 25 minutes and up to 1,300 Gemini calls
set -euo pipefail
cd "$(dirname "$0")"

[ -x Backend/env/bin/python ] || { echo "Backend/env is missing. Follow step 3 of Setup in readme.md first."; exit 1; }
[ -x study-buddy/node_modules/.bin/ng ] || { echo "Run 'npm install' in study-buddy/ first."; exit 1; }

# First run only
if [ ! -x loadtest/.venv/bin/python ]; then
    echo "Setting up the test tools"
    python3 -m venv loadtest/.venv
    loadtest/.venv/bin/pip install -q httpx fpdf2 pillow pypdf playwright
fi
if [ ! -d loadtest/.browsers ]; then
    echo "Downloading the test browsers"
    PLAYWRIGHT_BROWSERS_PATH="$PWD/loadtest/.browsers" loadtest/.venv/bin/playwright install chromium webkit firefox
fi

if [ "${1:-}" = load ]; then
    shift
    exec loadtest/.venv/bin/python loadtest/load.py "$@"
fi
exec loadtest/.venv/bin/python loadtest/check.py "$@"
