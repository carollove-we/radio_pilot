"""Collect and publish the bound file assets of one final run."""

import os
import shutil
import stat
import tempfile
from pathlib import Path

from gnu_radio_dsp_experiment.observations import measure
from gnu_radio_flowgraph_ir.paths import absolute_path, relative_path
from gnu_radio_validation import file_digest


def _file_state(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if path.resolve() != path or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"run output is not a regular, non-symlinked file: {path}")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class RunOutputs:
    def __init__(self, directory, context):
        self.paths, self.before, self.arguments = {}, {}, {}
        self.outputs = context["outputs"]
        parameters = context.get("output_parameters", {})
        for item in self.outputs:
            asset_id = item["asset_id"]
            delivery = absolute_path(item["path"])
            if parameter := parameters.get(asset_id):
                capture = directory / "outputs" / (parameter + delivery.suffix)
                capture.parent.mkdir(exist_ok=True)
                self.arguments[parameter] = str(capture)
                self.paths[asset_id] = capture
            else:
                # Previously delivered static GRC uses the destination directly.
                self.before[asset_id] = _file_state(delivery)
                self.paths[asset_id] = delivery

    def collect(self, *, publish):
        observed, missing = [], []
        for item in self.outputs:
            asset_id = item["asset_id"]
            path = self.paths[asset_id]
            staged = asset_id not in self.before
            observation = {**item, "exists": False, "published": False}
            if staged:
                observation["capture_path"] = relative_path(path)
            try:
                state = _file_state(path)
                if state is not None and (staged or state != self.before[asset_id]):
                    metrics, error = measure(path)
                    observation.update(exists=True, bytes=state[2], sha256=file_digest(path), metrics=metrics)
                    if error:
                        observation["measurement_error"] = error
                    if not staged and state[2] > 0:
                        observation["published"] = True
            except (OSError, ValueError) as error:
                observation["error"] = str(error)
            if not observation.get("bytes"):
                missing.append(asset_id)
            observed.append(observation)
        result = {"outputs": observed, "missing_outputs": missing, "output_status": "none"}
        if missing:
            result["output_status"] = "missing"
        elif observed:
            result["output_status"] = "captured"
            if publish:
                try:
                    self._publish(observed)
                except (OSError, ValueError) as error:
                    result.update(output_status="publish_failed", output_error=str(error))
                else:
                    result["output_status"] = "published"
        return result

    def _publish(self, outputs):
        staged = []
        try:
            # Prepare and verify all copies before replacing any delivery file.
            for item in outputs:
                if item["published"]:
                    continue
                destination = absolute_path(item["path"])
                _file_state(destination)
                if destination.parent.resolve() != destination.parent:
                    raise ValueError(f"output parent was redirected: {destination.parent}")
                with tempfile.NamedTemporaryFile(prefix=".gra-output-", dir=destination.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    staged.append((temporary, destination, item))
                    with self.paths[item["asset_id"]].open("rb") as source:
                        shutil.copyfileobj(source, stream)
                if file_digest(temporary) != item["sha256"]:
                    raise ValueError(f"captured output changed during publication: {item['asset_id']}")
                shutil.copymode(self.paths[item["asset_id"]], temporary)
            for temporary, destination, item in staged:
                os.replace(temporary, destination)
                item["published"] = True
        finally:
            for temporary, _, _ in staged:
                temporary.unlink(missing_ok=True)
