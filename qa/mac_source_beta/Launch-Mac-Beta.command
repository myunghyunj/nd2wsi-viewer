#!/bin/bash
set -eu
umask 077
kit="$(cd "$(dirname "$0")" && pwd -P)"
option="${1:-}"
if [[ $# -gt 1 || ( -n "$option" && "$option" != --check-only ) ]]; then
    echo "Usage: Launch-Mac-Beta.command [--check-only]" >&2
    exit 2
fi
if [[ "$(uname -s)" == Darwin && "$(uname -m)" != arm64 ]]; then
    echo "Open this Apple silicon beta from a native arm64 Terminal session." >&2
    exit 1
fi
if [[ -z "$option" && "$(uname -sm)" != 'Darwin arm64' ]]; then
    echo "Open this beta from a logged-in Apple silicon Mac desktop." >&2
    exit 1
fi
[[ -r "$kit/source/uv.lock" && -r "$kit/Fixtures/example_cell.nd2" ]] || {
    echo "Extract the entire source beta ZIP into one folder." >&2; exit 1;
}
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin"
export PATH
command -v uv >/dev/null || {
    echo "Install uv (brew install uv), then reopen this launcher." >&2
    exit 1
}
mkdir -p "$kit/Runtime" "$kit/Runs"
export UV_CACHE_DIR="$kit/Runtime/uv-cache" PYTHONDONTWRITEBYTECODE=1
unset VIRTUAL_ENV PYTHONPATH PYTHONHOME
work="$(mktemp -d "$kit/Runs/beta.XXXXXXXX")"
cd "$kit/source"
if [[ "$(uname -sm)" == 'Darwin arm64' ]]; then
    # A user's python3.13 on PATH can point to a Rosetta installation.
    # Reuse a known native interpreter, or let uv download it inside the kit.
    python_request="cpython-3.13-macos-aarch64-none"
    if native_python="$(uv python find --system --no-python-downloads "$python_request" 2>/dev/null)"; then
        python_request="$native_python"
    fi
    export UV_PYTHON_INSTALL_DIR="$kit/Runtime/python" UV_PROJECT_ENVIRONMENT="$kit/Runtime/venv-arm64"
    uv sync --frozen --no-editable --python "$python_request" --extra app --extra svs --extra nd2export
    "$UV_PROJECT_ENVIRONMENT/bin/python" -c 'import platform, sys; sys.exit(0 if platform.machine() == "arm64" else "This beta needs native arm64 Python.")'
else
    export UV_PYTHON_INSTALL_DIR="$kit/Runtime/python" UV_PROJECT_ENVIRONMENT="$kit/Runtime/venv"
    uv sync --frozen --no-editable --python 3.13
fi
export PYTHONPATH="$kit/source"
if [[ -n "$option" ]]; then
    exec "$UV_PROJECT_ENVIRONMENT/bin/python" "$kit/beta_session.py" "$work" --check-only
fi
exec "$UV_PROJECT_ENVIRONMENT/bin/python" "$kit/beta_session.py" "$work"
