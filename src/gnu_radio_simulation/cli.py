from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gnu_radio_flowgraph_ir.current import task_state_lock

from .runner import SimulationRunner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gra-simulation")
    parser.add_argument("action", choices=("run", "get"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json"))
    parser.add_argument("--environment", type=Path, default=Path(".cache/gnu-radio-environment/snapshot.json"))
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--reader-session")
    parser.add_argument("--reader-agent")
    args = parser.parse_args(argv)
    try:
        with task_state_lock(args.state_dir):
            runner = SimulationRunner(
                args.state_dir, args.task_id, args.index, args.environment, args.timeout
            )
            report = runner.run() if args.action == "run" else runner.get()
            if args.reader_session and args.action in {"get"}:
                from gnu_radio_review.reads import read_report
                report = {"task_id": args.task_id, **read_report(args.state_dir, args.reader_session,
                          args.reader_agent, report)}
        json.dump(report, sys.stdout, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, ImportError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr,
                  ensure_ascii=False)
        sys.stderr.write("\n")
        return 2
