from __future__ import annotations

import copy
from pathlib import Path

import yaml

from gnu_radio_agent_stage0.catalog import Catalog, CatalogLoader, Record
from gnu_radio_agent_stage0.scope import ScopeJudge


ROOT = Path(__file__).resolve().parents[1]


def catalog() -> Catalog:
    return CatalogLoader().load(ROOT / "catalog")


def replace_record(base: Catalog, record_id: str, document: dict) -> Catalog:
    records = dict(base.records)
    original = records[record_id]
    records[record_id] = Record(original.kind, original.id, document, original.source)
    return Catalog(records, base.root)


def mutable_record(base: Catalog, record_id: str) -> dict:
    return copy.deepcopy(base.records[record_id].document)


def judge(base: Catalog | None = None) -> ScopeJudge:
    version = yaml.safe_load((ROOT / "config/version_matrix.yaml").read_text(encoding="utf-8"))
    safety = yaml.safe_load((ROOT / "config/safety_policy.yaml").read_text(encoding="utf-8"))
    return ScopeJudge(base or catalog(), version, safety)


def environment(*modules: str, devices: list[dict] | None = None) -> dict:
    return {
        "snapshot_id": "test-snapshot",
        "source": "fixture",
        "captured_at": "2026-09-19T00:00:00Z",
        "gnuradio_version": "3.10.9.2",
        "python_version": "3.12",
        "modules": list(modules),
        "devices": devices or [],
        "probes": [{
            "name": "fixture", "command": ["fixture"], "available": True,
            "success": True, "return_code": 0,
            "device_count": len(devices or []), "error": None,
        }],
    }
