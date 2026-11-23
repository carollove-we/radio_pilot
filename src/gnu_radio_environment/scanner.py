from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from gnu_radio_flowgraph_ir.paths import project_python
from gnu_radio_hardware.locks import DeviceBusy, device_locks

from .snapshots import SCHEMA_VERSION, snapshot_identity

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ALSA_CARD = re.compile(r"^card\s+(\d+):\s+([^\[]+)\[([^\]]+)\],\s+device\s+(\d+):\s+([^\[]+)", re.IGNORECASE)


@dataclass(frozen=True)
class CommandResult:
    return_code: int | None
    stdout: str
    stderr: str
    error: str | None = None


class CommandRunner(Protocol):
    def run(self, command: list[str], timeout_seconds: float) -> CommandResult: ...


class SubprocessCommandRunner:
    """Run read-only probes without a shell, from the system temporary directory."""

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
            )
            return CommandResult(completed.returncode, completed.stdout, completed.stderr)
        except subprocess.TimeoutExpired as error:
            return CommandResult(None, self._text(error.stdout), self._text(error.stderr), "timeout")
        except OSError as error:
            return CommandResult(None, "", "", type(error).__name__)

    @staticmethod
    def _text(value: str | bytes | None) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value or ""


class EnvironmentScanner:
    """Create a snapshot with driver-ready serials from bounded, read-only probes."""

    def __init__(
        self,
        runner: CommandRunner | None = None,
        command_finder: Callable[[str], str | None] = shutil.which,
        clock: Callable[[], datetime] | None = None,
        timeout_seconds: float = 10.0,
    ):
        self.runner = runner or SubprocessCommandRunner()
        self.command_finder = command_finder
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.timeout_seconds = timeout_seconds

    def scan(self, *, state_dir: Path | None = None, iio_uris=()) -> dict[str, Any]:
        version, version_probe = self._version()
        probes = [version_probe]
        devices: list[dict[str, Any]] = []
        empty_discoveries = []
        definitions = (
            ("uhd", ["uhd_find_devices"], self._parse_uhd),
            ("soapy", ["SoapySDRUtil", "--find"], self._parse_soapy),
            ("alsa_capture", ["arecord", "-l"], lambda output: self._parse_alsa(output, "input")),
            ("alsa_playback", ["aplay", "-l"], lambda output: self._parse_alsa(output, "output")),
            ("alsa_playback_pcms", ["aplay", "-L"], self._parse_playback_pcms),
        )
        for name, command, parser in definitions:
            found, probe, explicitly_empty = self._probe_hardware(name, command, parser)
            devices.extend(found)
            probes.append(probe)
            if explicitly_empty:
                empty_discoveries.append(name)
        iio_devices, iio_probes = self._iio_devices(iio_uris, state_dir)
        devices.extend(iio_devices)
        probes.extend(iio_probes)
        identities = [
            (d.get("discovery_backend"), d.get("driver"), d.get("serial"))
            for d in devices
        ]
        for device in devices:
            if device.get("driver") in {"alsa", "iio"}:
                continue
            identity = (
                device.get("discovery_backend"), device.get("driver"), device.get("serial")
            )
            if (identities.count(identity) != 1
                    or not self._safe_selector(device.get("serial"))
                    or not self._safe_selector(device.get("driver"))):
                probes.append(self._probe_record(
                    f"{device['driver']}_direction", [], False, False, None, 0,
                    "unique_serial_required",
                ))
                continue
            lock = (
                device_locks(state_dir, [device])
                if state_dir is not None else nullcontext()
            )
            try:
                with lock:
                    channels, probe = self._probe_directions(device)
            except DeviceBusy:
                channels = None
                probe = self._probe_record(
                    f"{device['discovery_backend']}_direction", [], False, False,
                    None, 0, "device_busy",
                )
            probes.append(probe)
            if channels is not None:
                device["stream_channels"] = channels
                device["direction_status"] = "verified"
                names = (
                    {"rx": "input", "tx": "output"}
                    if device["kind"] == "audio"
                    else {"rx": "rx", "tx": "tx"}
                )
                device["capabilities"] = [names[key] for key in ("rx", "tx") if channels[key] > 0]
        devices = self._merge_devices(devices)

        fingerprint = {
            "gnuradio_version": version,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
            "devices": devices,
            "probes": probes,
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "snapshot_id": snapshot_identity(fingerprint),
            "captured_at": self.clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            **fingerprint,
            # UHD reports a clean empty result with exit code 1. Keep the
            # archived fingerprint stable and expose that distinction for review.
            **({"empty_discoveries": empty_discoveries} if state_dir is not None else {}),
        }

    def _iio_devices(self, uris, state_dir):
        from gnu_radio_hardware.iio import validate_uri

        if isinstance(uris, (str, bytes)) or len(uris) > 16:
            raise ValueError("iio_uris must contain at most 16 explicit IIO URIs")
        requested = list(dict.fromkeys(validate_uri(uri) for uri in uris))

        def run(name, arguments):
            command = [project_python(), "-m", "gnu_radio_hardware.iio", *arguments]
            result = self.runner.run(command, self.timeout_seconds)
            try:
                value = json.loads(result.stdout)
                if not isinstance(value, dict):
                    value = {}
            except (ValueError, TypeError):
                value = {}
            success = result.return_code == 0 and not result.error and bool(value)
            probe = self._probe_record(
                name, command, True, success, result.return_code, 0,
                result.error or (None if success else value.get("error", "invalid_iio_probe")),
            )
            if not success and value.get("message"):
                probe["detail"] = value["message"]
            if result.stderr.strip():
                probe["diagnostics"] = result.stderr.strip()[-2000:]
                if name == "iio" and re.search(r"\berror\b|\bunable\b|\bfailed\b", result.stderr, re.IGNORECASE):
                    probe.update(success=False, error="iio_discovery_incomplete")
            return value, probe

        discovery, probe = run("iio", ["--discover"])
        probes = [probe]
        contexts = discovery.get("contexts", {})
        if isinstance(contexts, dict):
            for uri in sorted(contexts):
                try:
                    uri = validate_uri(uri)
                except ValueError:
                    continue
                if uri not in requested and len(requested) < 16:
                    requested.append(uri)
            probe["device_count"] = len(contexts)
        devices = []
        for uri in requested:
            lock = device_locks(state_dir, [{"backend": "iio"}]) if state_dir is not None else nullcontext()
            try:
                with lock:
                    value, connection = run("iio_context", ["--uri", uri])
            except DeviceBusy:
                probes.append({**self._probe_record("iio_context", [], True, False, None, 0, "device_busy"), "uri": uri})
                continue
            connection["uri"] = uri
            device = value.get("device") if connection["success"] else None
            if isinstance(device, dict) and device.get("driver") == "iio" and device.get("address") == uri:
                devices.append(device)
                connection["device_count"] = 1
            elif value.get("context_connected"):
                connection["context_connected"] = True
                connection["detail"] = value.get("unsupported")
            probes.append(connection)
        return devices, probes

    def _version(self) -> tuple[str, dict[str, Any]]:
        command = ["gnuradio-config-info", "--version"]
        executable = self.command_finder(command[0])
        if not executable:
            return "unknown", self._probe_record("gnuradio", command, False, False, None, 0, "command_not_found")
        result = self.runner.run([executable, *command[1:]], self.timeout_seconds)
        version = result.stdout.strip().splitlines()[0] if result.return_code == 0 and result.stdout.strip() else "unknown"
        success = version != "unknown"
        error = result.error if not success else None
        if not success and error is None:
            error = f"exit_{result.return_code}"
        return version, self._probe_record("gnuradio", command, True, success, result.return_code, 0, error)

    def _probe_hardware(
        self,
        name: str,
        command: list[str],
        parser: Callable[[str], list[dict[str, Any]]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
        executable = self.command_finder(command[0])
        if not executable:
            return [], self._probe_record(name, command, False, False, None, 0, "command_not_found"), False
        result = self.runner.run([executable, *command[1:]], self.timeout_seconds)
        combined = ANSI.sub("", f"{result.stdout}\n{result.stderr}")
        success = result.return_code == 0
        error = result.error
        if not success and error is None:
            error = f"exit_{result.return_code}"
        devices = parser(combined) if success else []
        if success and "[ERROR]" in combined and not devices:
            success = False
            error = "probe_reported_errors"
        if not success:
            devices = []
        explicitly_empty = (
            name == "uhd" and result.return_code == 1 and not result.error
            and "no uhd devices found" in combined.lower() and "[ERROR]" not in combined
        )
        return devices, self._probe_record(name, command, True, success, result.return_code, len(devices), error), explicitly_empty

    @staticmethod
    def _safe_selector(serial: Any) -> bool:
        return isinstance(serial, str) and bool(serial) and not any(
            character in serial for character in ",=\r\n"
        )

    def _probe_directions(self, device: dict[str, Any]) -> tuple[dict[str, int] | None, dict[str, Any]]:
        driver, serial = device["driver"], device["serial"]
        if device["discovery_backend"] == "uhd":
            name = "uhd_direction"
            command = ["uhd_usrp_probe", f"--args=serial={serial}"]
            parser = self._parse_uhd_directions
        else:
            name = "soapy_direction"
            command = ["SoapySDRUtil", f"--probe=driver={driver},serial={serial}"]
            parser = self._parse_soapy_directions
        executable = self.command_finder(command[0])
        if not executable:
            return None, self._probe_record(name, command, False, False, None, 0, "command_not_found")
        result = self.runner.run([executable, *command[1:]], self.timeout_seconds)
        channels = parser(ANSI.sub("", f"{result.stdout}\n{result.stderr}")) if result.return_code == 0 else None
        error = result.error or (f"exit_{result.return_code}" if result.return_code != 0 else None)
        if channels is None and error is None:
            error = "direction_unavailable"
        return channels, self._probe_record(
            name, command, True, channels is not None, result.return_code,
            int(channels is not None), error,
        )

    @staticmethod
    def _parse_soapy_directions(output: str) -> dict[str, int] | None:
        matches = re.findall(r"^\s*Channels:\s*(\d+)\s+Rx,\s*(\d+)\s+Tx\b", output, re.IGNORECASE | re.MULTILINE)
        if len(matches) != 1:
            return None
        rx, tx = matches[0]
        return {"rx": int(rx), "tx": int(tx)}

    @staticmethod
    def _parse_uhd_directions(output: str) -> dict[str, int] | None:
        rx = len(re.findall(r"\bRX Channel:\s*\d+\b", output, re.IGNORECASE))
        tx = len(re.findall(r"\bTX Channel:\s*\d+\b", output, re.IGNORECASE))
        return {"rx": rx, "tx": tx} if rx or tx else None

    @classmethod
    def _parse_uhd(cls, output: str) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        current: dict[str, str] | None = None
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if re.match(r"-- UHD Device \d+", line):
                if current is not None:
                    devices.append(cls._radio_device("uhd", current, "uhd"))
                current = {}
            elif current is not None and ":" in line:
                key, value = line.split(":", 1)
                current[key.strip().lower()] = value.strip()
        if current is not None:
            devices.append(cls._radio_device("uhd", current, "uhd"))
        return devices

    @classmethod
    def _parse_soapy(cls, output: str) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        current: dict[str, str] | None = None
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if re.match(r"Found device \d+", line, re.IGNORECASE):
                if current and current.get("driver"):
                    devices.append(cls._radio_device(current["driver"], current, "soapy"))
                current = {}
            elif current is not None and "=" in line:
                key, value = line.split("=", 1)
                current[key.strip().lower()] = value.strip()
        if current and current.get("driver"):
            devices.append(cls._radio_device(current["driver"], current, "soapy"))
        return devices

    @staticmethod
    def _parse_playback_pcms(output: str) -> list[dict[str, Any]]:
        return [{"kind": "audio", "driver": "alsa", "model": f"Playback PCM {line}",
                 "address": line, "capabilities": ["output"]}
                for line in output.splitlines()
                if line and not line[0].isspace() and line in {"default", "pipewire", "pulse"}]

    @staticmethod
    def _parse_alsa(output: str, capability: str) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        for raw_line in output.splitlines():
            match = ALSA_CARD.match(raw_line.strip())
            if not match:
                continue
            card_number, _card_id, card_label, device_number, device_label = match.groups()
            devices.append({
                "kind": "audio",
                "driver": "alsa",
                "model": f"{card_label.strip()} / {device_label.strip()}",
                "address": f"hw:{card_number},{device_number}",
                "capabilities": [capability],
            })
        return devices

    @classmethod
    def _radio_device(cls, driver: str, values: dict[str, str], backend: str) -> dict[str, Any]:
        is_audio = driver.lower() == "audio"
        device: dict[str, Any] = {
            "kind": "audio" if is_audio else "sdr",
            "driver": driver,
            "discovery_backend": backend,
            "capabilities": [],
            "direction_status": "unknown",
        }
        model = values.get("hardware") or values.get("product") or values.get("type") or values.get("label") or values.get("name")
        if model:
            device["model"] = model
        serial = values.get("serial")
        if serial:
            device["serial"] = serial
        return device

    @staticmethod
    def _merge_devices(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        counts: dict[str, int] = {}
        for device in devices:
            identity = json.dumps(
                {key: device.get(key) for key in (
                    "kind", "driver", "discovery_backend", "model", "address", "serial"
                )},
                sort_keys=True,
                separators=(",", ":"),
            )
            key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
            # Keep distinct SDR enumeration entries: duplicate serials are ambiguous.
            counts[key] = counts.get(key, 0) + 1
            if device["kind"] == "sdr" and counts[key] > 1:
                key = f"{key}-{counts[key]}"
            if key not in merged:
                merged[key] = {"device_id": f"device-{key}", **device}
            else:
                merged[key]["capabilities"] = sorted(set(merged[key]["capabilities"] + device["capabilities"]))
        return [merged[key] for key in sorted(merged)]

    @staticmethod
    def _probe_record(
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
