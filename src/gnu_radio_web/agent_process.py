"""Supervise one Agent tool command and reap its processes on cancellation.

GNU Radio compilers and runners may create their own process groups. A Linux
subreaper keeps those descendants owned by this supervisor even if their parent
exits, so stopping a tool also stops detached grandchildren.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def children(roots: set[int] | None = None) -> dict[int, tuple[int, str]]:
    """Return descendants with their start times to avoid signaling reused PIDs."""
    processes = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            processes[int(entry.name)] = (int(fields[1]), fields[19])
        except (OSError, ValueError, IndexError):
            continue
    roots = {os.getpid()} if roots is None else roots
    descendants = set(roots)
    while True:
        found = {pid for pid, (parent, _) in processes.items() if parent in descendants}
        if found <= descendants:
            break
        descendants.update(found)
    return {pid: processes[pid] for pid in descendants if pid not in roots}


def task_tools(worktree: Path, state: Path) -> dict[int, tuple[int, str]]:
    """Find this task's CLI tools, including those loaded before cancellation support."""
    modules = {
        "gnu_radio_dsp_experiment",
        "gnu_radio_review",
        "gnu_radio_compile",
        "gnu_radio_simulation",
        "gnu_radio_grc",
        "gnu_radio_flowgraph_ir",
    }
    roots = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / "cmdline").read_bytes().decode().split("\0")
            if len(args) < 3 or args[1] != "-m" or args[2] not in modules:
                continue
            if Path(args[args.index("--state-dir") + 1]).resolve() != state.resolve():
                continue
            if (entry / "cwd").resolve() != worktree.resolve():
                continue
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            roots[int(entry.name)] = (int(fields[1]), fields[19])
        except (OSError, ValueError, IndexError, UnicodeError):
            continue
    return roots | children(set(roots))


def stop_tools(worktree: Path, state: Path, captured: dict) -> bool:
    """Bounded cleanup restricted to task-bound CLI roots and their descendants."""
    started = time.monotonic()
    while time.monotonic() - started < 5:
        captured.update(task_tools(worktree, state))
        pending = False
        sig = signal.SIGTERM if time.monotonic() - started < 2 else signal.SIGKILL
        for pid, (_, identity) in captured.items():
            try:
                fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                if fields[19] == identity and fields[0] != "Z":
                    pending = True
                    os.kill(pid, sig)
            except ProcessLookupError:
                continue
            except PermissionError:
                return False
            except (OSError, ValueError, IndexError):
                continue
        if not pending:
            return True
        time.sleep(0.02)
    return False


def terminate() -> None:
    deadline = time.monotonic() + 2
    while True:
        pending = children()
        if not pending:
            return
        sig = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
        for pid, (_, started) in pending.items():
            try:
                current = (
                    Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                )
                if current[19] == started:
                    os.kill(pid, sig)
            except (OSError, ValueError, IndexError):
                continue
        # Reap the direct child and any adopted orphans, including zombies.
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        time.sleep(0.02)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args.pop(0) != "--" or not args:
        raise ValueError("expected -- followed by an Agent tool command")
    # PR_SET_CHILD_SUBREAPER: the project targets Linux GNU Radio hosts.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot supervise Agent tool descendants")
    cancelled = False

    def stop(signum, frame):
        nonlocal cancelled
        cancelled = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        if cancelled:
            return 130
        child = subprocess.Popen(args, start_new_session=True)
        while not cancelled and child.poll() is None:
            time.sleep(0.02)
        return 130 if cancelled else child.returncode
    finally:
        owned = children() if cancelled else {}
        try:
            terminate()
        finally:
            if cancelled and "--state-dir" in args:
                from gnu_radio_artifacts.attempts import mark_cancelled_attempts
                try:
                    state = Path(args[args.index("--state-dir") + 1])
                    mark_cancelled_attempts(state, owned)
                except (OSError, ValueError, KeyError, IndexError) as error:
                    print(f"Cancellation evidence unavailable: {error}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
