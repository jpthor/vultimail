# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite](https://github.com/jpthor/protonlite) at commit `034233d3ac738a767c31109490e7c259d73d556e`, version `0.4.0+jpthor.4`. Its SHA-256 is `d96c801e105552cf3c5969f5dc9048146442729a3ad40c1ce6819702d9ce09bb`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
