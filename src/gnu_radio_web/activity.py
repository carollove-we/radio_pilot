"""Read task activity from recorded evidence, independently of current workflow gates."""

import math
import re
from datetime import datetime, timezone

from gnu_radio_artifact_schema.validator import (
    validate_document,
    validate_dsp_experiment,
)
from gnu_radio_artifacts import content_id as _id
from gnu_radio_artifacts.reports import validate_report
from gnu_radio_compile.compiler import compile_report_id
from gnu_radio_dsp_experiment.cases import has_current_experiment_contract
from gnu_radio_dsp_experiment.workflow import DspExperimentWorkflow
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_review.clearance import ReviewerClearanceRecorder
from gnu_radio_review.task_spec import TaskSpecStore

from .errors import WebError
from .models import GraphOperations
from .repository import activity_time

_HEX = "[0-9a-f]{16}"
_ATTEMPT = r"(?:attempts/attempt-[0-9a-f]{32}/)?"
_POINTERS = {
    "flowgraph-ir.json": "ir",
    "dsp-review.json": "review",
    "reviewer-clearance.json": "clearance",
    "dsp-experiment.json": "experiment",
    "dsp-experiment-review.json": "experiment_review",
    "dsp-analysis.json": "analysis",
    "runner/report.json": "execution",
    "hardware-preflight.json": "hardware_preflight",
    "hardware-approval.json": "hardware_approval",
}
_HISTORY = {
    "ir": rf"flowgraphs/flowgraph-ir-{_HEX}\.json",
    "review": rf"reviews/dsp-review-{_HEX}\.json",
    "clearance": rf"clearances/review-clearance-{_HEX}\.json",
    "experiment": r"dsp-experiment\.json",
    "experiment_review": rf"dsp-experiments/dsp-experiment-{_HEX}/reviews/dsp-experiment-review-{_HEX}\.json",
    "analysis": rf"dsp-experiments/dsp-experiment-{_HEX}/analyses/dsp-analysis-{_HEX}\.json",
    "compile": rf"compilations/flowgraph-ir-{_HEX}/compile-{_HEX}/{_ATTEMPT}report\.json",
    "dsp_compile": rf"dsp-experiments/dsp-experiment-{_HEX}/compilation/{_ATTEMPT}report\.json",
    "dsp_simulation": rf"dsp-experiments/dsp-experiment-{_HEX}/simulation/{_ATTEMPT}report\.json",
    "execution": r"runner/report\.json",
    "hardware_preflight": rf"hardware-preflights/preflight-{_HEX}/report\.json",
    "hardware_approval": rf"hardware-approvals/approval-{_HEX}\.json",
    "hardware_runtime": r"runner/report\.json",
    "graph_operation": rf"graph-operations/[1-9][0-9]*-flowgraph-ir-{_HEX}\.json",
}
_PATTERNS = {kind: re.compile(pattern) for kind, pattern in _HISTORY.items()}
_GLOBS = (
    *_POINTERS,
    "flowgraphs/*.json",
    "reviews/*.json",
    "clearances/*.json",
    "dsp-experiments/*/reviews/*.json",
    "dsp-experiments/*/analyses/*.json",
    "dsp-experiments/*/compilation/report.json",
    "dsp-experiments/*/simulation/report.json",
    "compilations/*/*/report.json",
    "hardware-preflights/*/report.json",
    "hardware-approvals/*.json",
    "graph-operations/*.json",
    "dsp-experiments/*/compilation/attempts/*/report.json",
    "dsp-experiments/*/simulation/attempts/*/report.json",
    "compilations/*/*/attempts/*/report.json",
)
_DOCUMENTS = {
    "experiment_review": (
        "dsp-experiment-review",
        "review_id",
        "experiment_id",
        "dsp-experiments",
        "reviews",
    ),
    "analysis": (
        "dsp-analysis",
        "analysis_id",
        "experiment_id",
        "dsp-experiments",
        "analyses",
    ),
}
_REPORTS = {
    "compile": ("compile-run", "compile-report"),
    "dsp_compile": ("dsp-compile-run", "dsp-compile-report"),
    "dsp_simulation": ("dsp-simulation-run", "dsp-simulation-report"),
    "execution": ("final-execution", "execution-report"),
    "hardware_preflight": ("hardware-preflight", "hardware-preflight"),
    "hardware_approval": ("hardware-approval", "hardware-approval"),
    "hardware_runtime": ("hardware-runtime", "hardware-runtime"),
}


