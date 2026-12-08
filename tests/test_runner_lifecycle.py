"""Run finite streams once, observe background runs, and stop only their owner."""

import copy
import hashlib
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_execution.lifecycle import graph_lifecycle, waiting_policy
from gnu_radio_execution.records import RunRecord
from tests import test_hardware_api, test_web


def graph(repeat=False):
    return {
        "nodes": [
            {
                "id": "source",
                "block_id": "blocks_file_source",
                "parameters": {"repeat": {"kind": "literal", "value": repeat}},
            },
            {"id": "sink", "block_id": "blocks_null_sink", "parameters": {}},
        ],
        "connections": [
            {
                "from": {"node": "source", "port": "0"},
                "to": {"node": "sink", "port": "0"},
            }
        ],
    }


class LifecycleTests(unittest.TestCase):
    def test_repeat_limits_unbounded_branches_and_custom_sources(self):
        ir = graph()
        self.assertEqual("finite", graph_lifecycle(ir)["kind"])
        ir["nodes"][0]["parameters"]["repeat"] = {
            "kind": "catalog_symbol",
            "value": "True",
        }
        self.assertEqual("continuous", graph_lifecycle(ir)["kind"])
        ir["nodes"].insert(
            1,
            {
                "id": "head",
                "block_id": "blocks_head",
                "parameters": {
                    "num_items": {"kind": "variable_ref", "variable_id": "count"}
                },
            },
        )
        ir["variables"] = [{"id": "count", "value": 1024}]
        ir["connections"][0]["to"]["node"] = "head"
        ir["connections"].append(
            {"from": {"node": "head", "port": "0"}, "to": {"node": "sink", "port": "0"}}
        )
        self.assertEqual("finite", graph_lifecycle(ir)["kind"])
        ir["nodes"].append({"id": "other", "block_id": "blocks_null_sink"})
        ir["connections"].append(
            {
                "from": {"node": "source", "port": "0"},
                "to": {"node": "other", "port": "0"},
            }
        )
        self.assertEqual("continuous", graph_lifecycle(ir)["kind"])
        ir = graph()
        ir["nodes"][0]["block_id"] = "epy_block"
        self.assertEqual("unknown", graph_lifecycle(ir)["kind"])

    def test_catalog_defaults_are_resolved_without_evaluating_python(self):
        ir = graph()
        ir["nodes"][0]["parameters"] = {}
        index = {
            "blocks": [
                {
                    "id": "blocks_file_source",
                    "parameters": [
                        {"id": "repeat", "has_default": True, "default": "False"}
                    ],
                }
            ]
        }
        self.assertEqual("finite", graph_lifecycle(ir, index)["kind"])
        index["blocks"][0]["parameters"][0]["default"] = "call_user_code()"
        self.assertEqual("unknown", graph_lifecycle(ir, index)["kind"])

    def test_feedback_and_message_graphs_remain_unknown(self):
        ir = graph()
        ir["connections"].append(
            {
                "from": {"node": "sink", "port": "0"},
                "to": {"node": "source", "port": "0"},
            }
        )
        self.assertEqual("unknown", graph_lifecycle(ir)["kind"])
        ir = graph()
        ir["connections"][0]["from"]["port"] = "pdus"
        self.assertEqual("unknown", graph_lifecycle(ir)["kind"])

    def test_waiting_and_gui_completion_are_independent_of_the_time_limit(self):
        finite = {"lifecycle": {"kind": "finite"}, "completion_policy": "eof"}
        self.assertEqual("wait", waiting_policy(finite, None))
        self.assertEqual("background", waiting_policy(finite, 3, "background"))
        window = {**finite, "completion_policy": "window_close"}
        self.assertEqual("background", waiting_policy(window, None))
        self.assertEqual("wait", waiting_policy(window, 3))
        unknown = {**finite, "lifecycle": {"kind": "unknown"}}
        self.assertEqual("background", waiting_policy(unknown, None))
        self.assertEqual("wait", waiting_policy(unknown, None, "wait"))


