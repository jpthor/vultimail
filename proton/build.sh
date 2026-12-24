#!/bin/bash
# Build an isolated owner SDK candidate. Does not install into the connector.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(blood --version) == 'blood 0.0.22 '* ]] || { echo "Expected Blood 0.0.22" >&2; exit 1; }
export BLOOD_CPU=generic
case $(uname -s) in
  Linux) ext=so ;;
  Darwin) ext=dylib ;;
  *) exit 1 ;;
esac
./native.sh
cd blood
out="../src/protonlite/_proton_blood.$ext"
blood build proton --release --emit cdylib -o "$out.tmp.$ext"
mv "$out.tmp.$ext" "$out"
cd ..
"${PYTHON:-python3}" wheel_build.py
