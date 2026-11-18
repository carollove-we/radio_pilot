"""Detect writes to declared outputs while GRC inspects an embedded block."""

from contextlib import contextmanager
import os
import sys

from gnu_radio_flowgraph_ir.paths import absolute_path


class EmbeddedInspectionError(ValueError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


@contextmanager
def protect_outputs(document):
    # This hook lives only in the disposable EPB inspection process. Ordinary
    # runtime workers execute the approved block with its normal file access.
    outputs = {
        os.path.abspath(absolute_path(asset["path"])): asset["id"]
        for asset in document["assets"] if asset["direction"] == "output"
    }
    # Experiment captures are relative to the inspection worker's working dir.
    outputs.update({
        os.path.abspath(asset["path"]): asset["id"]
        for asset in document["assets"] if asset["direction"] == "output"
        and not os.path.isabs(asset["path"])
    })
    active = True
    violations = []

    def audit(event, arguments):
        if not active or event != "open":
            return
        path, mode, flags = arguments
        if not isinstance(path, (str, bytes, os.PathLike)):
            return
        if not ((mode and any(letter in mode for letter in "wax+")) or
                flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            return
        asset_id = outputs.get(os.path.abspath(os.fsdecode(path)))
        if asset_id is None:
            return
        frame = sys._getframe(1)
        node_id = None
        while frame is not None:
            if (frame.f_globals.get("__name__") == "gnuradio.grc.core.blocks.embedded_python"
                    and frame.f_code.co_name == "rewrite"):
                node_id = frame.f_locals["self"].name
                break
            frame = frame.f_back
        if node_id is not None:
            details = {
                "failure_code": "EPB_CONSTRUCTOR_IO", "failure_owner": "planner",
                "operation": "epb_inspect", "node_id": node_id, "asset_id": asset_id,
            }
            message = f"EPB {node_id} writes output asset {asset_id} during GRC inspection; move file writes to start(), work() or stop()"
            violations.append((message, details))
            raise EmbeddedInspectionError(message, details)

    sys.addaudithook(audit)
    try:
        yield violations
        if violations:
            raise EmbeddedInspectionError(*violations[0])
    finally:
        active = False
