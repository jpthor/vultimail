#!/usr/bin/env bash
# Build the same Linux target on macOS or Linux with Python 3.12.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3.12 -m venv "$tmp/build"
export PATH="$tmp/build/bin:$PATH"
python -m pip install --disable-pip-version-check --only-binary=:all: pip==26.3.1 pex==2.109.5
mkdir -p "$tmp/src/deploy" dist
cp vultidav.py vultidav_web.py vultimail_dav.py lite.py providers.py native.py "$tmp/src/"
cp deploy/{protonlite_service.py,dav_invitations.py,verification.py,PROTONLITE-NOTICES.md} "$tmp/src/deploy/"
touch "$tmp/src/deploy/__init__.py"
platforms=()
for i in {28..17}; do platforms+=(--platform "manylinux_2_${i}_x86_64"); done
python -m pip download --disable-pip-version-check --require-hashes --only-binary=:all: \
  "${platforms[@]}" --platform manylinux2014_x86_64 -d "$tmp/wheels" \
  -r requirements-dav.txt -r requirements-protonlite.txt
# Supply the complete ABI tag list when cross-building native dependencies.
python - > "$tmp/platform.json" <<'PY'
import json
from pip._vendor.packaging import tags, markers
info = markers.default_environment()
info.update(os_name="posix", sys_platform="linux", platform_system="Linux", platform_machine="x86_64",
            python_full_version="3.12.16", implementation_version="3.12.16")
for name in ("platform_release", "platform_version"):
    info.pop(name)
platforms = [f"manylinux_2_{i}_x86_64" for i in range(28,16,-1)] + ["manylinux2014_x86_64","linux_x86_64"]
supported = [*tags.cpython_tags(platforms=platforms), *tags.compatible_tags(platforms=platforms)]
print(json.dumps(dict(marker_environment=info, compatible_tags=list(map(str, supported)))))
PY
pex --pre-resolved-dists "$tmp/wheels" --complete-platform "$tmp/platform.json" \
  protonlite radicale segno waitress -D "$tmp/src" -m vultidav \
  --scie eager --scie-only --scie-platform linux-x86_64 --scie-name-style platform-file-suffix \
  --scie-python-version 3.12.16 --scie-pbs-release 20261215 --scie-pbs-stripped \
  -o "$tmp/vultidav"
mv "$tmp/vultidav-linux-x86_64" dist/
cd dist
shasum -a 256 vultidav-linux-x86_64 | tee vultidav-linux-x86_64.sha256
