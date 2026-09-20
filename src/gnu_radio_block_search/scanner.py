from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import yaml

from .normalizer import BlockNormalizer
from .semantics import SemanticEnricher


def discover_block_paths(explicit: Iterable[Path] = ()) -> list[Path]:
    candidates = [
        Path(sys.prefix) / "share/gnuradio/grc/blocks",
        Path("/usr/share/gnuradio/grc/blocks"),
        Path("/usr/local/share/gnuradio/grc/blocks"),
    ]

    try:
        result = subprocess.run(
            ["gnuradio-config-info", "--prefix"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            candidates.append(Path(result.stdout.strip()) / "share/gnuradio/grc/blocks")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    environment = os.environ.get("GRC_BLOCKS_PATH", "")
    candidates.extend(Path(path) for path in environment.split(os.pathsep) if path)
    candidates.extend(Path(path) for path in explicit)
    unique: dict[str, Path] = {}
    for path in candidates:
        resolved = path.expanduser().resolve()
        if resolved.is_dir():
            unique.pop(str(resolved), None)
            unique[str(resolved)] = resolved
    return list(unique.values())


class BlockScanner:
    """Read installed GRC block descriptions without importing GNU Radio blocks."""

    def __init__(self, normalizer: BlockNormalizer, enricher: SemanticEnricher):
        self.normalizer = normalizer
        self.enricher = enricher

    def scan(self, paths: Iterable[Path]) -> dict:
        records: dict[str, dict] = {}
        diagnostics: list[dict[str, str]] = []
        files: list[Path] = []
        for path in paths:
            path_files = [*path.rglob("*.block.yml"), *path.rglob("*.block.yaml")]
            files.extend(sorted(set(path_files)))

        for source in files:
            try:
                with source.open("r", encoding="utf-8") as handle:
                    document = yaml.safe_load(handle)
                if not isinstance(document, dict):
                    raise ValueError("document is not an object")
                record = self.enricher.enrich(self.normalizer.normalize(document, source))
                previous = records.get(record["id"])
                if previous is not None:
                    diagnostics.append({
                        "code": "duplicate_block_id",
                        "source": str(source),
                        "message": f"{record['id']} also defined by {previous['source']}; later file wins",
                    })
                records[record["id"]] = record
            except (OSError, UnicodeError, yaml.YAMLError, ValueError) as error:
                diagnostics.append({
                    "code": "block_parse_failed",
                    "source": str(source),
                    "message": str(error),
                })
        return {
            "records": [records[key] for key in sorted(records)],
            "diagnostics": diagnostics,
            "files_seen": len(files),
        }
