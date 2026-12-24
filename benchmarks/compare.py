"""Measure local, end-to-end fixture calls on both implementations."""

import argparse
import base64
import hashlib
import http.client
import json
import os
import platform
import runpy
import selectors
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import ExitStack
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
(WHEEL,) = (ROOT / "vendor").glob("protonlite-*.whl")
BINS = {
    "mail": ROOT / "proton/build/vultimail-owner",
    "sdk": ROOT / "proton/build/vultimail-sdk",
    "dav": ROOT / "dav-blood/davpilot",
    "gateway": ROOT / "dav-blood/davpilot",
}
MOCK = ROOT / "proton/build/vultimail-auth-mock"
HEADER = {
    "Authorization": "Basic " + base64.b64encode(b"vulti:fixture-all").decode(),
    "Depth": "1",
    "Connection": "close",
    "Content-Type": "application/xml",
}
DEVICE = "fixture-" + "x" * 43
AUTH = "Basic " + base64.b64encode(f"vulti:{DEVICE}".encode()).decode()
REPORT = (
    b'<C:addressbook-query xmlns:C="urn:ietf:params:xml:ns:carddav" xmlns:D="DAV:">'
    b"<D:prop><D:getetag/><C:address-data/></D:prop><C:filter/></C:addressbook-query>"
)
DISCOVERY = b'<D:propfind xmlns:D="DAV:"><D:prop><D:displayname/><D:resourcetype/></D:prop></D:propfind>'
DATA = {
    "c1": "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:c1\r\nFN:Zoë & Mei\r\nEMAIL:demo@example.invalid\r\nEND:VCARD\r\n",
    "e1": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//VultiMail//DAV Fixture//EN\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTAMP:20261224T080000Z\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Fixture meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
}
TASKS = [
    ("header", "provider.text", {"value": "abc\n\u202e" * 40, "limit": 400}),
    ("vCard", "contacts.parse_vcard", {"vcard": DATA["c1"]}),
    ("fold12K", "calendar._fold", {"line": "SUMMARY:" + "☃abcd " * 1500}),
]


