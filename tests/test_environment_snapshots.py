import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gnu_radio_artifacts import read_object
from gnu_radio_artifacts.storage import write_pointer
from gnu_radio_environment import CommandResult, EnvironmentScanner
from gnu_radio_environment.cli import main
from gnu_radio_environment.snapshots import (
    load_snapshot,
    publish_snapshot,
    snapshot_identity,
)
from gnu_radio_review.hardware import compare_environment

from .test_environment_scanner import FakeRunner


def snapshot(devices=(), captured_at="2026-11-10T09:42:38Z"):
    fingerprint = {
        "gnuradio_version": "3.10.9.2",
        "python_version": "3.12",
        "devices": list(devices),
        "probes": [],
    }
    return {
        "schema_version": "gnu-radio-environment/v1",
        "snapshot_id": snapshot_identity(fingerprint),
        "captured_at": captured_at,
        **fingerprint,
    }


class EnvironmentSnapshotTests(unittest.TestCase):
    def test_review_distinguishes_uhd_empty_discovery_without_changing_snapshot_id(self):
        executable = "uhd_find_devices"
        scanner = EnvironmentScanner(
            runner=FakeRunner({executable: CommandResult(1, "No UHD Devices Found", "")}),
            command_finder=lambda command: command if command == executable else None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ordinary = scanner.scan()
            observed = scanner.scan(state_dir=Path(tmp))
            self.assertEqual(ordinary["snapshot_id"], observed["snapshot_id"])
            self.assertEqual(["uhd"], observed["empty_discoveries"])

    def test_original_review_compares_temporary_snapshot_without_publishing_it(self):
        device = {
            "device_id": "device-a", "discovery_backend": "uhd", "driver": "uhd",
            "serial": "A", "capabilities": ["rx"], "direction_status": "verified",
            "stream_channels": {"rx": 1, "tx": 0},
        }
        frozen = snapshot([device])
        reader = SimpleNamespace(
            context_id="context",
            content={
                "environment": frozen,
                "active_ir_epoch": 3,
                "flowgraph_ir_id": "ir",
                "flowgraph_ir": {"hardware_binding": {"devices": [{"device_id": "device-a"}]}},
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            latest = root / "snapshot.json"
            publish_snapshot(latest, frozen)
            originals = {path: path.read_bytes() for path in root.rglob("*.json")}
            with (
                patch("gnu_radio_review.reader.load_reader", return_value=reader) as load,
                patch("gnu_radio_environment.EnvironmentScanner") as scanner,
            ):
                scan = scanner.return_value.scan
                scan.return_value = {**frozen, "captured_at": "later"}
                same = compare_environment(root, root / "index.json", latest, "context")
                self.assertEqual("unchanged", same["status"])
                self.assertEqual("unchanged", same["bound_devices"][0]["status"])
                scan.return_value = snapshot([{**device, "device_id": "device-b", "serial": "B"}])
                scan.return_value["probes"] = [{"name": "uhd", "success": True, "error": None}]
                changed = compare_environment(root, root / "index.json", latest, "context")
                self.assertEqual("changed", changed["status"])
                self.assertIn("devices", changed["changed_fields"])
                self.assertEqual("not_found", changed["bound_devices"][0]["status"])
                scan.return_value["probes"] = [{"name": "uhd", "success": False, "error": "timeout"}]
                unknown = compare_environment(root, root / "index.json", latest, "context")
                self.assertEqual("unverified", unknown["bound_devices"][0]["status"])
                load.side_effect = [reader, SimpleNamespace(context_id="different")]
                with self.assertRaisesRegex(ValueError, "context changed"):
                    compare_environment(root, root / "index.json", latest, "context")
            self.assertEqual(originals, {path: path.read_bytes() for path in root.rglob("*.json")})

    def test_new_scan_keeps_previous_content_and_later_same_id_only_updates_capture_time(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            latest = Path(tmp) / "snapshot.json"
            empty = snapshot()
            present = snapshot([{"device_id": "device-rtl"}])
            write_pointer(
                latest, present
            )  # Existing cache before the archive was introduced.
            with (
                patch("gnu_radio_environment.cli.EnvironmentScanner") as scanner,
                redirect_stdout(io.StringIO()),
            ):
                scanner.return_value.scan.return_value = empty
                self.assertEqual(0, main(["scan", "--output", str(latest)]))
            self.assertEqual(empty, read_object(latest))
            frozen = load_snapshot(latest, present["snapshot_id"])
            self.assertEqual(present["devices"], frozen["devices"])
            self.assertNotIn("captured_at", frozen)

            seen_again = {**present, "captured_at": "2026-11-14T05:00:00Z"}
            publish_snapshot(latest, seen_again)
            self.assertEqual(seen_again, read_object(latest))
            self.assertEqual(frozen, load_snapshot(latest, present["snapshot_id"]))
            self.assertEqual([], load_snapshot(latest, empty["snapshot_id"])["devices"])

            archive = latest.parent / "snapshots" / f"{present['snapshot_id']}.json"
            write_pointer(archive, {**frozen, "devices": []})
            with self.assertRaisesRegex(ValueError, "content does not match"):
                load_snapshot(latest, present["snapshot_id"])
            archive.unlink()
            latest.unlink()
            with self.assertRaisesRegex(
                ValueError, "missing from the snapshot archive"
            ):
                load_snapshot(latest, present["snapshot_id"])

    def test_import_review_context_validates_snapshot_identity_and_keeps_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            latest = Path(tmp) / "snapshot.json"
            context = Path(tmp) / "context.json"
            current = snapshot()
            former = snapshot([{"device_id": "device-rtl"}])
            write_pointer(latest, current)
            write_pointer(context, {"content": {"environment": former}})
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(
                    0, main(["archive", str(context), "--output", str(latest)])
                )
            self.assertEqual(
                {"archived": [former["snapshot_id"]]}, json.loads(stdout.getvalue())
            )
            self.assertEqual(current, read_object(latest))

            changed = copy.deepcopy(former)
            changed["devices"][0]["device_id"] = "untrusted"
            write_pointer(context, {"content": {"environment": changed}})
            with redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(
                    2, main(["archive", str(context), "--output", str(latest)])
                )
            self.assertIn(
                "content does not match", json.loads(stderr.getvalue())["message"]
            )
