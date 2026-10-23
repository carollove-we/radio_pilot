"""Complete external responses retained as immutable task evidence."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_validation import depend, read_json

from .reads import load_item, save_item

SCOPES = {
    "task": ("task",),
    "original": ("task", "original"),
    "core": ("task", "original", "core"),
    "experiment": ("task", "original", "core", "experiment"),
}


def normalize_url(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ValueError(
            "external evidence requires an HTTP(S) URL without credentials"
        )
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, "")
    )


def bindings(state: Path) -> dict:
    path = state / "review-evidence" / "sources.json"
    depend(path)
    return read_json(path) if path.exists() else {}


def source_evidence(state: Path, scope: str) -> list[dict]:
    bound = bindings(state)
    selected = {}
    for upstream in SCOPES[scope]:
        selected.update(bound.get(upstream, {}))
    values = [
        load_item(state, identity) for identity in dict.fromkeys(selected.values())
    ]
    return [value for value in values if value["integrity"]["source_complete"]]


def fetch_source(
    state: Path, scope: str, url: str, *, refresh=False, timeout=30
) -> dict:
    url = normalize_url(url)
    bound = bindings(state)
    # A global artifact licenses reuse of bytes, never another session's coverage.
    if not refresh:
        for selected in reversed(SCOPES[scope]):
            identity = bound.get(selected, {}).get(url)
            if identity:
                return load_item(state, identity)
    with httpx.Client(follow_redirects=True, timeout=min(timeout, 60)) as client:
        try:
            response = client.get(url)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise ValueError(f"external evidence fetch failed: {error}") from error
        if response.status_code != 200 or response.headers.get("content-range"):
            raise ValueError("external evidence response is partial; full content is required")
        data = response.content  # httpx rejects broken/short Content-Length bodies.
    text = data.decode("utf-8")
    content_type = response.headers.get("content-type", "").split(";")[0]
    # HTML pages, directory listings and search results may be complete documents,
    # but are NEVER represented as complete implementation source.
    suffix = Path(urlsplit(str(response.url)).path).suffix.lower()
    is_source = suffix in {
        ".cc",
        ".cpp",
        ".c",
        ".h",
        ".hpp",
        ".py",
        ".yml",
        ".yaml",
        ".t",
        ".i",
    }
    is_source = (
        is_source
        and "html" not in content_type
        and not text.lstrip().lower().startswith(("<!doctype html", "<html"))
    )
    parts = urlsplit(str(response.url)).path.strip("/").split("/")
    revision = (
        parts[2]
        if urlsplit(str(response.url)).hostname == "raw.githubusercontent.com"
        and len(parts) > 3
        else None
    )
    sha = hashlib.sha256(data).hexdigest()
    value = {
        "source_url": url,
        "resolved_url": str(response.url),
        "version": revision or response.headers.get("etag") or sha,
        "sha256": sha,
        "bytes": len(data),
        "content_type": content_type,
        "integrity": {
            "response_complete": True,
            "source_complete": bool(is_source),
            "encoding": "utf-8",
            "truncated": False,
        },
        "source": text,
    }
    identity = save_item(state, value)
    bound.setdefault(scope, {})[url] = identity
    # Explicit refresh advances the binding; immutable old evidence/proofs remain.
    write_pointer(state / "review-evidence" / "sources.json", bound)
    return value