def frame(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def read(proc):
    with selectors.DefaultSelector() as s:
        s.register(proc.stdout, selectors.EVENT_READ)
        if not s.select(10):
            raise TimeoutError("process did not reply")
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("process closed before reply")
    return line


def mock_env(folder):
    # Only called for a newly created temporary directory. Never pass the
    # caller's environment or an owner path to the synthetic process.
    prepare = runpy.run_path(str(ROOT / "tests/auth_fixture.py"))["prepare"]
    return prepare(folder)


def start_gateway(stack, path, auth_mock, encrypted):
    # Same owner and input for both variants, with a fresh isolated socket.
    env = (
        mock_env(path.parent)
        if auth_mock
        else {
            "VULTIMAIL_OWNER_FIXTURE_DIR": str(path.parent),
            "VULTIMAIL_OWNER_FIXTURE_SCOPE": "full",
        }
    )
    if encrypted:
        subprocess.run(
            [
                "go",
                "test",
                "-mod=readonly",
                "-tags",
                "vmfixture",
                "-run",
                "^TestRecordFixture$",
                "-count=1",
                ".",
            ],
            cwd=ROOT / "proton/crypto",
            env={**os.environ, "VM_RECORD_FIXTURE": str(path.parent)},
            stdout=subprocess.DEVNULL,
            timeout=120,
            check=True,
        )
        record = json.loads((path.parent / "contact.json").read_bytes())
        (card,) = record["Contact"]["Cards"]
        if card["Type"] != 1 or not card["Data"].startswith(
            "-----BEGIN PGP MESSAGE-----"
        ):
            raise ValueError("expected a single encrypted synthetic contact")
    owner = stack.enter_context(
        subprocess.Popen(
            [MOCK if auth_mock else BINS["mail"]],
            cwd=path.parent,
            env=env,
        )
    )
    stack.callback(owner.terminate)
    wait_socket(owner, path)
    config = {
        "socket": str(path),
        "uid": os.getuid(),
        "token": "a" * 64,
        "account_identity": hashlib.sha256(b'["account","fixture-owner"]').hexdigest(),
        "calendar_identity": hashlib.sha256(
            b'["calendar","fixture-owner","fixture-calendar"]'
        ).hexdigest(),
        "address": "fixture@example.invalid",
        "start": "20261224T000000Z",
        "end": "20261225T000000Z",
        "devices": [
            {
                "authorization_sha256": hashlib.sha256(AUTH.encode()).hexdigest(),
                "scope": "all",
            }
        ],
    }
    cfg = path.parent / "config.json"
    cfg.write_text(json.dumps(config))
    cfg.chmod(0o600)
    return owner


def wait_socket(proc, path):
    deadline = time.monotonic() + 10
    while not path.is_socket():
        if time.monotonic() > deadline or proc.poll() is not None:
            raise RuntimeError("no fixture socket")
        time.sleep(0.002)


def calls(proc, kind, path, native):
    if kind == "sdk":

        def ask(payload):
            proc.stdin.write(payload)
            proc.stdin.flush()
            return read(proc)

        return {
            name: partial(ask, frame({"op": op, "args": args}))
            for name, op, args in TASKS
        }
    if kind == "mail":
        wait_socket(proc, path)
        request = frame(
            ["a" * 64, "mail", {"folder": "INBOX", "unread": False, "limit": 10}]
        )

        def listing():
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect(str(path))
                client.sendall(request)
                with client.makefile("rb") as stream:
                    return stream.readline()

        return {"inbox": listing}
    if not native:
        proc.stdin.write(frame({"device": DEVICE} if kind == "gateway" else DATA))
        proc.stdin.flush()
    port = int(read(proc))

    def discover(method, route, payload, headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, route, payload, headers)
            response = conn.getresponse()
            if response.status != 207:
                raise ValueError(response.status)
            return response.read()
        finally:
            conn.close()

    headers = HEADER | {"Authorization": AUTH} if kind == "gateway" else HEADER
    tasks = {"discovery": partial(discover, "PROPFIND", "/vulti/", DISCOVERY, headers)}
    if kind == "gateway":
        tasks["contact_report"] = partial(
            discover, "REPORT", "/vulti/contacts/", REPORT, headers
        )
    return tasks


def canonical(name, data):
    if name == "contact_report":
        cards = ET.fromstring(data).findall(
            ".//{urn:ietf:params:xml:ns:carddav}address-data"
        )
        if len(cards) != 1 or not cards[0].text or "UID:c1" not in cards[0].text:
            raise ValueError("missing synthetic contact")
        fields = sorted(
            line
            for line in cards[0].text.splitlines()
            if line.startswith(("UID:", "FN:", "EMAIL:"))
        )
        if fields != ["EMAIL:demo@example.invalid", "FN:Zoë & Mei", "UID:c1"]:
            raise ValueError("synthetic contact content mismatch")
        return fields
    if name == "discovery":
        found = sorted(
            el.text for el in ET.fromstring(data).findall("{DAV:}response/{DAV:}href")
        )
        if not {"/vulti/contacts/", "/vulti/default/"}.issubset(found):
            raise ValueError("missing collection")
        return found
    result = json.loads(data)
    if not result or (name == "inbox" and len(result["messages"]) != 1):
        raise ValueError("incomplete result")
    return result


def linux_memory(proc):
    # wait4 includes the resident Python launcher before exec on Linux.
    # VmHWM belongs to the workload's own memory map.
    fields = {}
    for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            key, size_kib, unit = line.split()
            if unit != "kB":
                raise ValueError("unexpected Linux memory unit")
            fields[key] = int(size_kib)
    return fields["VmRSS:"], fields["VmHWM:"]


def run(kind, native, python, seen, auth_mock, encrypted=False, batch_size=100):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder, ExitStack() as stack:
        path = Path(folder) / "socket"
        args = (
            [str(BINS[kind])]
            if native
            else [
                python,
                "-I",
                "-B",
                str(ROOT / "benchmarks/reference.py"),
                "dav" if kind == "gateway" else kind,
            ]
        )
        if not native and kind == "mail":
            args.append(str(path))
        env = (
            {"VULTIDAV_SYNTHETIC": "1", "VULTIMAIL_OWNER_FIXTURE_DIR": folder}
            if native
            else {}
        )
        if kind == "mail" and auth_mock:
            if native:
                args = [str(MOCK)]
                env = mock_env(folder)
            else:
                mock_env(folder)
                args.append("fixture-api")
        if kind == "gateway":
            owner = start_gateway(stack, path, auth_mock, encrypted)
            if native:
                env = {"VULTIDAV_CONFIG_DIR": folder}
        with subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=folder, env=env
        ) as proc:
            try:
                times = {}
                for name, call in calls(proc, kind, path, native).items():
                    # Measure the first contact query separately. The process
                    # and collection discovery are warm, but no contact body
                    # has yet been requested from this gateway.
                    start = time.perf_counter_ns()
                    first = call()
                    if name == "contact_report":
                        times["first_contact_report"] = (
                            time.perf_counter_ns() - start
                        ) / 1000
                    result = canonical(name, first)
                    if seen.setdefault(name, result) != result:
                        raise ValueError(f"parity failure: {name}")
                    for _ in range(10):
                        call()
                    series = []
                    for _ in range(7):
                        start = time.perf_counter_ns()
                        for _ in range(batch_size):
                            last = call()
                        series.append(
                            (time.perf_counter_ns() - start) / (1000 * batch_size)
                        )
                        if canonical(name, last) != result:
                            raise ValueError("unstable result")
                    times[name] = statistics.median(series)
                if sys.platform == "linux":
                    rss, peak = linux_memory(proc)
                    if kind == "gateway":
                        # Report the separate owner's memory too. It performs
                        # decryption and may retain cards across warm queries.
                        times["owner_rss_kib"], times["owner_peak_kib"] = linux_memory(
                            owner
                        )
                else:
                    rss = int(
                        subprocess.check_output(
                            ["ps", "-o", "rss=", "-p", str(proc.pid)]
                        )
                    )
            finally:
                proc.terminate()
                _, status, usage = os.wait4(proc.pid, 0)
                proc.returncode = os.waitstatus_to_exitcode(status)
            if sys.platform != "linux":
                peak = usage.ru_maxrss / (1024 if sys.platform == "darwin" else 1)
            return {**times, "rss_kib": rss, "peak_kib": peak}


