import copy
import re
from contextlib import contextmanager

from gnu_radio_artifact_schema import validate_flowgraph_draft
from gnu_radio_artifacts.attempts import execution_lease
from gnu_radio_artifacts import read_object
from gnu_radio_environment.snapshots import load_snapshot
from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.current import (
    advance_active_ir,
    read_active_ir,
    require_task_epoch,
    task_state_lock,
    write_pointer,
)
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator

from .errors import WebError
from .repository import now


@contextmanager
def _edit_lease(state):
    try:
        with execution_lease(state):
            yield
    except BlockingIOError as error:
        raise WebError("TASK_BUSY", "Wait for the current execution or edit before changing this design", 409) from error


class GraphService:
    def __init__(self, artifacts, repository):
        self.artifacts, self.repository = artifacts, repository

    def catalog(self):
        return read_object(self.artifacts.settings.index)

    def facts(self, ir):
        environment = load_snapshot(
            self.artifacts.settings.environment, ir["provenance"]["environment_snapshot_id"]
        )
        return self.catalog(), environment

    def validate_current(self, task_id):
        with task_state_lock(self.artifacts.state(task_id)):
            active = read_active_ir(self.artifacts.state(task_id))
            if active is None:
                raise WebError("IR_MISSING", "Planner has not recorded an IR", 409)
            return {
                **self.validate(self.artifacts.object(task_id, "flowgraph-ir.json")),
                "active_ir": active,
            }

    def validate(self, document):
        draft = {k: v for k, v in document.items() if k != "artifact"}
        try:
            validate_flowgraph_draft(draft)
        except ValueError as error:
            return {
                "schema": "failed",
                "semantic": "pending",
                "errors": [self.error(error).payload()],
            }
        try:
            ports = {}
            checked = FlowgraphReferenceValidator().validate(draft, *self.facts(draft), resolved_ports=ports)
            return {
                "schema": "passed",
                "semantic": "passed",
                "checked": checked,
                "errors": [],
                "ports": ports,
                "scope": "Catalog structure only; DSP correctness requires independent review and simulation.",
            }
        except (OSError, ValueError) as error:
            return {
                "schema": "passed",
                "semantic": "failed",
                "errors": [self.error(error).payload()],
            }

    @staticmethod
    def error(error):
        message = str(error)
        code = next(
            (
                code
                for text, code in [
                    ("unknown block", "UNKNOWN_BLOCK"),
                    ("unknown parameter", "UNKNOWN_PARAMETER"),
                    ("required parameter", "MISSING_PARAMETER"),
                    ("unknown variable", "UNKNOWN_VARIABLE"),
                    ("no output port", "MISSING_PORT"),
                    ("no input port", "MISSING_PORT"),
                    ("no active port", "MISSING_PORT"),
                    ("dtype mismatch", "PORT_TYPE_MISMATCH"),
                    ("domain mismatch", "PORT_DOMAIN_MISMATCH"),
                    ("vector length", "VECTOR_LENGTH_MISMATCH"),
                    ("schema violation", "SCHEMA_VALIDATION"),
                ]
                if text in message
            ),
            "SEMANTIC_VALIDATION",
        )
        node = re.search(r"\bnode ([^\s:]+)", message)
        return WebError(code, message, **({"block_id": node.group(1)} if node else {}))

    def mutate(self, task_id, request):
        state = self.artifacts.state(task_id)
        with _edit_lease(state), task_state_lock(state):
            try:
                require_task_epoch(state, request.expected_epoch)
            except ValueError as error:
                raise WebError("STALE_EPOCH", str(error), 409) from error
            active = read_active_ir(state)
            if active is None:
                raise WebError("IR_MISSING", "Planner has not recorded an IR", 409)
            if active["flowgraph_ir_id"] != request.base_ir_id:
                raise WebError(
                    "STALE_IR",
                    "Design changed. Refresh before editing.",
                    409,
                    artifact_id=active["flowgraph_ir_id"],
                )
            original = self.artifacts.object(task_id, "flowgraph-ir.json")
            draft = copy.deepcopy(original)
            draft.pop("artifact", None)
            previous_draft = copy.deepcopy(draft)
            # Review-based Planner lineage does not describe a manual graph edit.
            # Manual ancestry is recorded in a separate immutable operation journal.
            for operation in request.operations:
                self.apply(draft, operation.model_dump())
            if draft == previous_draft:
                try:
                    FlowgraphReferenceValidator().validate(draft, *self.facts(draft))
                except ValueError as error:
                    raise self.error(error) from error
                return {"ir": original, "active_ir": active, "invalidated": False}
            draft.pop("lineage", None)
            try:
                artifact = FlowgraphIrRecorder().record(draft, *self.facts(draft))
            except ValueError as error:
                raise self.error(error) from error
            new_id = artifact["artifact"]["ir_id"]
            changed = new_id != request.base_ir_id
            if changed:
                history = state / "flowgraphs" / f"{new_id}.json"
                if history.exists():
                    prior = self.artifacts.object(task_id, f"flowgraphs/{new_id}.json")
                    if FlowgraphIrRecorder.content_id(prior, "flowgraph-ir") != new_id:
                        raise WebError("IDENTITY_MISMATCH", "IR history was modified")
                    artifact = prior
                else:
                    write_pointer(history, artifact)
                journal = (
                    state / "graph-operations" / f"{active['epoch'] + 1}-{new_id}.json"
                )
                write_pointer(
                    journal,
                    {
                        "schema_version": "graph-operations/v1",
                        "parent_ir_id": request.base_ir_id,
                        "ir_id": new_id,
                        "operations": [op.model_dump() for op in request.operations],
                        "recorded_at": now(),
                    },
                )
                write_pointer(state / "flowgraph-ir.json", artifact)
                active = advance_active_ir(state, new_id, changed=True, previous=active)
                if (state / "design.json").exists():
                    for old in (state / "flowgraphs").glob("*.json"):
                        if old != history:
                            old.unlink()
                self.repository.copy_layout(task_id, request.base_ir_id, new_id)
                self.repository.activity(task_id, "graph-edited")
            return {
                "ir": artifact if changed else original,
                "active_ir": active,
                "invalidated": changed,
            }

    @staticmethod
    def apply(draft, operation):
        op = operation["op"]
        nodes = {n["id"]: n for n in draft["nodes"]}
        if (
            op in {"remove_block", "set_parameter"}
            and operation["block_id"] not in nodes
        ):
            raise WebError(
                "UNKNOWN_NODE", "Unknown block instance", block_id=operation["block_id"]
            )
        if op == "add_block":
            if operation["instance_id"] in nodes:
                raise WebError("DUPLICATE_NODE", "Instance ID already exists")
            draft["nodes"].append(
                {
                    "id": operation["instance_id"],
                    "block_id": operation["block_id"],
                    "description": operation["description"],
                    "parameters": operation["parameters"],
                }
            )
        elif op == "remove_block":
            instance = operation["block_id"]
            draft["nodes"] = [n for n in draft["nodes"] if n["id"] != instance]
            draft["connections"] = [
                e
                for e in draft["connections"]
                if instance not in {e["from"]["node"], e["to"]["node"]}
            ]
        elif op == "set_parameter":
            nodes[operation["block_id"]]["parameters"][operation["parameter"]] = (
                operation["value"]
            )
        elif op in {"connect", "disconnect"}:
            edge = {
                "from": {
                    "node": operation["src"]["block"],
                    "port": operation["src"]["port"],
                },
                "to": {
                    "node": operation["dst"]["block"],
                    "port": operation["dst"]["port"],
                },
            }
            if op == "disconnect":
                if edge not in draft["connections"]:
                    raise WebError("EDGE_MISSING", "Connection does not exist")
                draft["connections"].remove(edge)
            elif edge in draft["connections"]:
                raise WebError("DUPLICATE_EDGE", "Connection already exists")
            else:
                if any(e["to"] == edge["to"] for e in draft["connections"]):
                    raise WebError(
                        "PORT_ALREADY_CONNECTED", "Input is already connected"
                    )
                draft["connections"].append(edge)
        elif op == "set_variable":
            variable = {
                "id": operation["variable_id"],
                "value_type": operation["value_type"],
                "value": operation["value"],
            }
            for index, prior in enumerate(draft["variables"]):
                if prior["id"] == operation["variable_id"]:
                    draft["variables"][index] = variable
                    break
            else:
                draft["variables"].append(variable)
        elif op == "remove_variable":
            if not any(v["id"] == operation["variable_id"] for v in draft["variables"]):
                raise WebError("UNKNOWN_VARIABLE", "Variable does not exist")
            draft["variables"] = [
                v for v in draft["variables"] if v["id"] != operation["variable_id"]
            ]
