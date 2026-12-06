"""One frozen experiment document; no separate core selection or core approval."""

import copy
import shutil

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_artifacts import content_id, read_object, utc_now
from gnu_radio_artifacts.storage import write_immutable, write_pointer
from gnu_radio_flowgraph_ir.assets import bound_asset_ids
from gnu_radio_flowgraph_ir.current import (
    invalidate_after,
    require_task_epoch,
    task_binding,
)
from gnu_radio_flowgraph_ir.embedded import EPB_ID, resolve_embedded_parameters
from gnu_radio_flowgraph_ir.file_formats import encodings, timing
from gnu_radio_flowgraph_ir.paths import relative_path
from gnu_radio_flowgraph_ir.validator import FlowgraphReferenceValidator
from gnu_radio_review.task_spec import TaskSpecStore

from .cases import case_plans
from .design import _external_device_or_network, check_input_basis, validate_predictions
from .fixture_engine import infer as infer_fixture
from .fixtures import FixtureError, contracts
from .fixtures import validate as validate_fixtures


def assets(document):
    return document["simulation_flowgraph"]["assets"]


def require_output_bindings(graph):
    outputs = {asset["id"] for asset in graph["assets"] if asset["direction"] == "output"}
    if missing := outputs - bound_asset_ids(graph):
        raise ValueError(f"experiment output assets need a writer bound with asset_ref: {', '.join(sorted(missing))}")


def _normalize_simulation_graph(document):
    if isinstance(document, dict) and isinstance(document.get("simulation_flowgraph"), dict):
        graph = document["simulation_flowgraph"]
        graph.setdefault("hardware_binding", {"required": False, "devices": []})
        graph.setdefault("unresolved", [])
        graph.setdefault("assumptions", [])
        graph.setdefault("validation", {"status": "not_run"})
    return document


