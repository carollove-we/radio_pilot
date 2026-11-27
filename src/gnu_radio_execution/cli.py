import argparse
import json
from pathlib import Path

from .executor import COMPLETED_OUTCOMES, FinalFlowgraphExecutor


def main():
    parser = argparse.ArgumentParser(
        description="Run the exact delivered original flowgraph on the host"
    )
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--task-id")
    parser.add_argument("--conversation-dir", type=Path)
    parser.add_argument("--design-id", help="Explicit design from this conversation; never defaults to another design")
    parser.add_argument(
        "--index", type=Path, default=Path(".cache/gnu-radio-blocks/index.json")
    )
    parser.add_argument(
        "--environment",
        type=Path,
        default=Path(".cache/gnu-radio-environment/snapshot.json"),
    )
    parser.add_argument("--expected-epoch", type=int)
    parser.add_argument("--completion-policy", choices=("auto", "eof", "window_close"), default="auto")
    parser.add_argument("--duration-seconds", type=float, help="Stop after this many seconds of flowgraph execution")
    parser.add_argument("--expected-ir-id", required=True)
    parser.add_argument("--expected-experiment-id", required=True)
    parser.add_argument("--expected-review-id", required=True)
    args = vars(parser.parse_args())
    args["block_index"] = args.pop("index")
    try:
        conversation, design = args.pop("conversation_dir"), args.pop("design_id")
        if conversation or design:
            if not conversation or not design or args["state_dir"] or args["task_id"]:
                raise ValueError("use --conversation-dir and --design-id together, or --state-dir and --task-id")
            from gnu_radio_review.designs import DesignStore
            args["state_dir"] = DesignStore(conversation).state(design)
            args["task_id"] = design
        if not args["state_dir"] or not args["task_id"]:
            raise ValueError("select a design to execute")
        report = FinalFlowgraphExecutor(**args).run()
        print(json.dumps(report, indent=2))
        return 0 if report["outcome"] in COMPLETED_OUTCOMES else 1
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": getattr(error, "code", type(error).__name__), "message": str(error)}))
        return 2
