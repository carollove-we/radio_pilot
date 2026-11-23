"""Claim the exact hardware devices used by preflight and execution."""

import fcntl
from contextlib import contextmanager
from urllib.parse import quote


class DeviceBusy(ValueError):
    pass


@contextmanager
def device_locks(state, devices):
    # Locks shared by every task in this runs root, held during probes/run.
    directory = state.parent / ".hardware-locks"
    directory.mkdir(exist_ok=True)
    streams = []
    try:
        for key in sorted(
            {
                "alsa-playback"
                if d.get("backend") == "alsa"
                else "iio-contexts"
                if d.get("backend", d.get("discovery_backend")) == "iio"
                else quote(d["driver"], safe="") + "-" + quote(d["serial"], safe="")
                for d in devices
            }
        ):
            stream = (directory / (key + ".lock")).open("a+b")
            streams.append(stream)
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise DeviceBusy("hardware device is busy in another task") from error
        yield
    finally:
        for stream in streams:
            stream.close()