def validate(workflow, document, *, check_writers=False, reused=False, allow_legacy=False):
    _normalize_simulation_graph(document)
    validate_dsp_experiment(document, allow_legacy=allow_legacy)
    original, clearance, index, environment = workflow.original()
    if not reused and document["flowgraph_ir_id"] != original["artifact"]["ir_id"]:
        raise ValueError("experiment belongs to another original design")
    if not reused:
        check_input_basis(document, original, TaskSpecStore().load(workflow.state_dir))
    graph = copy.deepcopy(document["simulation_flowgraph"])
    if graph["hardware_binding"]["required"] or graph["hardware_binding"]["devices"]:
        raise ValueError("experiment must be hardware-free")
    blocks = {b["id"]: b for b in index["blocks"]}
    original_epbs = {n["id"]: n for n in original["nodes"] if n["block_id"] == EPB_ID}
    original_variables = {v["id"]: v for v in original["variables"]}
    original_assets = {a["id"]: a for a in original["assets"]}
    captures = {a["id"]: a for a in graph["assets"]}
    exercised = set()
    for node in graph["nodes"]:
        reference = node.pop("original_epb", None)
        if node["block_id"] == EPB_ID:
            if reference not in original_epbs:
                raise ValueError(f"EPB {node['id']} must reference an approved original EPB")
            if node["parameters"]:
                raise ValueError(f"EPB {node['id']} inherits parameters from its approved original EPB")
            original_node = original_epbs[reference]
            node["embedded_python"] = copy.deepcopy(original_node["embedded_python"])
            node["parameters"] = resolve_embedded_parameters(original_node, original_variables, original_assets)
            for binding in node["parameters"].values():
                if binding["kind"] != "asset_ref":
                    continue
                asset_id = binding["asset_id"]
                source, capture = original_assets[asset_id], captures.get(asset_id)
                if capture is None or capture["direction"] != source["direction"]:
                    raise ValueError(f"EPB {node['id']} requires original {source['direction']} asset {asset_id}")
                if "format" in source:
                    expected = encodings(source["format"])
                    actual = encodings(capture.setdefault("format", source["format"]))
                    if not actual.issubset(expected):
                        raise ValueError(f"EPB {node['id']} asset {asset_id} must preserve the original format")
                for key, value in timing(source).items():
                    metadata = capture.setdefault("metadata", {})
                    if metadata.setdefault(key, value) != value:
                        raise ValueError(f"EPB {node['id']} asset {asset_id} must preserve {key}")
            exercised.add(reference)
            continue
        if reference is not None:
            raise ValueError(f"original_epb requires block_id={EPB_ID}")
        block = blocks.get(node["block_id"])
        if block is None or _external_device_or_network(node["block_id"], block):
            raise ValueError("experiment cannot use hardware, GUI or network blocks")
    if missing := sorted(set(original_epbs) - exercised):
        raise ValueError(f"experiment must include original EPBs: {', '.join(missing)}")
    ports = {}
    FlowgraphReferenceValidator().validate(graph, index, environment, resolved_ports=ports)
    if check_writers:
        require_output_bindings(graph)
    plan = document["simulation_plan"]
    inputs = {a["id"] for a in graph["assets"] if a["direction"] == "input"}
    outputs = {a["id"] for a in graph["assets"] if a["direction"] == "output"}
    for asset in graph["assets"]:
        if "allow_empty" in asset.get("metadata", {}) and type(asset["metadata"]["allow_empty"]) is not bool:
            raise ValueError("asset metadata.allow_empty must be boolean")
        if asset["id"].startswith("fixture:"):
            raise ValueError("fixture: is reserved for measurement-only input references")
        if asset["direction"] == "input" and "sha256" in asset:
            raise ValueError("generated inputs cannot declare a pre-generation SHA256; freeze the fixture spec instead")
        if (
            asset["direction"] == "input"
            and asset["path"] != "fixture://" + asset["id"]
        ):
            raise ValueError("experiment input must use fixture://asset_id")
    cases = case_plans(plan)
    if len({case_id for case_id, _ in cases}) != len(cases):
        raise ValueError("experiment case IDs must be unique")
    formats = {}
    for case_id, case in cases:
        try:
            fixtures = {item["asset_id"]: item["sample_format"] for item in case["fixtures"]}
            if not inputs or not outputs or fixtures.keys() != inputs or len(fixtures) != len(case["fixtures"]):
                raise ValueError("every experiment input needs one generated fixture and an output capture")
            if formats and fixtures != formats:
                raise ValueError("fixture sample format for each input must be the same in all cases")
            formats = fixtures
            if check_writers:
                validate_fixtures(case["fixtures"], graph, ports)
            if any(p["asset_id"] not in outputs for p in case["predictions"]):
                raise ValueError("prediction names an unknown output")
            if outputs != {p["asset_id"] for p in case["predictions"]}:
                raise ValueError("every experiment output requires frozen predictions")
        except FixtureError as error:
            if case_id is not None:
                error.details["case_id"] = case_id
            raise
        except ValueError as error:
            if case_id is None:
                raise
            raise ValueError(f"case {case_id}: {error}") from error
    validate_predictions({**document, "simulation_flowgraph": graph})
    return graph, clearance


def experiment_content_id(
    document,
    clearance_id,
    fixture_generator,
    capture_layout,
    binding,
    epoch,
    verification=None,
    approved_method=None,
):
    inner = content_id(
        "dsp-experiment",
        {
            "document": document,
            "original_clearance_id": clearance_id,
            "fixture_generator": fixture_generator,
            "capture_layout": capture_layout,
        },
    )
    return content_id(
        "dsp-experiment",
        {
            "content_id": inner,
            "task_binding": binding,
            "experiment_epoch": epoch,
            **({"verification": verification} if verification is not None else {}),
            **({"approved_method": approved_method} if approved_method else {}),
        },
    )


def experiment_id(
    workflow,
    document,
    clearance,
    binding,
    epoch,
    verification=None,
    approved_method=None,
):
    return experiment_content_id(
        document,
        clearance["artifact"]["clearance_id"],
        workflow.fixture_generator(document),
        workflow.CAPTURE_LAYOUT,
        binding,
        epoch,
        verification,
        approved_method,
    )


