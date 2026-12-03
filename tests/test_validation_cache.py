import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from gnu_radio_compile.compiler import _template_fingerprint, _verify_grc_semantics


class GrcValidationCacheTests(unittest.TestCase):
    def setUp(self):
        _verify_grc_semantics.cache_clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.graph = {
            "options": {"parameters": {"id": "approved"}},
            "blocks": [],
            "connections": [],
        }

    def emit(self, _ir, _task, output):
        output.write_text(yaml.safe_dump(self.graph))

    def semantic(self, value=None):
        return json.dumps(value or self.graph, sort_keys=True, separators=(",", ":"))

    def test_unchanged_semantics_reuse_validation_and_changes_are_not_authorized(self):
        with patch(
            "gnu_radio_compile.compiler.GrcEmitter.emit", side_effect=self.emit
        ) as emitter:
            for _ in range(8):
                _verify_grc_semantics(
                    '{"intent":"approved"}',
                    "task-1234567890abcdef",
                    self.semantic(),
                    "templates-v1",
                )
            self.assertEqual(1, emitter.call_count)
            _verify_grc_semantics(
                '{"intent":"approved"}',
                "task-1234567890abcdef",
                self.semantic(),
                "templates-v2",
            )
            self.assertEqual(2, emitter.call_count)
            with self.assertRaisesRegex(ValueError, "does not match"):
                _verify_grc_semantics(
                    '{"intent":"approved"}',
                    "task-1234567890abcdef",
                    self.semantic({**self.graph, "connections": [["tampered"]]}),
                    "templates-v2",
                )
            self.assertEqual(3, emitter.call_count)

    def test_installed_template_changes_and_new_implicit_templates_invalidate_cache(
        self,
    ):
        template = self.root / "radio.block.yml"
        template.write_text("id: radio\n")
        index = {"blocks": [{"source": str(template)}]}
        first = _template_fingerprint(index)
        template.write_text("id: radio\nparameters: []\n")
        second = _template_fingerprint(index)
        self.assertNotEqual(first, second)
        (self.root / "options.block.yml").write_text("id: options\n")
        self.assertNotEqual(second, _template_fingerprint(index))
