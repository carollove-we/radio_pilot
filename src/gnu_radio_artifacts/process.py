"""Own one command and all of its descendants, including detached grandchildren."""

from __future__ import annotations

import argparse
import ctypes
import errno
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def children(roots=None):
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


def terminate(grace=2.0):
    """Signal owned identities, reap adopted orphans, and report bounded failure."""
    started = time.monotonic()
    while True:
        pending = children()
        if not pending:
            return True
        sig = signal.SIGTERM if time.monotonic() - started < grace else signal.SIGKILL
        for pid, (_, identity) in pending.items():
            try:
                fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                if fields[19] == identity:
                    os.kill(pid, sig)
            except (OSError, ValueError, IndexError):
                continue
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        if time.monotonic() - started > grace + 3:
            return not children()
        time.sleep(0.02)


def launch(command, *, limits=None, **kwargs):
    """Each launch gets its own subreaper; never install one in the Web process."""
    from gnu_radio_flowgraph_ir.paths import project_python

    python = project_python()
    venv_bin = Path(python).parent
    env = dict(kwargs.pop("env", os.environ))
    env["PATH"] = os.pathsep.join((str(venv_bin), env.get("PATH", os.defpath)))
    env["VIRTUAL_ENV"] = str(venv_bin.parent)
    executable = command[0]
    candidate = Path(executable)
    if "/" in executable:
        if not candidate.is_absolute():
            candidate = Path(kwargs.get("cwd", ".")) / candidate
        if not candidate.exists():
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), executable)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), executable)
    elif shutil.which(executable, path=env.get("PATH")) is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), executable)
    args = [python, "-m", "gnu_radio_artifacts.process"]
    for name, value in (limits or {}).items():
        args.extend(["--" + name.replace("_", "-"), str(value)])
    for fd in kwargs.get("pass_fds", ()):
        args.extend(["--pass-fd", str(fd)])
    return subprocess.Popen([*args, "--", *command], env=env, start_new_session=True, **kwargs)


def finish(process, grace=6):
    """Stop the supervisor even when the original command has already exited."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def main(argv=None):
    parser = argparse.ArgumentParser()
    for name in ("cpu-seconds", "address-space-bytes", "file-bytes"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--pass-fd", type=int, action="append", default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("a command is required")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot supervise command descendants")
    for value, kind in (
        (args.cpu_seconds, resource.RLIMIT_CPU),
        (args.address_space_bytes, resource.RLIMIT_AS),
        (args.file_bytes, resource.RLIMIT_FSIZE),
    ):
        if value is not None:
            resource.setrlimit(kind, (value, value))
    cancelled = False

    def stop(*_):
        nonlocal cancelled
        cancelled = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        child = subprocess.Popen(command, start_new_session=True, pass_fds=tuple(args.pass_fd))
        for fd in args.pass_fd:
            os.close(fd)
        while not cancelled and child.poll() is None:
            time.sleep(0.02)
        code = 130 if cancelled else child.returncode
    except OSError as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        code = 127
    finally:
        cleaned = terminate(grace=2 if cancelled else 0.1)
    if not cleaned:
        print("Descendant cleanup failed", file=sys.stderr)
        return 125
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
