"""Installed GRC template identity and executable graph semantics."""

import hashlib
from pathlib import Path
from typing import Any

import yaml

from gnu_radio_validation import depend, file_digest, read_text


def semantic_grc(path: Path) -> dict[str, Any]:
    graph = yaml.safe_load(read_text(path))
    if not isinstance(graph, dict):
        raise ValueError(f"invalid GRC document: {path}")
    for block in [graph.get("options"), *graph.get("blocks", [])]:
        if isinstance(block, dict) and isinstance(block.get("states"), dict):
            block["states"].pop("coordinate", None)
            block["states"].pop("rotation", None)
    return graph


def template_fingerprint(index: dict[str, Any]) -> str:
    """Bind cached lowering to the installed template bytes, including implicit blocks."""
    sources = {
        Path(block["source"]) for block in index["blocks"] if block.get("source")
    }
    for directory in {path.parent for path in sources}:
        depend(directory)
        sources.update(directory.glob("*.block.yml"))
    digest = hashlib.sha256()
    digest.update(file_digest(Path(__file__).with_name("emitter.py")).encode())
    for path in sorted(sources):
        digest.update(str(path).encode())
        digest.update(file_digest(path).encode() if path.is_file() else b"missing")
    return digest.hexdigest()
