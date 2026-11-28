"""One current Runner record per session/task; run IDs never select history."""

import fcntl
import hashlib
import json
import os
import re
import shutil
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path

from gnu_radio_artifacts import content_id, read_object, utc_now
from gnu_radio_flowgraph_ir.current import task_binding, task_state_lock, write_pointer
from gnu_radio_flowgraph_ir.paths import absolute_path, project_root, relative_path
from gnu_radio_validation import file_digest

_PROTECTED_PROJECT_DIRS = (".git", ".cache", "src", "frontend", ".opencode", ".venv")
_INTERNAL_RUN_CHILD = re.compile(r"(?:task-[0-9a-f]{16}|[0-9a-f]{64})\Z")


def validate_output_destination(state: Path, record_directory: Path, path: str | Path) -> Path:
    """Reject output paths targeting internal task/runner state or project code."""
    resolved = absolute_path(path).resolve()
    state_resolved = Path(state).resolve()
    runs_root = state_resolved.parent
    protected = [
        state_resolved,
        Path(record_directory).resolve(),
        *(project_root() / name for name in _PROTECTED_PROJECT_DIRS),
    ]
    if any(resolved.is_relative_to(directory) for directory in protected):
        raise ValueError(
            f"IR output cannot target internal state or protected repository directories: {path}"
        )
    if resolved.is_relative_to(runs_root) and resolved != runs_root:
        child = resolved.relative_to(runs_root).parts[0]
        if _INTERNAL_RUN_CHILD.fullmatch(child):
            raise ValueError(
                f"IR output cannot target another task or Runner record directory: {path}"
            )
    return resolved


class RunExpired(ValueError):
    code = "RUN_EXPIRED"

    def __init__(self):
        super().__init__(
            "RUN_EXPIRED: this task has a newer run; reload the current run ID"
        )


class RunnerBusy(ValueError):
    code = "RUNNER_BUSY"


@lru_cache(maxsize=128)
def _check_log(path, digest, file_state):
    """Stat changes invalidate the cache; status polling need not rehash GB logs."""
    if file_digest(path) != digest:
        raise ValueError("Runner log was modified")