def message_activity(info):
    """Use host message times, never tool completion times or fetch time."""
    if not isinstance(info, dict) or info.get("role") not in {"user", "assistant"}:
        return []
    identity, times = info.get("id"), info.get("time")
    if not isinstance(identity, str) or not identity or not isinstance(times, dict):
        return []
    records = []
    for phase in ("created", "completed"):
        value = times.get(phase)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            continue
        try:
            date = datetime.fromtimestamp(value / 1000, timezone.utc)
        except (ValueError, OverflowError, OSError):
            continue
        timestamp = activity_time(date.isoformat())
        if timestamp:
            records.append((f"message:{identity}:{phase}", timestamp))
    return records


class ActivityEvidence:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.diagnostics = {}

    @staticmethod
    def _kind(name):
        if name in _POINTERS:
            return _POINTERS[name]
        return next(
            (kind for kind, pattern in _PATTERNS.items() if pattern.fullmatch(name)),
            None,
        )

    def _paths(self, task_id):
        state = self.artifacts.state(task_id)
        paths = set()
        for pattern in _GLOBS:
            for path in state.glob(pattern):
                name = path.relative_to(state).as_posix()
                if self._kind(name):
                    try:
                        paths.add(self.artifacts.path(task_id, name))
                    except (OSError, ValueError, WebError):
                        continue
        try:
            self.artifacts.path(task_id, "runner/report.json")
        except (OSError, ValueError, WebError):
            pass
        else:
            paths.add(state / "runner/report.json")
        return state, sorted(paths)

    def signature(self, task_id):
        """Filesystem metadata is only a trigger to re-read formal JSON evidence."""
        state, paths = self._paths(task_id)
        signature = []
        for path in paths:
            try:
                stat = self.artifacts.path(
                    task_id, path.relative_to(state).as_posix()
                ).stat()
                signature.append(
                    (path.relative_to(state).as_posix(), stat.st_mtime_ns, stat.st_size)
                )
            except OSError:
                continue
        return tuple(signature)

    def collect(self, task_id):
        state, paths = self._paths(task_id)
        cache, records = {}, {}
        diagnostics = []

        def read(name):
            if name not in cache:
                cache[name] = self.artifacts.object(task_id, name)
            return cache[name]

        experiment_contracts = {}
        if state / "dsp-experiment.json" in paths:
            try:
                current = read("dsp-experiment.json")
            except (OSError, ValueError, WebError):
                pass  # The scan below reports an unreadable pointer.
            else:
                metadata = current.get("artifact")
                if isinstance(metadata, dict) and isinstance(metadata.get("experiment_id"), str):
                    experiment_contracts[metadata["experiment_id"]] = (
                        has_current_experiment_contract(current)
                    )

        def has_experiment(experiment_id):
            if not isinstance(experiment_id, str) or not re.fullmatch(
                rf"dsp-experiment-{_HEX}", experiment_id
            ):
                return False
            if experiment_id not in experiment_contracts:
                try:
                    experiment = read(f"dsp-experiments/{experiment_id}/experiment.json")
                except (OSError, ValueError, WebError):
                    experiment_contracts[experiment_id] = False
                else:
                    experiment_contracts[experiment_id] = (
                        has_current_experiment_contract(experiment)
                        and experiment["artifact"]["experiment_id"] == experiment_id
                    )
            return experiment_contracts[experiment_id]

        for path in paths:
            name = path.relative_to(state).as_posix()
            try:
                value = read(name)
                kind = (
                    "hardware_runtime"
                    if name == "runner/report.json" and value.get("mode") == "hardware"
                    else self._kind(name)
                )
                if kind == "experiment" and not has_current_experiment_contract(value):
                    continue
                if kind in _DOCUMENTS or kind in {"dsp_compile", "dsp_simulation"}:
                    document = value.get("document", value)
                    if isinstance(document, dict) and not has_experiment(document.get("experiment_id")):
                        continue
                if kind == "graph_operation":
                    if value.get("schema_version") != "graph-operations/v1":
                        continue
                    GraphOperations.model_validate(
                        {
                            "base_ir_id": value["parent_ir_id"],
                            "operations": value["operations"],
                        }
                    )
                    ir = read(f"flowgraphs/{value['ir_id']}.json")
                    if (
                        name.rsplit("-flowgraph-ir-", 1)[-1]
                        != value["ir_id"].removeprefix("flowgraph-ir-") + ".json"
                        or FlowgraphIrRecorder.content_id(ir, "flowgraph-ir")
                        != value["ir_id"]
                    ):
                        continue
                    timestamp = activity_time(value.get("recorded_at"))
                    if timestamp:
                        records.setdefault(f"graph-operation:{name}", timestamp)
                    continue
                identity, timestamp, history = self._record(kind, value, task_id, read)
                # A pointer cannot redefine an immutable record's original time.
                if name in _POINTERS:
                    if (state / history).exists() and read(history) != value:
                        continue
                elif name != history:
                    continue
                records.setdefault(f"artifact:{identity}", timestamp)
            except (OSError, ValueError, TypeError, KeyError, WebError) as error:
                diagnostics.append({"path": name, "error": str(error)})
        self.diagnostics[task_id] = diagnostics
        return sorted(records.items())

    @staticmethod
    def _task_spec(identity, task_id, read):
        if identity is None:
            return
        if not isinstance(identity, str) or not re.fullmatch(
            rf"task-spec-{_HEX}", identity
        ):
            raise ValueError("invalid TaskSpec identity")
        try:
            spec = read(f"task-specs/{identity}.json")
        except (OSError, WebError):
            spec = read("task-spec.json")
        if (
            spec.get("schema_version")
            not in {"task-spec/v1", "task-spec/v2", "task-spec/v3", "task-spec/v4"}
            or spec.get("task_id") != task_id
            or TaskSpecStore.task_id_for_session(spec.get("source_session_id"))
            != spec.get("conversation_id", task_id)
            or spec.get("task_spec_id") != identity
            or TaskSpecStore.content_id(spec) != identity
        ):
            raise ValueError("TaskSpec belongs to different task or content")

    def _record(self, kind, value, task_id, read):
        metadata = value.get("artifact", {})
        document = value.get("document", value)
        if not isinstance(metadata, dict) or not isinstance(document, dict):
            raise TypeError("invalid artifact wrapper")
        for item in (value, metadata, document):
            if "task_id" in item and item["task_id"] != task_id:
                raise ValueError("artifact belongs to different task")
        self._task_spec(
            document.get("task_spec_id", metadata.get("task_spec_id")), task_id, read
        )
        if kind in {"ir", "review", "clearance"}:
            if kind == "clearance":
                validate_document(
                    value, "reviewer-clearance-v1.schema.json", "activity clearance"
                )
                identity = metadata["clearance_id"]
                expected = ReviewerClearanceRecorder.content_id(value)
                history = f"clearances/{identity}.json"
            else:
                draft = {k: v for k, v in value.items() if k != "artifact"}
                prefix = "flowgraph-ir" if kind == "ir" else "dsp-review"
                validate_document(
                    draft, prefix + "-v1.schema.json", "activity artifact"
                )
                identity = metadata["ir_id" if kind == "ir" else "review_id"]
                expected = FlowgraphIrRecorder.content_id(value, prefix)
                history = (
                    f"{'flowgraphs' if kind == 'ir' else 'reviews'}/{identity}.json"
                )
            source_time = metadata.get("recorded_at")
        elif kind == "experiment":
            from gnu_radio_dsp_experiment.complete import experiment_content_id

            validate_dsp_experiment(document)
            identity = metadata["experiment_id"]
            expected = experiment_content_id(
                document,
                metadata["original_clearance_id"],
                metadata["fixture_generator"],
                DspExperimentWorkflow.CAPTURE_LAYOUT,
                metadata["task_binding"],
                metadata["experiment_epoch"],
                verification=metadata.get("verification"),
                approved_method=metadata.get("approved_method"),
            )
            source_time, history = metadata.get("recorded_at"), "dsp-experiment.json"
        elif kind in _DOCUMENTS:
            prefix, field, parent_field, directory, subdirectory = _DOCUMENTS[kind]
            validate_document(document, prefix + "-v1.schema.json", "activity document")
            identity, expected = value[field], _id(prefix, document)
            source_time = value.get("recorded_at")
            history = (
                f"{directory}/{document[parent_field]}/{subdirectory}/{identity}.json"
            )
        elif kind in _REPORTS:
            schema, prefix = _REPORTS[kind]
            if (
                value.get("schema_version") != schema + "/v1"
                or value.get("task_id") != task_id
            ):
                raise ValueError("invalid report schema or task")
            if kind in {"compile", "dsp_compile", "dsp_simulation"}:
                validate_report(value, task_id=task_id)
            else:
                self._runtime_shape(kind, value)
            identity = value["report_id"]
            content = {k: v for k, v in value.items() if k != "report_id"}
            expected = (
                compile_report_id(value) if kind == "compile" else _id(prefix, content)
            )
            source_time = value.get(
                "approved_at" if kind == "hardware_approval" else "recorded_at"
            )
            if kind == "compile":
                history = f"compilations/{value['flowgraph_ir_id']}/{value['compile_id']}/report.json"
            elif kind in {"dsp_compile", "dsp_simulation"}:
                stage = "compilation" if kind == "dsp_compile" else "simulation"
                history = (
                    f"dsp-experiments/{value['experiment_id']}/{stage}/report.json"
                )
            elif kind == "hardware_approval":
                history = f"hardware-approvals/{value['approval_id']}.json"
            elif kind in {"execution", "hardware_runtime"}:
                history = "runner/report.json"
            else:
                directory, field = ("hardware-preflights", "preflight_id")
                history = f"{directory}/{value[field]}/report.json"
        else:
            raise ValueError("unrecognized activity source")
        if kind in {"compile", "dsp_compile", "dsp_simulation"} and value.get(
            "attempt_id"
        ):
            attempt = value["attempt_id"]
            if not re.fullmatch(r"attempt-[0-9a-f]{32}", attempt):
                raise ValueError("invalid attempt identity")
            history = (
                history.removesuffix("report.json") + f"attempts/{attempt}/report.json"
            )

        timestamp = activity_time(source_time)
        if (
            identity != expected
            or not timestamp
            or not _PATTERNS[kind].fullmatch(history)
        ):
            raise ValueError("invalid evidence identity or time")
        return identity, timestamp, history

    @staticmethod
    def _runtime_shape(kind, value):
        # These host envelopes have no standalone JSON Schema. Check their fixed
        # version and required structure, then verify the entire envelope hash.
        if kind == "hardware_approval":
            if value.get("confirmed") is not True or not isinstance(
                value.get("expires_at"), (int, float)
            ):
                raise ValueError("invalid hardware approval")
            if not re.fullmatch(rf"preflight-{_HEX}", value.get("preflight_id", "")):
                raise ValueError("invalid hardware approval binding")
        elif kind == "hardware_preflight":
            if not isinstance(value.get("checks"), list) or not isinstance(
                value.get("passed"), bool
            ):
                raise ValueError("invalid hardware preflight")
            if not isinstance(value.get("binding"), dict) or not isinstance(
                value.get("files"), dict
            ):
                raise ValueError("invalid hardware preflight evidence")
        else:
            if (
                value.get("runtime") is not None
                and not isinstance(value.get("runtime"), dict)
            ) or not isinstance(value.get("outputs"), list):
                raise ValueError("invalid runtime report")
            if not isinstance(value.get("outcome"), str) or not value["outcome"]:
                raise ValueError("invalid runtime outcome")
