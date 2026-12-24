#!/bin/bash
# Build only the synthetic stack. No Python, installer, configuration or session needed.
set -euo pipefail
cd "$(dirname "$0")/.."
export BLOOD_CPU=generic
proton/native.sh
tests/verify_worker.sh
(cd blood && blood check && blood test --release && blood build --release -o vultimail)
(cd dav-blood && blood pkg fetch && blood check && blood test --release && blood test --asan && blood test --seeds 2000 && blood build --release -o davpilot)
