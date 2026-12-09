import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from labs_catalog import get_rubric
from labs_evaluator import EvaluationUnavailable, evaluate

ASSIGNMENT = "sql-joins"
RUBRIC_VERSION = "demo-v1"
VARIANT = "products-sales"
FILE_ID = "main-sql"
FILE_NAME = "Продажи.sql"
JOINED_COUNT = (
    "SELECT p.id, COUNT(s.id) AS sale_count\n"
    "FROM products p\n"
    "LEFT JOIN sales s ON s.product_id = p.id\n"
    "GROUP BY p.id"
)
CORRELATED_COUNT = (
    "SELECT p.id, (\n"
    "  SELECT COUNT(*) FROM sales s WHERE s.product_id = p.id\n"
    ") AS sale_count\n"
    "FROM products p;"
)


class SalesSqlRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.files_dir = Path(directory.name)

    def unexpected_request(self, request: httpx.Request) -> httpx.Response:
        self.fail(f"Static SQL path sent a model request to {request.url.path}")

    async def evaluate_sql(self, sql, *, version="v2", rubric=None, extra_sql=None, handler=None):
        (self.files_dir / FILE_ID).write_text(sql, encoding="utf-8")
        files = [{"fileId": FILE_ID, "fileName": FILE_NAME, "kind": "sql"}]
        (self.files_dir / "report").write_text("Отчёт по запросу продаж.", encoding="utf-8")
        files.append({"fileId": "report", "fileName": "Отчёт.txt", "kind": "report"})

        if extra_sql is not None:
            (self.files_dir / "another-sql").write_text(extra_sql, encoding="utf-8")
            files.append({"fileId": "another-sql", "fileName": "Дополнение.sql", "kind": "sql"})

        snapshot = rubric if rubric is not None else get_rubric(ASSIGNMENT, RUBRIC_VERSION, [VARIANT])
        run = {
            "assignmentId": ASSIGNMENT,
            "criteriaVersionId": snapshot["id"],
            "promptVersion": version,
            "rubric": snapshot,
        }
        state = {"variantId": VARIANT, "files": files}
        transport = httpx.MockTransport(handler or self.unexpected_request)
        async with httpx.AsyncClient(base_url="http://model.test", transport=transport) as client:
            return await evaluate(client, run, state, self.files_dir, lambda _stage: None)

    def assert_static_result(self, result, verdict, statuses, sql):
        self.assertEqual(result["verdict"], verdict)
        self.assertEqual(result["model"], "")
        self.assertEqual([item["id"] for item in result["criteria"]], ["keep-products", "count-sales"])
        self.assertEqual([item["status"] for item in result["criteria"]], statuses)
        for criterion in result["criteria"]:
            self.assertEqual(criterion["assessmentMethod"], "sql_structure")
            self.assertTrue(criterion["evidence"], criterion["id"])
            for item in criterion["evidence"]:
                self.assertEqual(item["fileId"], FILE_ID)
                self.assertEqual(item["fileName"], FILE_NAME)
                line = item["line"]
                self.assertGreaterEqual(line, 1)
                self.assertLessEqual(line, len(sql.splitlines()))
                self.assertTrue(item["excerpt"].strip())
                self.assertIn(item["excerpt"], sql.splitlines()[line - 1])

    async def test_joined_count_star_counts_null_extended_row(self):
        sql = "\n-- Продажи, включая товары без продаж.\n\n" + JOINED_COUNT.replace("COUNT(s.id)", "COUNT(*)") + ";"
        result = await self.evaluate_sql(sql)
        self.assert_static_result(result, "revise", ["passed", "failed"], sql)
        self.assertTrue(any(
            item["line"] == 4 and "COUNT(*)" in item["excerpt"]
            for item in result["criteria"][1]["evidence"]
        ))

    async def test_joined_and_correlated_counts_allow_zero_sales(self):
        for sql in (JOINED_COUNT + ";", CORRELATED_COUNT):
            with self.subTest(sql=sql):
                result = await self.evaluate_sql(sql)
                self.assert_static_result(result, "ready", ["passed", "passed"], sql)

    async def test_queries_outside_supported_structure_require_manual_review(self):
        cases = {
            "where": JOINED_COUNT.replace("GROUP BY", "WHERE p.id > 1\nGROUP BY") + ";",
            "having": JOINED_COUNT + "\nHAVING COUNT(s.id) > 0;",
            "limit": JOINED_COUNT + "\nLIMIT 1;",
            "extra statement": JOINED_COUNT + ";\nSELECT 1;",
            "quoted identifier": JOINED_COUNT.replace("products p", '"Products" p') + ";",
            "schema qualifier": JOINED_COUNT.replace("sales s", "archive.sales s") + ";",
            "scope shadowing": CORRELATED_COUNT.replace(
                "FROM sales s WHERE s.product_id = p.id",
                "FROM sales p WHERE p.product_id = p.id",
            ),
        }
        for name, sql in cases.items():
            with self.subTest(name=name):
                result = await self.evaluate_sql(sql)
                self.assertEqual(result["verdict"], "manual_review")
                self.assertEqual(result["model"], "")
                self.assertEqual([item["status"] for item in result["criteria"]], [
                    "manual_review", "manual_review",
                ])

    async def test_extra_sql_file_requires_manual_review(self):
        result = await self.evaluate_sql(JOINED_COUNT + ";", extra_sql=CORRELATED_COUNT)
        self.assertEqual(result["verdict"], "manual_review")
        self.assertEqual(result["model"], "")
        self.assertEqual([item["status"] for item in result["criteria"]], [
            "manual_review", "manual_review",
        ])

    async def test_v1_and_changed_rubrics_still_use_model(self):
        modified = get_rubric(ASSIGNMENT, RUBRIC_VERSION, [VARIANT])
        modified["variants"][VARIANT]["criteria"][1]["expected"] = "Учитывать только оплаченные продажи."
        custom = get_rubric(ASSIGNMENT, RUBRIC_VERSION, [VARIANT])
        custom.update(id="v-custom", approved=True)
        for version, rubric in (("v1", None), ("v2", modified), ("v2", custom)):
            with self.subTest(version=version, rubric_id=rubric["id"] if rubric else RUBRIC_VERSION):
                paths = []

                def unavailable(request: httpx.Request) -> httpx.Response:
                    paths.append(request.url.path)
                    raise httpx.ConnectError("model unavailable", request=request)

                with self.assertRaises(EvaluationUnavailable):
                    await self.evaluate_sql(JOINED_COUNT + ";", version=version, rubric=rubric, handler=unavailable)
                self.assertEqual(paths, ["/props"])


if __name__ == "__main__":
    unittest.main()
