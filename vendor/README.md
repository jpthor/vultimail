# Bundled ProtonLite wheel

The optional backend uses [jpthor/protonlite at 2bbe43b](https://github.com/jpthor/protonlite/tree/2bbe43b4b74abc58acee54570136c2401ebe4056), version `0.4.0+jpthor.2`. Its SHA-256 is `646616f1e53b9c6418302fbff6db819e0c0db8d37180394f56bd9d51c024dd12`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
