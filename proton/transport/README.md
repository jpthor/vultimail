# Authenticated transport

The owner binary runs Blood and calls two native dependencies. The libcurl
binding in this directory transports JSON over HTTPS. The Go archive
integrates Proton's SRP and OpenPGP libraries, and connects protected
session storage to the owner's GPG environment in the real build. No
Python interpreter is needed to build or run either owner variant.

## Build variants

From the repository root, use Blood 0.0.22, Go 1.25 or later with cgo,
a C compiler and libcurl development files. The first build fetches the
pinned test package and Go modules.

```sh
proton/transport/build.sh --mock --check
proton/transport/build.sh
```

* The first command builds `proton/build/vultimail-auth-mock`. Only this
  binary uses `mock.c` and the `vmfixture` Go tag. Mock data is synthetic
  and its storage is unencrypted. Never use it with real accounts.
* The second command builds `proton/build/vultimail-auth`. It uses
  `https.c` and a separate archive. The production binary cannot switch
  to the mock transport or the in-process enrollment peer at runtime.
  Building it does not connect or log in.
* `--check` exercises response bounds, Go bridge fixtures and Blood tests
  including the verifier, seeded properties, fuzzing, ASan and release mode.

Run the optional synthetic enrollment comparison with Python 3.12 on
an unprivileged account. It uses the test binary and ephemeral inputs only.

```sh
VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock" \
  python3 -m unittest discover -s tests -p test_authenticated_enrollment.py
```

The mock peer uses the upstream go-srp interoperability fixture, fresh
challenges and generated in-memory keys. Its fixed second-factor input only
exercises the control flow. No production login or keyring is needed.

## Transport boundaries

Blood validates the API path and each allowed query key before dispatch.
Account scope and permission checks belong to the authenticated owner.
The transport accepts only an enumerated set of GETs and fixed authentication
operations. It constrains HTTPS to the compiled Proton Mail origin, checks
certificates and hostnames, disables proxies, redirects and netrc, and never
logs response data. The owner controls refresh and retries. The FFI returns
one response through a 16 KiB initial span. Larger responses grow on demand
up to 8 MiB and transfer once without repeating the request.

Private enrollment runs separately from the MCP service. It rejects direct
TTY, file and socket input, requires a single bounded record from an inherited
anonymous pipe and fails closed on unsupported challenges. The persistence
gate requires a confirmed server proof, completion of required second-factor
checks, matching account and address, and an unlocked primary key. The
verifier covers these decisions; it does not prove the security of the
libraries, the remote endpoint or the entire application.
