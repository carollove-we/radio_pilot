from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from gnu_radio_flowgraph_ir import FlowgraphIrRecorder
from gnu_radio_flowgraph_ir.cli import main as flowgraph_main

BLOCK_INDEX = {
    "schema_version": "gnu-radio-block-index/v1",
    "snapshot_id": "blocks-real",
    "blocks": [
        {
            "id": "blocks_file_source",
            "label": "File Source",
            "parameters": [
                {
                    "id": "file",
                    "dtype": "file_open",
                    "has_default": False,
                    "default": None,
                    "options": [],
                },
                {
                    "id": "type",
                    "dtype": "enum",
                    "has_default": True,
                    "default": "complex",
                    "options": ["complex", "float"],
                },
            ],
            "inputs": [],
            "outputs": [
                {"id": "0", "domain": "stream", "dtype": "${ type }"}
            ],
            "semantics": {"hardware_related": False},
        },
        {
            "id": "blocks_complex_to_mag",
            "label": "Complex to Mag",
            "parameters": [],
            "inputs": [{"id": "0", "domain": "stream", "dtype": "complex"}],
            "outputs": [{"id": "0", "domain": "stream", "dtype": "float"}],
            "semantics": {"hardware_related": False},
        },
        {
            "id": "blocks_wavfile_sink",
            "label": "WAV File Sink",
            "parameters": [
                {
                    "id": "file",
                    "dtype": "file_save",
                    "has_default": False,
                    "default": None,
                    "options": [],
                },
                {
                    "id": "samp_rate",
                    "dtype": "int",
                    "has_default": False,
                    "default": None,
                    "options": [],
                },
            ],
            "inputs": [{"id": "0", "domain": "stream", "dtype": "float"}],
            "outputs": [],
            "semantics": {"hardware_related": False},
        },
    ],
}

ENVIRONMENT = {
    "schema_version": "gnu-radio-environment/v1",
    "snapshot_id": "environment-real",
    "gnuradio_version": "3.10.9.2",
    "devices": [],
}


def flowgraph_document() -> dict:
    return {
        "schema_version": "flowgraph-ir/v1",
        "intent": "demodulate an AM IQ file to WAV",
        "target": {"backend": "grc", "gnuradio_version": "3.10.9.2"},
        "provenance": {
            "block_snapshot_id": "blocks-real",
            "environment_snapshot_id": "environment-real",
        },
        "hardware_binding": {"required": False, "devices": []},
        "assets": [
            {
                "id": "iq_input",
                "kind": "file",
                "direction": "input",
                "path": "/tmp/input.cf32",
                "format": "complex-f32-le",
            },
            {
                "id": "wav_output",
                "kind": "file",
                "direction": "output",
                "path": "/tmp/output.wav",
                "format": "wav-f32",
            },
        ],
        "variables": [
            {"id": "audio_rate", "value_type": "integer", "value": 48000}
        ],
        "nodes": [
            {
                "id": "source",
                "block_id": "blocks_file_source",
                "description": "IQ file source",
                "parameters": {
                    "file": {"kind": "asset_ref", "asset_id": "iq_input"},
                    "type": {"kind": "catalog_symbol", "value": "complex"},
                },
            },
            {
                "id": "envelope",
                "block_id": "blocks_complex_to_mag",
                "description": "AM envelope detector",
                "parameters": {},
            },
            {
                "id": "sink",
                "block_id": "blocks_wavfile_sink",
                "description": "WAV output",
                "parameters": {
                    "file": {"kind": "asset_ref", "asset_id": "wav_output"},
                    "samp_rate": {
                        "kind": "variable_ref",
                        "variable_id": "audio_rate",
                    },
                },
            },
        ],
        "connections": [
            {
                "from": {"node": "source", "port": "0"},
                "to": {"node": "envelope", "port": "0"},
            },
            {
                "from": {"node": "envelope", "port": "0"},
                "to": {"node": "sink", "port": "0"},
            },
        ],
        "unresolved": [],
        "assumptions": ["Input IQ already has a 48 kHz sample rate."],
        "validation": {
            "status": "not_run",
            "statement": "Compilation and simulation have not run.",
        },
    }


def source_review(flowgraph_ir: dict, verdict: str = "revise") -> dict:
    document = {
        "schema_version": "dsp-review/v1",
        "flowgraph_ir_id": flowgraph_ir["artifact"]["ir_id"],
        "review_state_id": "review-state-0000000000000000",
        "provenance": copy.deepcopy(flowgraph_ir["provenance"]),
        "verdict": verdict,
        "summary": "Revise the complete formal flowgraph.",
        "confirmed_facts": [],
        "contradictions": [],
        "risks": [],
        "alternatives": [],
        "questions": [],
        "review_scope": {
            "status": "advisory_unvalidated",
            "statement": "No simulation has run.",
        },
    }
    document["artifact"] = {
        "review_id": FlowgraphIrRecorder.content_id(document, "dsp-review"),
        "recorded_at": "2026-09-21T00:00:00Z",
        "status": "advisory_unvalidated",
    }
    return document


