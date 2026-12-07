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
        from gnu_radio_review.designs import DesignStore, conversation_state

        conversation = args.pop("conversation_dir")
        if conversation:
            if args["state_dir"] or args["task_id"]:
                raise ValueError("use --conversation-dir or --state-dir and --task-id")
            store = DesignStore(conversation)
            design_id = store.design_id()
            if design_id is None:
                raise ValueError("the conversation has no design to execute")
            args["state_dir"] = store.state(design_id)
            args["task_id"] = design_id
        state = args["state_dir"]
        if state is None or not args["task_id"]:
            raise ValueError("provide a conversation or design task to execute")
        owner = conversation_state(state)
        if owner != state:
            DesignStore(owner).state(state.name)
        report = FinalFlowgraphExecutor(**args).run()
        print(json.dumps(report, indent=2))
        return 0 if report["outcome"] in COMPLETED_OUTCOMES else 1
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": getattr(error, "code", type(error).__name__), "message": str(error)}))
        return 2