@contextmanager
def _locks(entries):
    # Shared across this user's checkouts and CLI runs, independent of runs root.
    merged = {}
    for key, exclusive, description in entries:
        previous = merged.get(key)
        if previous is None or (exclusive and not previous[0]):
            merged[key] = (exclusive, description)
    directory = Path("/tmp") / f"gnu-radio-runner-locks-{os.getuid()}"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as stack:
        for key in sorted(merged):
            exclusive, description = merged[key]
            stream = stack.enter_context(
                (directory / (hashlib.sha256(key.encode()).hexdigest() + ".lock")).open(
                    "a+b"
                )
            )
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            try:
                fcntl.flock(stream, mode | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RunnerBusy(description) from error
        yield


class RunRecord:
    def __init__(self, state):
        self.state = Path(state).resolve()
        binding = task_binding(self.state)
        if binding is None:
            path = self.state / "task-spec.json"
            spec = read_object(
                path if path.is_file() else self.state / "conversation.json"
            )
            binding = {
                "session_id": spec.get("source_session_id"),
                "task_id": self.state.name,
                "epoch": None,
            }
        if not isinstance(binding.get("session_id"), str) or not binding["session_id"]:
            raise ValueError("Runner requires a trusted session/task identity")
        self.identity = {
            key: binding[key] for key in ("session_id", "task_id", "epoch")
        }
        encoded = json.dumps(
            [binding["session_id"], binding["task_id"]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self.task_hash = hashlib.sha256(encoded.encode()).hexdigest()
        self.directory = self.state.parent / self.task_hash
        if self.directory.is_symlink():
            raise ValueError("Runner record must not be a symlink")

    @contextmanager
    def lease(self, outputs, inputs=()):
        internal_inputs = [
            self.directory,
            self.state / "executions",
            self.state / "hardware-runs",
        ]
        output_paths = set()
        for item in outputs:
            output_paths.add(
                validate_output_destination(self.state, self.directory, item["path"])
            )
        input_paths = set()
        for item in inputs:
            resolved = absolute_path(item["path"]).resolve()
            if any(
                resolved.is_relative_to(directory) for directory in internal_inputs
            ):
                raise ValueError(
                    "IR assets cannot be stored in internal Runner record directories"
                )
            input_paths.add(resolved)
        if output_paths & input_paths:
            raise ValueError("input and output asset paths must be distinct")
        entries = [
            ("task:" + self.task_hash, True, "This task already has an active Runner")
        ]
        entries.extend(
            (
                "asset:" + str(resolved),
                True,
                "Output path is already in use by another Runner: " + item["path"],
            )
            for item, resolved in (
                (item, absolute_path(item["path"]).resolve()) for item in outputs
            )
        )
        entries.extend(
            (
                "asset:" + str(resolved),
                False,
                "Input path is currently being written by another Runner: "
                + item["path"],
            )
            for item, resolved in (
                (item, absolute_path(item["path"]).resolve()) for item in inputs
            )
        )
        with _locks(entries):
            yield

    def discard_legacy(self):
        """Once a new run starts, forget the replaced Runner record layout."""
        for name in ("executions", "hardware-runs"):
            path = self.state / name
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)
        for name in ("execution.json", "hardware-runtime.json"):
            (self.state / name).unlink(missing_ok=True)

    @property
    def exists(self):
        return (self.directory / "report.json").is_file()

    def start(self, *, run_id, mode, flowgraph_ir_id, **fields):
        if not re.fullmatch(r"(?:hardware-run|execution)-[0-9a-f]{16}", run_id):
            raise ValueError("Invalid run ID")
        self.directory.mkdir(parents=True, exist_ok=True)
        for name in ("stdout.log", "stderr.log", "report.json"):
            if (self.directory / name).is_symlink():
                raise ValueError("Runner record files must not be symlinks")
        report = {
            "schema_version": "hardware-runtime/v1"
            if mode == "hardware"
            else "final-execution/v1",
            **self.identity,
            "task_hash": self.task_hash,
            "mode": mode,
            "run_id": run_id,
            "flowgraph_ir_id": flowgraph_ir_id,
            "record_directory": relative_path(self.directory),
            "status": "starting",
            "outcome": "starting",
            "process_outcome": "not_started",
            "runtime": None,
            "lifecycle": None,
            "outputs": [],
            "output_status": "not_run",
            "missing_outputs": [],
            "started_at": utc_now(),
            "owner_pid": os.getpid(),
            "owner_start": Path(f"/proc/{os.getpid()}/stat")
            .read_text()
            .rsplit(")", 1)[1]
            .split()[19],
            **fields,
        }
        for stream in ("stdout", "stderr"):
            (self.directory / (stream + ".log")).write_bytes(b"")
        self.save(report)
        return report

    def save(self, report):
        value = {key: item for key, item in report.items() if key != "report_id"}
        value["recorded_at"] = utc_now()
        prefix = (
            "hardware-runtime" if value["mode"] == "hardware" else "execution-report"
        )
        value["report_id"] = content_id(prefix, value)
        write_pointer(self.directory / "report.json", value)
        report.update(value)
        return report

    def read(self, run_id=None):
        with task_state_lock(self.state):
            return self._read(run_id)

    def _read(self, run_id=None):
        if run_id is not None and not re.fullmatch(
            r"(?:execution|hardware-run)-[0-9a-f]{16}", run_id
        ):
            raise ValueError("Invalid run ID")
        report = read_object(self.directory / "report.json")
        if run_id is not None and report.get("run_id") != run_id:
            raise RunExpired()
        if (
            any(
                report.get(key) != self.identity[key]
                for key in ("session_id", "task_id")
            )
            or report.get("task_hash") != self.task_hash
            or report.get("record_directory") != relative_path(self.directory)
            or not re.fullmatch(
                r"(?:execution|hardware-run)-[0-9a-f]{16}", report.get("run_id", "")
            )
        ):
            raise ValueError("Runner report identity is invalid")
        prefix = (
            "hardware-runtime" if report["mode"] == "hardware" else "execution-report"
        )
        if report.get("report_id") != content_id(
            prefix, {k: v for k, v in report.items() if k != "report_id"}
        ):
            raise ValueError("Runner report was modified")
        if report.get("status") == "finished":
            if set(report.get("log_sha256", {})) != {"stdout.log", "stderr.log"}:
                raise ValueError("Runner report is missing log hashes")
            for name, digest in report["log_sha256"].items():
                path = self.directory / name
                if path.resolve() != path:
                    raise ValueError("Runner log was modified")
                info = path.stat()
                _check_log(
                    path,
                    digest,
                    (
                        info.st_dev,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    ),
                )
        return report

    @staticmethod
    def owner_alive(report):
        try:
            return (
                Path(f"/proc/{report['owner_pid']}/stat")
                .read_text()
                .rsplit(")", 1)[1]
                .split()[19]
                == report["owner_start"]
            )
        except (OSError, KeyError, IndexError):
            return False
