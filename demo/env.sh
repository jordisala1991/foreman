# Sourced by setup.sh and run.sh (needs $run): the demo's registry, and the gh stand-in first on PATH, so no call of the
# demo's backlog reaches github.com. It stops when `gh` is not the wrapper: the next commands would reach the real GitHub.
export FOREMAN_REGISTRY="$run/registry.json"
export PATH="$run/bin:$PATH"
[ "$(command -v gh)" = "$run/bin/gh" ] || { echo "demo: command -v gh is not $run/bin/gh: stop, the next commands would reach the real GitHub" >&2; exit 1; }
