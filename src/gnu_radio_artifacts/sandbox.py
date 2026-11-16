"""Run approved EPB compilation and simulation with task-scoped files."""

import shutil
import sys
from pathlib import Path


def isolated_command(command, workspace, *, readonly=(), environment=None):
    bubblewrap = shutil.which("bwrap")
    if bubblewrap is None:
        raise RuntimeError("embedded Python requires Bubblewrap (bwrap)")
    args = [
        bubblewrap, "--unshare-net", "--unshare-pid", "--unshare-ipc",
        "--die-with-parent", "--cap-drop", "ALL", "--clearenv",
        "--dev", "/dev", "--tmpfs", "/dev/shm", "--proc", "/proc", "--tmpfs", "/tmp",
    ]
    system = (
        "/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/alternatives",
        "/etc/gnuradio",
    )
    for path in dict.fromkeys(Path(p) for p in (*system, sys.prefix, *readonly)):
        if path.exists():
            args.extend(["--ro-bind", str(path), str(path)])
    args.extend(["--bind", str(workspace), str(workspace), "--chdir", str(workspace)])
    for name, value in {
        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(workspace),
        "TMPDIR": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1",
        **(environment or {}),
    }.items():
        args.extend(["--setenv", name, value])
    return [*args, "--", *command]
