"""GRC library rebuilds in one viewer must not clear another viewer's blocks."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from gnu_radio_grc.emitter import GrcEmitter

from .test_flowgraph_ir import flowgraph_document
from .test_grc import _installed_grc_matches_fixture


@unittest.skipUnless(
    _installed_grc_matches_fixture(), "requires installed GNU Radio/GRC"
)
class GrcIsolationTests(unittest.TestCase):
    def test_concurrent_library_rebuild_does_not_remove_another_graphs_options(self):
        from gnuradio.grc.core.platform import Platform

        first_loaded = threading.Event()
        second_cleared = threading.Event()
        first_finished = threading.Event()
        worker = threading.local()
        build_library = Platform.build_library

        def controlled_build(platform, *args, **kwargs):
            if worker.role == "first":
                result = build_library(platform, *args, **kwargs)
                first_loaded.set()
                if not second_cleared.wait(15):
                    raise AssertionError("second library did not start rebuilding")
                return result
            if not first_loaded.wait(15):
                raise AssertionError("first library did not load")
            # This is the first operation in GNU Radio's build_library(). Hold
            # the second build here while the first creates its graph/blocks.
            platform.blocks.clear()
            second_cleared.set()
            if not first_finished.wait(15):
                raise AssertionError("first graph did not finish")
            return build_library(platform, *args, **kwargs)

        def prepare(role):
            worker.role = role
            try:
                return GrcEmitter()._prepare(
                    flowgraph_document(), "task-0000000000000000"
                )
            finally:
                if role == "first":
                    first_finished.set()

        with (
            patch.object(Platform, "build_library", controlled_build),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(prepare, "first")
            second = pool.submit(prepare, "second")
            first_platform, first_graph, first_nodes = first.result(timeout=30)
            second_platform, second_graph, _ = second.result(timeout=30)
        self.assertIsNot(first_platform.block_classes, second_platform.block_classes)
        self.assertIs(first_platform.blocks, first_platform.block_classes)
        self.assertIn("options", first_platform.blocks)
        self.assertIsNotNone(first_graph.options_block)
        self.assertIsNotNone(second_graph.options_block)
        self.assertEqual(
            {node["id"] for node in flowgraph_document()["nodes"]}, set(first_nodes)
        )
