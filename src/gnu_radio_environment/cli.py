from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gnu_radio_artifacts import read_object
from gnu_radio_flowgraph_ir.paths import project_root
from gnu_radio_hardware.capabilities import overview

from .scanner import EnvironmentScanner
from .snapshots import archive_snapshot, publish_snapshot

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
    scan.add_argument("--iio-uri", action="append", default=[], help="connect an explicit IIO URI; repeat for multiple contexts")
    archive = subparsers.add_parser("archive", help="import existing snapshots or original review contexts")
    archive.add_argument("sources", type=Path, nargs="+")
    archive.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "archive":
            archived = []
            for path in args.sources:
                value = read_object(path)
                snapshot = value if "snapshot_id" in value else value.get("content", {}).get("environment")
                if not isinstance(snapshot, dict):
                    raise ValueError(f"No environment snapshot in {path}")
                archived.append(archive_snapshot(args.output, snapshot))
            print(json.dumps({"archived": sorted(set(archived))}))
            return 0
        uris = list(args.iio_uri)
        if len(uris) > 16:
            raise ValueError("at most 16 explicit IIO URIs are supported")
        if args.output.is_file():
            previous = read_object(args.output)
            for device in previous.get("devices", []):
                if device.get("discovery_backend") == "iio" and device.get("address") not in uris and len(uris) < 16:
                    uris.append(device["address"])
        state = project_root() / ".cache/gnu-radio-agent/runs/.environment-scan"
        state.parent.mkdir(parents=True, exist_ok=True)
        snapshot = EnvironmentScanner(timeout_seconds=args.timeout).scan(iio_uris=uris, state_dir=state)
        publish_snapshot(args.output, snapshot)
        json.dump({**snapshot, "output": str(args.output), "hardware_preflight": overview()}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
