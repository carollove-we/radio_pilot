import hashlib
import json
import re
from pathlib import Path

from gnu_radio_validation import depend

from .errors import WebError

TASK_PATTERN = re.compile(r"task-[0-9a-f]{16}\Z")


class Artifacts:
    def __init__(self, settings):
        self.settings = settings

    def state(self, task_id):
        if not TASK_PATTERN.fullmatch(task_id):
            raise WebError("INVALID_TASK", "Invalid task ID")
        root = self.settings.runs.resolve()
        path = self.settings.runs / task_id
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise WebError("UNSAFE_PATH", "Task path escapes artifact root")
        return path

    def path(self, task_id, name):
        state = self.state(task_id)
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise WebError("UNSAFE_PATH", "Artifact path must be task-relative")
        if relative.parts and relative.parts[0] == "runner":
            from gnu_radio_execution.records import RunRecord

            if name not in {
                "runner/report.json",
                "runner/stdout.log",
                "runner/stderr.log",
            }:
                raise WebError("UNSAFE_PATH", "Only current Runner files are available")
            path = RunRecord(state).directory / relative.name
            if path.resolve() != path or not path.is_file():
                raise WebError("ARTIFACT_MISSING", "Runner artifact not found", 404)
            return path
        path = state / relative
        if any(
            p.is_symlink() for p in (path, *path.parents)
        ) or not path.resolve().is_relative_to(state.resolve()):
            raise WebError("UNSAFE_PATH", "Artifact symlinks are forbidden")
        if not path.is_file():
            raise WebError("ARTIFACT_MISSING", "Artifact not found", 404)
        if path.suffix not in {".json", ".grc", ".py", ".log", ".txt"}:
            raise WebError(
                "UNSUPPORTED_ARTIFACT", "Only text artifacts can be previewed"
            )
        return path

    def read(self, task_id, name):
        path = self.path(task_id, name)
        depend(path)
        if path.stat().st_size > 2_000_000:
            raise WebError("ARTIFACT_TOO_LARGE", "Artifact exceeds preview limit")
        data = path.read_bytes()
        return {
            "path": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "content": data.decode("utf-8", errors="replace"),
            "read_only": True,
        }

    def object(self, task_id, name):
        value = json.loads(self.read(task_id, name)["content"])
        if not isinstance(value, dict):
            raise WebError("INVALID_ARTIFACT", "Artifact must be a JSON object")
        return value

    def optional(self, task_id, name):
        if not (self.state(task_id) / name).exists():
            return None
        return self.object(task_id, name)

    def list(self, task_id):
        state = self.state(task_id)
        result = []
        if not state.exists():
            from gnu_radio_execution.records import RunRecord
        try:
            record = RunRecord(state)
        except FileNotFoundError:
            return result
        if record.exists:
            for name in ("report.json", "stdout.log", "stderr.log"):
                path = self.path(task_id, "runner/" + name)
                result.append({"path": "runner/" + name, "bytes": path.stat().st_size})
        return result
        for path in sorted(state.rglob("*")):
            if (
                path.is_file()
                and not path.name.startswith(".")
                and path.suffix in {".json", ".grc", ".py", ".log", ".txt"}
            ):
                name = path.relative_to(state).as_posix()
                self.path(task_id, name)
                result.append({"path": name, "bytes": path.stat().st_size})
        from gnu_radio_execution.records import RunRecord

        try:
            record = RunRecord(state)
        except FileNotFoundError:
            return result
        if record.exists:
            for name in ("report.json", "stdout.log", "stderr.log"):
                path = self.path(task_id, "runner/" + name)
                result.append({"path": "runner/" + name, "bytes": path.stat().st_size})
        return result
