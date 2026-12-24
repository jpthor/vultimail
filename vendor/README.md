# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite](https://github.com/jpthor/protonlite) at commit `e27f90cbe974a55f27794f7accb7537b26702578`, with [the invitation changes](invitations.patch), [mail filter changes](filters.patch) and [reviewed workflows](workflows.patch) applied locally, version `0.4.0+jpthor.12.vulti4`. Its SHA-256 is `7a83dc13e5129b432794096532af6b755ad25536e5bfb12b086c15a0a3669edf`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    git apply "$V/vendor/invitations.patch"
    git apply "$V/vendor/filters.patch"
    git apply "$V/vendor/workflows.patch"
    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
