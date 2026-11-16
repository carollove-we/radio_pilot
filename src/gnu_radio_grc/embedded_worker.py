"""GRC's EPB inspection executes Python. Invoke this worker in the EPB sandbox."""

import json
import sys
from pathlib import Path

from .emitter import GrcEmitter


if __name__ == "__main__":
    staged = Path(sys.argv[1])
    document = json.loads(staged.with_suffix(".json").read_text(encoding="utf-8"))
    GrcEmitter(capture_outputs=document["capture_outputs"])._render(
        document["ir"], staged.stem, staged
    )
