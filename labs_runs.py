import json
import logging
import os
import shutil
from asyncio import Event, sleep
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from uuid import UUID, uuid4

from fastapi.concurrency import contextmanager_in_threadpool
from starlette.concurrency import run_in_threadpool

from labs_reports import export_report

logger = logging.getLogger(__name__)
CHUNK_BYTES = 1024 * 1024
VERDICTS = {"ready", "revise", "manual_review"}
CRITERION_STATUSES = {"passed", "failed", "manual_review"}


class RunNotFound(LookupError):
    pass


class RunConflict(Exception):
    pass


class InsufficientSpace(Exception):
    pass


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return data


def write_json(path: Path, data: dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_original(upload, destination: Path) -> str:
    digest = sha256()
    with destination.open("xb") as file:
        while chunk := upload.file.read(CHUNK_BYTES):
            digest.update(chunk)
            file.write(chunk)
        file.flush()
        os.fsync(file.fileno())
    return digest.hexdigest()


def validate_result(run: dict, state: dict, result: dict) -> None:
    expected_ids = {
        item["id"] for item in run["rubric"]["variants"][state["variantId"]]["criteria"]
    }
    criteria = result.get("criteria")
    if (
        result.get("verdict") not in VERDICTS
        or not isinstance(result.get("message"), str)
        or not isinstance(result.get("model"), str)
        or not isinstance(criteria, list)
        or len(criteria) != len(expected_ids)
    ):
        raise ValueError("Invalid submission result")

    actual_ids = set()
    for item in criteria:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or item.get("status") not in CRITERION_STATUSES
            or not isinstance(item.get("evidence"), list)
        ):
            raise ValueError("Invalid criterion result")
        actual_ids.add(item["id"])
    if actual_ids != expected_ids:
        raise ValueError("Unexpected criteria in submission result")


