"""Read installed Python block implementations without running block constructors."""

import ast
import hashlib
import importlib.util
import re
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=64)
def _module_sources(module: str, root: str) -> dict:
    result = {}
    directory = Path(root) / module
    if not directory.is_dir():
        return result
    for path in sorted(directory.glob("*.py")):
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            continue
        try:
            data = path.read_bytes()
            source = data.decode("utf-8")
            tree = ast.parse(source)
        except (OSError, UnicodeError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
                excerpt = ast.get_source_segment(source, node) or ""
                result[node.name] = {
                    "path": str(path.resolve()),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "line": node.lineno,
                    "source": excerpt[:16000],
                    "truncated": len(excerpt) > 16000,
                }
    return result


def implementation_evidence(
    document: dict, *, package_root: Path | None = None
) -> dict:
    templates = document.get("templates") or {}
    make = str(templates.get("make", ""))
    factories = sorted(set(re.findall(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*\(", make)))
    if package_root is None:
        spec = importlib.util.find_spec("gnuradio")
        locations = list(spec.submodule_search_locations or []) if spec else []
        package_root = Path(locations[0]) if locations else None
    sources = []
    if package_root:
        for module, factory in factories:
            evidence = _module_sources(module, str(package_root)).get(factory)
            if evidence:
                sources.append({"factory": f"{module}.{factory}", **evidence})
    return {
        "constructor_template": make,
        "python_sources": sources,
        "status": "source_available" if sources else "metadata_only",
        "limitation": "Read the implementation before deriving gain, offsets or filtering. "
        "Metadata alone does not establish an internal transfer function.",
    }
