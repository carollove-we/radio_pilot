from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .semantics import SemanticEnricher, normalize_text, tokenize


class BlockIndex:
    """Immutable JSON snapshot plus deterministic lexical/concept search."""

    def __init__(self, snapshot: dict[str, Any], enricher: SemanticEnricher):
        self.snapshot = snapshot
        self.enricher = enricher
        self.records = list(snapshot.get("blocks", []))
        self.by_id = {record["id"]: record for record in self.records}
        self._documents = {record["id"]: self._fields(record) for record in self.records}
        document_frequency: Counter[str] = Counter()
        for fields in self._documents.values():
            document_frequency.update(set(token for tokens in fields.values() for token in tokens))
        count = max(len(self.records), 1)
        self._idf = {
            term: math.log((count + 1) / (frequency + 1)) + 1
            for term, frequency in document_frequency.items()
        }

    @classmethod
    def build(
        cls,
        scanned: dict[str, Any],
        paths: Iterable[Path],
        enricher: SemanticEnricher,
    ) -> "BlockIndex":
        blocks = scanned["records"]
        fingerprint = json.dumps(
            {"profile_version": enricher.version, "blocks": blocks},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        snapshot = {
            "schema_version": "gnu-radio-block-index/v1",
            "snapshot_id": f"blocks-{hashlib.sha256(fingerprint).hexdigest()[:16]}",
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "semantic_profile_version": enricher.version,
            "source_paths": [str(Path(path).resolve()) for path in paths],
            "block_count": len(blocks),
            "diagnostics": scanned["diagnostics"],
            "blocks": blocks,
        }
        return cls(snapshot, enricher)

    @classmethod
    def load(cls, path: Path, enricher: SemanticEnricher) -> "BlockIndex":
        with path.open("r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        if snapshot.get("schema_version") != "gnu-radio-block-index/v1":
            raise ValueError(f"unsupported block index: {snapshot.get('schema_version')}")
        return cls(snapshot, enricher)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(self.snapshot, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        temporary.replace(path)

    def describe(self, block_id: str) -> dict[str, Any] | None:
        return self.by_id.get(block_id)

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        module: str | None = None,
        input_type: str | None = None,
        output_type: str | None = None,
        domain: str | None = None,
        concept: str | None = None,
    ) -> dict[str, Any]:
        expansion = self.enricher.expand_query(query)
        terms = expansion["terms"]
        results: list[dict[str, Any]] = []
        for record in self.records:
            if module and module not in record.get("modules", []):
                continue
            if input_type and not self._has_port(record.get("inputs", []), input_type, domain):
                continue
            if output_type and not self._has_port(record.get("outputs", []), output_type, domain):
                continue
            if domain and not input_type and not output_type and not any(
                port.get("domain") == domain
                for port in [*record.get("inputs", []), *record.get("outputs", [])]
            ):
                continue
            concepts = set(record.get("semantics", {}).get("concepts", []))
            if concept and concept not in concepts:
                continue

            score, matches = self._score(record, terms, expansion["concepts"])
            if score <= 0 and query.strip():
                continue
            results.append({
                "id": record["id"],
                "label": record["label"],
                "category": record.get("category", ""),
                "module": record.get("module", "unknown"),
                "score": round(score, 4),
                "matched": matches,
                "concepts": sorted(concepts),
                "hardware_related": record.get("semantics", {}).get("hardware_related", False),
                "inputs": record.get("inputs", []),
                "outputs": record.get("outputs", []),
                "parameters_without_default": [
                    parameter["id"]
                    for parameter in record.get("parameters", [])
                    if not parameter.get("has_default", False)
                ][:12],
            })
        results.sort(key=lambda item: (-item["score"], item["id"]))
        return {
            "snapshot_id": self.snapshot["snapshot_id"],
            "query": expansion,
            "filters": {
                "module": module,
                "input_type": input_type,
                "output_type": output_type,
                "domain": domain,
                "concept": concept,
            },
            "total": len(results),
            "results": results[: max(1, min(limit, 50))],
        }

    @staticmethod
    def _has_port(ports: list[dict[str, Any]], dtype: str, domain: str | None) -> bool:
        return any(
            dtype in port.get("dtype_options", [port.get("dtype")])
            and (domain is None or port.get("domain") == domain)
            for port in ports
        )

    @staticmethod
    def _fields(record: dict[str, Any]) -> dict[str, list[str]]:
        semantics = record.get("semantics", {})
        ports = " ".join(
            " ".join([port.get("domain", ""), port.get("dtype", ""), *port.get("dtype_options", [])])
            for port in [*record.get("inputs", []), *record.get("outputs", [])]
        )
        parameters = " ".join(
            f"{item.get('id', '')} {item.get('label', '')}"
            for item in record.get("parameters", [])
        )
        return {
            "id": tokenize(record["id"]),
            "label": tokenize(record["label"]),
            "category": tokenize(record.get("category", "")),
            "documentation": tokenize(record.get("documentation", "")),
            "semantic": tokenize(" ".join([*semantics.get("concepts", []), *semantics.get("aliases", [])])),
            "ports": tokenize(ports),
            "parameters": tokenize(parameters),
        }

    def _score(
        self,
        record: dict[str, Any],
        terms: list[str],
        concepts: list[str],
    ) -> tuple[float, list[str]]:
        weights = {
            "id": 5.0,
            "label": 4.0,
            "semantic": 3.5,
            "category": 2.0,
            "ports": 1.5,
            "parameters": 1.3,
            "documentation": 0.7,
        }
        caps = {"parameters": 1, "ports": 2, "documentation": 2}
        fields = self._documents[record["id"]]
        score = 0.0
        matched: list[str] = []
        name_hits = 0
        for term in terms:
            term_score = sum(
                weights[name] * min(tokens.count(term), caps.get(name, 3))
                for name, tokens in fields.items()
            )
            if term_score:
                score += self._idf.get(term, 1.0) * term_score
                matched.append(term)
                if term in fields["id"] or term in fields["label"]:
                    name_hits += 1
        if name_hits > 1:
            score += 10.0 * name_hits

        record_concepts = set(record.get("semantics", {}).get("concepts", []))
        concept_matches = sorted(record_concepts.intersection(concepts))
        score += 12.0 * len(concept_matches)
        matched.extend(f"concept:{item}" for item in concept_matches)

        normalized_query = normalize_text(" ".join(terms))
        if normalized_query and normalized_query == normalize_text(record["id"]):
            score += 30
        if normalized_query and normalized_query == normalize_text(record["label"]):
            score += 25
        return score, sorted(set(matched))