def submit(workflow, document, *, expected_epoch, expected_experiment_id):
    require_task_epoch(workflow.state_dir, expected_epoch)
    pointer = workflow.state_dir / "dsp-experiment.json"
    current = read_object(pointer) if pointer.exists() else None
    if (current or {}).get("artifact", {}).get(
        "experiment_id"
    ) != expected_experiment_id:
        error = ValueError("stale expected_experiment_id; reload the current experiment")
        error.details = {"code": "EXPERIMENT_CHANGED", "read_with": {
            "task_id": workflow.task_id, "scope": "experiment"}}
        raise error
    graph, clearance = validate(workflow, document, check_writers=True)
    binding = task_binding(workflow.state_dir)
    from .verification import execution_basis, subject
    original, _, index, environment = workflow.original()
    dependencies = workflow.execution_dependencies()
    verification = {"subject_id": subject(original, document.get("verification_scope"), index, environment, dependencies),
                    "execution_id": execution_basis(graph, document, dependencies, index)}
    if (
        current
        and current["document"] == document
        and current["artifact"]["original_clearance_id"]
        == clearance["artifact"]["clearance_id"]
        and current["artifact"].get("verification") == verification
        and not current["artifact"].get("approved_method")
        and "execution_source" not in current["artifact"]
    ):
        experiment(workflow, current)
        return {
            "task_id": workflow.task_id,
            "experiment_id": current["artifact"]["experiment_id"],
            "flowgraph_ir_id": document["flowgraph_ir_id"],
            "status": "awaiting_independent_review",
        }
    generation = workflow.state_dir / "experiment-epoch.json"
    epoch = (read_object(generation)["epoch"] if generation.exists() else 0) + 1
    identity = experiment_id(workflow, document, clearance, binding, epoch, verification)
    workflow._attach_fixtures(document, graph, identity, create=False)
    workflow._attach_output_paths(document, graph)
    graph["artifact"] = {"ir_id": identity}
    artifact = {
        "document": copy.deepcopy(document),
        "artifact": {
            "experiment_id": identity,
            "original_clearance_id": clearance["artifact"]["clearance_id"],
            "task_binding": binding,
            "experiment_epoch": epoch,
            "verification": verification,
            "fixture_generator": workflow.fixture_generator(document),
            "recorded_at": utc_now(),
        },
    }
    invalidate_after(workflow.state_dir, "experiment")
    (workflow.state_dir / "method-rerun-fallback.json").unlink(missing_ok=True)
    write_immutable(
        workflow.state_dir / "dsp-experiments" / identity / "experiment.json",
        artifact,
    )
    write_immutable(
        workflow.state_dir / "dsp-experiments" / identity / "original-ir.json",
        original,
    )
    write_pointer(generation, {"epoch": epoch})
    write_pointer(pointer, artifact)
    if (workflow.state_dir / "design.json").exists():
        for old in (workflow.state_dir / "dsp-experiments").iterdir():
            if old.name != identity and old.is_dir():
                shutil.rmtree(old)
    return {
        "task_id": workflow.task_id,
        "experiment_id": identity,
        "flowgraph_ir_id": document["flowgraph_ir_id"],
        "status": "awaiting_independent_review",
    }