class RunnerLifecycleApiTests(unittest.TestCase):
    setUp = test_web.WebApiTests.setUp
    tearDown = test_web.WebApiTests.tearDown

    def setup_runner(self, finite, *, stall_start=False, gui=False):
        context = test_hardware_api.HardwareApiTests.context(self, finite=finite)
        source = self.root / "surrogate.py"
        code = source.read_text()
        if gui:
            self.enterContext(patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}))
            code = code.replace(
                "from gnuradio import gr, analog, blocks",
                "from gnuradio import gr, analog, blocks, qtgui\nfrom PyQt5 import Qt, sip",
            ).replace(
                "(gr.top_block):", "(gr.top_block, Qt.QWidget):"
            ).replace(
                "super().__init__('test-only offline hardware runner surrogate')",
                "gr.top_block.__init__(self, 'Continuous QtGUI test')\n        Qt.QWidget.__init__(self)",
            ).replace(
                "self.sink = blocks.null_sink(gr.sizeof_float)",
                "self.sink = qtgui.freq_sink_f(1024, 0, 0, 48000, 'Spectrum', 1)\n"
                "        layout = Qt.QVBoxLayout(self)\n"
                "        layout.addWidget(sip.wrapinstance(self.sink.qwidget(), Qt.QWidget))",
            )
        if stall_start:
            code += (
                "\n    def start(self):\n"
                "        print('start called', flush=True)\n"
                "        __import__('time').sleep(60)\n"
            )
        source.write_text(code)
        context["compiled"]["python_sha256"] = hashlib.sha256(code.encode()).hexdigest()
        ir = graph(repeat=not finite)
        if gui:
            ir["nodes"][-1]["block_id"] = "qtgui_freq_sink_x"
        context.update(
            hardware=False,
            devices=[],
            gui=gui,
            ir=ir,
            delivery={"experiment_id": "exp-test"},
        )
        context["compiled"].update(flowgraph_ir_id=self.ir, report_id="compile-test")
        self.bridge = self.app.state.tasks.bridge
        self.bridge.statuses[self.task] = "running"
        self.session = self.app.state.tasks.project(self.task)["session_id"]
        self.messages = [
            {
                "info": {
                    "id": "run-turn",
                    "role": "user",
                    "agent": "gnu-radio-block-planner",
                    "time": {"created": 1},
                },
                "parts": [],
            }
        ]
        stage = {
            "task_binding": None,
            "artifact_refs": {
                "flowgraph_ir_id": self.ir,
                "experiment_id": "exp-test",
                "experiment_review_id": "review-test",
            },
        }
        for patcher in (
            patch.object(
                self.bridge,
                "messages",
                new=AsyncMock(return_value=self.messages),
                create=True,
            ),
            patch("gnu_radio_web.planner_run.stage_context", return_value=stage),
            patch.object(
                FinalFlowgraphExecutor,
                "prepare_delivery",
                side_effect=lambda: copy.deepcopy(context),
            ),
            patch.object(
                FinalFlowgraphExecutor,
                "prepare",
                side_effect=lambda: copy.deepcopy(context),
            ),
            patch.object(DspExperimentWorkflow, "approved"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, action, **fields):
        return self.client.post(
            self.url + "/agent/run",
            json={"action": action, "session_id": self.session, **fields},
        )

    def start(self, **fields):
        response = self.call("preflight", **fields)
        self.assertEqual(200, response.status_code, response.text)
        prepared = response.json()
        self.messages[1:] = [
            {
                "info": {
                    "role": "assistant",
                    "agent": "gnu-radio-block-planner",
                    "parentID": "run-turn",
                },
                "parts": [
                    {
                        "type": "tool",
                        "tool": "question",
                        "state": {
                            "status": "completed",
                            "input": prepared["question_args"],
                            "metadata": {"answers": [["Approve run"]]},
                        },
                    }
                ],
            }
        ]
        result = self.call("run", confirmation_id=prepared["confirmation_id"])
        self.assertEqual(200, result.status_code, result.text)
        return result.json()

    def test_finite_untimed_run_waits_for_eof_and_reports_no_files_as_valid(self):
        self.setup_runner(finite=True)
        result = self.start()
        self.assertEqual("finished", result["status"])
        self.assertEqual("executed", result["outcome"])
        self.assertEqual("none", result["output_status"])
        self.assertEqual([], result["outputs"])
        self.assertTrue(
            result["lifecycle"]["stop_called"] and result["lifecycle"]["wait_completed"]
        )
        self.assertEqual(result, self.call("get", run_id=result["run_id"]).json())
        self.assertEqual(result, self.call("stop", run_id=result["run_id"]).json())
        self.assertEqual(
            1, len(list(RunRecord(self.state).directory.glob("report.json")))
        )

    def test_background_eof_can_be_queried_and_old_stop_does_not_touch_next_run(self):
        self.setup_runner(finite=True)
        first = self.start(wait_policy="background")
        self.assertIn(first["status"], {"running", "finished"})
        self.assertTrue(first["lifecycle"]["started"])
        self.assertNotIn("startup_timeout", first)
        for _ in range(100):
            result = self.call("get", run_id=first["run_id"]).json()
            if result["status"] == "finished":
                break
            time.sleep(0.03)
        self.assertEqual("executed", result["outcome"], result)
        self.setup_runner(finite=False)
        second = self.start(wait_policy="background")
        for _ in range(100):
            current = self.call("get", run_id=second["run_id"]).json()
            if current["status"] == "running":
                break
            time.sleep(.03)
        stopped = self.call("stop", run_id=first["run_id"])
        self.assertEqual(410, stopped.status_code, stopped.text)
        self.assertEqual("RUN_EXPIRED", stopped.json()["code"])
        from gnu_radio_web.runtime import Runtime
        with self.assertRaisesRegex(ValueError, "RUN_EXPIRED"):
            Runtime(self.app.state.tasks)._stored_run(self.task, first["run_id"])
        self.assertIn(
            self.call("get", run_id=second["run_id"]).json()["status"],
            {"starting", "running"},
        )
        unknown = self.call("stop", run_id="execution-" + "f" * 16)
        self.assertEqual(410, unknown.status_code, unknown.text)
        self.assertEqual(
            403,
            self.call("get", run_id=first["run_id"], session_id="wrong").status_code,
        )
        self.call("stop", run_id=second["run_id"])

    def test_continuous_qtgui_allows_chat_but_rejects_graph_edits(self):
        self.setup_runner(finite=False, gui=True)
        result = self.start()
        self.assertEqual("background", result["wait_policy"])
        self.assertEqual("running", result["status"])
        self.assertTrue(result["lifecycle"]["started"])
        self.assertNotIn("startup_timeout", result)
        self.assertNotIn("startup", result["lifecycle"])
        self.assertIn("stdout", result["logs"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            active = self.call("get", run_id=result["run_id"]).json()
            if active["lifecycle"].get("window_opened"):
                break
            time.sleep(0.03)
        self.assertTrue(active["lifecycle"]["window_opened"])
        self.assertEqual("running", active["status"])
        busy = self.client.post(self.url + "/messages", json={"text": "Can you stop?"})
        self.assertEqual(409, busy.status_code, busy.text)
        self.assertEqual("AGENT_BUSY", busy.json()["code"])
        self.bridge.statuses[self.task] = "idle"
        snapshot = self.client.get(self.url).json()
        self.assertTrue(snapshot["flowgraph_running"])
        self.assertFalse(snapshot["agent_running"])
        message = self.client.post(
            self.url + "/messages", json={"text": "Stop the flowgraph"}
        )
        self.assertEqual(202, message.status_code, message.text)
        self.bridge.statuses[self.task] = "running"
        self.assertEqual(
            "running", self.call("get", run_id=result["run_id"]).json()["status"]
        )
        operation = self.client.post(
            self.url + "/operations",
            json={
                "base_ir_id": self.ir,
                "operations": [
                    {
                        "op": "set_variable",
                        "variable_id": "audio_rate",
                        "value_type": "integer",
                        "value": 96000,
                    }
                ],
            },
        )
        self.assertEqual(409, operation.status_code, operation.text)
        stopped = self.call("stop", run_id=result["run_id"])
        self.assertEqual(200, stopped.status_code, stopped.text)
        result = stopped.json()
        self.assertEqual("stopped", result["outcome"])
        self.assertTrue(result["lifecycle"]["stop_called"])
        self.assertTrue(result["lifecycle"]["wait_completed"])
        self.assertTrue(result["logs"]["stdout"]["path"])
        self.assertEqual(result, self.call("stop", run_id=result["run_id"]).json())

    def test_start_timeout_returns_diagnostics_instead_of_background_success(self):
        self.setup_runner(finite=False, stall_start=True)
        result = self.start(wait_policy="background", duration_seconds=0.05)
        self.assertEqual("finished", result["status"])
        self.assertEqual("timed_out", result["outcome"])
        self.assertFalse(result["lifecycle"]["started"])
        self.assertEqual(
            {
                "phase": "graph_start",
                "deadline": "duration_before_start",
                "limit_seconds": 0.05,
                "input_validation": "not_required",
                "graph_construction": "passed",
                "device_readback": "not_required",
            },
            result["startup_timeout"],
        )
        self.assertIn("start called", result["logs"]["stdout"]["content"])
        self.assertEqual(
            result["startup_timeout"],
            self.call("get", run_id=result["run_id"]).json()["startup_timeout"],
        )

    def test_stop_while_background_call_awaits_start_returns_the_same_report(self):
        self.setup_runner(finite=False, stall_start=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            launch = pool.submit(self.start, wait_policy="background")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                active = self.call("get").json()
                lifecycle = active.get("lifecycle") or {}
                if lifecycle.get("activation_monotonic"):
                    break
                time.sleep(0.03)
            self.assertEqual("starting", active["status"])
            self.assertFalse(launch.done())
            stopped = self.call("stop", run_id=active["run_id"])
            self.assertEqual(200, stopped.status_code, stopped.text)
            result = stopped.json()
            self.assertEqual("stopped", result["process_outcome"])
            self.assertFalse(result["lifecycle"]["started"])
            self.assertNotIn("startup_timeout", result)
            self.assertIn("start called", result["logs"]["stdout"]["content"])
            self.assertEqual(
                {"wait_policy": "background", **result},
                launch.result(timeout=5),
            )

    def test_failed_start_diagnostics_survive_runtime_recreation(self):
        from gnu_radio_web.runtime import Runtime

        self.setup_runner(finite=True)
        def fail_after_start(executor, **kwargs):
            RunRecord(executor.state).start(run_id=kwargs["run_id"], mode="software", flowgraph_ir_id=self.ir)
            raise RuntimeError("constructor startup failed")
        with patch.object(FinalFlowgraphExecutor, "run", fail_after_start):
            result = self.start()
        self.assertEqual("blocked", result["outcome"])
        self.assertEqual("constructor startup failed", result["error"])
        self.assertTrue(self.app.state.tasks.artifacts.path(self.task, result["report_path"]).is_file())
        restored = Runtime(self.app.state.tasks)
        self.assertEqual(result, restored._stored_run(self.task, result["run_id"]))
        self.assertEqual(result, restored._stored_run(self.task, None))
        self.assertEqual(result, self.call("stop", run_id=result["run_id"]).json())

    def test_interrupted_run_is_not_reported_as_success(self):
        from gnu_radio_web.runtime import Runtime

        self.setup_runner(finite=True)
        record = RunRecord(self.state)
        run_id = "execution-" + "f" * 16
        report = record.start(run_id=run_id, mode="software", flowgraph_ir_id=self.ir)
        report["owner_start"] = "expired-process-identity"
        record.save(report)
        restored = Runtime(self.app.state.tasks)
        self.assertEqual("interrupted", restored._stored_run(self.task, run_id)["status"])
        self.assertEqual("interrupted", restored.final_report(self.task)["report"]["status"])

    def test_artifacts_list_returns_task_and_runner_files(self):
        self.setup_runner(finite=True)
        result = self.start()
        self.assertEqual("executed", result["outcome"])
        response = self.client.get(self.url + "/artifacts")
        self.assertEqual(200, response.status_code, response.text)
        paths = {item["path"] for item in response.json()}
        self.assertIn("flowgraph-ir.json", paths)
        self.assertTrue(
            {"runner/report.json", "runner/stdout.log", "runner/stderr.log"}.issubset(
                paths
            )
        )

    def test_rejected_run_start_preserves_previous_run_history_in_db(self):
        from gnu_radio_execution.records import RunnerBusy

        self.setup_runner(finite=True)
        first = self.start()
        self.assertEqual("executed", first["outcome"])
        before = self.app.state.tasks.repository.history(self.task)
        with patch.object(
            FinalFlowgraphExecutor,
            "run",
            side_effect=RunnerBusy("Output path is already in use"),
        ):
            failed = self.start()
        self.assertEqual("blocked", failed["outcome"])
        after = self.app.state.tasks.repository.history(self.task)
        self.assertEqual(before, after)
