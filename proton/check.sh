#!/bin/bash
# PYTHON should point at a disposable environment with both locked dependency sets.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin=${PYTHON:-.venv/bin/python}
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
PYTHON=$("$python_bin" -c "import sys; print(sys.executable)") proton/build.sh | tee "$stage/build.log"
wheel=$(tail -n 1 "$stage/build.log")
"$python_bin" -m pip install --disable-pip-version-check --no-index --no-deps --target "$stage" "$wheel"
"$python_bin" proton/compare.py --candidate "$stage"
PYTHONPATH="$stage" "$python_bin" -s -B - <<'PY'
from pathlib import Path
import os
import unittest
from protonlite import _blood

if not _blood.available() or not Path(_blood.__file__).resolve().is_relative_to(Path(os.environ["PYTHONPATH"]).resolve()):
    raise SystemExit("Wrong staged SDK")
suite = unittest.defaultTestLoader.discover("tests", pattern="test_native*.py")
suite.addTests(unittest.defaultTestLoader.discover("tests", pattern="test_workflows_native.py"))
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.wasSuccessful() or result.skipped or not result.testsRun:
    raise SystemExit(1)
PY
