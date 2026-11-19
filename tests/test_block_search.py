from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from gnu_radio_block_search import BlockIndex, BlockNormalizer, BlockScanner, SemanticEnricher


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/blocks"
SEMANTICS = ROOT / "config/block_semantics.yaml"


class BlockNormalizerTests(unittest.TestCase):
    def test_port_visibility_expressions_are_preserved_as_catalog_data(self):
        record = BlockNormalizer().normalize({"id": "dynamic", "inputs": [{
            "domain": "message", "id": "control", "hide": "${ not enabled }",
            "optional": "${ enabled }", "multiplicity": "${ count }",
        }]}, Path('/tmp/dynamic.yml'))
        self.assertEqual("${ not enabled }", record["inputs"][0]["hide"])
        self.assertEqual("${ enabled }", record["inputs"][0]["optional"])

    def test_stream_port_label_is_not_its_grc_id(self):
        record = BlockNormalizer().normalize({"id": "converter", "inputs": [
            {"label": "re", "dtype": "float"}, {"label": "im", "dtype": "float"},
        ]}, Path('/tmp/converter.yml'))
        self.assertEqual(['0', '1'], [p['id'] for p in record['inputs']])
        self.assertEqual(['re', 'im'], [p['label'] for p in record['inputs']])

    def test_installed_am_implementation_evidence_contains_offsets_and_gain(self):
        from gnu_radio_block_search.evidence import implementation_evidence
        evidence = implementation_evidence({'templates': {'make': 'analog.am_demod_cf(${rate}, 1, 5000, 5500)'}})
        if evidence['status'] != 'source_available':
            self.skipTest('requires installed GNU Radio Python source')
        source = evidence['python_sources'][0]
        self.assertIn('add_const_ff(-1.0)', source['source'])
        self.assertIn('low_pass(0.5', source['source'])
        self.assertEqual(64, len(source['sha256']))

    def test_dynamic_port_types_and_module_are_normalized(self):
        source = FIXTURES / "filter_rational_resampler_xxx.block.yml"
        document = yaml.safe_load(source.read_text(encoding="utf-8"))

        record = BlockNormalizer().normalize(document, source)

        self.assertEqual("filter", record["module"])
        self.assertEqual(["complex", "float"], record["inputs"][0]["dtype_options"])
        self.assertEqual(["complex", "float"], record["outputs"][0]["dtype_options"])
        self.assertFalse(record["parameters"][0]["has_default"])
        self.assertTrue(record["parameters"][1]["has_default"])

    def test_raw_parameters_with_options_emit_catalog_or_boolean_bindings(self):
        record = BlockNormalizer().normalize(
            {
                "id": "filter_with_raw_options",
                "parameters": [
                    {
                        "id": "win",
                        "dtype": "raw",
                        "default": "window.WIN_HAMMING",
                        "options": ["window.WIN_HAMMING", "window.WIN_KAISER"],
                    },
                    {
                        "id": "mute",
                        "dtype": "raw",
                        "default": "False",
                        "options": ["True", "False"],
                    },
                ],
            },
            Path("/tmp/filter.block.yml"),
        )
        self.assertEqual(
            {"kind": "catalog_symbol", "value": "window.WIN_HAMMING"},
            record["parameters"][0]["binding"],
        )
        self.assertEqual(
            {"kind": "literal", "value_type": "boolean", "value": False},
            record["parameters"][1]["binding"],
        )


class BlockSearchTests(unittest.TestCase):
    def setUp(self):
        self.enricher = SemanticEnricher.from_file(SEMANTICS)
        scanned = BlockScanner(BlockNormalizer(), self.enricher).scan([FIXTURES])
        self.index = BlockIndex.build(scanned, [FIXTURES], self.enricher)

    def test_scanner_builds_semantically_enriched_records(self):
        self.assertEqual(3, self.index.snapshot["block_count"])
        fm = self.index.describe("analog_fm_demod_cf")
        self.assertIn("demodulation.fm", fm["semantics"]["concepts"])
        self.assertEqual([], self.index.snapshot["diagnostics"])

    def test_chinese_semantic_query_and_port_filters_rank_fm_demodulator(self):
        result = self.index.search(
            "把 FM 信号解调为音频",
            input_type="complex",
            output_type="float",
        )

        self.assertEqual("analog_fm_demod_cf", result["results"][0]["id"])
        self.assertIn("demodulation.fm", result["query"]["concepts"])
        self.assertEqual(["audio_decim", "chan_rate"], sorted(result["results"][0]["parameters_without_default"]))

    def test_query_expansion_finds_resampler_and_structural_filter_excludes_other_blocks(self):
        result = self.index.search(
            "重采样复数流",
            module="filter",
            input_type="complex",
            output_type="complex",
        )

        self.assertEqual(1, result["total"])
        self.assertEqual("rational_resampler_xxx", result["results"][0]["id"])
        self.assertIn("concept:rate.resample", result["results"][0]["matched"])

    def test_words_may_intervene_between_multilingual_alias_parts(self):
        result = self.index.search("读取复数 IQ 文件", output_type="complex")

        self.assertEqual("blocks_file_source", result["results"][0]["id"])
        self.assertIn("source.file", result["query"]["concepts"])
        self.assertEqual(["complex", "float"], self.index.describe("blocks_file_source")["outputs"][0]["dtype_options"])

    def test_snapshot_id_depends_on_content_not_creation_time(self):
        scanned = BlockScanner(BlockNormalizer(), self.enricher).scan([FIXTURES])
        rebuilt = BlockIndex.build(scanned, [FIXTURES], self.enricher)
        self.assertEqual(self.index.snapshot["snapshot_id"], rebuilt.snapshot["snapshot_id"])

    def test_index_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.json"
            self.index.save(path)
            loaded = BlockIndex.load(path, self.enricher)

        self.assertEqual(self.index.snapshot["snapshot_id"], loaded.snapshot["snapshot_id"])
        self.assertEqual("File Source", loaded.describe("blocks_file_source")["label"])

    def test_later_directory_overrides_duplicate_and_emits_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            override_dir = Path(directory)
            override = override_dir / "override.block.yml"
            document = yaml.safe_load((FIXTURES / "analog_fm_demod_cf.block.yml").read_text(encoding="utf-8"))
            document["label"] = "Custom FM Demod"
            override.write_text(yaml.safe_dump(document), encoding="utf-8")

            scanned = BlockScanner(BlockNormalizer(), self.enricher).scan([FIXTURES, override_dir])

        records = {record["id"]: record for record in scanned["records"]}
        self.assertEqual("Custom FM Demod", records["analog_fm_demod_cf"]["label"])
        self.assertEqual("duplicate_block_id", scanned["diagnostics"][0]["code"])


class BlockIndexFormatTests(unittest.TestCase):
    def test_saved_index_is_plain_json(self):
        enricher = SemanticEnricher.from_file(SEMANTICS)
        scanned = BlockScanner(BlockNormalizer(), enricher).scan([FIXTURES])
        index = BlockIndex.build(scanned, [FIXTURES], enricher)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.json"
            index.save(path)
            payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("gnu-radio-block-index/v1", payload["schema_version"])


if __name__ == "__main__":
    unittest.main()
