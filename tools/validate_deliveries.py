"""Execute the two reviewed IQ deliveries as a baseline before executor integration."""

import json
import sys
from pathlib import Path

import numpy as np
from gnuradio.filter import optfir

from gnu_radio_compile.compiler import GrcCompiler, _sha256
from gnu_radio_dsp_experiment import DspExperimentWorkflow
from gnu_radio_simulation.runner import SimulationRunner, _wav_metrics

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".cache/gnu-radio-agent/validation/20261004-repair"

GUI_CAPTURE = """
import importlib.util,json,sys
from pathlib import Path
from PyQt5 import Qt
source,task,screenshot,result = sys.argv[1:]
app=Qt.QApplication([])
spec=importlib.util.spec_from_file_location('reviewed_graph',source)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
graph=getattr(module,task.replace('-','_'))()
graph.start();graph.show()
def finish():
    saved=graph.grab().save(screenshot,'PNG')
    Path(result).write_text(json.dumps({'window_visible':graph.isVisible(),'screenshot_saved':saved,'width':graph.width(),'height':graph.height()}))
    graph.stop();graph.wait();graph.close();app.quit()
Qt.QTimer.singleShot(4000,finish)
app.exec_()
"""


def main():
    manifest = json.loads((BASE / "inputs.json").read_text())
    output = BASE / "baseline"
    output.mkdir(exist_ok=False)
    results = {}
    for name, task in [
        ("wav", manifest["wav_task"]),
        ("spectrum", manifest["spectrum_task"]),
    ]:
        state = ROOT / ".cache/gnu-radio-agent/runs" / task
        workflow = DspExperimentWorkflow(
            state,
            task,
            ROOT / ".cache/gnu-radio-blocks/index.json",
            ROOT / ".cache/gnu-radio-environment/snapshot.json",
        )
        assert workflow.run_get()["outcome"] == "passed"
        assert workflow.analysis_get()["document"]["route"] == "release"
        compiled = GrcCompiler(
            state, task, workflow.block_index, workflow.environment
        ).get()
        source = Path(compiled["python_path"])
        if name == "wav":
            run = SimulationRunner._command(
                [sys.executable, str(source)], output, 20, host_direct=True
            )
            file = BASE / "agent-am.wav"
            metrics = _wav_metrics(file)
            import wave

            with wave.open(str(file), "rb") as w:
                y = (
                    np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(
                        float
                    )
                    / 32768
                )
            iq = np.fromfile(manifest["am"]["path"], dtype="<c8")
            taps = np.asarray(optfir.low_pass(0.5, 48000, 5000, 5500, 0.1, 60))
            reference = np.convolve(np.abs(iq).astype(float) - 1, taps)[: len(iq)]
            error = float(np.max(np.abs(y - reference)))
            assert run["exit_code"] == 0 and metrics["frames"] == 96000
            assert (
                metrics["dominant_frequency_hz"] == 1000
                and metrics["clipped_samples"] == 0
            )
            assert error < 4e-5
            observation = {
                "path": str(file),
                "sha256": _sha256(file),
                "metrics": metrics,
                "reference_max_error": error,
            }
        else:
            screenshot = output / "spectrum.png"
            window_file = output / "window.json"
            run = SimulationRunner._command(
                [
                    sys.executable,
                    "-c",
                    GUI_CAPTURE,
                    str(source),
                    task,
                    str(screenshot),
                    str(window_file),
                ],
                output,
                20,
                host_direct=True,
            )
            window = json.loads(window_file.read_text())
            assert (
                run["exit_code"] == 0
                and window["window_visible"]
                and window["screenshot_saved"]
            )
            x = np.fromfile(manifest["spectrum"]["path"], dtype="<c8")[:4800]
            frequencies = np.fft.fftshift(np.fft.fftfreq(len(x), 1 / 48000))
            power = np.abs(np.fft.fftshift(np.fft.fft(x * np.hanning(len(x)))))
            peaks = [float(frequencies[np.argmax(power)])]
            power[np.abs(frequencies - peaks[0]) < 100] = 0
            peaks.append(float(frequencies[np.argmax(power)]))
            assert peaks == [6000.0, -3000.0]
            observation = {
                "screenshot": str(screenshot),
                "screenshot_sha256": _sha256(screenshot),
                "window": window,
                "input_reference_peaks_hz": peaks,
            }
        results[name] = {
            "task_id": task,
            "python_sha256": compiled["python_sha256"],
            "run": run,
            "observation": observation,
            "passed": True,
        }
        (output / (name + ".log")).write_text(run["stdout"] + run["stderr"])
    (output / "report.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
