import argparse
import json
from pathlib import Path

from .executor import FinalFlowgraphExecutor


def main():
    parser = argparse.ArgumentParser(
        description="Run the exact delivered original flowgraph on the host"
    )
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument(
        "--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json")
    )
    parser.add_argument(
        "--environment",
        type=Path,
        default=Path(".cache/gnu-radio-environment/snapshot.json"),
    )
    parser.add_argument("--expected-ir-id", required=True)
    parser.add_argument("--expected-experiment-id", required=True)
    parser.add_argument("--expected-review-id", required=True)
    parser.add_argument("--timeout-seconds", type=int, default=30)
    parser.add_argument("--gui-duration-seconds", type=int, default=10)
    args = vars(parser.parse_args())
    args["block_index"] = args.pop("index")
    try:
        report = FinalFlowgraphExecutor(**args).run()
        print(json.dumps(report, indent=2))
        return 0 if report["outcome"] == "executed" else 1
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": type(error).__name__, "message": str(error)}))
        return 2
