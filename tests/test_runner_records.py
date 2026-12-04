"""Real worker tests for single-generation, direct-destination Runner semantics."""

import copy
import json
import os
import struct
import tempfile
import time
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_execution.outputs import RunOutputs
from gnu_radio_execution.records import RunExpired, RunnerBusy, RunRecord
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_hardware import HardwareExecution
from gnu_radio_validation import file_digest


class RunnerRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "task-1234567890abcdef"
        self.state.mkdir()
        write_pointer(
            self.state / "task-spec.json",
            {"source_session_id": "runner-test-" + self.root.name},
        )
        self.target = self.root / "target.cf32"

    def context(self, **metadata):
        return {
            "compiled": {},
            "inputs": [],
            "gui": False,
            "hardware": False,
            "delivery": {"experiment_id": "experiment-test"},
            "outputs": [{"asset_id": "result", "path": str(self.target)}],
            "ir": {
                "assets": [
                    {
                        "id": "result",
                        "path": str(self.target),
                        "format": "cf32_le",
                        "metadata": metadata,
                    }
                ],
                "nodes": [
                    {
                        "id": "sink",
                        "block_id": "blocks_file_sink",
                        "parameters": {
                            "file": {"kind": "asset_ref", "asset_id": "result"},
                            "append": {"kind": "literal", "value": False},
                        },
                    }
                ],
                "connections": [],
            },
            "index": {"blocks": []},
        }

    def executor(
        self,
        *,
        append=False,
        payload=b"12345678",
        fail=False,
        hang=False,
        emit=True,
        **metadata,
    ):
        source = self.root / "graph.py"
        source.write_text(f"""
import threading
from pathlib import Path
class task_1234567890abcdef:
    def __init__(self):
        self.done = threading.Event()
    def start(self):
        print("worker started", flush=True)
        if {emit!r}:
            with Path({str(self.target)!r}).open({"ab" if append else "wb"!r}) as stream:
                stream.write({payload!r})
        if {fail!r}:
            raise RuntimeError("deliberate failure after write")
    def wait(self):
        if {hang!r}:
            self.done.wait()
    def stop(self):
        self.done.set()
        print("worker stopped", flush=True)
""")
        context = self.context(**metadata)
        context["ir"]["nodes"][0]["parameters"]["append"]["value"] = append
        context["compiled"] = {
            "python_path": str(source),
            "python_sha256": file_digest(source),
            "flowgraph_ir_id": "flowgraph-ir-test",
            "report_id": "compiled-test",
        }
        executor = FinalFlowgraphExecutor(
            self.state,
            self.state.name,
            self.root / "index",
            self.root / "env",
            expected_ir_id="flowgraph-ir-test",
            expected_experiment_id="experiment-test",
            expected_review_id="review-test",
        )
        executor.prepare = Mock(side_effect=lambda: copy.deepcopy(context))
        executor.workflow.approved = Mock()
        return executor

    def test_direct_write_latest_record_and_expired_id_after_restart(self):
        runner = self.executor()
        first = runner.run()
        record = RunRecord(self.state)
        self.assertEqual("executed", first["outcome"], first)
        self.assertEqual("valid", first["output_status"])
        self.assertEqual(b"12345678", self.target.read_bytes())
        self.assertEqual(
            {"stdout.log", "stderr.log", "report.json"},
            {p.name for p in record.directory.iterdir()},
        )
        self.assertEqual(record.directory, self.state.parent / record.task_hash)
        self.assertIn("worker stopped", (record.directory / "stdout.log").read_text())
        second = runner.run()
        self.assertEqual(first["task_hash"], second["task_hash"])
        self.assertNotEqual(first["run_id"], second["run_id"])
        with self.assertRaises(RunExpired):
            FinalFlowgraphExecutor.read(self.state, first["run_id"])
        self.assertEqual(
            second, FinalFlowgraphExecutor.read(self.state, second["run_id"])
        )
        self.assertFalse((self.state / "executions").exists())
        self.assertFalse((self.state / "execution.json").exists())

    def test_append_and_overwrite_follow_graph_and_confirmation(self):
        self.target.write_bytes(b"old data")
        runner = self.executor(append=True)
        plan = runner.run_plan(runner.prepare())
        self.assertEqual("append", plan["outputs"][0]["writers"][0]["mode"])
        report = runner.run()
        self.assertEqual(b"old data12345678", self.target.read_bytes())
        self.assertEqual(8, report["outputs"][0]["before"]["bytes"])
        self.executor().run()
        self.assertEqual(b"12345678", self.target.read_bytes())

    def test_old_file_cannot_count_as_new_output(self):
        self.target.write_bytes(b"old data")
        result = self.executor(emit=False).run()
        self.assertEqual("executed", result["process_outcome"])
        self.assertEqual("output_missing", result["outcome"])
        self.assertEqual("unchanged", result["outputs"][0]["status"])
        self.assertEqual(b"old data", self.target.read_bytes())
        self.assertEqual(file_digest(self.target), result["outputs"][0]["sha256"])

    def test_failed_process_preserves_partial_file_and_diagnostics(self):
        result = self.executor(payload=b"partial", fail=True).run()
        self.assertEqual("runtime_failed", result["process_outcome"])
        self.assertEqual("incomplete", result["output_status"])
        self.assertEqual(b"partial", self.target.read_bytes())
        self.assertIn(
            "deliberate failure",
            (RunRecord(self.state).directory / "stderr.log").read_text(),
        )
        self.assertEqual(result, RunRecord(self.state).read())

    def test_startup_exception_is_persisted_and_does_not_replace_destination(self):
        runner = self.executor()
        runner.prepare()[
            "compiled"
        ]  # The source is removed only after gate validation.
        source = self.root / "graph.py"
        source.unlink()
        self.target.write_bytes(b"old data")
        result = runner.run()
        self.assertEqual("runtime_failed", result["process_outcome"])
        self.assertIn("FileNotFoundError", result["error"])
        self.assertEqual(b"old data", self.target.read_bytes())
        self.assertEqual("finished", RunRecord(self.state).read()["status"])

    def test_running_switch_stop_and_task_and_output_locks(self):
        runner = self.executor(hang=True)
        runner.duration_seconds = 5
        with ThreadPoolExecutor() as pool:
            future = pool.submit(runner.run)
            self.addCleanup(runner.stop)
            record = RunRecord(self.state)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if record.exists and record.read()["status"] == "running":
                    break
                time.sleep(0.03)
            self.assertEqual("running", record.read()["status"])
            active_id = record.read()["run_id"]
            with self.assertRaises((BlockingIOError, RunnerBusy)):
                runner.run()
            other = self.root / "task-fedcba0987654321"
            other.mkdir()
            write_pointer(
                other / "task-spec.json", {"source_session_id": "another-session"}
            )
            other_record = RunRecord(other)
            with (
                self.assertRaises(RunnerBusy),
                other_record.lease(runner.prepare()["outputs"]),
            ):
                self.fail("A second Runner acquired the same output")
            self.assertFalse(other_record.exists)
            self.assertEqual(active_id, record.read()["run_id"])
            runner.stop()
            result = future.result(timeout=8)
        self.assertEqual("stopped", result["process_outcome"])
        self.assertTrue(result["lifecycle"]["wait_completed"])
        with other_record.lease(runner.prepare()["outputs"]):
            pass

    def test_rejected_gate_preserves_record_and_logs(self):
        runner = self.executor()
        previous = runner.run()
        logs = (RunRecord(self.state).directory / "stdout.log").read_bytes()
        runner.prepare.side_effect = ValueError("approval stale")
        with self.assertRaisesRegex(ValueError, "stale"):
            runner.run()
        self.assertEqual(previous, RunRecord(self.state).read())
        self.assertEqual(
            logs, (RunRecord(self.state).directory / "stdout.log").read_bytes()
        )

    def test_hardware_shares_direct_outputs_records_and_output_locks(self):
        software = self.executor()
        previous = software.run()
        context = software.prepare()
        context.update(binding={"flowgraph_ir_id": "flowgraph-ir-test"}, devices=[])
        hardware = HardwareExecution(
            self.state,
            self.state.name,
            self.root / "index",
            self.root / "env",
            expected_ir_id="flowgraph-ir-test",
            expected_experiment_id="experiment-test",
            expected_review_id="review-test",
        )
        hardware.check_approval = Mock(
            return_value=(
                {"observations": []},
                {"expires_at": time.time() + 30},
                context,
            )
        )
        hardware.context = Mock(return_value=context)
        hardware.probes = Mock(return_value=[])
        # Device list is empty and probes are mocked: this never opens hardware.
        other = self.root / "task-fedcba0987654321"
        other.mkdir()
        write_pointer(other / "task-spec.json", {"source_session_id": "other-session"})
        with RunRecord(other).lease(context["outputs"]), self.assertRaises(RunnerBusy):
            hardware.run("preflight-test", "approval-test")
        self.assertEqual(previous, RunRecord(self.state).read())
        report = hardware.run("preflight-test", "approval-test")
        self.assertEqual("executed", report["outcome"], report)
        self.assertEqual("hardware", report["mode"])
        self.assertEqual(previous["task_hash"], report["task_hash"])
        self.assertEqual(b"12345678", self.target.read_bytes())
        with self.assertRaises(RunExpired):
            FinalFlowgraphExecutor.read(self.state, previous["run_id"])
        self.assertEqual(
            report, HardwareExecution.read(self.state, "runtime", report["run_id"])
        )

    def test_epoch_does_not_change_directory_but_is_recorded_separately(self):
        binding = {
            "session_id": "epoch-session",
            "task_id": self.state.name,
            "epoch": 1,
        }
        with patch("gnu_radio_execution.records.task_binding", return_value=binding):
            first = RunRecord(self.state)
            report = first.start(
                run_id="execution-" + "1" * 16, mode="software", flowgraph_ir_id="ir-A"
            )
        binding = {**binding, "epoch": 2}
        with patch("gnu_radio_execution.records.task_binding", return_value=binding):
            second = RunRecord(self.state)
            latest = second.start(
                run_id="execution-" + "2" * 16, mode="software", flowgraph_ir_id="ir-B"
            )
            self.assertEqual(first.directory, second.directory)
            self.assertEqual(2, latest["epoch"])
            with self.assertRaises(RunExpired):
                second.read(report["run_id"])

    def test_output_lock_is_shared_across_different_project_roots(self):
        first = RunRecord(self.state)
        other = self.root / "other-runs" / "task-fedcba0987654321"
        other.mkdir(parents=True)
        write_pointer(other / "task-spec.json", {"source_session_id": "other-project"})
        outputs = [{"asset_id": "shared", "path": str(self.target)}]
        with (
            first.lease(outputs),
            patch.dict(os.environ, {"GRA_ROOT": str(self.root / "other-project")}),
            self.assertRaises(RunnerBusy),
            RunRecord(other).lease(outputs),
        ):
            self.fail("An output lock must span project roots")

    def test_finished_log_validation_is_cached_but_detects_restored_mtime(self):
        runner = self.executor()
        runner.run()
        record = RunRecord(self.state)
        with patch(
            "gnu_radio_execution.records.file_digest", wraps=file_digest
        ) as digest:
            record.read()
            record.read()
            self.assertEqual(2, digest.call_count)
        path = record.directory / "stdout.log"
        before = path.stat()
        path.write_bytes(b"Z" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "modified"):
            record.read()

    def test_start_removes_replaced_legacy_runner_records(self):
        for name in ("executions", "hardware-runs"):
            directory = self.state / name / "old-run"
            directory.mkdir(parents=True)
            (directory / "stdout.log").write_text("old logs")
        for name in ("execution.json", "hardware-runtime.json"):
            (self.state / name).write_text("old report")
        report = self.executor().run()
        self.assertEqual("executed", report["outcome"])
        for name in (
            "executions",
            "hardware-runs",
            "execution.json",
            "hardware-runtime.json",
        ):
            self.assertFalse((self.state / name).exists())

    def test_empty_and_length_contracts(self):
        for metadata, expected in (
            ({}, "output_incomplete"),
            ({"allow_empty": True}, "executed"),
            ({"allow_empty": True, "expected_bytes": 8}, "output_incomplete"),
        ):
            with self.subTest(metadata=metadata):
                result = self.executor(payload=b"", **metadata).run()
                self.assertEqual(expected, result["outcome"], result)
                self.assertEqual("executed", result["process_outcome"])
        result = self.executor(expected_frames=2).run()
        self.assertEqual("output_incomplete", result["outcome"])

    def test_nonfinite_output_invalidates_artifact_but_preserves_report(self):
        raw = struct.pack("<ff", 1.0, float("nan"))
        result = self.executor(payload=raw).run()
        self.assertEqual("executed", result["process_outcome"])
        self.assertEqual("output_incomplete", result["outcome"])
        self.assertEqual(["result"], result["incomplete_outputs"])
        output = result["outputs"][0]
        self.assertEqual("invalid", output["status"])
        self.assertIn("non-finite cf32_le sample component (nan)", output["error"])
        self.assertIn("byte offset 4", output["error"])
        self.assertNotIn("metrics", output)
        self.assertEqual(raw, self.target.read_bytes())
        self.assertEqual(result, RunRecord(self.state).read(result["run_id"]))
        json.dumps(result, allow_nan=False)

    def test_raw_validation_reads_past_the_metrics_prefix_using_declared_encoding(self):
        self.target = self.root / "values.bin"
        context = self.context()
        context["ir"]["assets"][0]["format"] = "f32_le"
        outputs = RunOutputs(context)
        offset = 2_000_000 * 4
        with self.target.open("wb") as destination:
            destination.seek(offset)
            destination.write(struct.pack("<f", float("-inf")))
        output = outputs.collect()["outputs"][0]
        self.assertEqual("invalid", output["status"])
        self.assertIn("non-finite f32_le sample component (-inf)", output["error"])
        self.assertIn(f"byte offset {offset}", output["error"])

    def test_large_finite_components_keep_finite_metrics(self):
        outputs = RunOutputs(self.context())
        self.target.write_bytes(struct.pack("<ffff", *(3e38,) * 4))
        output = outputs.collect()["outputs"][0]
        self.assertEqual("valid", output["status"])
        self.assertGreater(output["metrics"]["peak_amplitude"], 3e38)
        json.dumps(output, allow_nan=False)

    def test_truncated_wav_detected_even_when_header_claims_full_length(self):
        self.target = self.root / "target.wav"
        context = self.context()
        context["ir"]["assets"][0]["format"] = "wav_pcm16"
        outputs = RunOutputs(context)
        with wave.open(str(self.target), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\\0" * 200)
        self.target.write_bytes(self.target.read_bytes()[:-20])
        report = outputs.collect()
        self.assertEqual("incomplete", report["output_status"])
        self.assertIn("WAV payload", " ".join(report["outputs"][0]["issues"]))

    def test_output_destination_rejects_internal_state_other_tasks_and_protected_repo_dirs(self):
        from gnu_radio_flowgraph_ir.paths import project_root

        record = RunRecord(self.state)
        other = self.root / "task-fedcba0987654321"
        other.mkdir()
        write_pointer(other / "task-spec.json", {"source_session_id": "other"})
        other_record = RunRecord(other)
        forbidden = [
            self.state / "dsp-review.json",
            record.directory / "report.json",
            other / "flowgraph-ir.json",
            other_record.directory / "stdout.log",
            project_root() / "src" / "injected.py",
            project_root() / ".cache" / "injected.cf32",
            project_root() / ".git" / "HEAD",
        ]
        for path in forbidden:
            with (
                self.subTest(path=str(path)),
                self.assertRaisesRegex(ValueError, "cannot target"),
                record.lease([{"asset_id": "bad", "path": str(path)}]),
            ):
                self.fail(f"forbidden output path was accepted: {path}")

    def test_input_shared_locks_allow_concurrent_reads_but_block_concurrent_writer(self):
        first = RunRecord(self.state)
        other = self.root / "task-fedcba0987654321"
        other.mkdir()
        write_pointer(other / "task-spec.json", {"source_session_id": "other"})
        second = RunRecord(other)
        shared = [{"asset_id": "shared", "path": str(self.target)}]

        with first.lease([], inputs=shared), second.lease([], inputs=shared):
            pass

        with (
            first.lease(shared),
            self.assertRaises(RunnerBusy),
            second.lease([], inputs=shared),
        ):
            self.fail("reader must contend with an active writer")

        with (
            second.lease([], inputs=shared),
            self.assertRaises(RunnerBusy),
            first.lease(shared),
        ):
            self.fail("writer must contend with an active reader")

    def test_start_clears_logs_before_publishing_new_report(self):
        record = RunRecord(self.state)
        record.directory.mkdir(parents=True, exist_ok=True)
        (record.directory / "stdout.log").write_bytes(b"stale log bytes")
        observed_log = []
        original_save = record.save

        def spy_save(report):
            observed_log.append((record.directory / "stdout.log").read_bytes())
            return original_save(report)

        with patch.object(record, "save", side_effect=spy_save):
            record.start(
                run_id="execution-" + "a" * 16,
                mode="software",
                flowgraph_ir_id="ir-test",
            )
        self.assertEqual([b""], observed_log)

    def test_small_json_output_is_returned_inline_and_stale_json_is_not(self):
        import json

        self.target = self.root / "result.json"
        payload = json.dumps({"peak_hz": 1000.0, "snr_db": 24.5, "ok": True}).encode()
        runner = self.executor(payload=payload)
        original_prepare = runner.prepare

        def prepare_json():
            ctx = original_prepare()
            ctx["ir"]["assets"][0]["format"] = "json"
            return ctx

        runner.prepare = Mock(side_effect=prepare_json)
        report = runner.run()
        self.assertEqual("executed", report["outcome"], report)
        output = report["outputs"][0]
        self.assertEqual("json", output["content_format"])
        self.assertFalse(output["content_truncated"])
        self.assertEqual({"peak_hz": 1000.0, "snr_db": 24.5, "ok": True}, output["content"])
        self.assertEqual(report, FinalFlowgraphExecutor.read(self.state, report["run_id"]))

        # An untouched pre-existing JSON file must not be exposed as fresh output.
        stale_runner = self.executor(emit=False)
        stale_prepare = stale_runner.prepare
        stale_runner.prepare = Mock(
            side_effect=lambda: {
                **stale_prepare(),
                "ir": {
                    **stale_prepare()["ir"],
                    "assets": [{**stale_prepare()["ir"]["assets"][0], "format": "json"}],
                },
            }
        )
        stale = stale_runner.run()
        self.assertEqual("unchanged", stale["outputs"][0]["status"])
        self.assertNotIn("content", stale["outputs"][0])
        self.assertNotIn("content_preview", stale["outputs"][0])

    def test_large_json_invalid_json_and_csv_outputs_are_bounded_properly(self):
        from gnu_radio_execution.outputs import MAX_INLINE_BYTES, PREVIEW_BYTES

        self.target = self.root / "large.json"
        ctx = self.context()
        ctx["ir"]["assets"][0]["format"] = "json"
        outputs = RunOutputs(ctx)
        big_data = {"meta": "ok", "items": list(range(2500))}
        raw = json.dumps(big_data).encode()
        self.assertGreater(len(raw), MAX_INLINE_BYTES)
        self.target.write_bytes(raw)
        observed = outputs.collect()["outputs"][0]
        self.assertEqual("valid", observed["status"])
        self.assertTrue(observed["content_truncated"])
        self.assertNotIn("content", observed)
        self.assertLessEqual(len(observed["content_preview"]), PREVIEW_BYTES)
        self.assertEqual(
            {"type": "object", "key_count": 2, "keys": ["meta", "items"]},
            observed["content_summary"],
        )

        # Invalid JSON is marked incomplete without exposing bogus content.
        self.target = self.root / "broken.json"
        ctx = self.context()
        ctx["ir"]["assets"][0]["format"] = "json"
        outputs = RunOutputs(ctx)
        self.target.write_bytes(b"{not valid json")
        broken = outputs.collect()["outputs"][0]
        self.assertEqual("incomplete", broken["status"])
        self.assertNotIn("content", broken)

        invalid_json_values = (
            (b'{"value": NaN}', "non-finite JSON number: NaN"),
            (b'{"value": Infinity}', "non-finite JSON number: Infinity"),
            (b'{"value": 1e999}', "non-finite JSON number: 1e999"),
            (b'{"key": "\\ud800"}', "unpaired Unicode surrogate"),
        )
        for raw, message in invalid_json_values:
            with self.subTest(raw=raw):
                self.target.write_bytes(b" " * (MAX_INLINE_BYTES + 1) + raw)
                output = outputs.collect()["outputs"][0]
                self.assertEqual("invalid", output["status"])
                self.assertIn(message, output["error"])
                self.assertNotIn("content", output)
                self.assertNotIn("content_preview", output)

        self.target.write_bytes(json.dumps({"x" * (MAX_INLINE_BYTES + 1): 1}).encode())
        summary = outputs.collect()["outputs"][0]["content_summary"]
        self.assertLess(len(json.dumps(summary)), PREVIEW_BYTES)

        # Small CSV returns inline text; binary cf32 returns no content fields.
        self.target = self.root / "table.csv"
        ctx = self.context()
        ctx["ir"]["assets"][0]["format"] = "csv"
        outputs = RunOutputs(ctx)
        self.target.write_text("freq_hz,db\n1000,-3.2\n", encoding="utf-8")
        csv_obs = outputs.collect()["outputs"][0]
        self.assertEqual("csv", csv_obs["content_format"])
        self.assertFalse(csv_obs["content_truncated"])
        self.assertEqual("freq_hz,db\n1000,-3.2\n", csv_obs["content"])

        self.target = self.root / "iq.cf32"
        ctx = self.context()
        outputs = RunOutputs(ctx)
        self.target.write_bytes(b"\x00" * 16)
        iq_obs = outputs.collect()["outputs"][0]
        self.assertNotIn("content", iq_obs)
        self.assertNotIn("content_preview", iq_obs)
