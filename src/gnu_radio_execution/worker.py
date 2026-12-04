"""Shared lifecycle for approved graphs, with an optional Qt window and devices."""

import argparse
import hashlib
import signal
import sys
import threading
import time
import types
from pathlib import Path

from gnu_radio_compile.bundle import module_path
from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_flowgraph_ir.paths import absolute_path
from gnu_radio_validation import file_digest, read_json


def run(request):
    output = Path(request["output"])
    stop, finished = threading.Event(), threading.Event()
    graph, app, waiter = None, None, None
    status = {
        "started": False,
        "stop_called": False,
        "wait_completed": False,
        "effective_configuration": [],
        "window_opened": False,
    }

    startup = status["startup"] = {
        "phase": "input_validation" if request["inputs"] else "graph_construction",
        "input_validation": "running" if request["inputs"] else "not_required",
        "graph_construction": "pending" if request["inputs"] else "running",
        "device_readback": "pending" if request.get("devices") else "not_required",
    }

    def interrupted(*_):
        stop.set()
        if app:
            app.quit()

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        write_pointer(output / "lifecycle.json", status)
        for item in request["inputs"]:
            if stop.is_set():
                return
            if file_digest(absolute_path(item["path"])) != item["sha256"]:
                raise ValueError("approved input changed")
        if stop.is_set():
            return
        if request["inputs"]:
            startup.update(
                phase="graph_construction",
                input_validation="passed",
                inputs_verified_monotonic=time.monotonic(),
                graph_construction="running",
            )
            write_pointer(output / "lifecycle.json", status)
        source = absolute_path(request["python_path"])
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != request["python_sha256"]:
            raise ValueError("approved Python hash changed")
        modules = {}
        for name, digest in request.get("python_modules", {}).items():
            path = module_path(source, name)
            code = path.read_bytes()
            if hashlib.sha256(code).hexdigest() != digest:
                raise ValueError(f"approved Python module hash changed: {name}")
            modules[path] = code
        if request["gui"]:
            from PyQt5 import Qt

            app = Qt.QApplication([])
        for path, code in modules.items():
            embedded = types.ModuleType(path.stem)
            embedded.__file__ = str(path)
            sys.modules[path.stem] = embedded
            exec(compile(code, str(path), "exec"), embedded.__dict__)  # noqa: S102 - verified generated module
        module = types.ModuleType("approved_flowgraph")
        module.__file__ = str(source)
        exec(compile(data, str(source), "exec"), module.__dict__)  # noqa: S102 - verified generated graph
        graph = getattr(module, request["task_id"].replace("-", "_"))()
        startup["graph_construction"] = "passed"
        if request.get("devices") and not stop.is_set():
            startup.update(phase="device_readback", device_readback="running")
            write_pointer(output / "lifecycle.json", status)
            from gnu_radio_hardware.readback import effective_configuration

            status["effective_configuration"] = effective_configuration(
                graph, request["devices"]
            )
            startup["device_readback"] = "passed"
        if stop.is_set():
            return
        startup["phase"] = "graph_start"
        status["activation_monotonic"] = time.monotonic()
        write_pointer(output / "lifecycle.json", status)
        if stop.is_set():
            return
        graph.start()
        status["started"] = True
        write_pointer(output / "lifecycle.json", status)

        def wait():
            try:
                graph.wait()
                status["wait_completed"] = True
                write_pointer(output / "lifecycle.json", status)
            except Exception as error:  # noqa: BLE001 - report errors from the scheduler thread
                status["error"] = str(error)
            finally:
                finished.set()

        waiter = threading.Thread(target=wait, daemon=True)
        waiter.start()
        if app:
            graph.show()
            status["window_opened"] = graph.isVisible()
            write_pointer(output / "lifecycle.json", status)
            # Let Python handle process signals while Qt owns the main thread.
            # Explicit window_close keeps the display available after EOF.
            timer = Qt.QTimer()
            timer.timeout.connect(
                lambda: (
                    app.quit()
                    if (
                        stop.is_set()
                        or status.get("error")
                        or (
                            request.get("completion_policy") == "eof"
                            and finished.is_set()
                        )
                    )
                    else None
                )
            )
            timer.start(100)
            app.exec_()
        else:
            while not finished.is_set() and not stop.is_set():
                stop.wait(0.05)
        if status.get("error"):
            raise RuntimeError(status["error"])
    except Exception as error:
        status["error"] = str(error)
        raise
    finally:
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
        except Exception as error:
            status["error"] = str(error)
            raise
        finally:
            write_pointer(output / "lifecycle.json", status)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    run(read_json(parser.parse_args().request))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
