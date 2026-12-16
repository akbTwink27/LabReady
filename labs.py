import errno
import json
import os
import shutil
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import ExitStack, aclosing, asynccontextmanager
from functools import partial
from hashlib import file_digest, sha256
from pathlib import PurePath
from tempfile import gettempdir
from typing import Annotated, Literal
from uuid import UUID, uuid4

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import contextmanager_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from labs_catalog import MANUAL_PROMPT_VERSION, MAX_MANUAL_BYTES, PROMPT_VERSION, get_catalog, get_rubric
from labs_evaluator import ContextOverflow, EvaluationUnavailable, check_context, manual_system_prompt
from labs_manuals import (
    MANUAL_ASSIGNMENT, MANUAL_CRITERIA, MANUAL_EXTENSIONS, MANUAL_TITLE, WORK_EXTENSIONS,
    list_manuals, load_manual, manual_rubric, save_manual,
)
from labs_runs import InsufficientSpace, RunConflict, RunNotFound
from labs_windows import (
    choose_path, input_errors, local_form, local_path, open_upload, prepare_output, preview, require_windows,
)

router = APIRouter(prefix="/api/labs")
FIXTURES_ENABLED = os.getenv("LABREADY_DEV_FIXTURES") == "1"
MAX_SUBMISSIONS = 30
MAX_FILES = 4
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MAX_FIXTURE_RUNS = 256

UPLOAD_TYPES = [
    {"id": "report", "label": "Отчёт", "extensions": [".pdf", ".docx", ".txt"], "required": True},
    {"id": "sql", "label": "SQL-код", "extensions": [".sql"], "required": True},
]
EXTENSION_TYPES = {
    extension: upload_type["id"]
    for upload_type in UPLOAD_TYPES
    for extension in upload_type["extensions"]
}
FIXTURE_MESSAGES = {
    "ready": "Все обязательные критерии выполнены.",
    "revise": "Проверьте, что запрос сохраняет строки, для которых нет совпадений во второй таблице.",
    "manual_review": "Нужны дополнительные пояснения к результату выполнения запроса.",
}
FIXTURE_RUNS: OrderedDict[str, tuple[str, dict[str, str]]] = OrderedDict()

Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]
WindowsPath = Annotated[str, Field(min_length=1, max_length=1024)]
VariantName = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$",
)]


class SubmissionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: VariantName = Field(alias="variantId")
    file_keys: list[Identifier] = Field(alias="fileKeys", max_length=MAX_SUBMISSIONS * MAX_FILES)
    label: str | None = Field(default=None, max_length=120)


class RunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignment_id: Identifier = Field(alias="assignmentId")
    criteria_version_id: Identifier = Field(alias="criteriaVersionId")
    manual_version_id: UUID | None = Field(default=None, alias="manualVersionId")
    working_directory: WindowsPath | None = Field(default=None, alias="workingDirectory")
    local_files: dict[Identifier, WindowsPath] = Field(
        default_factory=dict, alias="localFiles", max_length=MAX_SUBMISSIONS * MAX_FILES,
    )
    submissions: list[SubmissionManifest] = Field(min_length=1, max_length=MAX_SUBMISSIONS)


def request_limit(max_submissions: int) -> int:
    return max_submissions * MAX_FILES * MAX_FILE_BYTES + 512 * 1024


