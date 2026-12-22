# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite](https://github.com/jpthor/protonlite) at commit `6970ffb43418034786aeb6abf930be4ebbf32675`, version `0.4.0+jpthor.5`. Its SHA-256 is `ec9c7fe5291b0ef12cd709e1dba50e9394a3c8644bf93a40ae768d5d7f5eae48`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
