#!/usr/bin/env bash
# Compatibility wrapper. Prefer install.sh on Ubuntu, Debian and Grok Bot hosts.
exec "$(cd -- "$(dirname -- "$0")" && pwd)/install.sh" "$@"
