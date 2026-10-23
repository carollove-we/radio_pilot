from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gnu_radio_flowgraph_ir.current import write_pointer
from gnu_radio_review.evidence import EvidenceError, EvidenceReader, digest, encoded
from gnu_radio_review.reads import load_item, read_item
from gnu_radio_review.sources import fetch_source, source_evidence
from gnu_radio_review.task_spec import TaskSpecStore
from tests.review_evidence import read_all


class ReadReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / TaskSpecStore.task_id_for_session("planner")
        self.spec = TaskSpecStore().record(
            self.state, "planner", [{"message_id": "original", "text": "request"}], []
        )
        self.block = {
            "id": "blocks_add_xx",
            "parameters": [{"id": "num_inputs"}],
            "source": "complete block",
        }

    def reader(self, **extra):
        return EvidenceReader(
            self.state,
            "experiment",
            {"block_descriptions": [self.block], **extra},
            self.spec,
        )

    def test_cross_tool_overlap_independent_session_and_explicit_reread(self):
        reader = self.reader()
        first = reader.read("reviewer-A", "dsp-reviewer")
        reused = read_item(self.state, "reviewer-A", "dsp-reviewer", self.block)
        self.assertTrue(reused["unchanged"])
        self.assertEqual(first["context_id"], reused["reference"]["context_id"])
        self.assertEqual(
            self.block,
            read_item(
                self.state, "reviewer-A", "dsp-reviewer", self.block, reread=True
            )["content"],
        )
        independent = read_item(self.state, "reviewer-B", "dsp-reviewer", self.block)
        self.assertEqual(self.block, independent["content"])
        self.assertNotIn("evidence_receipt", independent)
        with self.assertRaises(EvidenceError):
            reader.approve("reviewer-B", first["evidence_receipt"])
        self.assertTrue(reader.read("reviewer-B", "dsp-reviewer")["complete"])
        changed = copy.deepcopy(self.block)
        changed["source"] += " revised"
        self.assertNotIn(
            "unchanged", read_item(self.state, "reviewer-A", "dsp-reviewer", changed)
        )
        self.assertTrue(reader.read("reviewer-A", "dsp-reviewer")["unchanged"])
        self.assertIsNotNone(
            reader.read("reviewer-A", "dsp-reviewer", reread=True)["content"]
        )

    def test_incomplete_object_never_counts_as_complete_and_chunks_can_restart(self):
        value = {"source": '汉字\\"\n' * 30000}
        a = read_item(self.state, "A", "dsp-reviewer", value)
        self.assertFalse(a["complete"])
        self.assertLess(len(encoded(a)), 51200)
        with self.assertRaises(EvidenceError):
            read_item(self.state, "B", "dsp-reviewer", value, cursor=a["next_cursor"])
        chunks = [a["content"]]
        while not a["complete"]:
            a = read_item(
                self.state, "A", "dsp-reviewer", value, cursor=a["next_cursor"]
            )
            chunks.append(a["content"])
        self.assertEqual(value, json.loads("".join(chunks)))
        self.assertTrue(read_item(self.state, "A", "dsp-reviewer", value)["unchanged"])
        self.assertEqual(
            0,
            read_item(self.state, "A", "dsp-reviewer", value, reread=True)[
                "start_byte"
            ],
        )

    def test_partial_context_cannot_hide_block_evidence_or_issue_receipt(self):
        self.block["source"] = "x" * 90000
        reader = self.reader()
        first = reader.read("reviewer", "dsp-reviewer")
        self.assertFalse(first["complete"])
        self.assertNotIn("evidence_receipt", first)
        actual = read_item(self.state, "reviewer", "dsp-reviewer", self.block)
        self.assertNotIn("unchanged", actual)
        with self.assertRaises(EvidenceError):
            reader.approve("reviewer", "invented")
        read_all(reader, "reviewer")
        self.assertTrue(
            read_item(self.state, "reviewer", "dsp-reviewer", self.block)["unchanged"]
        )

    def test_external_source_reuse_version_integrity_and_stage_isolation(self):
        before_sources = self.reader()
        old_receipt = before_sources.read("before-source", "dsp-reviewer")[
            "evidence_receipt"
        ]
        calls = []

        def handle(request):
            calls.append(str(request.url))
            return httpx.Response(
                200,
                content=b"int work() { return 4; }",
                headers={"content-type": "text/plain"},
                request=request,
            )

        client = httpx.Client(transport=httpx.MockTransport(handle))
        with patch("gnu_radio_review.sources.httpx.Client", return_value=client):
            first = fetch_source(
                self.state,
                "original",
                "https://raw.githubusercontent.com/gnuradio/gnuradio/v3.10.9.2/gr-blocks/lib/add_impl.cc",
            )
        with self.assertRaises(EvidenceError):
            self.reader().approve("before-source", old_receipt)
        self.assertTrue(first["integrity"]["source_complete"])
        self.assertEqual("v3.10.9.2", first["version"])
        self.assertEqual(
            first,
            fetch_source(self.state, "experiment", first["source_url"] + "#lines"),
        )
        self.assertEqual(1, len(calls))
        old = self.reader()
        receipt = old.read("reviewer", "dsp-reviewer")["evidence_receipt"]
        self.assertTrue(
            read_item(self.state, "reviewer", "dsp-reviewer", first)["unchanged"]
        )
        original_version = digest(source_evidence(self.state, "original"))
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, content=b"int work() { return 5; }", request=r
                )
            )
        )
        with patch("gnu_radio_review.sources.httpx.Client", return_value=client):
            revised = fetch_source(
                self.state, "experiment", first["source_url"], refresh=True
            )
        self.assertNotEqual(first["sha256"], revised["sha256"])
        self.assertEqual(
            original_version, digest(source_evidence(self.state, "original"))
        )
        current = self.reader()
        with self.assertRaises(EvidenceError):
            current.approve("reviewer", receipt)
        self.assertEqual(first, load_item(self.state, "evidence-" + digest(first)))
        write_pointer(
            self.state
            / "review-evidence/objects"
            / ("evidence-" + digest(first) + ".json"),
            revised,
        )
        with self.assertRaisesRegex(ValueError, "content changed"):
            load_item(self.state, "evidence-" + digest(first))

    def test_html_is_not_complete_source_and_failed_fetch_is_not_persisted(self):
        url = "https://example.org/src.cc"
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    content=b"<html>directory</html>",
                    headers={"content-type": "text/html"},
                    request=r,
                )
            )
        )
        with patch("gnu_radio_review.sources.httpx.Client", return_value=client):
            self.assertFalse(
                fetch_source(self.state, "original", url)["integrity"][
                    "source_complete"
                ]
            )
        before = (self.state / "review-evidence/sources.json").read_bytes()
        client = httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(404, request=r))
        )
        with (
            patch("gnu_radio_review.sources.httpx.Client", return_value=client),
            self.assertRaises(ValueError),
        ):
            fetch_source(self.state, "original", url, refresh=True)
        self.assertEqual(
            before, (self.state / "review-evidence/sources.json").read_bytes()
        )
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    206,
                    content=b"partial source",
                    headers={"content-range": "bytes 0-13/100"},
                    request=r,
                )
            )
        )
        with (
            patch("gnu_radio_review.sources.httpx.Client", return_value=client),
            self.assertRaisesRegex(ValueError, "partial"),
        ):
            fetch_source(self.state, "original", url, refresh=True)
        self.assertEqual(
            before, (self.state / "review-evidence/sources.json").read_bytes()
        )

    def test_immutable_report_overlap_does_not_modify_business_or_environment(self):
        report = {
            "report_id": "verified-report",
            "outcome": "passed",
            "metrics": {"samples": 1024},
        }
        business = self.state / "simulation-report.json"
        environment = self.state / "environment.json"
        write_pointer(business, report)
        write_pointer(
            environment,
            {"captured_at": "unchanged", "snapshot_id": "environment-current"},
        )
        paths = [business, environment]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
        self.reader(execution_evidence={"simulation": report}).read(
            "reviewer", "dsp-reviewer"
        )
        result = read_item(self.state, "reviewer", "dsp-reviewer", report)
        self.assertTrue(result["unchanged"])
        self.assertEqual(
            report,
            read_item(self.state, "reviewer", "dsp-reviewer", report, reread=True)[
                "content"
            ],
        )
        self.assertEqual(
            before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
        )

    def test_report_get_revalidates_before_considering_same_session_coverage(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from gnu_radio_compile.cli import main

        report = {
            "task_id": self.state.name,
            "report_id": "compile-verified",
            "outcome": "compiled",
        }
        args = [
            "get",
            "--state-dir",
            str(self.state),
            "--task-id",
            self.state.name,
            "--reader-session",
            "planner",
            "--reader-agent",
            "gnu-radio-block-planner",
        ]
        with patch("gnu_radio_compile.cli.GrcCompiler") as compiler:
            compiler.return_value.get.side_effect = [
                report,
                report,
                ValueError("compile log was modified"),
            ]
            for repeated in (False, True):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(0, main(args))
                self.assertEqual(
                    repeated, json.loads(output.getvalue()).get("unchanged", False)
                )
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, main(args))
            self.assertEqual(3, compiler.return_value.get.call_count)

    def test_fetch_returns_exact_updated_context_reference_without_issuing_receipt(
        self,
    ):
        import hashlib
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace

        from gnu_radio_review.evidence import main

        session = "source-reviewer"
        folder = (
            self.state
            / "review-evidence"
            / hashlib.sha256(session.encode()).hexdigest()
        )
        write_pointer(folder / "original.json", {"stage": "original_review"})
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    content=b"int work() { return 4; }",
                    headers={"content-type": "text/plain"},
                    request=r,
                )
            )
        )
        output = io.StringIO()
        with (
            patch("gnu_radio_review.sources.httpx.Client", return_value=client),
            patch(
                "gnu_radio_review.reader.page_reader",
                return_value=SimpleNamespace(context_id="a" * 64),
            ),
            redirect_stdout(output),
        ):
            code = main(
                [
                    "--state-dir",
                    str(self.state),
                    "--session-id",
                    session,
                    "--agent",
                    "dsp-reviewer",
                    "--source-url",
                    "https://example.org/v1/work.cc",
                ]
            )
        self.assertEqual(0, code)
        result = json.loads(output.getvalue())
        self.assertEqual(
            {"task_id": self.state.name, "context_id": "a" * 64},
            result["context_update"]["read_with"],
        )
        self.assertNotIn("evidence_receipt", result)
        self.assertTrue(result["complete"])

    def test_complete_source_members_cover_new_aggregate_only_in_own_session(self):
        sources = [
            {
                "source_url": f"https://example.org/{n}.cc",
                "source": chr(65 + n) * 25000,
                "sha256": str(n),
                "integrity": {"source_complete": True},
            }
            for n in range(3)
        ]
        # Each complete response was actually delivered in A; storing global
        # objects alone must never cover B's independent reading.
        for source in sources:
            self.assertTrue(
                read_item(self.state, "A", "dsp-reviewer", source)["complete"]
            )
        reader = self.reader(external_evidence=sources)
        a = reader.read("A", "dsp-reviewer")
        self.assertTrue(a["complete"])
        self.assertEqual([], a["required_artifacts"])
        self.assertEqual(3, len(a["reused_artifacts"][0]["members"]))
        b = reader.read("B", "dsp-reviewer")
        self.assertFalse(b["complete"])
        self.assertNotIn("evidence_receipt", b)
        with self.assertRaises(EvidenceError):
            reader.approve("B", a["evidence_receipt"])
        fresh = reader.read("A", "dsp-reviewer", reread=True)
        self.assertTrue(fresh["required_artifacts"])

    def test_planner_report_summary_does_not_cover_full_report(self):
        from gnu_radio_review.reads import read_report

        report = {
            "report_id": "full-report",
            "outcome": "passed",
            "prediction_checks": [
                {"passed": True, "prediction": {"source": "full derivation"}}
            ],
        }
        summary = read_report(self.state, "planner", "gnu-radio-block-planner", report)
        self.assertEqual("summary", summary["content"]["view"])
        identity = summary["content"]["full_report_ref"]["artifact_id"]
        full = read_item(
            self.state,
            "planner",
            "gnu-radio-block-planner",
            load_item(self.state, identity),
        )
        self.assertNotIn("unchanged", full)
        self.assertEqual(report, full["content"])
        self.assertTrue(
            read_report(self.state, "planner", "gnu-radio-block-planner", report)[
                "unchanged"
            ]
        )
