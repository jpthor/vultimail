#!/bin/bash
# Read a NUL-delimited list so unusual filenames cannot hide a source file.
# Allow upstream crypto bindings and offline test fixtures.
set -euo pipefail
export LC_ALL=C
while IFS= read -r -d '' file; do
    file=${file#./}
    case "$file" in
        proton/crypto/binding.go|proton/crypto/enrollment_fixture.go|proton/crypto/fixture_files.go|\
        proton/crypto/internal/interop/database.go|*_test.go) continue ;;
        *.go) printf 'Unexpected Go source %q. Keep application logic in Blood.\n' "$file" >&2; exit 1 ;;
        proton/aliases/mock.c|proton/transport/mock.c|proton/transport/upload_mock.c|\
        proton/transport/response.h|proton/transport/test_response.c|\
        proton/vmhttp/fixture.c|tests/owner_tty.c) continue ;;
        *.[cChH]|*.cc|*.cpp|*.cxx|*.hpp)
            printf 'Unexpected native source %q. Keep application logic in Blood.\n' "$file" >&2
            exit 1 ;;
    esac
done
