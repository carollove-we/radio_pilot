"""Run a verified generated Qt flowgraph and close it cleanly after observation."""

import argparse
import importlib.util
import json
import signal
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from PyQt5 import Qt

    app = Qt.QApplication([])
    spec = importlib.util.spec_from_file_location("delivered_flowgraph", args.python)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    graph = getattr(module, args.task_id.replace("-", "_"))()
    graph.start()
    graph.show()
    opened = graph.isVisible()
    captured = False

    def capture():
        nonlocal captured
        if captured:
            return
        captured = True
        saved = graph.grab().save(str(args.output / "screenshot.png"), "PNG")
        (args.output / "window.json").write_text(
            json.dumps(
                {
                    "window_opened": opened,
                    "visible_at_capture": graph.isVisible(),
                    "screenshot_saved": saved,
                    "width": graph.width(),
                    "height": graph.height(),
                }
            )
        )

    def finish(*_):
        capture()
        app.quit()

    signal.signal(signal.SIGTERM, finish)
    signal.signal(signal.SIGINT, finish)
    app.aboutToQuit.connect(capture)
    timer = Qt.QTimer()
    timer.timeout.connect(lambda: None)
    timer.start(100)
    Qt.QTimer.singleShot(int(args.duration * 1000), finish)
    try:
        app.exec_()
    finally:
        capture()
        graph.stop()
        graph.wait()
        graph.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
