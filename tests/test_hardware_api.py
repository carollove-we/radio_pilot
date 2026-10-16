import copy
import time
import unittest
from unittest.mock import patch

from gnu_radio_compile.compiler import _sha256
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
            409, self.client.post(self.url + "/hardware/execution/stop").status_code
        )

    def test_end_to_end_approval_background_runner_report_and_one_use(self):
        context = self.context(finite=True)
        with (
            patch.object(
                HardwareExecution, "context", side_effect=lambda: copy.deepcopy(context)
            ),
            patch.object(HardwareExecution, "probes", side_effect=observations),
        ):
            response = self.client.post(
                self.url + "/hardware/preflight", json=self.request()
            )
            self.assertEqual(200, response.status_code, response.text)
            preflight = response.json()
            self.assertTrue(preflight["passed"])
            pending = self.client.get(self.url + "/hardware").json()
            self.assertIsNone(pending["approval"])
            self.assertIsNone(pending["runtime"])
            response = self.client.post(
                self.url + "/hardware/approval",
                json=self.request(
                    preflight_id=preflight["preflight_id"], confirmed=True
                ),
            )
            self.assertEqual(200, response.status_code, response.text)
            approval = response.json()
            request = self.request(
                preflight_id=preflight["preflight_id"],
                approval_id=approval["approval_id"],
            )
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
            response = self.client.post(self.url + "/hardware/execution/stop")
            self.assertEqual(200, response.status_code, response.text)
            until = time.monotonic() + 6
            while time.monotonic() < until:
                status = self.client.get(self.url + "/hardware").json()
                if not status["running"]:
                    break
                time.sleep(0.05)
            self.assertEqual("stopped", status["runtime"]["outcome"], status)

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
