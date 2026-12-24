#!/bin/bash
# Optional historical comparison only. Run in a disposable Linux checkout.
# The native build, installer and release tests do not invoke this script.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $(uname -s) == Linux && $# -ge 3 && $# -le 4 ]] || {
    echo "Usage: $0 BUILD_DIR OWNER_PYTHON DAV_PYTHON [--refresh-reference|--gateway]" >&2
    exit 2
}
build=$(realpath "$1")
owner=$(realpath -s "$2")
dav=$(realpath -s "$3")
[[ -x $owner && -x $dav ]]
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
git archive 195265958c3f61767e6c6c63e4c0b947a04f9029 | tar xf - -C "$tmp"
cd "$tmp"
mkdir -p proton/build
cp "$build"/proton/build/vultimail-{sdk,auth-mock} proton/build/
cp "$build"/dav-blood/davpilot dav-blood/
extra=()
if [[ ${4:-} == --gateway ]]; then
    extra=(--kinds gateway)
elif [[ $# == 4 ]]; then
    [[ $4 == --refresh-reference ]]
    # Diagnostic only. Expire the collection snapshot after publication.
    [[ $(grep -Fc 'self.expires = time.monotonic() + 600' vultimail_dav.py) == 1 ]]
    sed -i 's/self.expires = time.monotonic() + 600/self.expires = time.monotonic() + 0/' vultimail_dav.py
    extra=(--kinds gateway)
fi
python3 -I -B benchmarks/compare.py --owner-python "$owner" --dav-python "$dav" \
    --auth-mock --encrypted-dav --pairs 7 --batch-size 50 "${extra[@]}"
