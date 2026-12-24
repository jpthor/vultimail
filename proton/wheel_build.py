"""Assemble the local, platform-specific SDK using the reference API version."""

import base64
import hashlib
import platform
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "protonlite-0.4.0+jpthor.12.vulti4"
INFO = NAME + ".dist-info"


def assemble():
    arch = platform.machine()
    if sys.platform == "darwin":
        major = platform.mac_ver()[0].split(".")[0]
        target = f"macosx_{major}_0_{arch}"
        extension = ".dylib"
    elif sys.platform == "linux":
        target = "linux_" + arch
        extension = ".so"
    else:
        raise SystemExit("Unsupported host")
    tag = "py3-none-" + target
    files = {}
    for package in ("protonlite", "protonlite_provider"):
        for path in (ROOT / "src" / package).glob("*.py"):
            files[package + "/" + path.name] = path.read_bytes()
    for name in ("METADATA", "entry_points.txt", "top_level.txt"):
        files[INFO + "/" + name] = (ROOT / "metadata" / name).read_bytes()
    library = "protonlite/_proton_blood" + extension
    files[library] = (ROOT / "src" / library).read_bytes()
    files[INFO + "/licenses/LICENSE"] = (ROOT / "LICENSE").read_bytes()
    files[INFO + "/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: VultiMail\nRoot-Is-Purelib: false\n"
        f"Build: 1blood\nTag: {tag}\n"
    ).encode()
    records = []
    for name, data in sorted(files.items()):
        digest = (
            base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            .rstrip(b"=")
            .decode()
        )
        records.append(f"{name},sha256={digest},{len(data)}\n")
    files[INFO + "/RECORD"] = ("".join(records) + INFO + "/RECORD,,\n").encode()
    out = ROOT / "build" / f"{NAME}-1blood-{tag}.whl"
    out.parent.mkdir(exist_ok=True)
    temporary = out.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(
                zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED
            )
    temporary.replace(out)
    print(out)


if __name__ == "__main__":
    assemble()
