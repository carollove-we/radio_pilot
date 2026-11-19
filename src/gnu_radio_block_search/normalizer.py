from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .evidence import implementation_evidence


EXPRESSION = re.compile(r"^\$\{\s*([A-Za-z_][\w]*)(?:\.([A-Za-z_][\w]*))?\s*\}$")
IMPORT_MODULE = re.compile(r"(?:from\s+gnuradio\s+import\s+|import\s+gnuradio\.)([A-Za-z_][\w]*)")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [_text(item) for item in value]
    return [_text(value)]


class BlockNormalizer:
    """Convert one GRC block YAML document into a stable search record."""

    def normalize(self, document: dict[str, Any], source: Path) -> dict[str, Any]:
        block_id = _text(document.get("id"))
        if not block_id:
            raise ValueError("missing block id")

        parameters = [self._parameter(item) for item in document.get("parameters", []) if isinstance(item, dict)]
        parameter_map = {parameter["id"]: parameter for parameter in parameters}
        inputs = [self._port(item, index, parameter_map) for index, item in enumerate(document.get("inputs", [])) if isinstance(item, dict)]
        outputs = [self._port(item, index, parameter_map) for index, item in enumerate(document.get("outputs", [])) if isinstance(item, dict)]
        modules = self._modules(document, block_id)

        return {
            "id": block_id,
            "label": _text(document.get("label")) or block_id,
            "category": _text(document.get("category")),
            "module": modules[0] if modules else "unknown",
            "modules": modules,
            "flags": sorted(set(_string_list(document.get("flags")))),
            "documentation": _text(document.get("documentation")),
            "implementation": implementation_evidence(document),
            "parameters": parameters,
            "inputs": inputs,
            "outputs": outputs,
            "assertions": _string_list(document.get("asserts")),
            "file_format": document.get("file_format"),
            "source": str(source.resolve()),
        }

    @staticmethod
    def _parameter(item: dict[str, Any]) -> dict[str, Any]:
        parameter = {
            "id": _text(item.get("id")),
            "label": _text(item.get("label")) or _text(item.get("id")),
            "dtype": _text(item.get("dtype")) or "raw",
            "has_default": "default" in item,
            "default": item.get("default"),
            "options": _string_list(item.get("options")),
            "option_labels": _string_list(item.get("option_labels")),
        }
        attributes = item.get("option_attributes")
        if isinstance(attributes, dict):
            parameter["option_attributes"] = {
                _text(name): _string_list(values) for name, values in attributes.items()
            }
        if parameter["dtype"] in {"enum", "raw"} and parameter["options"]:
            selected = parameter["default"] if parameter["default"] in parameter["options"] else parameter["options"][0]
            parameter["binding"] = {"kind": "catalog_symbol", "value": selected}
            if set(parameter["options"]) == {"True", "False"}:
                parameter["binding"] = {"kind": "literal", "value_type": "boolean",
                                        "value": str(selected) == "True"}
        return parameter

    @staticmethod
    def _port(
        item: dict[str, Any],
        index: int,
        parameters: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        dtype = _text(item.get("dtype")) or "raw"
        dtype_options = [dtype]
        match = EXPRESSION.match(dtype)
        if match:
            parameter = parameters.get(match.group(1), {})
            if match.group(2):
                values = parameter.get("option_attributes", {}).get(match.group(2), [])
            else:
                values = parameter.get("options", [])
            if values:
                dtype_options = sorted(set(values))
        return {
            "id": _text(item.get("id")) or str(index),
            "label": _text(item.get("label")),
            "domain": _text(item.get("domain")) or "stream",
            "dtype": dtype,
            "dtype_options": dtype_options,
            "optional": item.get("optional", False),
            "hide": item.get("hide", False),
            "multiplicity": item.get("multiplicity", 1),
            "vlen": item.get("vlen", 1),
        }

    @staticmethod
    def _modules(document: dict[str, Any], block_id: str) -> list[str]:
        template_sections = [document.get("templates"), document.get("cpp_templates")]
        corpus = "\n".join(str(section) for section in template_sections if section)
        modules = set(IMPORT_MODULE.findall(corpus))
        prefix = block_id.split("_", 1)[0]
        known_prefixes = {
            "analog", "audio", "blocks", "channels", "digital", "dtv", "fec",
            "fft", "filter", "iio", "network", "pdu", "qtgui", "soapy",
            "trellis", "uhd", "video", "vocoders", "wavelet", "zeromq",
        }
        if prefix in known_prefixes:
            modules.add(prefix)
        return sorted(modules)
