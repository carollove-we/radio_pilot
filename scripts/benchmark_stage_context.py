"""Offline reader transport comparison using captured saved-experiment contexts.

Capture inputs and baseline metrics before upgrading; pass those JSON files here.
No model, device, environment scan, execution or business artifact writes occur.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from gnu_radio_review.evidence import EvidenceReader


def measure(case, repeats):
    timings = []
    for _ in range(repeats):
        with tempfile.TemporaryDirectory() as directory:
            start = time.perf_counter()
            reader = EvidenceReader(
                Path(directory),
                case["scope"],
                case.get("after_context", case["context"]),
                case["spec"],
            )
            response = reader.read("benchmark-reviewer", "dsp-reviewer")
            responses = [response]
            for ref in response["required_artifacts"]:
                cursor = None
                while True:
                    response = reader.read(
                        "benchmark-reviewer",
                        "dsp-reviewer",
                        reader.context_id,
                        cursor,
                        ref["artifact_id"],
                    )
                    responses.append(response)
                    if response["artifact_complete"]:
                        break
                    cursor = response["next_cursor"]
            if not response["complete"]:
                raise ValueError("benchmark left required evidence unread")
            timings.append((time.perf_counter() - start) * 1000)
            repeated = reader.read(
                "benchmark-reviewer", "dsp-reviewer", reader.context_id
            )
    byte_count = sum(
        len(json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode()) + 1
        for p in responses
    )
    return {
        "name": case["name"],
        "reads": len(responses),
        "bytes": byte_count,
        "estimated_tokens": round(byte_count / 4),
        "reader_ms": round(statistics.median(timings), 3),
        "same_session_repeat_bytes": len(
            json.dumps(repeated, ensure_ascii=False, separators=(",", ":")).encode()
        )
        + 1,
    }


def worker(args):
    case = json.loads(args.inputs.read_text())[args.case]
    cls = EvidenceReader
    if args.implementation:
        spec = importlib.util.spec_from_file_location(
            "baseline_evidence", args.implementation
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls = module.EvidenceReader
    reader = cls(
        args.worker_state,
        case["scope"],
        case["context"]
        if args.implementation
        else case.get("after_context", case["context"]),
        case["spec"],
    )
    response = reader.read(
        "benchmark-reviewer", "dsp-reviewer", **json.loads(args.request)
    )
    print(
        json.dumps(
            response,
            ensure_ascii=False,
            **({} if args.implementation else {"separators": (",", ":")}),
        )
    )


def tool_time(inputs, case, implementation, repeats):
    timings = []
    for _ in range(repeats):
        with tempfile.TemporaryDirectory() as directory:
            start = time.perf_counter()

            def call(**request):
                command = [
                    sys.executable,
                    __file__,
                    "--inputs",
                    str(inputs),
                    "--worker-state",
                    directory,
                    "--case",
                    str(case),
                    "--request",
                    json.dumps(request),
                ]
                if implementation:
                    command.extend(["--implementation", str(implementation)])
                return json.loads(
                    subprocess.check_output(
                        command, env={**os.environ, "PYTHONPATH": "src"}
                    )
                )

            response = call()
            if implementation:
                while not response["complete"]:
                    response = call(
                        context_id=response["context_id"],
                        cursor=response["next_cursor"],
                    )
            else:
                for ref in response["required_artifacts"]:
                    cursor = None
                    while True:
                        response = call(
                            context_id=response["context_id"],
                            cursor=cursor,
                            artifact_id=ref["artifact_id"],
                        )
                        if response["artifact_complete"]:
                            break
                        cursor = response["next_cursor"]
            timings.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(timings), 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--baseline-implementation", type=Path)
    parser.add_argument("--implementation", type=Path)
    parser.add_argument("--worker-state", type=Path)
    parser.add_argument("--case", type=int)
    parser.add_argument("--request")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.worker_state:
        worker(args)
        return
    before = json.loads(args.before.read_text())
    after = [
        measure(case, args.repeats) for case in json.loads(args.inputs.read_text())
    ]
    if args.baseline_implementation:
        for i, (old, new) in enumerate(zip(before, after)):
            old["tool_ms"] = tool_time(
                args.inputs, i, args.baseline_implementation, args.repeats
            )
            new["tool_ms"] = tool_time(args.inputs, i, None, args.repeats)
    print(
        json.dumps(
            {
                "before": before,
                "after": after,
                "method": "reader_ms: median offline construction+reads+receipt fsync; tool_ms: separate Python process per read including startup+parsing+receipt fsync; both exclude model, network, hardware; tokens=serialized UTF-8 bytes/4 (estimate, not provider tokenizer)",
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
