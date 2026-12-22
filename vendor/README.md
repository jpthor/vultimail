# Bundled ProtonLite wheel

The native backend uses [jpthor/protonlite at 3181ff0](https://github.com/jpthor/protonlite/tree/3181ff0109436c4c9c063a196fee3ed428f0e08e), version `0.4.0+jpthor.3`. Its SHA-256 is `84d82250939aebde897bfc8a08b352a4e0d36c6a1a0422f49e49ff06fafdbd8d`. See the [license and notices](../deploy/PROTONLITE-NOTICES.md).

From that checkout, with VultiMail's absolute path in V, build with

    SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) uv build --wheel --out-dir "$V/vendor"

For a new release, update the version in the installer, owner service and requirements-protonlite.in. Regenerate the lock from VultiMail's root using the command in its header. Verify the wheel hash, include the new wheel and run the cross-environment tests before distribution.
