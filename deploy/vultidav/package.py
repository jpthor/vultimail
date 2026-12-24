"""Package only reviewed release files, excluding local configs, logs and state."""

import gzip
import hashlib
import io
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
dist = root / "dist"
binary = dist / "vultidav-linux-x86_64"
bundle = dist / "vultidav-deploy.tar.gz"
files = {
    name: Path(__file__).with_name(name)
    for name in (
        "install.sh",
        "update-connector.sh",
        "vultidav.service",
        "example.toml",
        "Caddyfile",
    )
}
files["PROTONLITE-NOTICES.md"] = root / "deploy/PROTONLITE-NOTICES.md"
for path in (
    "providers.py",
    "deploy/protonlite_service.py",
    "deploy/dav_invitations.py",
):
    files["connector/" + Path(path).name] = root / path

with (
    gzip.GzipFile(str(bundle), "wb", mtime=0) as stream,
    tarfile.open(fileobj=stream, mode="w") as archive,
):
    for name, path in files.items():
        content = path.read_bytes()
        item = tarfile.TarInfo(name)
        item.size = len(content)
        item.mode = 0o755 if name.endswith(".sh") else 0o644
        archive.addfile(item, io.BytesIO(content))

checks = "".join(
    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
    for path in (binary, bundle)
)
if checks.splitlines()[0] != binary.with_suffix(".sha256").read_text().strip():
    raise SystemExit("Rebuild the binary first")
(dist / "SHA256SUMS").write_text(checks)
print(checks, end="")
