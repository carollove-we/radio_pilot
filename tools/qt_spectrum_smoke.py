"""Generate, compile, and display a known-tone QT frequency-sink flowgraph.

Run with PYTHONPATH=src /usr/bin/python3 tools/qt_spectrum_smoke.py --output-dir DIR.
The generated flowgraph is an isolated validation example, not an approved task IR.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gnuradio import gr

from gnu_radio_compile.compiler import GrcCompiler
from gnu_radio_grc.emitter import GrcEmitter
from gnu_radio_simulation.runner import SimulationRunner


TASK_ID = "task-aaaaaaaaaaaaaaaa"
SAMPLE_RATE = 48_000
TONE_HZ = 8_000


def _literal(value: object) -> dict[str, object]:
    return {"kind": "literal", "value": value}


def _symbol(value: str) -> dict[str, str]:
    return {"kind": "catalog_symbol", "value": value}


def _graph() -> dict:
    return {
        "artifact": {"ir_id": "qt-spectrum-smoke-v1"},
        "target": {"backend": "grc", "gnuradio_version": gr.version()},
        "assets": [],
        "variables": [],
        "nodes": [
            {"id": "tone", "block_id": "analog_sig_source_x", "parameters": {
                "type": _symbol("complex"), "samp_rate": _literal(SAMPLE_RATE),
                "waveform": _symbol("analog.GR_COS_WAVE"), "freq": _literal(TONE_HZ),
                "amp": _literal(1), "offset": _literal(0),
            }},
            {"id": "pace", "block_id": "blocks_throttle", "parameters": {
                "type": _symbol("complex"), "samples_per_second": _literal(SAMPLE_RATE),
            }},
            {"id": "spectrum", "block_id": "qtgui_freq_sink_x", "parameters": {
                "type": _symbol("complex"), "name": _literal("Known +8 kHz complex tone"),
                "fc": _literal(0), "bw": _literal(SAMPLE_RATE),
                "fftsize": _literal(1024), "autoscale": _symbol("True"),
            }},
        ],
        "connections": [
            {"from": {"node": "tone", "port": "0"}, "to": {"node": "pace", "port": "0"}},
            {"from": {"node": "pace", "port": "0"}, "to": {"node": "spectrum", "port": "0"}},
        ],
    }


CAPTURE = """
import importlib.util
import json
import sys
from pathlib import Path
from PyQt5 import Qt

source, screenshot, result_file = map(Path, sys.argv[1:4])
spec = importlib.util.spec_from_file_location('spectrum_flowgraph', source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
app = Qt.QApplication([])
graph = getattr(module, 'task_aaaaaaaaaaaaaaaa')()
graph.start()
graph.show()

def finish():
    visible = graph.isVisible()
    saved = graph.grab().save(str(screenshot), 'PNG')
    result_file.write_text(json.dumps({
        'window_visible': visible,
        'screenshot_saved': saved,
        'window_width': graph.width(),
        'window_height': graph.height(),
    }), encoding='utf-8')
    graph.stop()
    graph.wait()
    app.quit()

Qt.QTimer.singleShot(3000, finish)
app.exec_()
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    grc = output / f"{TASK_ID}.grc"
    GrcEmitter().emit(_graph(), TASK_ID, grc)
    compiled_dir = output / "compiled"
    compiled_dir.mkdir()
    compile_result = GrcCompiler._command(
        GrcCompiler._compile_command(grc, compiled_dir), output, 30,
    )
    compiled = compiled_dir / "task_aaaaaaaaaaaaaaaa.py"
    if compile_result["exit_code"] != 0 or not compiled.is_file():
        print(json.dumps({"compile": compile_result}, ensure_ascii=False, indent=2))
        return 1
    screenshot = output / "spectrum.png"
    window_result = output / "window.json"
    run_result = SimulationRunner._command(
        ["/usr/bin/python3", "-c", CAPTURE, str(compiled), str(screenshot), str(window_result)],
        output, 15, host_direct=True,
    )
    window = json.loads(window_result.read_text(encoding="utf-8")) if window_result.is_file() else None
    report = {
        "grc": str(grc), "compiled_python": str(compiled),
        "screenshot": str(screenshot) if screenshot.is_file() else None,
        "expected_peak_hz": TONE_HZ, "sample_rate_hz": SAMPLE_RATE,
        "generate_options": "qt_gui", "compile": compile_result,
        "run": run_result, "window": window,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if (run_result["exit_code"] == 0 and window and
                 window["window_visible"] and window["screenshot_saved"] and
                 screenshot.is_file()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
