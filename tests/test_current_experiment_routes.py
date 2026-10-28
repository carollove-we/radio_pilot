import contextlib
import copy
import io
import tempfile
import unittest
from pathlib import Path

from gnu_radio_artifact_schema import validate_dsp_experiment
from gnu_radio_dsp_experiment.cli import main as experiment_cli
from gnu_radio_review.reader import load_reader

from .test_complete_experiment import complete_fixture
from .test_simulation import _installed_grc


@unittest.skipUnless(_installed_grc(), "requires installed GNU Radio")
class CurrentExperimentRouteTests(unittest.TestCase):
    def test_only_complete_v3_documents_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            workflow, document = complete_fixture(Path(folder))
            validate_dsp_experiment(document)
            for version in ("v1", "v2"):
                with self.subTest(version=version):
                    old = copy.deepcopy(document)
                    old["schema_version"] = "dsp-experiment/" + version
                    with self.assertRaises(ValueError):
                        validate_dsp_experiment(old)
            with self.assertRaisesRegex(ValueError, "scope"):
                load_reader(
                    workflow.state_dir,
                    "core",
                    workflow.block_index,
                    workflow.environment,
                )

    def test_removed_core_action_is_rejected_at_the_cli_boundary(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as raised,
        ):
            experiment_cli(
                [
                    "core-submit",
                    "--state-dir",
                    "/tmp/unused",
                    "--task-id",
                    "task-1234567890abcdef",
                ]
            )
        self.assertEqual(2, raised.exception.code)
