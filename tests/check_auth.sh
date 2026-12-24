#!/bin/bash
# Only the mock-linked owner is executable in the integration suite.
set -euo pipefail
cd "$(dirname "$0")/.."
proton/transport/build.sh --mock --check
proton/transport/build.sh
export VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock"
export VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot"
export VULTIMAIL_BLOOD_BIN="${VULTIMAIL_BLOOD_BIN:-$PWD/blood/vultimail}"
"${DAV_PYTHON:-.venv/bin/python}" -B - <<'PY'
import unittest

suite = unittest.defaultTestLoader.discover("tests", pattern="test_authenticated*.py")
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful() or result.skipped or not result.testsRun:
    raise SystemExit(1)
PY