@router.get("/assignments")
def assignments(request: Request) -> dict:
    max_submissions = 1 if FIXTURES_ENABLED else MAX_SUBMISSIONS
    catalog = get_catalog()
    extra = {}
    if not FIXTURES_ENABLED:
        versions = list_manuals(request.app.state.run_store.manuals)
        for assignment in catalog:
            assignment["manualVersions"] = [v for v in versions if v["assignmentId"] == assignment["id"]]
        extra = {
            "windowsPaths": os.name == "nt",
            "manualAssignment": {
                "id": MANUAL_ASSIGNMENT, "title": MANUAL_TITLE, "criteriaVersionId": MANUAL_CRITERIA,
                "manualVersions": [v for v in versions if v["assignmentId"] == MANUAL_ASSIGNMENT],
                "workExtensions": WORK_EXTENSIONS,
            },
            "manualUpload": {"extensions": MANUAL_EXTENSIONS, "maxFileBytes": MAX_MANUAL_BYTES},
        }
    return {
        "assignments": catalog,
        **extra,
        "upload": {
            "maxFiles": MAX_FILES,
            "maxFileBytes": MAX_FILE_BYTES,
            "maxSubmissions": max_submissions,
            "maxRequestBytes": request_limit(max_submissions),
            "types": UPLOAD_TYPES,
        },
        "fixturesEnabled": FIXTURES_ENABLED,
        "runsEnabled": not FIXTURES_ENABLED,
    }


class InvalidSubmission(Exception):
    def __init__(self, detail: str, issues: list[dict], status_code: int = 422):
        self.detail = detail
        self.issues = issues
        self.status_code = status_code

    def as_response(self) -> JSONResponse:
        return JSONResponse(
            {"detail": self.detail, "code": "invalid_submission", "issues": self.issues},
            status_code=self.status_code,
        )


def issue(message: str, submission_index: int | None = None, file_key: str | None = None) -> dict:
    return {"submissionIndex": submission_index, "fileKey": file_key, "message": message}


class UploadTooLarge(MultiPartException):
    pass


def insufficient_space() -> HTTPException:
    return HTTPException(507, "Недостаточно места для загрузки работ.")


def disk_is_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in {39, 112}


async def limited_body(request: Request, limit: int, free_bytes: int) -> AsyncIterator[bytes]:
    size = 0
    async with aclosing(request.stream()) as stream:
        async for chunk in stream:
            size += len(chunk)
            if size > limit:
                raise UploadTooLarge("Слишком большой объём загрузки.")
            if size > free_bytes:
                raise insufficient_space()
            yield chunk


@asynccontextmanager
async def upload_form(
    request: Request,
    *,
    max_bytes: int | None = None,
    max_files: int | None = None,
    max_fields: int = 1,
) -> AsyncIterator[FormData]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        raise HTTPException(415, "Ожидается загрузка файлов в формате multipart/form-data.")

    max_submissions = 1 if FIXTURES_ENABLED else MAX_SUBMISSIONS
    limit = max_bytes if max_bytes is not None else request_limit(max_submissions)
    if max_files is None:
        max_files = max_submissions * MAX_FILES
    free_bytes = shutil.disk_usage(gettempdir()).free
    length = request.headers.get("content-length", "")
    if length.isascii() and len(length) <= 20 and length.isdecimal():
        size = int(length)
        if size > limit:
            raise HTTPException(413, "Слишком большой объём загрузки.")
        if size > free_bytes:
            raise insufficient_space()

    async with aclosing(limited_body(request, limit, free_bytes)) as body:
        try:
            form = await MultiPartParser(
                request.headers, body, max_files=max_files, max_fields=max_fields,
                max_part_size=MAX_MANIFEST_BYTES,
            ).parse()
        except UploadTooLarge as exc:
            raise HTTPException(413, exc.message) from exc
        except MultiPartException as exc:
            raise HTTPException(400, "Не удалось прочитать данные загрузки.") from exc
        except OSError as exc:
            if disk_is_full(exc):
                raise insufficient_space() from exc
            raise

    try:
        yield form
    finally:
        with CancelScope(shield=True):
            await form.close()


class PathInput(BaseModel):
    path: WindowsPath


