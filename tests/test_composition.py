from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.composition import CompositionValidator

from .support import catalog


class CompositionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.validator = CompositionValidator(catalog())

    def test_audio_pipeline_is_composable(self) -> None:
        pipeline = ["source.file.wav", "fragment.audio.conditioning", "sink.file.wav"]
        self.assertEqual([], self.validator.validate(pipeline))

    def test_audio_source_cannot_feed_baseband_receiver(self) -> None:
        pipeline = ["source.file.wav", "fragment.receiver.wbfm_audio", "sink.file.wav"]
        diagnostics = self.validator.validate(pipeline)
        self.assertIn("composition.contract_mismatch", [item.code for item in diagnostics])


if __name__ == "__main__":
    unittest.main()
