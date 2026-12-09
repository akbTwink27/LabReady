import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from labs_quality import InstructorLabel, build_report, load_labels


class QualityReportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run_id = str(uuid4())

    def label(self, verdict):
        return InstructorLabel(self.run_id, str(uuid4()), verdict)

    def saved(self, label, name, **data):
        directory = self.root / "runs" / label.run_id / label.submission_id
        directory.mkdir(parents=True, exist_ok=True)
        record = {"runId": label.run_id, "submissionId": label.submission_id, "attempt": 1, **data}
        (directory / f"{name}.json").write_text(json.dumps(record), encoding="utf-8")

    def result(self, label, verdict, **overrides):
        fields = {
            "verdict": verdict, "model": "Test evaluator", "criteriaVersionId": "demo-v1",
            "promptVersion": "v1", "variantId": "clients-orders", **overrides,
        }
        self.saved(label, "result", **fields)

    def test_denominator_includes_failures_pending_and_missing(self):
        ready, false_ready, false_revise, manual, failed, pending, missing, stale = [
            self.label(verdict) for verdict in (
                "ready", "revise", "ready", "ready", "ready", "ready", "ready", "ready"
            )
        ]
        for label, verdict in (
            (ready, "ready"), (false_ready, "ready"), (false_revise, "revise"), (manual, "manual_review")
        ):
            self.result(label, verdict)
        self.saved(ready, "state", status="completed", verdict="ready", variantId="clients-orders")
        self.saved(failed, "state", status="failed", attempt=2, error={"code": "model_unavailable"})
        self.result(failed, "ready")
        self.saved(pending, "state", status="running")
        self.saved(stale, "state", status="completed", attempt=2, verdict="ready", variantId="clients-orders")
        self.result(stale, "ready")

        report = build_report(self.root, [ready, false_ready, false_revise, manual, failed, pending, missing, stale])

        self.assertEqual(report["total"], 8)
        self.assertTrue(all(count == 1 for count in report["counts"].values()))
        self.assertEqual(report["agreementPercent"], 12.5)
        self.assertFalse(report["passed"])
        self.assertEqual(report["submissions"][4]["reason"], "model_unavailable")
        self.assertIsNone(report["submissions"][4]["labReadyVerdict"])
        self.assertEqual(report["submissions"][-1]["reason"], "result_does_not_match_current_state")
        self.assertEqual(report["configurations"], [{
            "model": "Test evaluator", "criteriaVersionId": "demo-v1", "promptVersion": "v1", "count": 4,
        }])

    def test_exact_threshold_and_exit_codes(self):
        labels = [self.label("ready") for _ in range(30)]
        for label in labels[:22]:
            self.result(label, "ready")
        path = self.root / "labels.json"
        path.write_text(json.dumps({"submissions": [
            {"runId": label.run_id, "submissionId": label.submission_id, "instructorVerdict": label.verdict}
            for label in labels
        ]}), encoding="utf-8-sig")
        count = self.run_cli(path)
        self.assertEqual(count.returncode, 1)
        report = json.loads(count.stdout)
        self.assertEqual(report["requiredMatches"], 23)
        self.assertEqual(report["counts"]["match"], 22)
        self.assertEqual(report["counts"]["missing"], 8)

        self.result(labels[22], "ready")
        count = self.run_cli(path)
        self.assertEqual(count.returncode, 0)
        self.assertEqual(json.loads(count.stdout)["agreementPercent"], 76.67)

        path.write_text('{"submissions":[]}', encoding="utf-8")
        count = self.run_cli(path)
        self.assertEqual(count.returncode, 2)
        self.assertEqual(count.stdout, "")

    def test_rejects_duplicate_labels_traversal_and_nonbinary_labels(self):
        path = self.root / "labels.json"
        valid = {"runId": self.run_id, "submissionId": str(uuid4()), "instructorVerdict": "ready"}
        for entries in (
            [valid, valid],
            [{**valid, "runId": "../../other"}],
            [{**valid, "instructorVerdict": "manual_review"}],
        ):
            with self.subTest(entries=entries):
                path.write_text(json.dumps({"submissions": entries}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_labels(path)

    def test_rejects_mismatched_identity_without_losing_denominator(self):
        label = self.label("ready")
        self.result(label, "ready", runId=str(uuid4()))
        report = build_report(self.root, [label])
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["counts"]["invalid_data"], 1)
        self.assertIsNone(report["submissions"][0]["labReadyVerdict"])

    def run_cli(self, path):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "labs_quality", str(path)],
            env={**os.environ, "LABREADY_DATA_DIR": str(self.root)},
            capture_output=True, encoding="utf-8", check=False,
        )


if __name__ == "__main__":
    unittest.main()
