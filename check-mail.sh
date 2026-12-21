#!/bin/bash
# Show public mail DNS records for comparison with Proton's domain setup screen.
set -eu
domain=${1:-}
domain=${domain%.}
if [[ $# != 1 || ${#domain} -gt 253 || ! $domain =~ ^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$ ]]; then
  echo "Usage: bash check-mail.sh example.com" >&2
  exit 2
fi
show_records() {
  local result
  printf '\n%s %s\n' "$1" "$2"
  result=$(dig +time=4 +tries=2 +noall +comments +answer "$1." "$2") || {
    echo "DNS lookup failed" >&2
    exit 1
  }
  if [[ $result == *"status: NXDOMAIN,"* ]]; then
    echo "(name does not exist)"
    return 0
  fi
  if [[ $result != *"status: NOERROR,"* ]]; then
    echo "$result" >&2
    exit 1
  fi
  printf '%s\n' "$result" | awk -v pattern="$3" '!/^;/ && NF && tolower($0) ~ pattern {print; found=1} END {if (!found) print "(no matching records)"}'
}
show_records "$domain" MX '.*'
show_records "$domain" TXT 'v=spf1|protonmail-verification='
for selector in protonmail protonmail2 protonmail3; do
  show_records "$selector._domainkey.$domain" CNAME '.*'
done
show_records "_dmarc.$domain" TXT 'v=dmarc1'
