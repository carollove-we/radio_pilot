from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml


TOKEN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


def normalize_text(value: str) -> str:
    return " ".join(TOKEN.findall(value.lower().replace("_", " ").replace("-", " ")))


def tokenize(value: str) -> list[str]:
    return TOKEN.findall(value.lower().replace("_", " ").replace("-", " "))


def query_contains_phrase(query: str, phrase: str) -> bool:
    """Match multilingual alias parts even when natural-language words intervene."""
    normalized_query = normalize_text(query)
    query_tokens = set(tokenize(query))
    phrase_tokens = tokenize(phrase)
    if not phrase_tokens:
        return False
    return all(
        token in query_tokens if token.isascii() else token in normalized_query
        for token in phrase_tokens
    )


class SemanticEnricher:
    """Attach reviewable DSP concepts and multilingual aliases to block records."""

    def __init__(self, profile: dict[str, Any]):
        self.profile = profile
        self.version = str(profile.get("version", "unknown"))
        self.concepts = [item for item in profile.get("concepts", []) if isinstance(item, dict)]

    @classmethod
    def from_file(cls, path: Path) -> "SemanticEnricher":
        with path.open("r", encoding="utf-8") as handle:
            profile = yaml.safe_load(handle) or {}
        if not isinstance(profile, dict):
            raise ValueError(f"semantic profile must be an object: {path}")
        return cls(profile)

    def enrich(self, record: dict[str, Any]) -> dict[str, Any]:
        result = dict(record)
        corpus = normalize_text(" ".join([
            record["id"], record["label"], record.get("category", ""),
            record.get("documentation", ""), " ".join(record.get("modules", [])),
        ]))
        concepts: list[str] = []
        aliases: set[str] = set()
        for concept in self.concepts:
            terms = [normalize_text(str(term)) for term in concept.get("match_terms", [])]
            if any(term and term in corpus for term in terms):
                concepts.append(str(concept["id"]))
                aliases.update(str(alias) for alias in concept.get("aliases", []))

        block_id = record["id"].lower()
        side_effects: list[str] = []
        hardware_related = any(token in block_id for token in ("uhd_", "soapy_", "osmosdr_", "iio_"))
        if hardware_related:
            side_effects.append("hardware_access")
        if hardware_related and (block_id.endswith("_sink") or "_sink_" in block_id):
            side_effects.append("possible_rf_transmit")

        result["semantics"] = {
            "concepts": sorted(set(concepts)),
            "aliases": sorted(aliases),
            "hardware_related": hardware_related,
            "side_effects": side_effects,
            "profile_version": self.version,
        }
        return result

    def expand_query(self, query: str) -> dict[str, Any]:
        normalized = normalize_text(query)
        expanded_terms = set(tokenize(query))
        matched_concepts: list[str] = []
        for concept in self.concepts:
            phrases = [str(concept.get("id", "")), *[str(alias) for alias in concept.get("aliases", [])]]
            if any(query_contains_phrase(query, phrase) for phrase in phrases):
                matched_concepts.append(str(concept["id"]))
                for term in concept.get("search_terms", []):
                    expanded_terms.update(tokenize(str(term)))
        return {
            "original": query,
            "normalized": normalized,
            "terms": sorted(expanded_terms),
            "concepts": sorted(set(matched_concepts)),
        }
