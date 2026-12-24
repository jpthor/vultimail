# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite](https://github.com/jpthor/protonlite) at commit `e27f90cbe974a55f27794f7accb7537b26702578`, with [the invitation changes](invitations.patch) and [mail filter changes](filters.patch) applied locally, version `0.4.0+jpthor.12.vulti3`. Its SHA-256 is `4104a9a36bfae47f2678cd228a3eb555b28a4177acb485b1d7e85579908ce423`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    git apply "$V/vendor/invitations.patch"
    git apply "$V/vendor/filters.patch"
    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