class FlowgraphIrRecorderTests(unittest.TestCase):
    def setUp(self):
        self.recorder = FlowgraphIrRecorder(
            clock=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc)
        )

    def test_records_formal_ir_without_claiming_dsp_validation(self):
        artifact = self.recorder.record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)

        self.assertEqual("flowgraph_unvalidated", artifact["artifact"]["status"])
        self.assertEqual("flowgraph_schema", artifact["artifact"]["checked"][0])
        self.assertIn("dsp_correctness", artifact["artifact"]["not_checked"])
        self.assertTrue(artifact["artifact"]["ir_id"].startswith("flowgraph-ir-"))

    def test_rejects_unknown_block_and_stale_snapshots(self):
        document = flowgraph_document()
        document["nodes"][0]["block_id"] = "invented_block"
        with self.assertRaisesRegex(ValueError, "unknown block"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["provenance"]["block_snapshot_id"] = "stale"
        with self.assertRaisesRegex(ValueError, "block_snapshot_id"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["target"]["gnuradio_version"] = "3.9"
        with self.assertRaisesRegex(ValueError, "target.gnuradio_version"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_schema_rejects_missing_fields_and_agent_owned_artifact(self):
        document = flowgraph_document()
        del document["connections"]
        with self.assertRaisesRegex(ValueError, "schema violation.*connections"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["artifact"] = {"status": "validated"}
        with self.assertRaisesRegex(ValueError, "schema violation.*artifact"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_rejects_bad_parameter_and_binding_references(self):
        document = flowgraph_document()
        document["nodes"][0]["parameters"]["invented"] = {
            "kind": "literal",
            "value_type": "integer",
            "value": 1,
        }
        with self.assertRaisesRegex(ValueError, "unknown parameter"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        del document["nodes"][0]["parameters"]["file"]
        with self.assertRaisesRegex(ValueError, "missing required parameter"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["nodes"][2]["parameters"]["samp_rate"]["variable_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "unknown variable"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["variables"][0]["value_type"] = "string"
        document["variables"][0]["value"] = "48000"
        with self.assertRaisesRegex(ValueError, "expects integer"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["assets"][0]["direction"] = "output"
        with self.assertRaisesRegex(ValueError, "requires an input asset"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["nodes"][0]["parameters"]["type"]["value"] = "byte"
        with self.assertRaisesRegex(ValueError, "unknown catalog symbol"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_raw_parameters_with_options_require_catalog_symbols_except_booleans(self):
        index = copy.deepcopy(BLOCK_INDEX)
        index["blocks"][1]["parameters"] = [
            {
                "id": "win",
                "dtype": "raw",
                "has_default": True,
                "default": "window.WIN_HAMMING",
                "options": ["window.WIN_HAMMING", "window.WIN_KAISER"],
            },
            {
                "id": "mute",
                "dtype": "raw",
                "has_default": True,
                "default": "False",
                "options": ["True", "False"],
            },
        ]
        document = flowgraph_document()
        document["nodes"][1]["parameters"] = {
            "win": {"kind": "literal", "value_type": "string", "value": "window.WIN_KAISER"},
            "mute": {"kind": "literal", "value_type": "boolean", "value": False},
        }
        with self.assertRaisesRegex(ValueError, "catalog_symbol"):
            self.recorder.record(document, index, ENVIRONMENT)

        document["nodes"][1]["parameters"]["win"] = {
            "kind": "catalog_symbol",
            "value": "window.WIN_INVALID",
        }
        with self.assertRaisesRegex(ValueError, "unknown catalog symbol"):
            self.recorder.record(document, index, ENVIRONMENT)

        document["nodes"][1]["parameters"]["win"] = {
            "kind": "catalog_symbol",
            "value": "window.WIN_KAISER",
        }
        self.recorder.record(document, index, ENVIRONMENT)

        document["nodes"][1]["parameters"]["mute"] = {
            "kind": "literal",
            "value_type": "string",
            "value": "False",
        }
        with self.assertRaisesRegex(ValueError, "catalog_symbol"):
            self.recorder.record(document, index, ENVIRONMENT)

    def test_rejects_invalid_connections_and_orphans(self):
        document = flowgraph_document()
        document["connections"][0]["from"]["port"] = "missing"
        with self.assertRaisesRegex(ValueError, "no output port"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["nodes"][0]["parameters"]["type"]["value"] = "float"
        with self.assertRaisesRegex(ValueError, "dtype mismatch"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

        document = flowgraph_document()
        document["connections"] = document["connections"][:1]
        with self.assertRaisesRegex(ValueError, "orphan node"):
            self.recorder.record(document, BLOCK_INDEX, ENVIRONMENT)

    def test_records_full_flowgraph_revision_with_review_lineage(self):
        parent = self.recorder.record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        review = source_review(parent)
        revised = flowgraph_document()
        revised["assumptions"] = ["Input IQ has a verified 48 kHz sample rate."]
        revised["lineage"] = {
            "parent_flowgraph_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": review["artifact"]["review_id"],
            "addressed_findings": ["RATE_ASSUMPTION"],
        }

        artifact = self.recorder.record(
            revised,
            BLOCK_INDEX,
            ENVIRONMENT,
            parent_flowgraph=parent,
            source_review=review,
        )

        self.assertIn("revision_lineage", artifact["artifact"]["checked"])
        self.assertNotEqual(parent["artifact"]["ir_id"], artifact["artifact"]["ir_id"])

    def test_rejects_lineage_only_revision(self):
        parent = self.recorder.record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        review = source_review(parent)
        revised = flowgraph_document()
        revised["lineage"] = {
            "parent_flowgraph_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": review["artifact"]["review_id"],
            "addressed_findings": ["NO_CHANGE"],
        }

        with self.assertRaisesRegex(ValueError, "does not change flowgraph content"):
            self.recorder.record(
                revised,
                BLOCK_INDEX,
                ENVIRONMENT,
                parent_flowgraph=parent,
                source_review=review,
            )

    def test_downstream_failure_lineage_requires_matching_verified_evidence(self):
        parent = self.recorder.record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        review = source_review(parent, "plausible")
        revised = flowgraph_document()
        revised["assumptions"] = ["Corrected after a failed DSP experiment."]
        revised["lineage"] = {
            "parent_flowgraph_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": review["artifact"]["review_id"],
            "addressed_findings": ["DSP_GAIN"],
            "source_failure": {"kind": "dsp_simulation",
                               "artifact_id": "dsp-simulation-report-0123456789abcdef"},
        }
        with self.assertRaisesRegex(ValueError, "source failure is missing"):
            self.recorder.record(revised, BLOCK_INDEX, ENVIRONMENT,
                                 parent_flowgraph=parent, source_review=review)
        evidence = {**revised["lineage"]["source_failure"],
                    "flowgraph_ir_id": parent["artifact"]["ir_id"]}
        artifact = self.recorder.record(revised, BLOCK_INDEX, ENVIRONMENT,
                                        parent_flowgraph=parent, source_review=review,
                                        source_failure=evidence)
        self.assertIn("revision_lineage", artifact["artifact"]["checked"])

    def test_experiment_review_failure_can_justify_planner_revision(self):
        parent = self.recorder.record(flowgraph_document(), BLOCK_INDEX, ENVIRONMENT)
        review = source_review(parent, "plausible")
        revised = flowgraph_document()
        revised["assumptions"] = ["Corrected after DSP core review."]
        experiment_review_id = "dsp-experiment-review-0123456789abcdef"
        revised["lineage"] = {
            "parent_flowgraph_ir_id": parent["artifact"]["ir_id"],
            "source_review_id": review["artifact"]["review_id"],
            "addressed_findings": ["CORE_BOUNDARY"],
            "source_failure": {"kind": "experiment_review", "artifact_id": experiment_review_id},
        }
        with self.assertRaisesRegex(ValueError, "source failure is missing"):
            self.recorder.record(revised, BLOCK_INDEX, ENVIRONMENT,
                                 parent_flowgraph=parent, source_review=review)
        artifact = self.recorder.record(
            revised, BLOCK_INDEX, ENVIRONMENT,
            parent_flowgraph=parent, source_review=review,
            source_failure={"kind": "experiment_review", "artifact_id": experiment_review_id,
                            "flowgraph_ir_id": parent["artifact"]["ir_id"],
                            "finding_codes": ["CORE_BOUNDARY"]},
        )
        self.assertIn("revision_lineage", artifact["artifact"]["checked"])
        with self.assertRaisesRegex(ValueError, "addressed findings"):
            self.recorder.record(
                revised, BLOCK_INDEX, ENVIRONMENT,
                parent_flowgraph=parent, source_review=review,
                source_failure={"kind": "experiment_review", "artifact_id": experiment_review_id,
                                "flowgraph_ir_id": parent["artifact"]["ir_id"],
                                "finding_codes": ["UNRELATED"]},
            )


class FlowgraphIrCliTests(unittest.TestCase):
    def test_active_ir_generation_invalidates_only_current_downstream_pointers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "runs" / "task-test"
            index = root / "index.json"
            environment_path = root / "environment.json"
            index.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            common = ["--state-dir", str(state), "--index", str(index),
                      "--environment", str(environment_path)]

            def emit(document: dict) -> dict:
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = flowgraph_main(["--document", json.dumps(document), *common])
                self.assertEqual(0, code, err.getvalue())
                return json.loads(out.getvalue())

            first = emit(flowgraph_document())
            self.assertEqual(1, first["active_ir"]["epoch"])
            pointer_names = ("dsp-review.json", "reviewer-clearance.json",
                             "dsp-experiment.json", "dsp-experiment-review.json",
                             "dsp-analysis.json")
            for name in pointer_names:
                (state / name).write_text("{}", encoding="utf-8")
            immutable = state / "flowgraphs" / f"{first['artifact']['ir_id']}.json"
            before = immutable.read_bytes()

            rebased_environment = {**ENVIRONMENT, "snapshot_id": "environment-rebased"}
            environment_path.write_text(json.dumps(rebased_environment), encoding="utf-8")
            rebased_document = flowgraph_document()
            rebased_document["provenance"]["environment_snapshot_id"] = "environment-rebased"
            second = emit(rebased_document)
            self.assertEqual(2, second["active_ir"]["epoch"])
            self.assertNotEqual(first["artifact"]["ir_id"], second["artifact"]["ir_id"])
            self.assertEqual(before, immutable.read_bytes())
            for name in ("dsp-review.json", "reviewer-clearance.json"):
                self.assertFalse((state / name).exists())
            for name in ("dsp-experiment.json", "dsp-experiment-review.json", "dsp-analysis.json"):
                self.assertTrue((state / name).exists())

            (state / "reviewer-clearance.json").write_text("{}", encoding="utf-8")
            repeated = emit(rebased_document)
            self.assertEqual(2, repeated["active_ir"]["epoch"])
            self.assertTrue((state / "reviewer-clearance.json").exists())

            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            restored = emit(flowgraph_document())
            self.assertEqual(3, restored["active_ir"]["epoch"])
            self.assertEqual(first["artifact"]["ir_id"], restored["artifact"]["ir_id"])
            self.assertEqual(before, immutable.read_bytes())
            self.assertFalse((state / "reviewer-clearance.json").exists())

    def test_ir_can_rebase_after_environment_changes_even_if_old_review_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "runs" / "task-test"
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            index_path.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")
            common = [
                "--state-dir", str(state_dir), "--index", str(index_path),
                "--environment", str(environment_path),
            ]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                first_code = flowgraph_main([
                    "--document", json.dumps(flowgraph_document()), *common,
                ])
            changed_environment = {**ENVIRONMENT, "snapshot_id": "environment-new"}
            environment_path.write_text(json.dumps(changed_environment), encoding="utf-8")
            rebased = flowgraph_document()
            rebased["provenance"]["environment_snapshot_id"] = "environment-new"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                rebase_code = flowgraph_main(["--document", json.dumps(rebased), *common])
            current = json.loads((state_dir / "flowgraph-ir.json").read_text())
            (state_dir / "dsp-review.json").write_text(json.dumps(source_review(current)))
            newest_environment = {**ENVIRONMENT, "snapshot_id": "environment-newer"}
            environment_path.write_text(json.dumps(newest_environment), encoding="utf-8")
            replacement = flowgraph_document()
            replacement["provenance"]["environment_snapshot_id"] = "environment-newer"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                second_rebase_code = flowgraph_main([
                    "--document", json.dumps(replacement), *common,
                ])
            latest = json.loads((state_dir / "flowgraph-ir.json").read_text())

        self.assertEqual(0, first_code)
        self.assertEqual(0, rebase_code)
        self.assertEqual("environment-new", current["provenance"]["environment_snapshot_id"])
        self.assertEqual(0, second_rebase_code)
        self.assertEqual("environment-newer", latest["provenance"]["environment_snapshot_id"])

    def test_state_directory_derives_current_and_history_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_dir = root / "runs" / "task-test"
            index_path = root / "index.json"
            environment_path = root / "environment.json"
            index_path.write_text(json.dumps(BLOCK_INDEX), encoding="utf-8")
            environment_path.write_text(json.dumps(ENVIRONMENT), encoding="utf-8")

            stdout = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = flowgraph_main(
                    [
                        "--document",
                        json.dumps(flowgraph_document()),
                        "--state-dir",
                        str(state_dir),
                        "--index",
                        str(index_path),
                        "--environment",
                        str(environment_path),
                    ]
                )
            result = json.loads(stdout.getvalue())
            current_exists = (state_dir / "flowgraph-ir.json").exists()
            history_exists = (
                state_dir / "flowgraphs" / f"{result['artifact']['ir_id']}.json"
            ).exists()

        self.assertEqual(0, code)
        self.assertEqual(str(state_dir), result["state_dir"])
        self.assertTrue(current_exists)
        self.assertTrue(history_exists)


if __name__ == "__main__":
    unittest.main()
