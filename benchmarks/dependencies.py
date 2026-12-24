"""Sum installed distribution files named in a runtime lock, excluding bytecode."""

import importlib.metadata
import re
import sys
from pathlib import Path

lock = Path(sys.argv[1])
pins = re.findall(r"^([\w.-]+)==([^ ;\n]+)", lock.read_text(), flags=re.MULTILINE)
files = set()
for name, version in pins:
    try:
        dist = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        continue
    if dist.version != version:
        continue
    for file in dist.files or ():
        path = Path(dist.locate_file(file))
        if path.suffix != ".pyc" and path.is_file():
            files.add(path.resolve())
print(sum(f.stat().st_size for f in files))
