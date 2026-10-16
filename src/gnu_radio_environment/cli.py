from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gnu_radio_hardware.capabilities import overview

from .scanner import EnvironmentScanner

DEFAULT_OUTPUT = Path(".cache/gnu-radio-environment/snapshot.json")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gra-environment",
        description="Perform read-only GNU Radio and hardware discovery",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan = subparsers.add_parser("scan", help="scan software, SDR, and audio devices")
    scan.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    scan.add_argument("--timeout", type=float, default=10.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        snapshot = EnvironmentScanner(timeout_seconds=args.timeout).scan()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        json.dump({**snapshot, "output": str(args.output), "hardware_preflight": overview()}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
