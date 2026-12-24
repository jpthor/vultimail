"""Run matching offline owner tests and benchmarks in separate interpreters."""

import argparse
import contextlib
import io
import json
import statistics
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
(WHEEL,) = (ROOT / "vendor").glob("protonlite-*.whl")


def run(mode, candidate):
    source = WHEEL if mode == "before" else candidate
    sys.path[:0] = [str(source), str(ROOT), str(ROOT / "tests")]
    from protonlite import calendar, contacts
    from protonlite_provider import provider, scope

    assert Path(provider.__file__).is_relative_to(source)
    if mode == "after":
        from protonlite import _blood

        if not _blood.available():
            raise SystemExit("Build proton/build.sh first")
    tests = unittest.defaultTestLoader.loadTestsFromNames(
        ["test_invites", "test_owner_workflows", "test_protonlite.Pilot"]
    )
    with contextlib.redirect_stdout(io.StringIO()):
        report = unittest.TextTestRunner().run(tests)
    if not report.wasSuccessful() or report.skipped:
        raise SystemExit(1)
    cfg = {
        "services": ["calendar", "contacts", "drive"],
        "grants": list(scope.GRANTS),
        "folders": list(scope.LABELS),
    }
    card = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Synthetic Person\r\nEMAIL:t@example.invalid\r\nEND:VCARD\r\n"
    tasks = {
        "grant": lambda: scope.enabled(cfg, "backfill_filter"),
        "header": lambda: provider.text("abc\n\u202e" * 40),
        "vcard": lambda: contacts.parse_vcard(card),
        "ical_fold": lambda: calendar._fold("SUMMARY:" + "☃abcd " * 90),
    }
    tasks["ical_fold_long"] = lambda: calendar._fold("SUMMARY:" + "☃abcd " * 1500)
    timings = {}
    for name, task in tasks.items():
        task()
        samples = []
        for _ in range(7):
            start = time.perf_counter_ns()
            for _ in range(1000):
                task()
            samples.append((time.perf_counter_ns() - start) / 1_000_000)
        timings[name] = round(statistics.median(samples), 3)
    print(
        json.dumps(
            {"mode": mode, "tests": report.testsRun, "microseconds_per_call": timings}
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("before", "after"))
    parser.add_argument("--candidate", type=Path, default=ROOT / "proton" / "src")
    args = parser.parse_args()
    if args.mode:
        run(args.mode, args.candidate.resolve())
    else:
        for mode in ("before", "after"):
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    __file__,
                    "--mode",
                    mode,
                    "--candidate",
                    str(args.candidate.resolve()),
                ],
                cwd=ROOT,
                check=True,
            )
