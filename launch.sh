#!/bin/bash
# Launch Linux Data Recovery Professional (development).
# Uses the project venv if present, otherwise the system Python.
# The application works offline; launching needs no network.
set -e
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
    PYTHON=.venv/bin/python
else
    PYTHON=python3
fi
# Build the scanner if cargo is available and the binary is missing/stale.
if command -v cargo >/dev/null 2>&1; then
    if [ ! -x scanner/target/debug/ldr-scanner ]; then
        echo "Building ldr-scanner (first run)..."
        (cd scanner && cargo build --quiet)
    fi
fi
exec "$PYTHON" -m app.main "$@"
