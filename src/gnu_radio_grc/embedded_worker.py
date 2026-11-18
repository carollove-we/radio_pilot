"""GRC's EPB inspection executes Python. Invoke this worker in the EPB sandbox."""

import json
import sys
from pathlib import Path

from .emitter import GrcEmitter
from .inspection import protect_outputs


if __name__ == "__main__":
    staged = Path(sys.argv[1])
    document = json.loads(staged.with_suffix(".json").read_text(encoding="utf-8"))
    violations = []
    try:
        with protect_outputs(document["ir"]) as violations:
            GrcEmitter(
                capture_outputs=document["capture_outputs"],
                runtime_outputs=document["runtime_outputs"],
            )._render(document["ir"], staged.stem, staged)
    except Exception as error:
        details = violations[0][1] if violations else getattr(error, "details", {})
        staged.with_suffix(".failure.json").write_text(json.dumps(details), encoding="utf-8")
        raise
