#!/bin/sh
# Writes the `gh` wrapper of the stand-in: `sh ghstandin.sh BIN_DIR STATE_FILE` (STATE_FILE absolute) makes BIN_DIR/gh,
# which runs tests/ghstandin.py on STATE_FILE. Put BIN_DIR first on PATH: no `gh` call then reaches github.com.
# The one place the wrapper's text lives: the verify recipe, the demo and the stand-in's test all call this script.
set -eu
w=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$1"
printf '#!/bin/sh\nPYTHONPATH=%s/plugins/foreman exec uv run --project %s python %s/tests/ghstandin.py %s "$@"\n' "$w" "$w" "$w" "$2" > "$1/gh"
chmod +x "$1/gh"
