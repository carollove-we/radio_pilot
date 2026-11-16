"""Persist design evidence by content ID and keep a pointer to the latest scan."""

import fcntl
import re
from contextlib import contextmanager
from pathlib import Path

from gnu_radio_artifacts import content_id, read_object
from gnu_radio_artifacts.storage import write_immutable, write_pointer
from gnu_radio_validation import depend

SCHEMA_VERSION = "gnu-radio-environment/v1"
SNAPSHOT_ID = re.compile(r"environment-[0-9a-f]{16}")
FINGERPRINT_FIELDS = ("gnuradio_version", "python_version", "devices", "probes")


def snapshot_identity(fingerprint):
    return content_id("environment", fingerprint, ensure_ascii=True)


def _frozen(snapshot):
    try:
        fingerprint = {key: snapshot[key] for key in FINGERPRINT_FIELDS}
    except KeyError as error:
        raise ValueError(f"environment snapshot is missing {error.args[0]}") from error
    identity = snapshot_identity(fingerprint)
    if (
        snapshot.get("snapshot_id") != identity
        or snapshot.get("schema_version") != SCHEMA_VERSION
    ):
        raise ValueError("environment snapshot content does not match its snapshot_id")
    return {"schema_version": SCHEMA_VERSION, "snapshot_id": identity, **fingerprint}


@contextmanager
def _snapshot_lock(latest: Path):
    latest.parent.mkdir(parents=True, exist_ok=True)
    with (latest.parent / ".snapshot.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _archive_snapshot(latest: Path, snapshot: dict) -> str:
    frozen = _frozen(snapshot)
    path = latest.parent / "snapshots" / f"{frozen['snapshot_id']}.json"
    if path.is_symlink():
        raise ValueError("archived environment snapshot must not be a symlink")
    write_immutable(path, frozen)
    return frozen["snapshot_id"]


def archive_snapshot(latest: Path, snapshot: dict) -> str:
    """Store the content hashed by the scanner. Capture time describes the scan."""
    with _snapshot_lock(latest):
        return _archive_snapshot(latest, snapshot)


def publish_snapshot(latest: Path, snapshot: dict) -> None:
    with _snapshot_lock(latest):
        if latest.is_file():
            previous = read_object(latest)
            identity = previous.get("snapshot_id")
            if isinstance(identity, str) and SNAPSHOT_ID.fullmatch(identity):
                _archive_snapshot(latest, previous)
        _archive_snapshot(latest, snapshot)
        write_pointer(latest, snapshot)


def _read_archive(path: Path, identity: str) -> dict | None:
    depend(path)
    if path.is_symlink():
        raise ValueError("archived environment snapshot must not be a symlink")
    if not path.is_file():
        return None
    frozen = _frozen(read_object(path))
    if frozen["snapshot_id"] != identity:
        raise ValueError(f"archived environment_snapshot_id does not match {identity}")
    return frozen


def load_snapshot(latest: Path, identity: str | None) -> dict:
    """Resolve an IR's exact snapshot, allowing a matching pre-archive file."""
    if not isinstance(identity, str) or not identity:
        raise ValueError("missing environment_snapshot_id")
    archive = (
        latest.parent / "snapshots" / f"{identity}.json"
        if SNAPSHOT_ID.fullmatch(identity)
        else None
    )
    if archive is not None and (frozen := _read_archive(archive, identity)) is not None:
        return frozen
    try:
        current = read_object(latest)
    except FileNotFoundError:
        current = {}
    if current.get("snapshot_id") == identity:
        return _frozen(current) if archive is not None else current
    # A concurrent scan may have archived the previous latest since our first read.
    if archive is not None and (frozen := _read_archive(archive, identity)) is not None:
        return frozen
    raise ValueError(
        f"environment_snapshot_id {identity} is missing from the snapshot archive"
    )
