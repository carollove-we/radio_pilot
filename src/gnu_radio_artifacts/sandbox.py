"""Run approved EPB compilation and simulation with task-scoped files."""

import shutil
from pathlib import Path

from gnu_radio_flowgraph_ir.paths import project_python


def isolated_command(command, workspace, *, readonly=(), environment=None):
    bubblewrap = shutil.which("bwrap")
    if bubblewrap is None:
        raise RuntimeError("embedded Python requires Bubblewrap (bwrap)")
    venv_bin = Path(project_python()).parent
    args = [
        bubblewrap, "--unshare-net", "--unshare-pid", "--unshare-ipc",
        "--die-with-parent", "--cap-drop", "ALL", "--clearenv",
        "--dev", "/dev", "--tmpfs", "/dev/shm", "--proc", "/proc", "--tmpfs", "/tmp",
    ]
    system = (
        "/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/alternatives",
        "/etc/gnuradio", "/etc/matplotlibrc",
    )
    workspace = Path(workspace)
    mounts = [path for path in dict.fromkeys(Path(p) for p in (*system, venv_bin.parent, *readonly))
              if path.exists()]
    for path in mounts:
        if not path.is_relative_to(workspace):
            args.extend(["--ro-bind", str(path), str(path)])
    args.extend(["--bind", str(workspace), str(workspace)])
    for path in mounts:
        if path.is_relative_to(workspace):
            args.extend(["--ro-bind", str(path), str(path)])
    args.extend(["--chdir", str(workspace)])
    for name, value in {
        "PATH": f"{venv_bin}:/usr/bin:/bin", "VIRTUAL_ENV": str(venv_bin.parent),
        "LANG": "C.UTF-8", "HOME": str(workspace),
        "TMPDIR": "/tmp", "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1",
        # Per-thread glibc arenas can exhaust the bounded virtual address space
        # before GNU Radio starts all of the blocks in a wide flowgraph.
        "MALLOC_ARENA_MAX": "2",
        **(environment or {}),
    }.items():
        args.extend(["--setenv", name, value])
    return [*args, "--", *command]
