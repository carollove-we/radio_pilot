import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from gnu_radio_compile.compiler import _template_fingerprint, _verify_grc_semantics
from gnu_radio_dsp_experiment.workflow import (
    DspExperimentWorkflow,
    _fixture_bytes,
    _fixture_digest,
)


class FixtureValidationCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workflow = DspExperimentWorkflow(
            self.root / "task-1234567890abcdef",
            "task-1234567890abcdef",
            self.root / "index.json",
            self.root / "environment.json",
        )
        self.spec = {
            "asset_id": "iq",
            "waveform": "complex_exponential",
            "sample_format": "cf32_le",
            "sample_rate_hz": 48000,
            "sample_count": 512,
            "frequency_hz": 1000,
            "amplitude": 0.5,
            "offset_real": 0,
            "offset_imag": 0,
            "phase_rad": 0,
        }

    def test_repeat_reads_reuse_synthesis_but_still_detect_fixture_tampering(self):
        document = {"simulation_plan": {"fixtures": [self.spec]}}
        graph = {"assets": [{"id": "iq", "path": "fixture://iq"}]}
        self.workflow._attach_fixtures(document, graph, "experiment-test", create=True)
        path = Path(graph["assets"][0]["path"])
        original = path.read_bytes()
        with patch(
            "gnu_radio_dsp_experiment.workflow._fixture_bytes", wraps=_fixture_bytes
        ) as synthesize:
            for _ in range(8):
                current = {"assets": [{"id": "iq", "path": "fixture://iq"}]}
                self.workflow._attach_fixtures(
                    document, current, "experiment-test", create=False
                )
                self.assertEqual(
                    hashlib.sha256(original).hexdigest(), current["assets"][0]["sha256"]
                )
            self.assertEqual(0, synthesize.call_count)
            changed = bytearray(original)
            changed[-1] ^= 1
            path.write_bytes(changed)
            with self.assertRaisesRegex(ValueError, "modified"):
                self.workflow._attach_fixtures(
                    document, copy.deepcopy(graph), "experiment-test", create=False
                )
            self.assertEqual(0, synthesize.call_count)

    def test_changed_fixture_parameters_get_their_own_expected_digest(self):
        def serialized(spec):
            return json.dumps(spec, sort_keys=True, separators=(",", ":"))

        changed = {**self.spec, "frequency_hz": 2000}
        first, second = (
            _fixture_digest(serialized(self.spec), self.root / "digests"),
            _fixture_digest(serialized(changed), self.root / "digests"),
        )
        self.assertNotEqual(first, second)
        self.assertEqual(hashlib.sha256(_fixture_bytes(changed)).hexdigest(), second)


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