if not FIXTURES_ENABLED:
    @router.post("/local/choose")
    def choose_windows_path(request: Request, kind: Literal["file", "folder"]) -> dict:
        require_windows(request)
        return choose_path(kind)

    @router.post("/local/preview")
    def preview_windows_works(request: Request, source: PathInput) -> dict:
        require_windows(request)
        return preview(source.path, WORK_EXTENSIONS, MAX_SUBMISSIONS, MAX_FILES)

    @router.post("/local/manual", status_code=201)
    def upload_windows_manual(request: Request, source: PathInput) -> dict:
        require_windows(request)
        with ExitStack() as stack, input_errors():
            upload = open_upload(stack, local_path(source.path), MANUAL_EXTENSIONS, MAX_MANUAL_BYTES)
            return save_manual(request.app.state.run_store.manuals, MANUAL_ASSIGNMENT, MANUAL_CRITERIA, upload)


@router.post("/assignments/{assignment_id}/manuals", status_code=201)
async def upload_manual(assignment_id: str, request: Request) -> dict:
    if FIXTURES_ENABLED:
        raise HTTPException(409, "Загрузка методичек доступна в обычном режиме.")
    async with upload_form(
        request, max_bytes=MAX_MANUAL_BYTES + 64 * 1024, max_files=1, max_fields=1,
    ) as form:
        upload = form.get("manual")
        if (not isinstance(upload, UploadFile) or len(form.getlist("manual")) != 1
                or set(form) - {"manual", "criteriaVersionId"}):
            raise HTTPException(422, "Добавьте файл методички в поле manual.")
        version = form.get("criteriaVersionId")
        if assignment_id == MANUAL_ASSIGNMENT:
            version = version if version is not None else MANUAL_CRITERIA
            if version != MANUAL_CRITERIA:
                raise HTTPException(422, "Выберите версию критериев проверки по методичке.")
        else:
            if version is None:
                assignment = next((item for item in get_catalog() if item["id"] == assignment_id), None)
                if assignment is None:
                    raise HTTPException(404, "Лабораторная не найдена.")
                version = assignment["criteriaVersions"][-1]["id"]
            get_rubric(assignment_id, version, [])
        try:
            return await run_in_threadpool(
                save_manual, request.app.state.run_store.manuals, assignment_id, version, upload,
            )
        except OSError as exc:
            if disk_is_full(exc):
                raise insufficient_space() from exc
            raise


def read_manifest(form: FormData) -> RunManifest:
    manifests = form.getlist("manifest")
    if len(manifests) != 1 or not isinstance(manifests[0], str):
        raise HTTPException(422, "Добавьте описание сдачи.")
    try:
        return RunManifest.model_validate_json(manifests[0])
    except ValidationError as exc:
        issues = []
        for problem in exc.errors(include_input=False, include_context=False):
            location = problem["loc"]
            index = (
                location[1] if len(location) >= 2
                and location[0] == "submissions" and isinstance(location[1], int)
                else None
            )
            issues.append(issue("Проверьте поля и формат описания сдачи.", index))
        raise InvalidSubmission("Проверьте описание сдач.", issues) from exc


def validate_submissions(form: FormData, manifest: RunManifest, rubric: dict) -> list[dict]:
    issues = []
    used_keys = set()
    submissions = []
    over_limit = False
    manual_only = manifest.assignment_id == MANUAL_ASSIGNMENT
    extensions = dict.fromkeys(WORK_EXTENSIONS, "report") if manual_only else EXTENSION_TYPES
    required_types = [] if manual_only else UPLOAD_TYPES

    for index, submission in enumerate(manifest.submissions):
        if submission.variant_id not in rubric["variants"]:
            issues.append(issue("Выберите доступный вариант.", index))
        if len(submission.file_keys) > MAX_FILES:
            issues.append(issue(f"Можно приложить до {MAX_FILES} файлов к одной сдаче.", index))

        files = []
        file_types = set()
        for key in submission.file_keys:
            if key in used_keys:
                issues.append(issue("Файл должен принадлежать только одной сдаче.", index, key))
                continue
            used_keys.add(key)

            parts = form.getlist(key) if key != "manifest" else []
            if len(parts) != 1 or not isinstance(parts[0], UploadFile) or not parts[0].filename:
                issues.append(issue("Добавьте один файл для этого поля сдачи.", index, key))
                continue

            uploaded = parts[0]
            filename = uploaded.filename
            kind = extensions.get(PurePath(filename).suffix.lower())
            if kind is None:
                issues.append(issue(f"Неподдерживаемый формат файла «{filename}».", index, key))
            elif not uploaded.size:
                issues.append(issue(f"Файл «{filename}» пуст.", index, key))
            elif uploaded.size > MAX_FILE_BYTES:
                issues.append(issue(f"Файл «{filename}» превышает допустимый размер.", index, key))
                over_limit = True
            else:
                file_types.add(kind)
                files.append((uploaded, kind))

        if manual_only and not files:
            issues.append(issue("Добавьте материалы работы.", index))
        for upload_type in required_types:
            if upload_type["required"] and upload_type["id"] not in file_types:
                issues.append(issue(f"Добавьте обязательный файл «{upload_type['label']}».", index))
        submissions.append({
            "variantId": submission.variant_id,
            "label": (submission.label or "").strip() or None,
            "files": files,
        })

    for key in form.keys():
        if key != "manifest" and key not in used_keys:
            issues.append(issue("Файл отсутствует в описании сдач.", file_key=key))

    if issues:
        raise InvalidSubmission(issues[0]["message"], issues, 413 if over_limit else 422)
    return submissions