def experiment(workflow, artifact, *, verify_assets=True):
    from .verification import (
        RevalidationRequired,
        execution_basis,
        verify_approved_method,
    )

    original, clearance, _, _ = workflow.original()
    historical = workflow.frozen_source is not None
    origin = artifact["artifact"]
    if "execution_source" in origin:
        raise RevalidationRequired("submit a new experiment to replace a retired capture reassessment")
    binding = task_binding(workflow.state_dir)
    if not historical and (
        artifact["document"]["flowgraph_ir_id"] != original["artifact"]["ir_id"]
        or origin.get("task_binding") != binding
        or origin.get("original_clearance_id") != clearance["artifact"]["clearance_id"]
    ):
        raise RevalidationRequired(
            "retained experiment belongs to a prior design or original approval; submit a new experiment or approve reuse/rerun_method"
        )
    approved = origin.get("approved_method")
    is_derived = isinstance(approved, dict)
    if not historical and is_derived:
        verify_approved_method(workflow, artifact, original, clearance)
    if origin.get("fixture_generator") != workflow.fixture_generator(artifact["document"]):
        raise RevalidationRequired("fixture engine changed or legacy fixture spec is unsupported; submit a new declaration for independent experiment review")
    graph, _ = validate(
        workflow, artifact["document"], reused=(historical or is_derived), allow_legacy=True
    )
    epoch = read_object(workflow.state_dir / "experiment-epoch.json")["epoch"]
    if not historical and origin.get("experiment_epoch") != epoch:
        raise ValueError("experiment generation is stale")
    identity = experiment_id(
        workflow,
        artifact["document"],
        {"artifact": {"clearance_id": origin["original_clearance_id"]}},
        origin.get("task_binding"),
        origin.get("experiment_epoch"),
        origin.get("verification"),
        approved,
    )
    if origin["experiment_id"] != identity:
        raise ValueError("experiment content changed after recording")
    if origin.get("verification") and origin["verification"]["execution_id"] != execution_basis(
        graph, artifact["document"], workflow.execution_dependencies(), read_object(workflow.block_index)
    ):
        raise RevalidationRequired(
            "experiment execution dependencies changed; submit the method again for independent review"
        )
    if workflow.expected_experiment_id and workflow.expected_experiment_id != identity:
        raise ValueError("expected experiment differs from current experiment")
    fixture_exp_id = (
        approved["simulation_experiment_id"]
        if is_derived and approved.get("mode") == "reuse"
        else identity
    )
    if verify_assets:
        workflow._attach_fixtures(
            artifact["document"], graph, fixture_exp_id, create=False
        )
    elif "cases" not in artifact["document"]["simulation_plan"]:
        # Display identities without synthesis or capture byte validation.
        # All execution and review paths still verify the actual assets.
        fixtures = {
            f["asset_id"]: f
            for f in artifact["document"]["simulation_plan"]["fixtures"]
        }
        for asset in graph["assets"]:
            if asset["id"] in fixtures:
                asset["path"] = relative_path(
                    workflow.fixture_path(
                        fixture_exp_id,
                        asset["id"],
                        fixtures[asset["id"]]["sample_format"],
                    )
                )
    workflow._attach_output_paths(artifact["document"], graph)
    graph["artifact"] = {"ir_id": identity}
    reuse_view = (
        {
            "verification_reuse": {
                "source_flowgraph_ir_id": approved["source_flowgraph_ir_id"],
                "current_flowgraph_ir_id": original["artifact"]["ir_id"],
                "current_task_binding": binding,
                "simulation_experiment_id": approved["simulation_experiment_id"],
            }
        }
        if is_derived and approved.get("mode") == "reuse"
        else {}
    )
    return {**artifact, "simulation_flowgraph": graph, **reuse_view}


def context(workflow, *, verify_assets=True):
    from .verification import RevalidationRequired

    base = workflow.design_context()
    path = workflow.state_dir / "dsp-experiment.json"
    if not path.exists():
        return {**base, "experiment": None, "review": None, "review_required": None}
    try:
        value = (
            workflow.experiment()
            if verify_assets
            else experiment(workflow, read_object(path), verify_assets=False)
        )
    except RevalidationRequired as error:
        from .verification import current_rerun_fallback

        fallback = current_rerun_fallback(
            workflow.state_dir,
            base["original_ir"]["artifact"]["ir_id"],
            base["original_approval"]["artifact"]["clearance_id"],
        )
        return {
            **base,
            "experiment": None,
            "review": None,
            "review_required": None,
            "retained_experiment_id": read_object(path)["artifact"]["experiment_id"],
            "retained_reason": str(error),
            **({"rerun_fallback": fallback} if fallback else {}),
        }
    review = workflow._read_review(value, optional=True)
    graph = value["simulation_flowgraph"]
    index = read_object(workflow.block_index)
    needed = {n["block_id"] for n in graph["nodes"]} | {
        n["block_id"] for n in base["original_ir"]["nodes"]
    }
    base["block_descriptions"] = [b for b in index["blocks"] if b["id"] in needed]
    plans = case_plans(value["document"]["simulation_plan"])
    analysis = {
        case_id: {fixture["asset_id"]: infer_fixture(fixture) for fixture in plan["fixtures"]}
        for case_id, plan in plans
    }
    return {
        **base,
        "experiment": value,
        "review": review,
        "review_required": review is None,
        "simulation_ports": FlowgraphReferenceValidator().resolve_ports(graph, index),
        "fixture_contract": {
            **base["fixture_contract"],
            "inputs": contracts(graph, FlowgraphReferenceValidator().resolve_ports(graph, index)),
            "analysis": analysis[None] if None in analysis else analysis,
        },
    }
