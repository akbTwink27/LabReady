import asyncio
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from labs_evaluator import EvaluationUnavailable
from main import app


def sample_materials(count: int) -> tuple[dict, list[tuple]]:
    submissions = []
    files = []
    for index in range(count):
        report_key = f"report-{index}"
        sql_key = f"sql-{index}"
        submissions.append({
            "variantId": "clients-orders",
            "label": f"Студент {index + 1}",
            "fileKeys": [report_key, sql_key],
        })
        files.extend([
            (report_key, ("Отчёт.txt", f"Report {index}".encode())),
            (sql_key, ("Запросы.sql", f"SELECT {index};".encode())),
        ])
    return {
        "assignmentId": "sql-joins",
        "criteriaVersionId": "demo-v1",
        "submissions": submissions,
    }, files


async def create_run(client, key: str, manifest: dict, files: list[tuple]):
    return await client.post(
        "/api/labs/runs",
        data={"manifest": json.dumps(manifest)},
        files=files,
        headers={"Idempotency-Key": key},
    )


def mock_result(run: dict, state: dict) -> dict:
    criteria = run["rubric"]["variants"][state["variantId"]]["criteria"]
    return {
        "verdict": "ready",
        "message": "Все критерии выполнены.",
        "model": "Test evaluator",
        "criteria": [
            {
                "id": criterion["id"],
                "title": criterion["title"],
                "status": "passed",
                "explanation": "Тестовое подтверждение.",
                "recommendation": "",
                "evidence": [],
            }
            for criterion in criteria
        ],
    }


async def wait_finished(client, run_id: str) -> dict:
    async with asyncio.timeout(10):
        while True:
            response = await client.get(f"/api/labs/runs/{run_id}")
            response.raise_for_status()
            summary = response.json()
            if summary["counts"]["queued"] + summary["counts"]["running"] == 0:
                return summary
            await asyncio.sleep(0.01)


