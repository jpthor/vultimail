#!/usr/bin/env bash
# Install only the optional user service. Pairing and starting are separate.
set -euo pipefail
[[ $EUID != 0 ]] || { echo 'Run as the enrolled bot without sudo.' >&2; exit 1; }
cd "$(dirname "$0")/.."
umask 077
base="$HOME/.local/share/vultimail-dav"
units="$HOME/.config/systemd/user"
mkdir -p "$base" "$units"
python3 -m venv "$base/venv"
"$base/venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements-dav.txt
install -m 0600 phone_regions.py vultimail_dav.py vultimail_import.py "$base/"
install -m 0600 deploy/vultimail-dav.service "$units/"
echo 'Installed. See DAV.md for private device pairing and startup.'
