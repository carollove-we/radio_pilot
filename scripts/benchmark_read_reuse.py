"""Same frozen stage trace before/after: no models, network or business writes.

Captures immutable context snapshots from saved experiments, then replays one
context read, one redundant scope/status read and describes each included block.
Each tool response runs in a separate Python process. Calls intentionally remain
identical: dedup avoids payload transfer, not the model's decision to call a tool.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from gnu_radio_review.evidence import EvidenceReader, digest
from gnu_radio_review.reads import read_item


def expand(value, definitions):
    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            return expand(definitions[value["$ref"].split("/")[-1]], definitions)
        return {key: expand(child, definitions) for key, child in value.items()}
    return [expand(v, definitions) for v in value] if isinstance(value, list) else value


def capture(tasks, output):
    cases = []
    for task in tasks:
        for stage in ("original_review", "experiment_review"):
            contexts = [
                json.loads(p.read_text())["content"]
                for p in (task / "review-evidence/contexts").glob(
                    "[a-f0-9]" * 64 + ".json"
                )
            ]
            candidates = [c for c in contexts if c["stage"] == stage]
            if not candidates:
                raise ValueError(f"No saved {stage} context for {task.name}")
            content = min(candidates, key=digest)
            blocks = expand(
                content.get("block_descriptions", []), content.get("definitions", {})
            )
            cases.append(
                {"name": f"{task.name}/{stage}", "content": content, "blocks": blocks}
            )
    output.write_text(json.dumps(cases, ensure_ascii=False))
    return cases


def worker(args):
    case = json.loads(args.inputs.read_text())[args.case]
    content = case["content"]
    cls = EvidenceReader
    if args.baseline:
        spec = importlib.util.spec_from_file_location(
            "gnu_radio_review.before_evidence", args.baseline
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls = module.EvidenceReader
    if args.operation == "context":
        reader = cls(
            args.state, content["scope"], content, content["task_spec"], assembled=True
        )
        value = reader.read("replay-reviewer", "dsp-reviewer")
        if not value["complete"]:
            raise ValueError(
                "Trace requires a complete single response; do not compare partial reads"
            )
    else:
        block = case["blocks"][args.block]
        graph = content.get("original_ir", content.get("simulation_graph"))
        value = (
            {"snapshot_id": graph["provenance"]["block_snapshot_id"], "block": block}
            if args.baseline
            else {
                "task_id": content["task_spec"]["task_id"],
                **read_item(args.state, "replay-reviewer", "dsp-reviewer", block),
            }
        )

    print(
        json.dumps(
            value,
            ensure_ascii=False,
            **(
                {"indent": 2, "sort_keys": True}
                if args.baseline and args.operation == "block"
                else {"separators": (",", ":")}
            ),
        )
    )


def measure(args, index, case, baseline):
    timings, samples = [], []
    for _ in range(args.repeats):
        with tempfile.TemporaryDirectory() as directory:
            outputs = []
            start = time.perf_counter()
            operations = [("context", None), ("context", None)] + [
                ("block", i) for i in range(len(case["blocks"]))
            ]
            for operation, block in operations:
                cmd = [
                    sys.executable,
                    __file__,
                    "--inputs",
                    str(args.inputs),
                    "--worker",
                    "--case",
                    str(index),
                    "--state",
                    directory,
                    "--operation",
                    operation,
                ]
                if block is not None:
                    cmd.extend(["--block", str(block)])
                if baseline:
                    cmd.extend(["--baseline", str(args.baseline)])
                outputs.append(subprocess.check_output(cmd).strip())
            timings.append((time.perf_counter() - start) * 1000)
            samples.append(sum(len(o) for o in outputs))
    if len(set(samples)) != 1:
        raise ValueError("non-reproducible response sizes")
    return {
        "calls": len(outputs),
        "full_responses": sum(
            not json.loads(o).get("unchanged", False) for o in outputs
        ),
        "bytes": samples[0],
        "estimated_tokens": round(samples[0] / 4),
        "tool_ms": round(statistics.median(timings), 2),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--capture", type=Path, nargs="+")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--case", type=int)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--operation", choices=("context", "block"))
    parser.add_argument("--block", type=int)
    args = parser.parse_args()
    if args.worker:
        worker(args)
        return
    if not args.baseline or not args.output or args.repeats < 1:
        parser.error("--baseline, --output and a positive --repeats are required")
    cases = (
        capture(args.capture, args.inputs)
        if args.capture
        else json.loads(args.inputs.read_text())
    )
    results = []
    one = argparse.Namespace(**{**vars(args), "repeats": 1})
    for i, case in enumerate(cases):
        samples = {True: [], False: []}
        for repeat in range(args.repeats):
            for baseline in (True, False) if repeat % 2 == 0 else (False, True):
                samples[baseline].append(measure(one, i, case, baseline))
        result = {"name": case["name"]}
        for baseline, name in ((True, "before"), (False, "after")):
            result[name] = {
                **samples[baseline][-1],
                "tool_ms": round(
                    statistics.median(
                        sample["tool_ms"] for sample in samples[baseline]
                    ),
                    2,
                ),
            }
        results.append(result)
    value = {
        "kind": "offline-frozen-trace",
        "input_sha256": digest(cases),
        "baseline_sha256": hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
        "timing_order": "alternating-before-after",
        "repeats": args.repeats,
        "cases": results,
    }
    args.output.write_text(json.dumps(value, indent=2) + "\n")
    print(json.dumps(value, indent=2))


if __name__ == "__main__":
    main()