class RunsTest(unittest.IsolatedAsyncioTestCase):
    async def test_batch_resumes_at_submission_18_and_preserves_completed_results(self):
        started_18 = asyncio.Event()
        seen_after_restart = []

        async def first_process(_client, run, state, files_dir, set_stage):
            set_stage("grading")
            if state["index"] == 17:
                started_18.set()
                await asyncio.Event().wait()
            return mock_result(run, state)

        async def next_process(_client, run, state, files_dir, set_stage):
            seen_after_restart.append(state["index"])
            originals = {item["fileName"]: (files_dir / item["fileId"]).read_bytes() for item in state["files"]}
            self.assertEqual(originals["Отчёт.txt"], f"Report {state['index']}".encode())
            self.assertEqual(originals["Запросы.sql"], f"SELECT {state['index']};".encode())
            return mock_result(run, state)

        manifest, files = sample_materials(30)
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LABREADY_DATA_DIR": directory}):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                with patch("labs_evaluator.evaluate", new=first_process):
                    async with app.router.lifespan_context(app):
                        first, second = await asyncio.gather(
                            create_run(client, "batch", manifest, files),
                            create_run(client, "batch", manifest, files),
                        )
                        self.assertEqual(first.status_code, 202, first.text)
                        self.assertEqual(second.status_code, 202, second.text)
                        self.assertEqual(first.json(), second.json())
                        run = first.json()
                        run_id = run["runId"]
                        await asyncio.wait_for(started_18.wait(), timeout=10)
                        summary = (await client.get(f"/api/labs/runs/{run_id}")).json()
                        self.assertEqual(summary["counts"], {
                            "total": 30, "queued": 12, "running": 1, "completed": 17, "failed": 0,
                        })
                        run_dir = Path(directory) / "runs" / run_id
                        completed = {
                            result_path: result_path.read_bytes()
                            for accepted in run["submissions"][:17]
                            if (result_path := run_dir / accepted["submissionId"] / "result.json").is_file()
                        }
                        self.assertEqual(len(completed), 17)

                with patch("labs_evaluator.evaluate", new=next_process):
                    async with app.router.lifespan_context(app):
                        replay = await create_run(client, "batch", manifest, files)
                        self.assertEqual(replay.json(), run)
                        summary = await wait_finished(client, run_id)
                        self.assertEqual(summary["counts"]["completed"], 30)
                        self.assertEqual(seen_after_restart, list(range(17, 30)))
                        self.assertEqual(list((Path(directory) / "runs").iterdir()), [run_dir])
                        for path, content in completed.items():
                            self.assertEqual(path.read_bytes(), content)

    async def test_batch_validation_and_retry_of_only_one_failed_submission(self):
        failed_once = []

        async def flaky_process(_client, run, state, files_dir, _set_stage):
            if state["index"] == 0 and not failed_once:
                failed_once.append(True)
                raise EvaluationUnavailable("Модель недоступна.")
            return mock_result(run, state)

        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LABREADY_DATA_DIR": directory}):
            with patch("labs_evaluator.evaluate", new=flaky_process):
                async with app.router.lifespan_context(app):
                    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                        manifest, files = sample_materials(2)
                        manifest["submissions"][0]["variantId"] = "missing"
                        manifest["submissions"][1]["fileKeys"] = ["report-0", "sql-1"]
                        bad = await create_run(client, "same-key", manifest, files)
                        self.assertEqual(bad.status_code, 422)
                        issues = bad.json()["issues"]
                        self.assertEqual({issue["submissionIndex"] for issue in issues}, {0, 1, None})
                        self.assertEqual((await client.get("/api/labs/runs")).json(), {"runs": []})

                        manifest, files = sample_materials(2)
                        accepted = await create_run(client, "same-key", manifest, files)
                        self.assertEqual(accepted.status_code, 202, accepted.text)
                        run = accepted.json()
                        run_id = run["runId"]
                        summary = await wait_finished(client, run_id)
                        self.assertEqual(summary["counts"]["failed"], 1)
                        self.assertEqual(summary["counts"]["completed"], 1)
                        failed, sibling = summary["submissions"]
                        self.assertIsNone(failed["verdict"])
                        self.assertTrue(failed["error"]["retryable"])

                        submission = f"/api/labs/runs/{run_id}/submissions/{failed['submissionId']}"
                        first, second = await asyncio.gather(*(
                            client.post(f"{submission}/retry", headers={"Idempotency-Key": "retry-one"})
                            for _ in range(2)
                        ))
                        self.assertEqual(first.status_code, 202)
                        self.assertEqual(second.json(), first.json())
                        self.assertEqual(first.json()["attempt"], 2)

                        summary = await wait_finished(client, run_id)
                        self.assertEqual(summary["counts"]["completed"], 2)
                        self.assertEqual(summary["submissions"][1], sibling)
                        detail = (await client.get(submission)).json()
                        self.assertEqual((detail["verdict"], detail["attempt"]), ("ready", 2))

                        files[-1] = ("sql-1", ("Запросы.sql", b"SELECT 'changed';"))
                        conflict = await create_run(client, "same-key", manifest, files)
                        self.assertEqual(conflict.status_code, 409)


    async def test_unreadable_state_is_skipped_during_recovery(self):
        async def reliable_process(_client, run, state, files_dir, _set_stage):
            return mock_result(run, state)

        manifest, files = sample_materials(2)
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LABREADY_DATA_DIR": directory}):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                with patch("labs_evaluator.evaluate", new=reliable_process):
                    async with app.router.lifespan_context(app):
                        created = await create_run(client, "corruption", manifest, files)
                        self.assertEqual(created.status_code, 202, created.text)
                        run_id = created.json()["runId"]
                        summary = await wait_finished(client, run_id)
                        first, second = summary["submissions"]
                        damaged = Path(directory) / "runs" / run_id / first["submissionId"] / "state.json"
                        damaged.write_text("{", encoding="utf-8")

                with self.assertLogs("labs_runs", level="ERROR") as journal:
                    async with app.router.lifespan_context(app):
                        restored = await wait_finished(client, run_id)
                self.assertIn(first["submissionId"], journal.output[0])
                unreadable, preserved = restored["submissions"]
                self.assertEqual(unreadable["status"], "failed")
                self.assertEqual(unreadable["label"], first["label"])
                self.assertFalse(unreadable["error"]["retryable"])
                self.assertEqual(preserved, second)
                detail = await client.get(f"/api/labs/runs/{run_id}/submissions/{second['submissionId']}")
                self.assertEqual(detail.json()["verdict"], "ready")


if __name__ == "__main__":
    unittest.main()
