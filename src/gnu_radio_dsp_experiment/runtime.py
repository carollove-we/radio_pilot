"""Finite, hardware-free execution of the approved complete experiment."""

import codecs
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from gnu_radio_artifacts.process import launch, finish
from gnu_radio_flowgraph_ir.paths import project_python, project_root


class ExperimentRunner:
    MAX_INPUT_BYTES = 512 * 1024 * 1024
    MAX_OUTPUT_BYTES = 64 * 1024 * 1024

    @staticmethod
    def command(
        command: list[str], cwd: Path, timeout: int, *, output_callback=None
    ) -> dict[str, Any]:
        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp",
            "TMPDIR": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }
        temporary = cwd / "process-tmp"
        temporary.mkdir(exist_ok=True)
        environment.update({"HOME": str(temporary), "TMPDIR": str(temporary)})
        environment["GRA_ROOT"] = str(project_root())
        for name in ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "QT_QPA_PLATFORM"):
            if os.environ.get(name):
                environment[name] = os.environ[name]
        with (
            (cwd / "process-stdout.log").open("w+b") as stdout,
            (cwd / "process-stderr.log").open("w+b") as stderr,
        ):
            process = launch(
                command,
                cwd=cwd,
                env=environment,
                stdout=stdout,
                stderr=stderr,
                limits={
                    "file_bytes": ExperimentRunner.MAX_OUTPUT_BYTES,
                    "cpu_seconds": timeout + 2,
                    "address_space_bytes": 2 * 1024**3,
                },
            )
            timed_out = False
            offsets = [0, 0]
            decoders = [
                codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)
            ]

            def publish_output(final=False):
                if output_callback is None:
                    return
                for index, (name, stream) in enumerate(
                    (("stdout", stdout), ("stderr", stderr))
                ):
                    chunk = os.pread(
                        stream.fileno(),
                        max(0, 100_000 - offsets[index]),
                        offsets[index],
                    )
                    offsets[index] += len(chunk)
                    text = decoders[index].decode(chunk, final=final)
                    if text:
                        output_callback(name, text)

            try:
                if output_callback is None:
                    process.wait(timeout=timeout)
                else:
                    deadline = time.monotonic() + timeout
                    while process.poll() is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            process.wait(timeout=min(0.2, remaining))
                        except subprocess.TimeoutExpired:
                            publish_output()
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                finish(process)
            publish_output(final=True)
            stdout.seek(0)
            stderr.seek(0)
            out = stdout.read(100_001)
            err = stderr.read(100_001)
            return {
                "exit_code": None if timed_out else process.returncode,
                "timed_out": timed_out,
                "stdout": out[:100_000].decode(errors="replace"),
                "stderr": err[:100_000].decode(errors="replace"),
                "log_truncated": len(out) > 100_000 or len(err) > 100_000,
            }

    @staticmethod
    def host_command(compiled: Path) -> list[str]:
        if (
            not compiled.is_absolute()
            or not compiled.is_file()
            or compiled.is_symlink()
        ):
            raise ValueError("compiled flowgraph must be an absolute regular file")
        return [project_python(), str(compiled)]