class RunStore:
    """Disk state is authoritative. The lock and queue belong to one Uvicorn process."""

    def __init__(self, data_dir: Path):
        self.directory = data_dir.resolve() / "runs"
        self.manuals = data_dir.resolve() / "manuals"
        self._lock = Lock()
        self._runs: dict[str, dict] = {}
        self._keys: dict[str, tuple[str, str]] = {}
        self._pending: deque[tuple[str, str]] = deque()
        self.work_available = Event()

    def recover(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for directory in self.directory.iterdir():
            if not directory.is_dir() or directory.is_symlink():
                continue
            if directory.name.startswith(".upload-"):
                if directory.resolve().parent == self.directory:
                    shutil.rmtree(directory)
                continue
            try:
                if str(UUID(directory.name)) != directory.name:
                    continue
                run = read_json(directory / "run.json")
                if run["runId"] != directory.name:
                    raise ValueError("Run ID does not match the directory")
                for submission_id in run["submissionIds"]:
                    if str(UUID(submission_id)) != submission_id:
                        raise ValueError("Invalid submission ID")
                key = run["idempotencyKey"]
                fingerprint = run["fingerprint"]
                for field in ("assignmentId", "assignmentTitle", "criteriaVersionId", "promptVersion", "createdAt"):
                    if not isinstance(run[field], str):
                        raise ValueError(f"Invalid {field}")
                self._runs[run["runId"]] = run
                self._keys[key] = fingerprint, run["runId"]
            except (OSError, ValueError, KeyError, TypeError):
                logger.exception("Could not load run from %s", directory)

        for run in sorted(self._runs.values(), key=lambda item: item["createdAt"]):
            for index, submission_id in enumerate(run["submissionIds"]):
                try:
                    state = self._read_state(run["runId"], submission_id)
                except (OSError, ValueError, KeyError, TypeError):
                    logger.exception("Could not read state for %s", submission_id)
                    self._quarantine(run, submission_id, index)
                    continue
                result = self._read_result(run, state)
                if result:
                    self._finish(run, state, result)
                elif not result and state["status"] in {"running", "completed"}:
                    self._set_state(state, "queued")
                if state["status"] == "queued":
                    self._pending.append((run["runId"], submission_id))

    async def submit(
        self, key: str, rubric: dict, prompt_version: str, submissions: list[dict],
        *, manual: dict | None = None, system_prompt: str | None = None,
        working_directory: str | None = None,
        preflight: Callable[[dict, Path], Awaitable[dict]] | None = None,
    ) -> dict:
        if manual is not None and (not system_prompt or preflight is None):
            raise ValueError("Manual grading requires a frozen prompt and context check.")
        staging = self._prepare(key, rubric, prompt_version, submissions, manual, system_prompt, working_directory)
        async with contextmanager_in_threadpool(staging) as (run, staged):
            if preflight is not None:
                # Replays of accepted runs must work even when the model is offline.
                existing = await run_in_threadpool(self._find_replay, run)
                if existing:
                    return existing
                run["contextBudget"] = await preflight(run, staged)
            return await run_in_threadpool(self._publish, run, staged)

    @contextmanager
    def _prepare(
        self, key: str, rubric: dict, prompt_version: str, submissions: list[dict],
        manual: dict | None, system_prompt: str | None, working_directory: str | None,
    ) -> Iterator[tuple[dict, Path]]:
        total_bytes = sum(
            upload.size for submission in submissions for upload, _kind in submission["files"]
        )
        if total_bytes > shutil.disk_usage(self.directory).free:
            raise InsufficientSpace()

        run_id = str(uuid4())
        run = {
            "runId": run_id,
            "assignmentId": rubric["assignmentId"],
            "assignmentTitle": rubric["assignmentTitle"],
            "criteriaVersionId": rubric["id"],
            "promptVersion": prompt_version,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "idempotencyKey": key,
            "rubric": rubric,
            "submissionIds": [],
            "submissionInputs": {},
        }
        if manual is not None:
            run.update(manualVersionId=manual["manualVersionId"], manual=manual, systemPrompt=system_prompt)
            run["assignmentTitle"] = f'{run["assignmentTitle"]} · {manual["fileName"]}'
        fingerprint_parts = []
        with TemporaryDirectory(dir=self.directory, prefix=".upload-") as directory:
            staged = Path(directory) / "run"
            staged.mkdir()

            for index, submission in enumerate(submissions):
                submission_id = str(uuid4())
                run["submissionIds"].append(submission_id)
                files_dir = staged / submission_id / "files"
                files_dir.mkdir(parents=True)

                files = []
                for upload, kind in submission["files"]:
                    file_id = str(uuid4())
                    files.append({
                        "fileId": file_id,
                        "fileName": upload.filename,
                        "sizeBytes": upload.size,
                        "kind": kind,
                        "sha256": save_original(upload, files_dir / file_id),
                    })
                state = {
                    "runId": run_id,
                    "submissionId": submission_id,
                    "index": index,
                    "variantId": submission["variantId"],
                    "variantTitle": rubric["variants"][submission["variantId"]]["title"],
                    "label": submission["label"],
                    "files": files,
                    "attempt": 1,
                    "status": "queued",
                    "stage": "queued",
                    "verdict": None,
                    "error": None,
                    "retryKeys": {},
                }
                run["submissionInputs"][submission_id] = {
                    key: state[key] for key in ("variantId", "variantTitle", "label")
                }
                write_json(files_dir.parent / "state.json", state)

                fingerprint_parts.append((
                    state["variantId"], state["label"],
                    sorted((item["fileName"], item["sha256"]) for item in files),
                ))

            identity = [run["assignmentId"], run["criteriaVersionId"], fingerprint_parts]
            if manual is not None:
                identity.append(run["manualVersionId"])
            if working_directory:
                run["workingDirectory"] = working_directory
                identity.append(working_directory.casefold())
            run["fingerprint"] = sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            yield run, staged

    def _publish(self, run: dict, staged: Path) -> dict:
        write_json(staged / "run.json", run)
        run_id = run["runId"]
        with self._lock:
            existing = self._replay(run)
            if existing:
                return existing

            staged.rename(self.directory / run_id)
            self._keys[run["idempotencyKey"]] = (run["fingerprint"], run_id)
            self._runs[run_id] = run
            self._pending.extend((run_id, sid) for sid in run["submissionIds"])
            return self._accepted(run)

    def _find_replay(self, run: dict) -> dict | None:
        with self._lock:
            return self._replay(run)

    def _replay(self, run: dict) -> dict | None:
        existing = self._keys.get(run["idempotencyKey"])
        if existing is None:
            return None
        fingerprint, previous_id = existing
        if fingerprint != run["fingerprint"]:
            raise RunConflict("Этот Idempotency-Key уже связан с другой сдачей или методичкой.")
        return self._accepted(self._runs[previous_id])

    @staticmethod
    def _manual_info(run: dict) -> dict:
        return {key: run[key] for key in ("manualVersionId", "contextBudget", "workingDirectory") if key in run}

    @staticmethod
    def _accepted(run: dict) -> dict:
        return {
            "runId": run["runId"],
            **RunStore._manual_info(run),
            "submissions": [
                {"submissionId": sid, "index": index}
                for index, sid in enumerate(run["submissionIds"])
            ],
        }

    def list_runs(self) -> list[dict]:
        with self._lock:
            ordered = sorted(self._runs.values(), key=lambda item: item["createdAt"], reverse=True)
            return [self._summary(run) for run in ordered]

    def get_run(self, run_id: str) -> dict:
        with self._lock:
            return self._summary(self._require_run(run_id), include_submissions=True)

    def get_submission(self, run_id: str, submission_id: str) -> dict:
        with self._lock:
            run = self._require_run(run_id)
            state = self._read_state(run_id, submission_id)
            result = self._read_result(run, state) if state["status"] == "completed" else None
            return {
                **(result or {}),
                **self._public_state(state),
                **self._public_run(run),
            }

    def retry(self, run_id: str, submission_id: str, key: str) -> dict:
        with self._lock:
            self._require_run(run_id)
            state = self._read_state(run_id, submission_id)
            attempt = state["retryKeys"].get(key)
            if attempt is None:
                if state["status"] != "failed" or not state["error"]["retryable"]:
                    raise RunConflict("Повтор доступен после технической ошибки.")
                attempt = state["attempt"] + 1
                state["retryKeys"][key] = attempt
                state["attempt"] = attempt
                self._set_state(state, "queued")
                self._pending.append((run_id, submission_id))
            return {"runId": run_id, "submissionId": submission_id, "attempt": attempt}

    def claim(self) -> tuple[dict, dict, Path] | None:
        with self._lock:
            if not self._pending:
                return None
            run_id, submission_id = self._pending[0]
            state = self._read_state(run_id, submission_id)
            self._set_state(state, "running", stage="extracting")
            self._pending.popleft()
            return self._runs[run_id], state, self.directory / run_id / submission_id / "files"

    def stage(self, run_id: str, submission_id: str, attempt: int, stage: str) -> None:
        if stage not in {"extracting", "grading"}:
            raise ValueError(f"Unknown evaluation stage {stage}")
        with self._lock:
            state = self._active(run_id, submission_id, attempt)
            if state is not None and state["stage"] != stage:
                self._set_state(state, "running", stage=stage)

    def complete(self, run: dict, state: dict, result: dict) -> None:
        with self._lock:
            active = self._active(run["runId"], state["submissionId"], state["attempt"])
            if active is None:
                return
            result = {
                **result,
                "runId": run["runId"],
                "submissionId": state["submissionId"],
                "variantId": state["variantId"],
                "criteriaVersionId": run["criteriaVersionId"],
                "promptVersion": run["promptVersion"],
                **self._manual_info(run),
                "attempt": state["attempt"],
            }
            validate_result(run, active, result)
            write_json(self._state_path(active).with_name("result.json"), result)
            self._finish(run, active, result)

    def _finish(self, run: dict, state: dict, result: dict) -> None:
        # A failed export must never discard a saved grade or repeat inference.
        before = (state.get("reportPath"), state.get("reportError"))
        if "manualVersionId" in run:
            try:
                state["reportPath"] = export_report(self.directory.parent, run, state, result)
                state.pop("reportError", None)
            except (OSError, ValueError, KeyError, TypeError):
                logger.exception("Could not export report for %s", state["submissionId"])
                state.pop("reportPath", None)
                state["reportError"] = "Не удалось записать файл проверки. Повтор при следующем запуске сервера."
        after = (state.get("reportPath"), state.get("reportError"))
        if state["status"] != "completed" or before != after:
            self._set_state(state, "completed", verdict=result["verdict"])

    def fail(self, run_id: str, submission_id: str, attempt: int, error: dict) -> None:
        with self._lock:
            active = self._active(run_id, submission_id, attempt)
            if active is None:
                return
            result = self._read_result(self._runs[run_id], active)
            if result is not None:
                self._finish(self._runs[run_id], active, result)
            else:
                self._set_state(active, "failed", error=error)

    def _require_run(self, run_id: str) -> dict:
        run = self._runs.get(run_id)
        if run is None:
            raise RunNotFound()
        return run

    def _read_state(self, run_id: str, submission_id: str) -> dict:
        if submission_id not in self._runs[run_id]["submissionIds"]:
            raise RunNotFound()
        state = read_json(self.directory / run_id / submission_id / "state.json")
        if (
            state["runId"] != run_id or state["submissionId"] != submission_id
            or state["status"] not in {"queued", "running", "completed", "failed"}
            or not isinstance(state["attempt"], int) or state["attempt"] < 1
            or not isinstance(state["index"], int)
            or not isinstance(state["variantId"], str)
            or not isinstance(state["files"], list)
            or not isinstance(state["retryKeys"], dict)
        ):
            raise ValueError(f"Invalid state for {submission_id}")
        return state

    def _quarantine(self, run: dict, submission_id: str, index: int) -> None:
        state = {
            "runId": run["runId"], "submissionId": submission_id, "index": index,
            "variantId": "", "variantTitle": "Вариант недоступен", "label": None,
            "files": [], "attempt": 1, "retryKeys": {},
            **run.get("submissionInputs", {}).get(submission_id, {}),
        }
        self._state_path(state).parent.mkdir(exist_ok=True)
        self._set_state(state, "failed", error={
            "code": "storage_corrupt",
            "message": "Сохранённое состояние сдачи повреждено. Создайте новую проверку.",
            "retryable": False,
        })

    def _state_path(self, state: dict) -> Path:
        return self.directory / state["runId"] / state["submissionId"] / "state.json"

    def _set_state(
        self, state: dict, status: str, *, stage: str | None = None,
        verdict: str | None = None, error: dict | None = None,
    ) -> None:
        state.update(status=status, stage=stage or status, verdict=verdict, error=error)
        write_json(self._state_path(state), state)

    def _active(self, run_id: str, submission_id: str, attempt: int) -> dict | None:
        state = self._read_state(run_id, submission_id)
        if state["status"] == "running" and state["attempt"] == attempt:
            return state
        return None

    def _read_result(self, run: dict, state: dict) -> dict | None:
        try:
            result = read_json(self._state_path(state).with_name("result.json"))
            for key in ("runId", "submissionId", "variantId", "attempt"):
                if result[key] != state[key]:
                    return None
            for key in ("criteriaVersionId", "promptVersion"):
                if result[key] != run[key]:
                    return None
            if result.get("manualVersionId") != run.get("manualVersionId"):
                return None
            validate_result(run, state, result)
            return result
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            logger.exception("Could not read result for %s", state["submissionId"])
            return None

    @staticmethod
    def _public_run(run: dict) -> dict:
        public = {
            key: run[key] for key in (
                "runId", "assignmentId", "assignmentTitle", "criteriaVersionId", "createdAt"
            )
        }
        return {**public, **RunStore._manual_info(run)}

    @staticmethod
    def _public_state(state: dict) -> dict:
        public = {key: value for key, value in state.items() if key != "retryKeys"}
        public["files"] = [
            {key: value for key, value in file.items() if key != "sha256"} for file in state["files"]
        ]
        return public

    def _summary(self, run: dict, *, include_submissions: bool = False) -> dict:
        states = [self._read_state(run["runId"], sid) for sid in run["submissionIds"]]
        counts = {"total": len(states), "queued": 0, "running": 0, "completed": 0, "failed": 0}
        for state in states:
            counts[state["status"]] += 1
        summary = {**self._public_run(run), "counts": counts}
        if include_submissions:
            summary["submissions"] = [self._public_state(state) for state in states]
        return summary


async def process_queue(store: RunStore, client, evaluate, unavailable_error) -> None:
    while True:
        await store.work_available.wait()
        store.work_available.clear()

        while True:
            try:
                claimed = await run_in_threadpool(store.claim)
            except OSError:
                logger.exception("Could not record claim for queued submission")
                await sleep(2)
                continue
            if claimed is None:
                break

            run, state, files_dir = claimed
            run_id, submission_id, attempt = run["runId"], state["submissionId"], state["attempt"]

            def set_stage(stage: str) -> None:
                store.stage(run_id, submission_id, attempt, stage)

            try:
                result = await evaluate(client, run, state, files_dir, set_stage)
                await run_in_threadpool(store.complete, run, state, result)
                continue
            except unavailable_error as exc:
                error = {"code": "model_unavailable", "message": str(exc), "retryable": True}
            except OSError:
                logger.exception("Could not write result for %s", submission_id)
                error = {
                    "code": "storage_error", "message": "Не удалось сохранить результат.",
                    "retryable": True,
                }
            except Exception:
                logger.exception("Could not evaluate %s", submission_id)
                error = {
                    "code": "evaluation_error", "message": "Не удалось обработать сдачу.",
                    "retryable": True,
                }
            try:
                await run_in_threadpool(store.fail, run_id, submission_id, attempt, error)
            except OSError:
                logger.exception("Could not save error for %s", submission_id)
