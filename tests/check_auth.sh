#!/bin/bash
# Offline only. The production-linked owner is compiled but never invoked.
set -euo pipefail
cd "$(dirname "$0")/.."
proton/transport/build.sh --mock --check
export VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock"
export VULTIMAIL_BLOOD_BIN="${VULTIMAIL_BLOOD_BIN:-$PWD/blood/vultimail}"
tests/check_enrollment.sh
tests/check_native_mcp.sh
(cd proton/crypto && GOWORK=off go test -tags vmfixture -count=1 -run ^TestDriveACL$ .)
proton/transport/build.sh
