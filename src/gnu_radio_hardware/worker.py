"""Start the approved generated graph, inspect effective RF settings and stop it."""

import argparse
import hashlib
import importlib.util
import json
import signal
import threading
import time
from pathlib import Path

from gnu_radio_flowgraph_ir.current import write_pointer

from .configuration import fingerprint
from .probe_worker import same


def effective_configuration(graph, requests):
    observations = []
    for r in requests:
        block = getattr(graph, r["node_id"])
        for logical, physical in enumerate(r["channels"]):
            if r["backend"] == "uhd":
                rate, freq = block.get_samp_rate(), block.get_center_freq(logical)
                serial = block.get_usrp_info(logical).get("mboard_serial")
                if not serial or fingerprint(serial) != r["serial_fingerprint"]:
                    raise ValueError("opened UHD device identity differs from approval")
            else:
                rate, freq = (
                    block.get_sample_rate(physical),
                    block.get_frequency(physical),
                )
                info = (
                    dict(block.get_hardware_info())
                    if hasattr(block, "get_hardware_info")
                    else {}
                )
                if (
                    info.get("serial")
                    and fingerprint(info["serial"]) != r["serial_fingerprint"]
                ):
                    raise ValueError(
                        "opened Soapy device identity differs from approval"
                    )
            observations.append(
                {
                    "node_id": r["node_id"],
                    "direction": r["direction"],
                    "channel": physical,
                    "sample_rate_hz": rate,
                    "frequency_hz": freq,
                    "identity_basis": "driver readback"
                    if r["backend"] == "uhd"
                    else "approved selectors and fresh preflight",
                }
            )
            if not same(rate, r["sample_rate_hz"]) or not same(
                freq, r["frequencies_hz"][logical]
            ):
                raise ValueError(
                    "driver coerced frequency/sample rate; stream was not started"
                )
    return observations


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    args = parser.parse_args()
    r = json.loads(args.request.read_text())
    output = Path(r["output"])
    stop = threading.Event()
    graph, app, waiter = None, None, None
    status = {
        "constructed": False,
        "started": False,
        "stop_called": False,
        "wait_completed": False,
        "effective_configuration": [],
        "window_opened": False,
        "screenshot_saved": False,
    }

    def interrupted(*_):
        stop.set()
        if app:
            app.quit()

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        source = Path(r["python_path"])
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != r["python_sha256"]:
            raise ValueError("approved Python hash changed")
        for item in r["inputs"]:
            if (
                hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()
                != item["sha256"]
            ):
                raise ValueError("approved input changed")
        if r["gui"]:
            from PyQt5 import Qt

            app = Qt.QApplication([])
        # Execute verified bytes to avoid a second file read between hashing/importing.
        spec = importlib.util.spec_from_file_location("approved_hardware_graph", source)
        module = importlib.util.module_from_spec(spec)
        exec(compile(data, str(source), "exec"), module.__dict__)  # noqa: S102 - verified generated flowgraph bytes
        graph = getattr(module, r["task_id"].replace("-", "_"))()
        status["constructed"] = True
        status["effective_configuration"] = effective_configuration(graph, r["devices"])
        if stop.is_set():
            return 0
        graph.start()
        status["started"] = True
        if app:
            graph.show()
            status["window_opened"] = graph.isVisible()

            def finish():
                status["screenshot_saved"] = graph.grab().save(
                    str(output / "screenshot.png"), "PNG"
                )
                app.quit()

            timer = Qt.QTimer()
            timer.timeout.connect(lambda: None)
            timer.start(100)
            Qt.QTimer.singleShot(int(r["duration_seconds"] * 1000), finish)
            app.exec_()
        else:
            finished = threading.Event()

            def wait():
                graph.wait()
                status["wait_completed"] = True
                finished.set()

            waiter = threading.Thread(target=wait, daemon=True)
            waiter.start()
            until = time.monotonic() + r["duration_seconds"]
            while (
                not finished.is_set() and not stop.is_set() and time.monotonic() < until
            ):
                stop.wait(0.05)
        return 0
    except Exception as error:
        status["error"] = str(error)
        raise
    finally:
        # Persist progress before cleanup, including if a driver hangs in stop/wait.
        write_pointer(output / "lifecycle.json", status)
        try:
            if graph is not None:
                graph.stop()
                status["stop_called"] = True
                write_pointer(output / "lifecycle.json", status)
                if waiter:
                    waiter.join()
                else:
                    graph.wait()
                    status["wait_completed"] = True
                if app:
                    graph.close()
        finally:
            write_pointer(output / "lifecycle.json", status)


if __name__ == "__main__":
    raise SystemExit(main())