def size(kind):
    if kind in ("dav", "gateway"):
        return (ROOT / "vultimail_dav.py").stat().st_size
    with zipfile.ZipFile(WHEEL) as z:
        n = sum(i.file_size for i in z.infolist() if i.filename.endswith(".py"))
    if kind == "mail":
        n += sum(
            (ROOT / f).stat().st_size
            for f in ("deploy/protonlite_service.py", "lite.py", "providers.py")
        )
    return n


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-python", required=True)
    parser.add_argument("--dav-python", default=".venv/bin/python")
    parser.add_argument("--kinds", nargs="+", choices=list(BINS), default=list(BINS))
    parser.add_argument(
        "--pairs", type=int, default=3, help="Number of fresh processes per variant"
    )
    parser.add_argument(
        "--auth-mock",
        action="store_true",
        help="Use only the mock-linked auth binary for mail and configured DAV",
    )
    parser.add_argument(
        "--encrypted-dav",
        action="store_true",
        help="Create synthetic OpenPGP fixtures for the configured gateway",
    )
    parser.add_argument("--batch-size", type=int, default=100)
    opts = parser.parse_args()
    if opts.pairs < 1:
        parser.error("--pairs must be positive")
    if not 1 <= opts.batch_size <= 140:
        parser.error(
            "--batch-size must be between 1 and 140 to fit the fixture connection budget"
        )
    if opts.encrypted_dav and (not opts.auth_mock or "gateway" not in opts.kinds):
        parser.error("--encrypted-dav requires --auth-mock and the gateway workload")
    print(
        json.dumps(
            {
                "os": platform.platform(),
                "arch": platform.machine(),
                "pairs": opts.pairs,
                "batch_size": opts.batch_size,
                "rss_source": "proc_status" if sys.platform == "linux" else "wait4",
            }
        )
    )
    for kind in opts.kinds:
        python = os.path.abspath(
            opts.dav_python if kind in ("dav", "gateway") else opts.owner_python
        )
        lock = (
            "requirements-dav.txt"
            if kind in ("dav", "gateway")
            else "requirements-protonlite.txt"
        )
        dependencies = int(
            subprocess.check_output(
                [
                    python,
                    "-I",
                    "-B",
                    str(ROOT / "benchmarks/dependencies.py"),
                    str(ROOT / lock),
                ]
            )
        )
        seen = {}
        samples = [[], []]
        for pair in range(opts.pairs):
            for native in (True, False) if pair % 2 else (False, True):
                samples[native].append(
                    run(
                        kind,
                        native,
                        python,
                        seen,
                        opts.auth_mock,
                        opts.encrypted_dav,
                        opts.batch_size,
                    )
                )
        for index, label in enumerate(["python", "blood"]):
            group = samples[index]
            values = {
                key: round(statistics.median(x[key] for x in group), 2)
                for key in group[0]
            }
            binary = MOCK if opts.auth_mock and kind == "mail" else BINS[kind]
            values["app_bytes"] = binary.stat().st_size if index else size(kind)
            values["dependency_bytes"] = 0 if index else dependencies
            if opts.auth_mock and kind in ("mail", "gateway"):
                values["mock_api"] = True
            if opts.encrypted_dav and kind == "gateway":
                values["encrypted_dav"] = True
            values["samples"] = [
                {key: round(value, 2) for key, value in row.items()} for row in group
            ]
            print(json.dumps({"kind": kind, "runtime": label, **values}), flush=True)
