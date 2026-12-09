import os
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from labs_catalog import editor_router, get_catalog, get_rubric


class CriteriaEditorTests(IsolatedAsyncioTestCase):
    async def test_publish_keeps_previous_rules_and_hides_answer_key(self):
        app = FastAPI()
        app.include_router(editor_router)
        with TemporaryDirectory() as data, patch.dict(os.environ, {"LABREADY_DATA_DIR": data}):
            before = get_rubric("sql-joins", "demo-v1", ["clients-orders"])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                created = await client.post(
                    "/api/labs/assignments/sql-joins/drafts",
                    files={"manual": ("example.txt", "Требования к работе".encode())},
                )
                self.assertEqual(created.status_code, 201, created.text)
                draft = created.json()
                self.assertTrue(draft["excerpts"])
                url = f"/api/labs/drafts/{draft['id']}"
                draft["rubric"]["title"] = "Уточнённые критерии"
                rubric = draft["rubric"]
                rubric["variants"]["clients-orders"]["criteria"][0]["passingScore"] = 5

                saved = await client.put(url, json={"revision": 1, "rubric": rubric})
                self.assertEqual(saved.status_code, 200, saved.text)
                conflict = await client.put(url, json={"revision": 1, "rubric": rubric})
                self.assertEqual(conflict.status_code, 409)
                approved = await client.post(f"{url}/approve", json={"revision": 2})
                self.assertEqual(approved.status_code, 200, approved.text)
                version = approved.json()["published"]["id"]

            self.assertEqual(get_rubric("sql-joins", "demo-v1", ["clients-orders"]), before)
            after = get_rubric("sql-joins", version, ["clients-orders"])
            self.assertEqual(after["variants"]["clients-orders"]["criteria"][0]["passingScore"], 5)
            public = get_catalog()[0]["criteriaVersions"]
            self.assertFalse(public[0]["approved"])
            self.assertTrue(public[-1]["approved"])
            published_criterion = public[-1]["variants"]["clients-orders"][0]
            self.assertNotIn("accepted", published_criterion)
            self.assertNotIn("expected", published_criterion)
