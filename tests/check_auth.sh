#!/bin/bash
# Offline only. The production-linked owner is compiled but never invoked.
set -euo pipefail
cd "$(dirname "$0")/.."
proton/transport/build.sh --mock --check
export VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock"
export VULTIMAIL_BLOOD_BIN="${VULTIMAIL_BLOOD_BIN:-$PWD/blood/vultimail}"
tests/check_enrollment.sh
tests/check_native_mcp.sh
(cd proton/crypto && GOWORK=off go test -tags vmfixture -count=1 -run '^Test(DriveACL|DriveTree|ContactWorkflows|MailWorkflows|DAVInvite|DAVFamily|CalendarAdmin|CalendarInvitationContext|CalendarWorkflows)$' .)
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" go test -count=1 dav-blood/gateway_test.go
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" go -C proton/crypto test -tags vmfixture -mod=readonly -count=1 -run ^TestCalendarOverride$ .
proton/transport/build.sh
