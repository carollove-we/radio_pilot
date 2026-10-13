from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from gnu_radio_web.agent_process import stop_tools, task_tools


class AgentProcessTests(unittest.TestCase):
    def test_stop_cleans_legacy_task_tools_without_signaling_another_task(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module = root / "gnu_radio_dsp_experiment.py"
            module.write_text("""
import os, pathlib, subprocess, sys, time
state = pathlib.Path(sys.argv[sys.argv.index('--state-dir') + 1])
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)
(state / 'ready').write_text(f'{os.getpid()} {child.pid}')
time.sleep(120)
""")
            owned, other = root / "task-owned", root / "task-other"
            for state in (owned, other):
                state.mkdir()
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "gnu_radio_web.agent_process",
                        "--",
                        sys.executable,
                        "-m",
                        "gnu_radio_dsp_experiment",
                        "--state-dir",
                        str(state),
                    ],
                    env={
                        **os.environ,
                        "PYTHONPATH": str(root) + os.pathsep + str(Path.cwd() / "src"),
                    },
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                self.addCleanup(self.cleanup, process)
                if state == other:
                    unrelated = process
            owned_pids, other_pids = (
                self.ready(owned / "ready"),
                self.ready(other / "ready"),
            )
            captured = task_tools(Path.cwd(), owned)
            self.assertTrue(set(owned_pids) <= set(captured))
            self.assertFalse(set(other_pids) & set(captured))
            self.assertTrue(stop_tools(Path.cwd(), owned, captured))
            self.assertIsNone(unrelated.poll())
            for pid in other_pids:
                self.assertTrue(Path(f"/proc/{pid}").exists())

    def launch(self, code, *args):
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "gnu_radio_web.agent_process",
                "--",
                sys.executable,
                "-c",
                code,
                *map(str, args),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self.cleanup, process)
        return process

    @staticmethod
    def cleanup(process):
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=10)

    @staticmethod
    def ready(path):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if path.exists():
                return [int(pid) for pid in path.read_text().split()]
            time.sleep(0.02)
        raise AssertionError("tool child did not start")

    def test_forwards_output_and_exit_status(self):
        process = self.launch(
            "import sys; print('tool output'); print('diagnostic', file=sys.stderr); sys.exit(3)"
        )
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(3, process.returncode)
        self.assertEqual("tool output\n", stdout)
        self.assertEqual("diagnostic\n", stderr)

    def test_cancel_terminates_detached_grandchildren_and_reaps_orphans(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "ready"
            code = """
import os, pathlib, signal, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)'], start_new_session=True)
pathlib.Path(sys.argv[1]).write_text(f'{os.getpid()} {child.pid}')
time.sleep(120)
"""
            process = self.launch(code, path)
            pids = self.ready(path)
            started = time.monotonic()
            process.send_signal(signal.SIGTERM)
            process.communicate(timeout=6)
            self.assertEqual(130, process.returncode)
            self.assertLess(time.monotonic() - started, 5)
            for pid in pids:
                self.assertFalse(
                    Path(f"/proc/{pid}").exists(), f"tool process {pid} survived Stop"
                )

    def test_normal_tool_exit_cleans_background_children(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "ready"
            code = """
import pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
"""
            process = self.launch(code, path)
            pids = self.ready(path)
            process.communicate(timeout=5)
            self.assertEqual(0, process.returncode)
            self.assertFalse(Path(f"/proc/{pids[0]}").exists())
