#!/usr/bin/env python3
import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import TextIO


def sample(path: Path) -> tuple[int, int]:
    report = subprocess.check_output(
        ["df", "-B1", "--output=used,avail", "--", str(path)], text=True
    )
    used, available = report.splitlines()[-1].split()
    return int(used), int(available)


def stop(process: subprocess.Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def measure(args: argparse.Namespace, report: TextIO) -> int:
    started = time.monotonic()
    used, available = sample(args.disk)
    peak = used
    minimum = available
    reserve = args.min_free_gib * 1024**3

    def write(event: str, **fields: int | str) -> None:
        record = {
            "stage": args.stage,
            "event": event,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            **fields,
        }
        print(json.dumps(record), file=report, flush=True)

    write("start", used_bytes=used, available_bytes=available, reserve_bytes=reserve)
    if available < reserve:
        write("disk-reserve", available_bytes=available)
        return 1

    with subprocess.Popen(args.command, start_new_session=True) as process:
        try:
            while True:
                try:
                    process.wait(timeout=args.interval)
                except subprocess.TimeoutExpired:
                    pass
                used, available = sample(args.disk)
                peak = max(peak, used)
                minimum = min(minimum, available)
                write("sample", used_bytes=used, available_bytes=available)
                if available < reserve:
                    stop(process)
                    write("disk-reserve", available_bytes=available)
                    return 1
                if process.returncode is not None:
                    write(
                        "finish",
                        peak_used_bytes=peak,
                        min_available_bytes=minimum,
                        exit_status=process.returncode,
                    )
                    return (
                        process.returncode
                        if process.returncode >= 0
                        else 128 - process.returncode
                    )
        except (KeyboardInterrupt, OSError, ValueError, subprocess.SubprocessError):
            stop(process)
            raise


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a stage and sample filesystem usage with df."
    )
    parser.add_argument("--stage", required=True)
    parser.add_argument("--disk", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--min-free-gib", type=int, required=True)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command or not 0 < args.interval <= 60 or args.min_free_gib < 1:
        parser.error(
            "Specify a command, a positive interval up to 60 seconds and a positive disk reserve"
        )
    try:
        source, filesystem = subprocess.check_output(
            [
                "findmnt",
                "--first-only",
                "--noheadings",
                "--output",
                "SOURCE,FSTYPE",
                "--target",
                str(args.disk),
            ],
            text=True,
        ).split()
        if not source.startswith("/dev/") or filesystem in {"tmpfs", "ramfs"}:
            raise ValueError(
                f"A disk-backed mount is required, found {source} ({filesystem})"
            )
        with args.report.open("x") as report:
            return measure(args, report)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"measure-stage: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
