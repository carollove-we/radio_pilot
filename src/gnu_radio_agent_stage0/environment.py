from __future__ import annotations

import ctypes.util
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
MODULES = (
    "gr-analog",
    "gr-audio",
    "gr-blocks",
    "gr-channels",
    "gr-digital",
    "gr-filter",
    "gr-uhd",
)


@dataclass(frozen=True)
class CommandResult:
    return_code: int | None
    stdout: str
    stderr: str
    error: str | None = None


class CommandRunner(Protocol):
    def run(self, command: list[str], timeout_seconds: float) -> CommandResult: ...


class SubprocessCommandRunner:
    """Run probes without a shell, outside the repository, with bounded time."""

    def run(self, command: list[str], timeout_seconds: float) -> CommandResult:
        environment = dict(os.environ)
        environment.update({"LC_ALL": "C", "LANG": "C"})
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                cwd=tempfile.gettempdir(),
                env=environment,
                preexec_fn=self._disable_core_dumps if os.name == "posix" else None,
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        except subprocess.TimeoutExpired as error:
            return CommandResult(None, self._text(error.stdout), self._text(error.stderr), "timeout")
        except OSError as error:
            return CommandResult(None, "", "", type(error).__name__)

    @staticmethod
    def _disable_core_dumps() -> None:
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (ImportError, OSError, ValueError):
            pass

    @staticmethod
    def _text(value: str | bytes | None) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value or ""


class EnvironmentScanner:
    """Create a fail-closed GNU Radio software and SDR hardware snapshot."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        command_finder: Callable[[str], str | None] = shutil.which,
        library_finder: Callable[[str], str | None] = ctypes.util.find_library,
        clock: Callable[[], datetime] | None = None,
        timeout_seconds: float = 10.0,
    ):
        self.runner = runner or SubprocessCommandRunner()
        self.command_finder = command_finder
        self.library_finder = library_finder
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout_seconds = timeout_seconds

    def scan(self) -> dict[str, Any]:
        probes: list[dict[str, Any]] = []
        version, version_probe = self._gnuradio_version()
        probes.append(version_probe)
        modules = sorted(module for module in MODULES if self._module_available(module))

        devices: list[dict[str, str]] = []
        uhd_devices, uhd_probe = self._hardware_probe("uhd", ["uhd_find_devices"], self._parse_uhd)
        probes.append(uhd_probe)
        devices.extend(uhd_devices)
        soapy_devices, soapy_probe = self._hardware_probe("soapy", ["SoapySDRUtil", "--find"], self._parse_soapy)
        probes.append(soapy_probe)
        devices.extend(soapy_devices)
        devices = self._deduplicate(devices)

        captured = self.clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        fingerprint = {
            "gnuradio_version": version,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
            "modules": modules,
            "devices": devices,
            "probes": probes,
        }
        digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
        return {
            "snapshot_id": f"scan-{digest}",
            "source": "scanned",
            "captured_at": captured,
            **fingerprint,
        }

    def _gnuradio_version(self) -> tuple[str, dict[str, Any]]:
        executable = self.command_finder("gnuradio-config-info")
        if not executable:
            return "unknown", self._probe("gnuradio", ["gnuradio-config-info", "--version"], False, False, None, 0, "command_not_found")
        result = self.runner.run([executable, "--version"], self.timeout_seconds)
        version = result.stdout.strip().splitlines()[0] if result.return_code == 0 and result.stdout.strip() else "unknown"
        success = version != "unknown"
        return version, self._probe("gnuradio", ["gnuradio-config-info", "--version"], True, success, result.return_code, 0, result.error if not success else None)

    def _module_available(self, module: str) -> bool:
        suffix = module.removeprefix("gr-")
        return self.library_finder(f"gnuradio-{suffix}") is not None

    def _hardware_probe(
        self,
        name: str,
        command: list[str],
        parser: Callable[[str], list[dict[str, str]]],
    ) -> tuple[list[dict[str, str]], dict[str, Any]]:
        executable = self.command_finder(command[0])
        if not executable:
            return [], self._probe(name, command, False, False, None, 0, "command_not_found")
        actual = [executable, *command[1:]]
        result = self.runner.run(actual, self.timeout_seconds)
        combined = ANSI.sub("", result.stdout + "\n" + result.stderr)
        devices = parser(combined) if result.return_code == 0 else []
        success = result.return_code == 0
        error = result.error
        if not success and error is None:
            error = f"exit_{result.return_code}"
        if success and not devices and "[ERROR]" in combined:
            success = False
            error = "probe_reported_errors"
        if not success:
            devices = []
        return devices, self._probe(name, command, True, success, result.return_code, len(devices), error)

    @staticmethod
    def _parse_uhd(output: str) -> list[dict[str, str]]:
        devices: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if re.match(r"-- UHD Device \d+", line):
                if current:
                    devices.append(EnvironmentScanner._uhd_device(current))
                current = {}
                continue
            if current is not None and ":" in line:
                key, value = line.split(":", 1)
                current[key.strip().lower()] = value.strip()
        if current:
            devices.append(EnvironmentScanner._uhd_device(current))
        return devices

    @staticmethod
    def _uhd_device(values: dict[str, str]) -> dict[str, str]:
        device = {"driver": "uhd"}
        model = values.get("product") or values.get("type") or values.get("name")
        if model:
            device["model"] = model
        if values.get("serial"):
            device["serial"] = values["serial"]
        return device

    @staticmethod
    def _parse_soapy(output: str) -> list[dict[str, str]]:
        devices: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if re.match(r"Found device \d+", line, re.IGNORECASE):
                if current and current.get("driver"):
                    devices.append(EnvironmentScanner._soapy_device(current))
                current = {}
                continue
            if current is not None and "=" in line:
                key, value = line.split("=", 1)
                current[key.strip().lower()] = value.strip()
        if current and current.get("driver"):
            devices.append(EnvironmentScanner._soapy_device(current))
        return devices

    @staticmethod
    def _soapy_device(values: dict[str, str]) -> dict[str, str]:
        device = {"driver": values["driver"]}
        model = values.get("hardware") or values.get("product") or values.get("label")
        if model:
            device["model"] = model
        if values.get("serial"):
            device["serial"] = values["serial"]
        return device

    @staticmethod
    def _deduplicate(devices: list[dict[str, str]]) -> list[dict[str, str]]:
        unique = {json.dumps(device, sort_keys=True): device for device in devices}
        return [unique[key] for key in sorted(unique)]

    @staticmethod
    def _probe(
        name: str,
        command: list[str],
        available: bool,
        success: bool,
        return_code: int | None,
        device_count: int,
        error: str | None,
    ) -> dict[str, Any]:
        return {
            "name": name,
            "command": command,
            "available": available,
            "success": success,
            "return_code": return_code,
            "device_count": device_count,
            "error": error,
        }
