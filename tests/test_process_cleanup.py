"""Real processes: descendants must be gone before an entry point returns."""

import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from gnu_radio_compile import GrcCompiler
from gnu_radio_dsp_experiment.runtime import ExperimentRunner
from gnu_radio_execution.executor import host_process


class DescendantCleanupTests(unittest.TestCase):
    def run_case(self, runner, mode="exit"):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # The descendant creates another session and ignores TERM. Waiting
            # for its ready file removes startup races from the assertion.
            descendant = (
                "import os,signal,time;from pathlib import Path;"
                "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                f"Path({str(root / 'descendant.pid')!r}).write_text(str(os.getpid()));"
                "time.sleep(60)"
            )
            parent = (
                "import subprocess,sys,time;from pathlib import Path;"
                f"subprocess.Popen([sys.executable,'-c',{descendant!r}],start_new_session=True);"
                f"p=Path({str(root / 'descendant.pid')!r});"
                "\nwhile not p.exists():time.sleep(.01)\n"
                "print('parent ready',flush=True)\n"
                + ("time.sleep(60)\n" if mode != "exit" else "")
            )
            try:
                result = runner([sys.executable, "-c", parent], root, mode)
                pid = int((root / "descendant.pid").read_text())
                self.assertFalse(
                    Path(f"/proc/{pid}").exists(), f"descendant {pid} survived"
                )
                return result
            finally:
                path = root / "descendant.pid"
                if path.exists():
                    try:
                        os.kill(int(path.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_normal_exit_cleans_detached_descendants_at_all_execution_entries(self):
        runners = {
            "host": lambda cmd, cwd, mode: host_process(cmd, cwd, 5, threading.Event()),
            "experiment": lambda cmd, cwd, mode: ExperimentRunner.command(cmd, cwd, 5),
            "compiler": lambda cmd, cwd, mode: GrcCompiler.command(cmd, cwd, 5),
            "agent": lambda cmd, cwd, mode: {
                "exit_code": subprocess.run(
                    [sys.executable, "-m", "gnu_radio_web.agent_process", "--", *cmd],
                    cwd=cwd,
                    timeout=10,
                    capture_output=True,
                ).returncode
            },
        }
        for name, runner in runners.items():
            with self.subTest(entry=name):
                self.assertEqual(0, self.run_case(runner)["exit_code"])

    def test_timeout_cleans_descendants_that_ignore_term(self):
        for runner in (ExperimentRunner.command, GrcCompiler.command):
            with self.subTest(entry=runner.__qualname__):
                result = self.run_case(
                    lambda cmd, cwd, mode: runner(cmd, cwd, 1), "timeout"
                )
                self.assertTrue(result["timed_out"])

    def test_stop_cleans_descendants(self):
        def stopped(cmd, cwd, mode):
            stop = threading.Event()
            timer = threading.Timer(1, stop.set)
            timer.start()
            try:
                return host_process(cmd, cwd, None, stop)
            finally:
                timer.cancel()

        self.assertTrue(self.run_case(stopped, "stop")["stopped"])

    def test_callback_exception_cleans_descendants_before_propagating(self):
        def failing(cmd, cwd, mode):
            def callback(*args):
                raise RuntimeError("consumer disconnected")

            with self.assertRaisesRegex(RuntimeError, "consumer disconnected"):
                ExperimentRunner.command(cmd, cwd, 5, output_callback=callback)
            return {}

        self.run_case(failing, "callback")
