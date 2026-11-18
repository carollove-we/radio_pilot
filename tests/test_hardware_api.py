import copy
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch

from gnu_radio_compile.compiler import _sha256
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_execution import FinalFlowgraphExecutor
from gnu_radio_hardware import HardwareExecution
from tests import test_web
from tests.test_hardware import SURROGATE, device_request, observations


class HardwareApiTests(unittest.TestCase):
    setUp = test_web.WebApiTests.setUp
    tearDown = test_web.WebApiTests.tearDown

    def request(self, **extra):
        return {
            "base_ir_id": self.ir,
            "experiment_id": "exp-test",
            "review_id": "review-test",
            **extra,
        }

    def context(self, finite=False):
        source = self.root / "surrogate.py"
        source.write_text(
            SURROGATE.replace("task_1234567890abcdef", self.task.replace("-", "_"))
        )
        if finite:
            source.write_text(
                source.read_text().replace(
                    "self.connect(self.source, self.throttle, self.sink)",
                    "self.head = blocks.head(gr.sizeof_float, 4800); self.connect(self.source, self.throttle, self.head, self.sink)",
                )
            )
        devices = [device_request()]
        return {
            "binding": {
                "flowgraph_ir_id": self.ir,
                "devices": devices,
            },
            "devices": devices,
            "errors": [],
            "inputs": [],
            "outputs": [],
            "gui": False,
            "compiled": {"python_path": str(source), "python_sha256": _sha256(source)},
            "ir": {"nodes": []},
            "index": {"blocks": []},
            "environment": {"gnuradio_version": "3.10.9.2"},
        }

    def test_delivery_and_explicit_confirmation_are_enforced_at_api_boundary(self):
        response = self.client.post(
            self.url + "/hardware/preflight", json=self.request()
        )
        self.assertEqual(409, response.status_code, response.text)
        empty = self.client.get(self.url + "/hardware").json()
        self.assertIsNone(empty["approval"])
        self.assertIsNone(empty["preflight"])
        for confirmation in ({}, {"confirmed": False}, {"confirmed": 1}):
            response = self.client.post(
                self.url + "/hardware/approval",
                json=self.request(preflight_id="preflight-test", **confirmation),
            )
            self.assertEqual(422, response.status_code, response.text)
        response = self.client.post(
            self.url + "/hardware/approval",
            json=self.request(preflight_id="preflight-test", confirmed=True),
            headers={"origin": "https://untrusted.example"},
        )
        self.assertEqual(403, response.status_code)
        response = self.client.post(
            self.url + "/hardware/execution",
            json=self.request(preflight_id="preflight-test"),
        )
        self.assertEqual(422, response.status_code)
        self.assertEqual(
            422, self.client.post(self.url + "/hardware/execution/stop").status_code
        )

    def test_planner_run_checks_native_confirmation_and_tx_then_uses_shared_runner(self):
        bridge = self.app.state.tasks.bridge
        bridge.statuses[self.task] = "running"
        session = self.app.state.tasks.project(self.task)["session_id"]
        planner = "gnu-radio-block-planner"
        turn = "msg-run"
        messages = [{
            "info": {"id": turn, "role": "user", "agent": planner, "time": {"created": 1}},
            "parts": [],
        }]
        stage = {
            "task_binding": None,
            "artifact_refs": {
                "flowgraph_ir_id": self.ir, "experiment_id": "exp-test",
                "experiment_review_id": "review-test",
            },
        }
        context = self.context()
        context["devices"][0]["direction"] = "tx"

        def call(action, **fields):
            return self.client.post(self.url + "/agent/run", json={
                "session_id": session, "action": action, **fields,
            })

        def question(prepared, answers, *, parent=turn):
            messages[1:] = [{
                "info": {"role": "assistant", "agent": planner, "parentID": parent},
                "parts": [{
                    "type": "tool", "tool": "question",
                    "state": {
                        "status": "completed", "input": prepared["question_args"],
                        "metadata": {"answers": answers},
                    },
                }],
            }]

        with (
            patch.object(bridge, "messages", new=AsyncMock(return_value=messages), create=True),
            patch("gnu_radio_web.planner_run.stage_context", return_value=stage),
            patch.object(FinalFlowgraphExecutor, "prepare_delivery", return_value={"hardware": True}),
            patch.object(HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)),
            patch.object(HardwareExecution, "probes", side_effect=observations),
        ):
            self.assertEqual(403, call("preflight", session_id="another-session").status_code)
            self.assertEqual(422, call("run", confirmed=True).status_code)
            context["errors"] = [{"message": "Unavailable test configuration"}]
            blocked = call("preflight").json()
            self.assertEqual("blocked", blocked["status"], blocked)
            self.assertNotIn("confirmation_id", blocked)
            context["errors"] = []
            duration = 0.4
            prepared = call("preflight", duration_seconds=duration).json()
            self.assertEqual("awaiting_confirmation", prepared["status"], prepared)
            self.assertEqual(2, len(prepared["question_args"]["questions"]))
            self.assertEqual(duration, prepared["duration_seconds"])
            for prompt in prepared["question_args"]["questions"]:
                self.assertIn("0.4 seconds", prompt["question"])
            args = {"confirmation_id": prepared["confirmation_id"]}
            self.assertEqual(409, call("run", **args).status_code)
            question(prepared, [["Approve run"], ["Approve RF transmit"]], parent="older-turn")
            self.assertEqual(409, call("run", **args).status_code)
            question(prepared, [["Approve run"], ["Cancel"]])
            denied = call("run", **args)
            self.assertEqual("RUN_DECLINED", denied.json()["code"], denied.text)
            self.assertIsNone(self.client.get(self.url + "/hardware").json()["approval"])
            question(prepared, [["Approve run"], ["Approve RF transmit"]])
            self.assertEqual(409, call("run", **args).status_code)

            fresh = call("preflight", duration_seconds=duration).json()
            question(fresh, [["Approve run"], ["Approve RF transmit"]])
            changed = call("run", confirmation_id=fresh["confirmation_id"], duration_seconds=1)
            self.assertEqual(409, changed.status_code, changed.text)
            finished = call("run", confirmation_id=fresh["confirmation_id"])
            result = finished.json()
            self.assertEqual("finished", result["status"], finished.text)
            self.assertEqual(duration, result["duration_seconds"])
            self.assertEqual("duration_reached", result["outcome"])
            self.assertEqual("duration_reached", result["process_outcome"])
            self.assertEqual(
                f"hardware-runs/{result['run_id']}/stdout.log", result["logs"]["stdout"]["path"]
            )
            self.assertEqual(409, call("run", confirmation_id=fresh["confirmation_id"]).status_code)
            status = self.client.get(self.url + "/hardware").json()
            self.assertFalse(status["running"])
            self.assertEqual(result["run_id"], status["runtime"]["run_id"])
            self.assertEqual(duration, status["runtime"]["duration_seconds"])
            self.assertTrue(status["runtime"]["lifecycle"]["wait_completed"])
            self.assertTrue(status["approval"]["transmit_confirmed"])

    def test_end_to_end_approval_background_runner_report_and_one_use(self):
        context = self.context(finite=True)
        duration = {"duration_seconds": 2.5}
        with (
            patch.object(
                HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)
            ),
            patch.object(HardwareExecution, "probes", side_effect=observations),
        ):
            response = self.client.post(
                self.url + "/hardware/preflight", json=self.request(**duration)
            )
            self.assertEqual(200, response.status_code, response.text)
            preflight = response.json()
            self.assertTrue(preflight["passed"])
            self.assertEqual(duration["duration_seconds"], preflight["duration_seconds"])
            pending = self.client.get(self.url + "/hardware").json()
            self.assertIsNone(pending["approval"])
            self.assertIsNone(pending["runtime"])
            approval_fields = {"preflight_id": preflight["preflight_id"], "confirmed": True}
            wrong = self.client.post(
                self.url + "/hardware/approval",
                json=self.request(**approval_fields),
            )
            self.assertEqual(409, wrong.status_code, wrong.text)
            self.assertIn("duration changed", wrong.json()["message"])
            response = self.client.post(
                self.url + "/hardware/approval",
                json=self.request(**approval_fields, **duration),
            )
            self.assertEqual(200, response.status_code, response.text)
            approval = response.json()
            request = self.request(
                preflight_id=preflight["preflight_id"],
                approval_id=approval["approval_id"],
                **duration,
            )
            wrong = self.client.post(
                self.url + "/hardware/execution", json={**request, "duration_seconds": 3}
            )
            self.assertEqual(409, wrong.status_code, wrong.text)
            self.assertIn("duration changed", wrong.json()["message"])
            response = self.client.post(self.url + "/hardware/execution", json=request)
            self.assertEqual(202, response.status_code, response.text)
            self.assertEqual(
                409,
                self.client.post(
                    self.url + "/hardware/preflight", json=self.request()
                ).status_code,
            )
            until = time.monotonic() + 10
            while time.monotonic() < until:
                status = self.client.get(self.url + "/hardware").json()
                if not status["running"]:
                    break
                time.sleep(0.05)
            self.assertEqual("executed", status["runtime"]["outcome"], status)
            self.assertTrue(status["runtime"]["lifecycle"]["wait_completed"])
            response = self.client.post(self.url + "/hardware/execution", json=request)
            self.assertEqual(409, response.status_code, response.text)
            self.assertIn("consumed", response.json()["message"])
            history = self.client.get(self.url + "/runs").json()
            self.assertTrue(any(row["action"] == "hardware_execute" for row in history))

    def test_busy_agent_blocks_probe_and_stop_terminates_hardware(self):
        self.app.state.tasks.bridge.statuses[self.task] = "running"
        response = self.client.post(
            self.url + "/hardware/preflight", json=self.request()
        )
        self.assertEqual(409, response.status_code)
        self.app.state.tasks.bridge.statuses[self.task] = "idle"
        context = self.context()
        request = self.request()
        with (
            patch.object(
                HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)
            ),
            patch.object(HardwareExecution, "probes", side_effect=observations),
        ):
            preflight = self.client.post(
                self.url + "/hardware/preflight", json=request
            ).json()
            approval = self.client.post(
                self.url + "/hardware/approval",
                json={
                    **request,
                    "preflight_id": preflight["preflight_id"],
                    "confirmed": True,
                },
            ).json()
            response = self.client.post(
                self.url + "/hardware/execution",
                json={
                    **request,
                    "preflight_id": preflight["preflight_id"],
                    "approval_id": approval["approval_id"],
                },
            )
            self.assertEqual(202, response.status_code, response.text)
            time.sleep(0.6)
            response = self.client.post(self.url + "/hardware/execution/stop", json={"run_id": self.client.get(self.url + "/hardware").json()["active_run_id"]})
            self.assertEqual(200, response.status_code, response.text)
            until = time.monotonic() + 6
            while time.monotonic() < until:
                status = self.client.get(self.url + "/hardware").json()
                if not status["running"]:
                    break
                time.sleep(0.05)
            self.assertEqual("stopped", status["runtime"]["outcome"], status)

    def test_planner_timed_wait_and_background_stop_return_logs_through_cleanup(self):
        bridge = self.app.state.tasks.bridge
        session = self.app.state.tasks.project(self.task)["session_id"]
        stop_path = self.url + "/agent/run"
        stop_request = {"action": "stop", "session_id": session}
        messages = [{
            "info": {
                "id": "msg-stop", "role": "user", "agent": "gnu-radio-block-planner",
                "time": {"created": 1},
            },
            "parts": [],
        }]
        stage = {
            "task_binding": None,
            "artifact_refs": {
                "flowgraph_ir_id": self.ir,
                "experiment_id": "exp-test",
                "experiment_review_id": "review-test",
            },
        }
        for mode, history in (("hardware", "hardware-runs"), ("software", "executions")):
            with self.subTest(mode=mode):
                bridge.statuses[self.task] = "running"
                stop_request.pop("run_id", None)
                messages[1:] = []
                context = self.context()
                source = self.root / "surrogate.py"
                source.write_text(source.read_text() + f"""
    def start(self):
        import sys
        super().start()
        print("x" * 9000, flush=True)
        print("{mode} stream ready", flush=True)
        print("{mode} diagnostic", file=sys.stderr, flush=True)
    def stop(self):
        super().stop()
        print("{mode} cleanup complete", flush=True)
""")
                context["compiled"].update(
                    python_sha256=_sha256(source), flowgraph_ir_id=self.ir, report_id="compiled-test"
                )
                context["delivery"] = {"experiment_id": "exp-test"}
                with (
                    patch.object(bridge, "messages", new=AsyncMock(return_value=messages), create=True),
                    patch("gnu_radio_web.planner_run.stage_context", return_value=stage),
                    patch.object(HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)),
                    patch.object(HardwareExecution, "probes", side_effect=observations),
                    patch.object(FinalFlowgraphExecutor, "prepare_delivery", return_value={"hardware": mode == "hardware"}),
                    patch.object(FinalFlowgraphExecutor, "prepare", return_value=context),
                    patch.object(DspExperimentWorkflow, "approved"),
                    ThreadPoolExecutor(max_workers=1) as waits,
                ):
                    duration = {} if mode == "hardware" else {"duration_seconds": 12}
                    response = self.client.post(
                        stop_path, json={"action": "preflight", "session_id": session, **duration}
                    )
                    self.assertEqual(200, response.status_code, response.text)
                    prepared = response.json()
                    self.assertEqual("awaiting_confirmation", prepared["status"], prepared)
                    messages.append({
                        "info": {"role": "assistant", "agent": "gnu-radio-block-planner", "parentID": "msg-stop"},
                        "parts": [{
                            "type": "tool", "tool": "question",
                            "state": {
                                "status": "completed", "input": prepared["question_args"],
                                "metadata": {"answers": [["Approve run"]]},
                            },
                        }],
                    })
                    start_path = "/hardware/execution" if mode == "hardware" else "/execution"
                    pending = waits.submit(
                        self.client.post, stop_path,
                        json={"action": "run", "session_id": session, "confirmation_id": prepared["confirmation_id"]},
                    )
                    try:
                        until = time.monotonic() + 6
                        while time.monotonic() < until:
                            if any(
                                f"{mode} stream ready" in path.read_text()
                                for path in (self.state / history).glob("*/stdout.log")
                            ):
                                break
                            time.sleep(0.03)
                        else:
                            self.fail("Flowgraph did not start")
                        if mode == "hardware":
                            started = pending.result(timeout=5).json()
                            self.assertIn(started["status"], {"starting", "running", "finished"})
                            self.assertRegex(started["run_id"], r"^hardware-run-[0-9a-f]{16}$")
                            denied = self.client.post(
                                stop_path, json={**stop_request, "session_id": "another-session"}
                            )
                            self.assertEqual(403, denied.status_code, denied.text)
                            stop_request["run_id"] = started["run_id"]
                            response = self.client.post(stop_path, json=stop_request)
                        else:
                            self.assertFalse(pending.done())
                            self.assertFalse(self.app.state.tasks.locks[self.task].locked())
                            response = self.client.post(self.url + start_path + "/stop", json={"run_id": self.client.get(self.url + start_path).json()["active_run_id"]})
                            self.assertEqual(200, response.status_code, response.text)
                            response = pending.result(timeout=6)
                            self.assertEqual("finished", response.json()["status"], response.text)
                    finally:
                        status = self.client.get(self.url + start_path).json()
                        if status.get("active_run_id"):
                            self.client.post(self.url + start_path + "/stop", json={"run_id": status["active_run_id"]})
                    self.assertEqual(200, response.status_code, response.text)
                    result = response.json()
                    self.assertEqual("stopped", result["outcome"], result)
                    self.assertEqual(mode, result["mode"])
                    self.assertEqual("stopped", result["process_outcome"])
                    self.assertEqual(f"{history}/{result['run_id']}/report.json", result["report_path"])
                    if mode == "hardware":
                        self.assertEqual(started["run_id"], result["run_id"])
                    stdout, stderr = (result["logs"][name] for name in ("stdout", "stderr"))
                    self.assertTrue(stdout["truncated"])
                    self.assertIn(f"{mode} cleanup complete", stdout["content"])
                    self.assertEqual(f"{mode} diagnostic\n", stderr["content"])
                    self.assertEqual(f"{history}/{result['run_id']}/stdout.log", stdout["path"])
                    idle = self.client.post(stop_path, json={**stop_request, "run_id": result["run_id"]})
                    self.assertEqual(result, idle.json(), idle.text)

    def test_ir_edits_remove_hardware_preflight_and_approval(self):
        context = self.context()
        with (
            patch.object(
                HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)
            ),
            patch.object(HardwareExecution, "probes", side_effect=observations),
        ):
            preflight = self.client.post(
                self.url + "/hardware/preflight", json=self.request()
            ).json()
            self.client.post(
                self.url + "/hardware/approval",
                json=self.request(
                    preflight_id=preflight["preflight_id"], confirmed=True
                ),
            )
            response = self.client.post(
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
            self.assertEqual(200, response.status_code, response.text)
            status = self.client.get(self.url + "/hardware").json()
            self.assertIsNone(status["preflight"])
            self.assertIsNone(status["approval"])
