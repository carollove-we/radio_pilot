import argparse
import json
from pathlib import Path

from gnu_radio_execution.executor import COMPLETED_OUTCOMES

from .service import HardwareExecution


def main():
    parser = argparse.ArgumentParser(
        description="Hardware Preflight → explicit operator approval → Hardware Runner"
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
    parser.add_argument("--expected-epoch", type=int)
    parser.add_argument("--completion-policy", choices=("auto", "eof", "window_close"), default="auto")
    parser.add_argument("--duration-seconds", type=float, help="Use the same run duration for preflight, approval and execution")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("preflight")
    approve = commands.add_parser("approve")
    approve.add_argument("--preflight-id", required=True)
    approve.add_argument(
        "--confirm-hardware-execution", action="store_true", required=True
    )
    approve.add_argument("--confirm-transmit", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("--preflight-id", required=True)
    run.add_argument("--approval-id", required=True)
    args = vars(parser.parse_args())
    action = args.pop("action")
    preflight_id = args.pop("preflight_id", None)
    approval_id = args.pop("approval_id", None)
    confirmed = args.pop("confirm_hardware_execution", False)
    transmit_confirmed = args.pop("confirm_transmit", False)
    args["block_index"] = args.pop("index")
    try:
        service = HardwareExecution(**args)
        if action == "preflight":
            result = service.preflight()
        elif action == "approve":
            result = service.approve(
                preflight_id, confirmed=confirmed, transmit_confirmed=transmit_confirmed
            )
        else:
            result = service.run(preflight_id, approval_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return (
            0
            if result.get("passed", True)
            and result.get("outcome", "executed") in COMPLETED_OUTCOMES
            else 1
        )
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": getattr(error, "code", type(error).__name__), "message": str(error)}))
        return 2