def idempotency_key(request: Request) -> str:
    key = request.headers.get("idempotency-key", "").strip()
    if not key or len(key) > 128:
        raise HTTPException(400, "Передайте Idempotency-Key длиной до 128 символов.")
    return key


async def run_fixture(request: Request):
    key = idempotency_key(request)
    scenario = request.headers.get("x-labready-test-scenario", "ready")
    if scenario != "error" and scenario not in FIXTURE_MESSAGES:
        raise HTTPException(422, "Выберите доступный тестовый сценарий.")

    try:
        async with upload_form(request) as form:
            manifest = read_manifest(form)
            if manifest.manual_version_id is not None or manifest.local_files or manifest.working_directory:
                raise HTTPException(422, "Проверка по методичке доступна в обычном режиме.")
            if len(manifest.submissions) != 1:
                raise HTTPException(422, "Для тестового сценария добавьте одну сдачу.")
            rubric = get_rubric(manifest.assignment_id, manifest.criteria_version_id, [])
            (submission,) = validate_submissions(form, manifest, rubric)
            metadata = []
            for upload, _kind in submission["files"]:
                digest = await run_in_threadpool(file_digest, upload.file, "sha256")
                metadata.append((upload.filename, digest.hexdigest()))
    except InvalidSubmission as exc:
        return exc.as_response()

    fingerprint = sha256(json.dumps([
        scenario, manifest.assignment_id, manifest.criteria_version_id,
        submission["variantId"], sorted(metadata),
    ]).encode()).hexdigest()
    cached = FIXTURE_RUNS.get(key)
    if cached is not None:
        previous_fingerprint, result = cached
        if fingerprint != previous_fingerprint:
            raise HTTPException(409, "Этот Idempotency-Key уже связан с другой сдачей.")
        return result
    if scenario == "error":
        raise HTTPException(503, "Тестовый сбой. Выберите другой сценарий и повторите проверку.")

    result = {
        "runId": str(uuid4()),
        "submissionId": str(uuid4()),
        "verdict": scenario,
        "message": FIXTURE_MESSAGES[scenario],
    }
    FIXTURE_RUNS[key] = (fingerprint, result)
    if len(FIXTURE_RUNS) > MAX_FIXTURE_RUNS:
        FIXTURE_RUNS.popitem(last=False)
    return result


@asynccontextmanager
async def run_inputs(request: Request) -> AsyncIterator[tuple[RunManifest, FormData]]:
    async with upload_form(request) as form:
        manifest = read_manifest(form)
        if manifest.local_files or manifest.working_directory:
            require_windows(request)
            if manifest.assignment_id != MANUAL_ASSIGNMENT or not manifest.manual_version_id:
                raise HTTPException(422, "Для локальных файлов выберите проверку по методичке.")
        if manifest.local_files:
            inputs = local_form(form, manifest.local_files, WORK_EXTENSIONS, MAX_FILE_BYTES)
            async with contextmanager_in_threadpool(inputs) as combined:
                yield manifest, combined
        else:
            yield manifest, form


