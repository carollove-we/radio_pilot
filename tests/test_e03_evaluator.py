"""E03 DSP and evidence rejection tests. Fixtures are synthetic; no SDR access."""

import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALUATOR = ROOT / "tasks/L3/E03/evaluator"
HAS_NUMPY = all(importlib.util.find_spec(name) for name in ("numpy", "scipy"))


@unittest.skipUnless(HAS_NUMPY, "requires project NumPy runtime")
@unittest.skipUnless(
    all((EVALUATOR / name).is_file() for name in ("e03_common.py", "e03_dataset.py", "e03_evaluate.py")),
    "requires the local E03 evaluator under tasks/",
)
class E03Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(EVALUATOR))
        cls.addClassCleanup(sys.path.remove, str(EVALUATOR))
        import e03_common
        import e03_dataset
        import e03_evaluate
        import numpy as np

        cls.common = e03_common
        cls.dataset = e03_dataset
        cls.audit = e03_evaluate
        cls.np = np
        rng = np.random.default_rng(42)
        cls.samples = (
            0.4 * e03_common.reference_tone()
            + 0.001
            * (
                rng.normal(size=e03_common.SAMPLES)
                + 1j * rng.normal(size=e03_common.SAMPLES)
            )
        ).astype("<c8")
        cls.analysis = e03_common.measure(cls.samples, 10.0)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def save(self, name, value):
        path = self.directory / name
        self.common.write_json(path, value)
        return self.common.file_ref(path)

    def seal(self, document, kind):
        document.pop("report_id", None)
        from gnu_radio_artifacts import content_id

        document["report_id"] = content_id(f"hardware-{kind}", document)
        return document

    def fixture(self):
        """Construct a fake complete bundle strictly inside a disposable test directory."""
        c = self.common
        plan = self.dataset.plan_template()
        plan.update(
            frozen=True,
            frozen_at_utc="2026-01-02T00:00:00Z",
            relative_frequency_uncertainty_hz=10.0,
        )
        plan["host"].update(
            project_commit="test-commit",
            python=sys.executable,
            gnuradio_version="test-version",
            driver_version="test-driver",
            network_link_mbps=1000,
        )
        config = plan["configuration"]
        config.update(
            serial="test-device",
            backend="uhd",
            address="test-address",
            frontend="AD9361",
            firmware="test-firmware",
            fpga="test-fpga",
            otw_format="sc16",
            clock_source="internal",
            time_source="internal",
        )
        for direction in ("rx", "tx"):
            config[direction].update(
                physical_port=f"test-{direction.upper()}0",
                gain_db=10,
                bandwidth_hz=1_000_000,
            )
        note = self.directory / "test-only-measurement.txt"
        note.write_text("SYNTHETIC TEST EVIDENCE, NOT HARDWARE RESULTS\n")
        note_ref = c.file_ref(note)
        plan["relative_frequency_calibration"] = note_ref
        plan["settling"].update(
            discard_samples_before_capture=100_000, evidence=note_ref
        )
        plan["rf_path"].update(
            no_antenna=True,
            terminated_and_rated=True,
            maximum_tx_power_dbm=0,
            minimum_attenuation_db=40,
            measured_attenuation_db=41,
            rx_maximum_input_dbm=-10,
            cable_group_delay_ns=3,
            calibration=note_ref,
        )
        baseline_capture = self.directory / "test-only-baseline.cf32"
        self.samples[:65536].tofile(baseline_capture)
        baseline = self.dataset.baseline_template()
        baseline.update(
            independent_of_candidate=True,
            measured_at_utc="2026-01-01T00:00:00Z",
            configuration=copy.deepcopy(config),
            capture=c.file_ref(baseline_capture),
        )
        baseline["linearity"].update(
            input_step_db=6,
            measured_output_step_db=6.1,
            fixed_rx_gain_and_path=True,
            evidence=note_ref,
        )
        plan["baseline"] = self.save("baseline.json", baseline)
        self.save("plan.json", plan)
        submission = self.directory / "submission"
        submission.mkdir()
        self.samples.tofile(submission / "capture.cf32")
        c.write_analysis(submission, *self.analysis)
        capture_ref = c.file_ref(submission / "capture.cf32")
        run = self.dataset.run_template()
        run.update(
            run_id="hardware-run-test",
            task_id="task-test",
            started_at_utc="2026-01-03T00:00:00Z",
            configuration=copy.deepcopy(config),
            plan_sha256=c.sha256_file(self.directory / "plan.json"),
            capture=capture_ref,
        )
        ir = {
            "schema_version": "flowgraph-ir/v1",
            "nodes": [
                {"id": "rx", "block_id": "uhd_usrp_source", "parameters": {}},
                {"id": "tx", "block_id": "uhd_usrp_sink", "parameters": {}},
                {"id": "osc", "block_id": "analog_sig_source_x", "parameters": {}},
                {
                    "id": "sink",
                    "block_id": "blocks_file_sink",
                    "parameters": {
                        "file": {"kind": "asset_ref", "asset_id": "rx-capture"}
                    },
                },
            ],
            "connections": [
                {
                    "from": {"node": "rx", "port": "0"},
                    "to": {"node": "sink", "port": "0"},
                },
                {
                    "from": {"node": "osc", "port": "0"},
                    "to": {"node": "tx", "port": "0"},
                },
            ],
        }
        from gnu_radio_flowgraph_ir.recorder import FlowgraphIrRecorder

        run["flowgraph_ir_id"] = FlowgraphIrRecorder.content_id(ir, "flowgraph-ir")
        run["flowgraph"]["ir"] = self.save("flowgraph-ir.json", ir)
        for kind, name in (("python", "approved.py"), ("grc", "graph.grc")):
            path = self.directory / name
            path.write_text("# test-only artifact; never executed\n")
            run["flowgraph"][kind] = c.file_ref(path)
        binding = {"flowgraph_ir_id": run["flowgraph_ir_id"], "epoch": 1}
        pf_dir = self.directory / "hardware-preflights/preflight-test"
        pf_dir.mkdir(parents=True)
        (pf_dir / "probe.txt").write_text("TEST ONLY\n")
        pf = self.seal(
            {
                "schema_version": "hardware-preflight/v1",
                "preflight_id": "preflight-test",
                "task_id": run["task_id"],
                "passed": True,
                "contains_tx": True,
                "binding": binding,
                "files": {"probe.txt": c.sha256_file(pf_dir / "probe.txt")},
            },
            "preflight",
        )
        run["native"]["preflight"] = self.save(
            "hardware-preflights/preflight-test/report.json", pf
        )
        approval = self.seal(
            {
                "schema_version": "hardware-approval/v1",
                "approval_id": "approval-test",
                "task_id": run["task_id"],
                "flowgraph_ir_id": run["flowgraph_ir_id"],
                "preflight_id": pf["preflight_id"],
                "preflight_report_id": pf["report_id"],
                "confirmed": True,
                "transmit_confirmed": True,
                "approved_at": "2026-01-02T23:59:00Z",
                "expires_at": 1_800_000_000,
            },
            "approval",
        )
        run["native"]["approval"] = self.save(
            "hardware-approvals/approval-test.json", approval
        )
        self.save(
            "hardware-approvals/approval-test.consumed.json",
            {"approval_id": "approval-test", "run_id": run["run_id"]},
        )
        encoded = json.dumps(["e03-test-session", run["task_id"]], ensure_ascii=False, separators=(",", ":"))
        task_hash = hashlib.sha256(encoded.encode()).hexdigest()
        rt_dir = self.directory / "runs" / task_hash
        rt_dir.mkdir(parents=True)
        (rt_dir / "approved.py").write_bytes(
            (self.directory / "approved.py").read_bytes()
        )
        observations = [
            {
                "node_id": direction,
                "direction": direction,
                "channel": 0,
                "frequency_hz": c.CENTER,
                "sample_rate_hz": c.FS,
            }
            for direction in ("rx", "tx")
        ]
        life = {
            "started": True,
            "stop_called": True,
            "wait_completed": True,
            "effective_configuration": observations,
        }
        self.save(f"runs/{task_hash}/lifecycle.json", life)
        self.save(
            f"runs/{task_hash}/request.json",
            {
                "task_id": run["task_id"],
                "completion_policy": "eof",
                "python_sha256": c.sha256_file(rt_dir / "approved.py"),
                "devices": [
                    {
                        "node_id": direction,
                        "direction": direction,
                        "serial": config["serial"],
                        "backend": "uhd",
                        "channels": [0],
                        "frequencies_hz": [c.CENTER],
                        "sample_rate_hz": c.FS,
                    }
                    for direction in ("rx", "tx")
                ],
            },
        )
        for name in ("stdout", "stderr"):
            (rt_dir / f"{name}.log").write_text("")
            run["logs"][name] = c.file_ref(rt_dir / f"{name}.log")
        request = c.read_json(rt_dir / "request.json")
        binding["devices"] = request["devices"]
        # The preflight/report must bind exactly the same device request.
        pf["binding"] = binding
        pf = self.seal({k: v for k, v in pf.items() if k != "report_id"}, "preflight")
        run["native"]["preflight"] = self.save("hardware-preflights/preflight-test/report.json", pf)
        approval["preflight_report_id"] = pf["report_id"]
        approval = self.seal({k: v for k, v in approval.items() if k != "report_id"}, "approval")
        run["native"]["approval"] = self.save("hardware-approvals/approval-test.json", approval)
        runtime = self.seal(
            {
                "schema_version": "hardware-runtime/v1",
                "run_id": run["run_id"],
                "task_id": run["task_id"],
                "session_id": "e03-test-session", "task_hash": task_hash, "status": "finished",
                "completion_policy": "eof", "python_sha256": request["python_sha256"],
                "flowgraph_ir_id": run["flowgraph_ir_id"],
                "preflight_id": pf["preflight_id"],
                "approval_id": approval["approval_id"],
                "binding": binding,
                "outcome": "executed",
                "error": None,
                "recorded_at": "2026-01-03T00:00:10Z",
                "runtime": {
                    "exit_code": 0,
                    "timed_out": False,
                    "stopped": False,
                    "duration_reached": False,
                },
                "lifecycle": life,
                "outputs": [
                    {
                        "exists": True, "updated": True, "status": "valid",
                        "asset_id": "rx-capture",
                        "bytes": c.SAMPLES * 8,
                        "sha256": capture_ref["sha256"],
                    }
                ],
                "log_sha256": {name: c.sha256_file(rt_dir / name) for name in ("stdout.log", "stderr.log")},
            },
            "runtime",
        )
        run["native"]["runtime"] = self.save(
            f"runs/{task_hash}/report.json", runtime
        )
        for name in ("approved.py", "request.json", "lifecycle.json"):
            (rt_dir / name).unlink()
        origin = run["capture_origin"]
        origin.update(
            rx_node_id="rx",
            tx_node_id="tx",
            capture_sink_node_id="sink",
            same_flowgraph_and_run=True,
            discarded_samples_before_capture=100_000,
        )
        origin["evidence"] = self.save(
            "origin.json",
            {
                "run_id": run["run_id"],
                "raw_evidence": [note_ref],
                "capture_sha256": capture_ref["sha256"],
                "actual_configuration": config,
                "rx_node_id": "rx",
                "tx_node_id": "tx",
                "capture_sink_node_id": "sink",
            },
        )
        run["lifecycle"].update(
            completion_reason="rx_sample_count_eof",
            rx_eof_monotonic_s=100,
            tx_stopped_monotonic_s=100.1,
            rx_stopped_monotonic_s=100.1,
            released_monotonic_s=100.2,
            control_reopened_monotonic_s=100.3,
            control_reopened_serial=config["serial"],
        )
        run["lifecycle"]["evidence"] = self.save(
            "stop.json",
            {
                "run_id": run["run_id"],
                "raw_evidence": [note_ref],
                **{
                    k: v
                    for k, v in run["lifecycle"].items()
                    if k not in ("evidence", "rf_stop")
                },
            },
        )
        run["lifecycle"]["rf_stop"].update(
            verified=True,
            run_id=run["run_id"],
            modulation_stopped=True,
            elapsed_after_rx_eof_s=0.15,
        )
        run["lifecycle"]["rf_stop"]["evidence"] = self.save(
            "rf-stop.json",
            {
                "run_id": run["run_id"],
                "raw_evidence": [note_ref],
                "modulation_stopped": True,
                "elapsed_after_rx_eof_s": 0.15,
            },
        )
        self.save("run.json", run)
        return plan, run

    def score(self, out="audit"):
        return self.audit.evaluate(
            self.directory / "submission",
            self.directory / "plan.json",
            self.directory / "run.json",
            self.directory / out,
        )

    def test_reference_and_preparation_are_deterministic_not_rx(self):
        result = self.dataset.prepare(self.directory)
        self.assertEqual("NOT_RUN", result["status"])
        self.assertEqual(16_000_000, result["bytes"])
        self.assertEqual(result, self.dataset.verify(self.directory))
        with self.assertRaisesRegex(ValueError, "no overwrite"):
            self.dataset.prepare(self.directory)
        path = self.directory / "data/tx-reference.cf32"
        with path.open("r+b") as stream:
            stream.write(b"bad-data")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.dataset.verify(self.directory)

    def test_welch_matches_independent_scipy_definition(self):
        from scipy.signal import welch

        tone, frequency, psd = self.analysis
        f, p = welch(
            self.samples.astype("complex128"),
            fs=self.common.FS,
            window="hann",
            nperseg=4096,
            noverlap=2048,
            detrend=False,
            return_onesided=False,
            scaling="density",
        )
        self.np.testing.assert_allclose(
            frequency, self.np.fft.fftshift(f), atol=0, rtol=0
        )
        self.np.testing.assert_allclose(
            psd, self.np.fft.fftshift(p), atol=1e-15, rtol=1e-10
        )
        self.assertEqual(975, tone["complete_windows"])
        self.assertAlmostEqual(100097.65625, tone["baseband_peak_hz"])
        self.assertAlmostEqual(
            10 * self.np.log10(0.08**2 / (2 * 0.001**2)), tone["snr_db"], delta=0.1
        )
        self.assertEqual("PASS", tone["numerical_status"])
        self.assertFalse(tone["absolute_rf_accuracy_verified"])

    def test_frequency_sign_snr_stability_and_zero_negative_cases(self):
        c, np = self.common, self.np
        n = np.arange(c.SAMPLES)
        cases = {
            "wrong_frequency": self.samples * np.exp(2j * np.pi * 2000 * n / c.FS),
            "negative_tone": self.samples.conjugate(),
            "low_snr": self.samples
            + 0.02
            * (
                np.random.default_rng(3).normal(size=c.SAMPLES)
                + 1j * np.random.default_rng(4).normal(size=c.SAMPLES)
            ),
            "unstable": self.samples * np.where(n < c.SAMPLES // 2, 1, 0.2),
            "zeros": np.zeros(c.SAMPLES, dtype="<c8"),
        }
        for name, samples in cases.items():
            with self.subTest(name=name):
                tone, _, _ = c.measure(samples)
                self.assertEqual("FAIL", tone["numerical_status"])
        with self.assertRaisesRegex(ValueError, "2000000"):
            c.measure(self.samples[:-1])
        with self.assertRaises(ValueError):
            c.measure(self.samples, float("nan"))

    def test_cf32_rejects_truncation_extra_samples_and_nonfinite(self):
        path = self.directory / "bad.cf32"
        for data in (b"", b"123", b"\0" * 8):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                self.common.read_cf32(path, exact_samples=self.common.SAMPLES)
        self.np.array([complex(float("nan"), 0)], dtype="<c8").tofile(path)
        with self.assertRaisesRegex(ValueError, "non-finite"):
            self.common.read_cf32(path)

    def test_full_relative_audit_passes_only_with_complete_test_evidence(self):
        self.fixture()
        report = self.score()
        self.assertEqual("PASS", report["status"], report)
        self.assertFalse(report["absolute_rf_accuracy_verified"])
        self.assertEqual("NOT_RUN", report["checks"]["absolute_rf"]["status"])

    def test_plan_rejects_unfrozen_postselected_unsafe_and_nonlinear_conditions(self):
        plan, _ = self.fixture()
        for name, mutate in (
            ("unfrozen", lambda p: p.update(frozen=False)),
            (
                "postselection",
                lambda p: p["measurement"].update(steady_samples=[500000, 2000000]),
            ),
            ("unsafe", lambda p: p["rf_path"].update(minimum_attenuation_db=1)),
            ("uncertainty", lambda p: p.update(relative_frequency_uncertainty_hz=9999)),
            ("agc", lambda p: p["configuration"]["rx"].update(gain_mode="auto")),
        ):
            with self.subTest(name=name):
                changed = copy.deepcopy(plan)
                mutate(changed)
                self.save("bad-plan.json", changed)
                with self.assertRaises(ValueError):
                    self.audit.validate_plan(self.directory / "bad-plan.json")
        baseline = self.common.read_json(self.directory / "baseline.json")
        baseline["linearity"]["measured_output_step_db"] = 1
        plan["baseline"] = self.save("baseline.json", baseline)
        self.save("plan.json", plan)
        with self.assertRaisesRegex(ValueError, "compression"):
            self.audit.validate_plan(self.directory / "plan.json")

    def test_missing_evidence_and_synthetic_label_fail_hardware_audit(self):
        _, run = self.fixture()
        for name, mutate in (
            ("synthetic", lambda r: r.update(source="synthetic")),
            ("stale_plan", lambda r: r.update(plan_sha256="0" * 64)),
            ("wrong_run", lambda r: r.update(run_id="another-run")),
            ("missing_native", lambda r: r["native"].update(runtime={})),
            ("agc", lambda r: r["configuration"]["rx"].update(gain_mode="auto")),
        ):
            with self.subTest(name=name):
                changed = copy.deepcopy(run)
                mutate(changed)
                self.save("run.json", changed)
                report = self.score(out=f"audit-{name}")
                self.assertEqual("FAIL", report["status"])
                self.assertEqual(
                    "FAIL", report["checks"]["approved_run_and_hardware_rx"]["status"]
                )

    def test_tampered_native_log_is_rejected(self):
        self.fixture()
        next((self.directory / "runs").glob("*/stdout.log")).write_text(
            "changed"
        )
        report = self.score()
        self.assertEqual("FAIL", report["status"])
        self.assertIn(
            "SHA-256", report["checks"]["approved_run_and_hardware_rx"]["reason"]
        )

    def test_software_branch_and_unapproved_tx_are_rejected(self):
        _, run = self.fixture()
        origin = run["capture_origin"]
        origin["rx_node_id"] = "osc"
        self.save("run.json", run)
        report = self.score()
        self.assertEqual(
            "FAIL", report["checks"]["approved_run_and_hardware_rx"]["status"]
        )
        origin["rx_node_id"] = "rx"
        approval_path = Path(run["native"]["approval"]["path"])
        approval = self.common.read_json(approval_path)
        approval["transmit_confirmed"] = False
        self.common.write_json(approval_path, self.seal(approval, "approval"))
        run["native"]["approval"] = self.common.file_ref(approval_path)
        self.save("run.json", run)
        report = self.score("unapproved")
        self.assertIn(
            "TX confirmation",
            report["checks"]["approved_run_and_hardware_rx"]["reason"],
        )

    def test_infinite_tx_missing_rf_stop_and_failed_reopen_are_rejected(self):
        _, run = self.fixture()
        for name, mutate in (
            (
                "infinite_tx",
                lambda r: r["lifecycle"].update(tx_stopped_monotonic_s=10000),
            ),
            ("no_rf_stop", lambda r: r["lifecycle"]["rf_stop"].update(verified=False)),
            (
                "no_reopen",
                lambda r: r["lifecycle"].update(control_reopened_monotonic_s=200),
            ),
            (
                "wrong_device",
                lambda r: r["lifecycle"].update(control_reopened_serial="other-device"),
            ),
        ):
            with self.subTest(name=name):
                changed = copy.deepcopy(run)
                mutate(changed)
                self.save("run.json", changed)
                report = self.score(f"audit-{name}")
                self.assertEqual(
                    "FAIL", report["checks"]["finite_tx_rx_stop_and_reopen"]["status"]
                )

    def test_unsupported_absolute_rf_claim_fails(self):
        self.fixture()
        path = self.directory / "submission/tone.json"
        tone = self.common.read_json(path)
        tone["absolute_rf_accuracy_verified"] = True
        self.common.write_json(path, tone)
        report = self.score()
        self.assertEqual("FAIL", report["checks"]["agent_outputs"]["status"])

    def test_native_timeout_or_duration_limit_cannot_replace_finite_eof(self):
        _, run = self.fixture()
        path = Path(run["native"]["runtime"]["path"])
        original = self.common.read_json(path)
        for name in ("timed_out", "duration_reached", "stopped"):
            with self.subTest(name=name):
                changed = copy.deepcopy(original)
                changed["runtime"][name] = True
                self.common.write_json(path, self.seal(changed, "runtime"))
                run["native"]["runtime"] = self.common.file_ref(path)
                self.save("run.json", run)
                report = self.score(f"audit-{name}")
                self.assertEqual(
                    "FAIL", report["checks"]["approved_run_and_hardware_rx"]["status"]
                )

    def test_instrument_claim_without_raw_evidence_fails(self):
        _, run = self.fixture()
        path = Path(run["capture_origin"]["evidence"]["path"])
        document = self.common.read_json(path)
        document.pop("raw_evidence")
        self.common.write_json(path, document)
        run["capture_origin"]["evidence"] = self.common.file_ref(path)
        self.save("run.json", run)
        report = self.score()
        self.assertIn(
            "raw_evidence", report["checks"]["approved_run_and_hardware_rx"]["reason"]
        )

    def test_full_absolute_audit_preserves_independent_measurement(self):
        plan, run = self.fixture()
        plan.update(absolute_rf_required=True, rf_frequency_uncertainty_hz=10)
        plan["rf_reference_calibration"] = plan["relative_frequency_calibration"]
        self.save("plan.json", plan)
        run["plan_sha256"] = self.common.sha256_file(self.directory / "plan.json")
        run["absolute_rf"].update(
            verified=True,
            independent_reference=True,
            run_id=run["run_id"],
            measured_peak_hz=self.common.CENTER + self.common.OFFSET + 20,
            uncertainty_hz=10,
        )
        run["absolute_rf"]["evidence"] = self.save(
            "rf-measurement.json",
            {
                "raw_evidence": [plan["relative_frequency_calibration"]],
                **{
                    key: value
                    for key, value in run["absolute_rf"].items()
                    if key != "evidence"
                },
            },
        )
        self.save("run.json", run)
        path = self.directory / "submission/tone.json"
        tone = self.common.read_json(path)
        tone["absolute_rf_accuracy_verified"] = True
        self.common.write_json(path, tone)
        report = self.score()
        self.assertEqual("PASS", report["status"], report)
        self.assertTrue(report["absolute_rf_accuracy_verified"])
        tone = self.common.read_json(self.directory / "audit/tone.json")
        self.assertTrue(tone["absolute_rf_accuracy_verified"])
        self.assertEqual(
            self.common.CENTER + self.common.OFFSET + 20,
            tone["absolute_rf"]["measured_peak_hz"],
        )

    def test_independent_absolute_rf_threshold_and_shared_clock_rejection(self):
        plan, run = self.fixture()
        plan.update(absolute_rf_required=True, rf_frequency_uncertainty_hz=10)
        plan["rf_reference_calibration"] = plan["relative_frequency_calibration"]
        rf = run["absolute_rf"]
        rf.update(
            verified=True,
            independent_reference=True,
            run_id=run["run_id"],
            measured_peak_hz=self.common.CENTER + self.common.OFFSET + 100,
            uncertainty_hz=10,
        )
        rf["evidence"] = self.save(
            "absolute-rf.json",
            {
                "raw_evidence": [plan["relative_frequency_calibration"]],
                **{k: v for k, v in rf.items() if k != "evidence"},
            },
        )
        self.assertEqual(
            "PASS",
            self.audit.validate_absolute_rf(run, plan, self.directory, self.directory)[
                "status"
            ],
        )
        rf["independent_reference"] = False
        with self.assertRaisesRegex(ValueError, "independent"):
            self.audit.validate_absolute_rf(run, plan, self.directory, self.directory)
        rf["independent_reference"] = True
        rf["measured_peak_hz"] += 5000
        rf["evidence"] = self.save(
            "absolute-rf.json",
            {
                "raw_evidence": [plan["relative_frequency_calibration"]],
                **{k: v for k, v in rf.items() if k != "evidence"},
            },
        )
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.audit.validate_absolute_rf(run, plan, self.directory, self.directory)

    def test_same_iq_submitted_spectrum_and_window_power_must_match(self):
        self.fixture()
        path = self.directory / "submission/tone.json"
        tone = self.common.read_json(path)
        tone["windows"][10]["tone_power"] *= 2
        self.common.write_json(path, tone)
        report = self.score()
        self.assertEqual("FAIL", report["checks"]["agent_outputs"]["status"])

    def test_cli_template_remains_not_run_and_analysis_cannot_grant_hardware_pass(self):
        template = self.directory / "template.json"
        self.common.write_json(template, self.dataset.plan_template())
        process = subprocess.run(
            [
                sys.executable,
                str(EVALUATOR / "e03_evaluate.py"),
                "check-plan",
                "--plan",
                str(template),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(2, process.returncode)
        self.assertEqual("NOT_RUN", json.loads(process.stdout)["status"])
        capture = self.directory / "synthetic.cf32"
        self.samples.tofile(capture)
        process = subprocess.run(
            [
                sys.executable,
                str(EVALUATOR / "e03_evaluate.py"),
                "analyze",
                "--capture",
                str(capture),
                "--out",
                str(self.directory / "analysis"),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(0, process.returncode, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual("PASS", result["numerical_status"])
        self.assertEqual("NOT_RUN", result["status"])


if __name__ == "__main__":
    unittest.main()
