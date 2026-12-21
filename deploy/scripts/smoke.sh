#!/bin/sh
# Controlled synthetic local smoke; no account token or public ticket issuer.
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "${PYTHON:-python}" "$SCRIPT_DIR/local_smoke.py"