async def create_run(request: Request):
    if "x-labready-test-scenario" in request.headers:
        raise HTTPException(400, "Тестовый сценарий доступен только в режиме разработки.")

    key = idempotency_key(request)
    store = request.app.state.run_store
    try:
        async with run_inputs(request) as (manifest, form):
            if manifest.assignment_id == MANUAL_ASSIGNMENT:
                if manifest.manual_version_id is None:
                    raise HTTPException(422, "Укажите manualVersionId для всего пакета.")
                rubric = manual_rubric(
                    manifest.criteria_version_id, [item.variant_id for item in manifest.submissions],
                )
            else:
                rubric = get_rubric(manifest.assignment_id, manifest.criteria_version_id, [])
            submissions = validate_submissions(form, manifest, rubric)
            rubric["variants"] = {
                variant_id: rubric["variants"][variant_id]
                for variant_id in {submission["variantId"] for submission in submissions}
            }
            if manifest.manual_version_id is not None:
                manual = await run_in_threadpool(load_manual, store.manuals, manifest.manual_version_id, rubric)
                output = None
                if manifest.working_directory:
                    output = await run_in_threadpool(prepare_output, manifest.working_directory)

                result = await store.submit(
                    key, rubric, MANUAL_PROMPT_VERSION, submissions,
                    manual=manual, system_prompt=manual_system_prompt(manual),
                    working_directory=output,
                    preflight=partial(check_context, request.app.state.model_client),
                )
            else:
                result = await store.submit(key, rubric, PROMPT_VERSION, submissions)
            store.work_available.set()
        return result
    except InvalidSubmission as exc:
        return exc.as_response()
    except ContextOverflow as exc:
        return JSONResponse({
            "detail": str(exc), "code": "context_overflow", "issues": [issue(str(exc), exc.index)],
            "contextBudget": exc.budget,
        }, status_code=422)
    except EvaluationUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except InsufficientSpace as exc:
        raise insufficient_space() from exc
    except OSError as exc:
        if disk_is_full(exc):
            raise insufficient_space() from exc
        raise


def not_found() -> HTTPException:
    return HTTPException(404, "Запуск или сдача не найдены.")


@router.get("/runs")
def list_runs(request: Request) -> dict:
    return {"runs": [] if FIXTURES_ENABLED else request.app.state.run_store.list_runs()}


@router.get("/runs/{run_id}")
def get_run(request: Request, run_id: str) -> dict:
    if FIXTURES_ENABLED:
        raise not_found()
    try:
        return request.app.state.run_store.get_run(run_id)
    except RunNotFound as exc:
        raise not_found() from exc


@router.get("/runs/{run_id}/submissions/{submission_id}")
def get_submission(request: Request, run_id: str, submission_id: str) -> dict:
    if FIXTURES_ENABLED:
        raise not_found()
    try:
        return request.app.state.run_store.get_submission(run_id, submission_id)
    except RunNotFound as exc:
        raise not_found() from exc


@router.post("/runs/{run_id}/submissions/{submission_id}/retry", status_code=202)
async def retry_submission(request: Request, run_id: str, submission_id: str) -> dict:
    if FIXTURES_ENABLED:
        raise HTTPException(409, "Повтор сохранённой сдачи доступен в обычном режиме.")
    store = request.app.state.run_store
    try:
        result = await run_in_threadpool(store.retry, run_id, submission_id, idempotency_key(request))
    except RunNotFound as exc:
        raise not_found() from exc
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    store.work_available.set()
    return result


if FIXTURES_ENABLED:
    router.add_api_route("/runs", run_fixture, methods=["POST"], status_code=201)
else:
    router.add_api_route("/runs", create_run, methods=["POST"], status_code=202)
