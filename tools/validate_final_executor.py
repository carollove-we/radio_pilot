"""Repeat WAV/QtGUI delivery validation through the production Web executor API."""

import hashlib
import json
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".cache/gnu-radio-agent/validation/20261004-repair"


def main():
    manifest = json.loads((BASE / "inputs.json").read_text())
    results = {}
    with httpx.Client(
        base_url="http://127.0.0.1:8010/api", timeout=60, trust_env=False
    ) as client:

        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            if response.is_error:
                raise AssertionError(
                    f"{method} {path}: {response.status_code} {response.text}"
                )
            response.raise_for_status()
            return response.json()

        def wait(task):
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                result = request("GET", f"/tasks/{task}/execution")
                if not result["running"]:
                    return result["report"]
                time.sleep(0.3)
            raise AssertionError(
                "final execution did not finish within the test deadline"
            )

        bodies = {}
        for name, task in [
            ("wav", manifest["wav_task"]),
            ("spectrum", manifest["spectrum_task"]),
        ]:
            state = request("GET", "/tasks/" + task)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                statuses = request("GET", "http://127.0.0.1:4096/session/status")
                if state["project"]["session_id"] not in statuses:
                    break
                time.sleep(1)
            else:
                raise AssertionError("Planner did not finish its delivery turn")
            assert state["stages"]["simulation"]["status"] == "passed"
            assert state["analysis"]["document"]["route"] == "release"
            body = {
                "base_ir_id": state["active_ir"]["flowgraph_ir_id"],
                "experiment_id": state["context"]["experiment"]["artifact"][
                    "experiment_id"
                ],
                "review_id": state["context"]["review"]["review_id"],
                "timeout_seconds": 30,
                "gui_duration_seconds": 4,
            }
            bodies[task] = body
            stale = client.post(
                f"/tasks/{task}/execution",
                json={**body, "base_ir_id": "flowgraph-ir-" + "0" * 16},
            )
            assert stale.status_code == 409
            request("POST", f"/tasks/{task}/execution", json=body)
            report = wait(task)
            assert report["outcome"] == "executed", report
            assert report["python_sha256"] == state["delivery"]["python_sha256"]
            if name == "wav":
                metrics = report["outputs"][0]["metrics"]
                assert metrics["frames"] == 96000 and metrics["sample_rate_hz"] == 48000
                assert (
                    metrics["dominant_frequency_hz"] == 1000
                    and metrics["clipped_samples"] == 0
                )
                assert (
                    report["outputs"][0]["sha256"]
                    == json.loads((BASE / "baseline/report.json").read_text())["wav"][
                        "observation"
                    ]["sha256"]
                )
            else:
                assert (
                    report["gui"]["window_opened"] and report["gui"]["screenshot_saved"]
                )
                response = client.get(
                    f"/tasks/{task}/execution/{report['run_id']}/screenshot"
                )
                response.raise_for_status()
                assert response.headers["content-type"] == "image/png"
                assert (
                    hashlib.sha256(response.content).hexdigest()
                    == report["screenshot_sha256"]
                )
                (BASE / "executor-spectrum.png").write_bytes(response.content)
            results[name] = report
            print(name, report["outcome"], report["run_id"], flush=True)
        # Exercise the public stop control on an actual QtGUI graph.
        task = manifest["spectrum_task"]
        request(
            "POST",
            f"/tasks/{task}/execution",
            json={**bodies[task], "gui_duration_seconds": 20},
        )
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            active = False
            for process in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    args = process.read_bytes().split(b"\0")
                except OSError:
                    continue
                if b"gnu_radio_execution.qt_worker" in args and task.encode() in args:
                    active = True
                    break
            if active:
                break
            time.sleep(0.3)
        else:
            raise AssertionError("QtGUI process did not start before stop test")
        time.sleep(3)
        request("POST", f"/tasks/{task}/execution/stop")
        stopped = wait(task)
        assert (
            stopped["outcome"] == "stopped"
            and stopped["runtime"]["elapsed_seconds"] < 10
        )
        assert stopped["gui"]["window_opened"] and stopped["gui"]["screenshot_saved"], (
            stopped
        )
        results["stop_control"] = stopped
        # Leave the final visible report as a successful completed spectrum observation.
        request("POST", f"/tasks/{task}/execution", json=bodies[task])
        results["spectrum_repeat"] = wait(task)
        assert results["spectrum_repeat"]["outcome"] == "executed"
    (BASE / "executor-report.json").write_text(json.dumps(results, indent=2))
    print("Both final executor experiments and the stop control passed.", flush=True)


if __name__ == "__main__":
    main()
