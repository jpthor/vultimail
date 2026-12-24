#!/bin/bash
# Python orchestrates the comparisons. The three servers are separate native processes.
set -euo pipefail
cd "$(dirname "$0")/.."
export VULTIMAIL_OWNER_BIN="${VULTIMAIL_OWNER_BIN:-$PWD/proton/build/vultimail-owner}"
export VULTIDAV_BLOOD_BIN="${VULTIDAV_BLOOD_BIN:-$PWD/dav-blood/davpilot}"
export VULTIMAIL_BLOOD_BIN="${VULTIMAIL_BLOOD_BIN:-$PWD/blood/vultimail}"
"${DAV_PYTHON:-.venv/bin/python}" -B - <<'PY'
import unittest

suite = unittest.TestSuite()
for file in ("test_blood_stack.py", "test_owner_blood.py", "test_dav_blood.py"):
    suite.addTests(unittest.defaultTestLoader.discover("tests", pattern=file))
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful() or result.skipped or not result.testsRun:
    raise SystemExit(1)
PY
