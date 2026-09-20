from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .index import BlockIndex
from .normalizer import BlockNormalizer
from .scanner import BlockScanner, discover_block_paths
from .semantics import SemanticEnricher


DEFAULT_INDEX = Path(".cache/gnu-radio-blocks/index.json")
DEFAULT_SEMANTICS = Path("config/block_semantics.yaml")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gra-blocks", description="Search installed GNU Radio GRC blocks")
    parser.add_argument("--semantics", type=Path, default=DEFAULT_SEMANTICS)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    subparsers = parser.add_subparsers(dest="command", required=True)

    build = subparsers.add_parser("build-index", help="scan installed *.block.yml files")
    build.add_argument("--block-dir", type=Path, action="append", default=[])

    search = subparsers.add_parser("search", help="search blocks using natural-language and structural filters")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--module")
    search.add_argument("--input-type")
    search.add_argument("--output-type")
    search.add_argument("--domain", choices=["stream", "message"])
    search.add_argument("--concept")
    search.add_argument("--refresh", action="store_true")
    search.add_argument("--block-dir", type=Path, action="append", default=[])

    describe = subparsers.add_parser("describe", help="return the complete normalized contract for a block")
    describe.add_argument("block_id")
    describe.add_argument("--refresh", action="store_true")
    describe.add_argument("--block-dir", type=Path, action="append", default=[])

    subparsers.add_parser("stats", help="show index metadata")
    return parser


def _build(args: argparse.Namespace, enricher: SemanticEnricher) -> BlockIndex:
    paths = discover_block_paths(args.block_dir)
    if not paths:
        raise RuntimeError("no GNU Radio GRC block directories found; pass --block-dir")
    scanner = BlockScanner(BlockNormalizer(), enricher)
    index = BlockIndex.build(scanner.scan(paths), paths, enricher)
    index.save(args.index)
    return index


def _load_or_build(args: argparse.Namespace, enricher: SemanticEnricher) -> BlockIndex:
    if getattr(args, "refresh", False) or not args.index.exists():
        return _build(args, enricher)
    return BlockIndex.load(args.index, enricher)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        enricher = SemanticEnricher.from_file(args.semantics)
        if args.command == "build-index":
            index = _build(args, enricher)
            payload = {
                "snapshot_id": index.snapshot["snapshot_id"],
                "block_count": index.snapshot["block_count"],
                "source_paths": index.snapshot["source_paths"],
                "diagnostics": index.snapshot["diagnostics"],
                "index": str(args.index),
            }
        elif args.command == "search":
            index = _load_or_build(args, enricher)
            payload = index.search(
                args.query,
                limit=args.limit,
                module=args.module,
                input_type=args.input_type,
                output_type=args.output_type,
                domain=args.domain,
                concept=args.concept,
            )
        elif args.command == "describe":
            index = _load_or_build(args, enricher)
            record = index.describe(args.block_id)
            if record is None:
                raise LookupError(f"unknown block id: {args.block_id}")
            payload = {"snapshot_id": index.snapshot["snapshot_id"], "block": record}
        else:
            index = BlockIndex.load(args.index, enricher)
            payload = {
                key: index.snapshot[key]
                for key in (
                    "schema_version",
                    "snapshot_id",
                    "created_at",
                    "semantic_profile_version",
                    "source_paths",
                    "block_count",
                    "diagnostics",
                )
            }
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, RuntimeError, LookupError, json.JSONDecodeError) as error:
        json.dump({"error": type(error).__name__, "message": str(error)}, sys.stderr, ensure_ascii=False)
        sys.stderr.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
