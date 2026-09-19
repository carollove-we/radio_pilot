from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import yaml


KIND_DIRS = {
    "Capability": "capabilities",
    "Fragment": "fragments",
    "Scenario": "scenarios",
}


@dataclass(frozen=True)
class Record:
    kind: str
    id: str
    document: dict[str, Any]
    source: Path


@dataclass(frozen=True)
class Catalog:
    records: dict[str, Record]
    root: Path

    def get(self, record_id: str) -> Record | None:
        return self.records.get(record_id)

    def by_kind(self, kind: str) -> list[Record]:
        return sorted(
            (record for record in self.records.values() if record.kind == kind),
            key=lambda record: record.id,
        )


class CatalogLoader:
    """Load catalog YAML only; semantic validation is intentionally separate."""

    def load(self, root: str | Path) -> Catalog:
        root_path = Path(root)
        records: dict[str, Record] = {}
        for kind, directory in KIND_DIRS.items():
            for source in self._sources(root_path / directory, kind):
                document = yaml.safe_load(source.read_text(encoding="utf-8"))
                if not isinstance(document, dict):
                    raise ValueError(f"{source}: YAML root must be an object")
                record_kind = document.get("kind")
                record_id = document.get("metadata", {}).get("id")
                if record_kind != kind or not isinstance(record_id, str):
                    raise ValueError(f"{source}: expected kind {kind!r} and metadata.id")
                if record_id in records:
                    raise ValueError(f"duplicate catalog id {record_id!r}: {source}")
                records[record_id] = Record(record_kind, record_id, document, source)
        return Catalog(records, root_path)

    @staticmethod
    def _sources(directory: Path, kind: str) -> Iterable[Path]:
        if kind == "Scenario":
            return sorted(directory.glob("*/scenario.yaml"))
        return sorted(directory.glob("*.yaml"))
