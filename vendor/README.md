# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite](https://github.com/jpthor/protonlite) at commit `a914bb1a90d9b41a95feb0e3e63a054252534056`, version `0.4.0+jpthor.7`. Its SHA-256 is `4dee0b8939e300f6de0a43233a119910430d07837af2cb94fca3b93b12b29cfc`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
