import json
import os
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from hashlib import file_digest, sha256
from pathlib import PurePath
from typing import Annotated
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

router = APIRouter(prefix="/api/labs")
FIXTURES_ENABLED = os.getenv("LABREADY_DEV_FIXTURES") == "1"
MAX_FILES = 4
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_FILES * MAX_FILE_BYTES + 64 * 1024
MAX_MANIFEST_BYTES = 4096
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

VARIANTS = [
    {"id": "clients-orders", "title": "Вариант 1 · Клиенты и заказы"},
    {"id": "products-sales", "title": "Вариант 2 · Товары и продажи"},
]
CRITERIA_VERSION = {
    "id": "demo-v1",
    "title": "Демонстрационные критерии · версия 1",
    "variants": {
        "clients-orders": [
            {
                "id": "keep-clients",
                "title": "Вывести всех клиентов",
                "description": "Сохранить клиентов без заказов через LEFT JOIN или эквивалентный запрос.",
            },
            {
                "id": "show-orders",
                "title": "Связать заказы с клиентами",
                "description": "Соединять таблицы по client_id. Для клиента без заказов поля заказа содержат NULL.",
            },
        ],
        "products-sales": [
            {
                "id": "keep-products",
                "title": "Вывести все товары",
                "description": "Сохранить товары без продаж через LEFT JOIN или эквивалентный запрос.",
            },
            {
                "id": "count-sales",
                "title": "Подсчитать количество продаж каждого товара",
                "description": "Сгруппировать по товару и считать идентификаторы продаж. Для товара без продаж вернуть 0.",
            },
        ],
    },
}
ASSIGNMENT = {
    "id": "sql-joins",
    "title": "SQL. Соединения таблиц",
    "source": "Учебный пример из README LabReady. Критерии ожидают согласования с преподавателем.",
    "variants": VARIANTS,
    "criteriaVersions": [CRITERIA_VERSION],
}

FIXTURE_MESSAGES = {
    "ready": "Все обязательные критерии выполнены.",
    "revise": "Проверьте, что запрос сохраняет строки, для которых нет совпадений во второй таблице.",
    "manual_review": "Нужны дополнительные пояснения к результату выполнения запроса.",
}
FIXTURE_RUNS: OrderedDict[str, tuple[str, dict[str, str]]] = OrderedDict()

Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")]


class SubmissionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: Identifier = Field(alias="variantId")
    file_keys: list[Identifier] = Field(alias="fileKeys", min_length=1, max_length=MAX_FILES)


class RunManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignment_id: Identifier = Field(alias="assignmentId")
    criteria_version_id: Identifier = Field(alias="criteriaVersionId")
    submissions: list[SubmissionManifest] = Field(min_length=1, max_length=1)


@router.get("/assignments")
def assignments() -> dict:
    return {
        "assignments": [ASSIGNMENT],
        "upload": {
            "maxFiles": MAX_FILES,
            "maxFileBytes": MAX_FILE_BYTES,
            "types": UPLOAD_TYPES,
        },
        "fixturesEnabled": FIXTURES_ENABLED,
    }


class UploadTooLarge(MultiPartException):
    pass


async def limited_body(request: Request) -> AsyncIterator[bytes]:
    size = 0
    async with aclosing(request.stream()) as stream:
        async for chunk in stream:
            size += len(chunk)
            if size > MAX_REQUEST_BYTES:
                raise UploadTooLarge("Слишком большой объём загрузки.")
            yield chunk


@asynccontextmanager
async def upload_form(request: Request) -> AsyncIterator[FormData]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        raise HTTPException(415, "Ожидается загрузка файлов в формате multipart/form-data.")

    async with aclosing(limited_body(request)) as body:
        try:
            form = await MultiPartParser(
                request.headers, body, max_files=MAX_FILES, max_fields=1,
                max_part_size=MAX_MANIFEST_BYTES,
            ).parse()
        except UploadTooLarge as exc:
            raise HTTPException(413, exc.message) from exc
        except MultiPartException as exc:
            raise HTTPException(400, "Не удалось прочитать данные загрузки.") from exc

    try:
        yield form
    finally:
        with CancelScope(shield=True):
            await form.close()


def read_manifest(form: FormData) -> RunManifest:
    manifests = form.getlist("manifest")
    if len(manifests) != 1 or not isinstance(manifests[0], str):
        raise HTTPException(422, "Добавьте описание сдачи.")
    try:
        return RunManifest.model_validate_json(manifests[0])
    except ValidationError as exc:
        raise HTTPException(422, "Проверьте описание сдачи и приложенных файлов.") from exc


def validate_submission(form: FormData, manifest: RunManifest) -> dict[str, UploadFile]:
    submission = manifest.submissions[0]
    if manifest.assignment_id != ASSIGNMENT["id"]:
        raise HTTPException(422, "Выберите лабораторную из списка.")
    if manifest.criteria_version_id != CRITERIA_VERSION["id"]:
        raise HTTPException(422, "Выберите доступную версию критериев.")
    if submission.variant_id not in CRITERIA_VERSION["variants"]:
        raise HTTPException(422, "Выберите доступный вариант.")

    files: dict[str, UploadFile] = {}
    file_types: set[str] = set()
    for key, file in form.multi_items():
        if key == "manifest":
            continue
        if key in files or not isinstance(file, UploadFile) or not file.filename:
            raise HTTPException(422, "Загрузите по одному файлу для каждого поля сдачи.")

        file_type = EXTENSION_TYPES.get(PurePath(file.filename).suffix.lower())
        if file_type is None:
            raise HTTPException(422, f"Неподдерживаемый формат файла «{file.filename}».")
        if not file.size:
            raise HTTPException(422, f"Файл «{file.filename}» пуст.")
        if file.size > MAX_FILE_BYTES:
            raise HTTPException(413, f"Файл «{file.filename}» превышает допустимый размер.")

        file_types.add(file_type)
        files[key] = file

    unique_keys = set(submission.file_keys)
    if len(unique_keys) != len(submission.file_keys) or unique_keys != set(files):
        raise HTTPException(422, "В описании должны быть перечислены все приложенные файлы.")
    for upload_type in UPLOAD_TYPES:
        if upload_type["required"] and upload_type["id"] not in file_types:
            raise HTTPException(422, f"Добавьте обязательный файл «{upload_type['label']}».")
    return files


async def run_fixture(request: Request) -> dict[str, str]:
    key = request.headers.get("idempotency-key", "").strip()
    if not key or len(key) > 128:
        raise HTTPException(400, "Передайте Idempotency-Key длиной до 128 символов.")
    scenario = request.headers.get("x-labready-test-scenario", "ready")
    if scenario != "error" and scenario not in FIXTURE_MESSAGES:
        raise HTTPException(422, "Выберите доступный тестовый сценарий.")

    async with upload_form(request) as form:
        manifest = read_manifest(form)
        files = validate_submission(form, manifest)
        metadata = []
        for field in sorted(files):
            upload = files[field]
            digest = await run_in_threadpool(file_digest, upload.file, "sha256")
            metadata.append((field, upload.filename, digest.hexdigest()))

    fingerprint = sha256(json.dumps([
        scenario, manifest.assignment_id, manifest.criteria_version_id,
        manifest.submissions[0].variant_id, metadata,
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


if FIXTURES_ENABLED:
    router.add_api_route("/runs", run_fixture, methods=["POST"], status_code=201)
