from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator

PROMPT_VERSION = "v2"
MANUAL_PROMPT_VERSION = "v3"
MAX_MANUAL_BYTES = 10 * 1024 * 1024
CATALOG_FILE = Path(__file__).with_name("lab-criteria.json")
editor_router = APIRouter(prefix="/api/labs", tags=["criteria"])
editor_lock = RLock()

Text = Annotated[str, Field(min_length=1, max_length=4000)]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class Criterion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Identifier
    title: Text
    description: Text
    reference: Text
    required: bool
    expected: Text
    accepted: list[Text] = Field(min_length=1, max_length=12)
    scale: dict[str, Text]
    passingScore: int = Field(ge=1, le=5)
    materials: list[Literal["report", "sql"]] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def validate_scale(self) -> Criterion:
        if set(self.scale) != set("12345"):
            raise ValueError("Шкала должна содержать баллы от 1 до 5.")
        if len(set(self.materials)) != len(self.materials):
            raise ValueError("Типы материалов должны быть уникальны.")
        return self


class Variant(BaseModel):
    title: Text
    criteria: list[Criterion] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def validate_criteria(self) -> Variant:
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("Идентификаторы критериев должны быть уникальны в пределах варианта.")
        if not any(item.required for item in self.criteria):
            raise ValueError("В варианте нужен хотя бы один обязательный критерий.")
        return self


class Rubric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Identifier
    title: Text
    assignmentId: Identifier
    assignmentTitle: Text
    verdictRule: Literal["required-v1"]
    variants: dict[Identifier, Variant] = Field(min_length=1, max_length=30)
    approved: bool = False


class Assignment(BaseModel):
    id: Identifier
    title: Text
    source: Text
    versions: list[Rubric] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_versions(self) -> Assignment:
        if len({version.id for version in self.versions}) != len(self.versions):
            raise ValueError("Идентификаторы версий должны быть уникальны.")
        if any(version.assignmentId != self.id for version in self.versions):
            raise ValueError("Версия привязана к другой лабораторной.")
        return self


class DocumentExcerpt(BaseModel):
    text: str
    line: int | None = None
    page: int | None = None
    section: str | None = None


class Draft(BaseModel):
    id: UUID
    revision: int
    fileName: str
    excerpts: list[DocumentExcerpt]
    warnings: list[str]
    rubric: Rubric
    published: Rubric | None = None
    publishedAt: datetime | None = None


class DraftUpdate(BaseModel):
    revision: int = Field(ge=1)
    rubric: Rubric


class Approval(BaseModel):
    revision: int = Field(ge=1)


class SuggestionRequest(Approval):
    variantId: Identifier


def draft_dir() -> Path:
    return Path(os.getenv("LABREADY_DATA_DIR", str(Path(__file__).with_name(".labready-data")))) / "drafts"


@lru_cache(maxsize=1)
def _load_catalog(mtime: int) -> tuple[Assignment, ...]:
    del mtime
    assignments = tuple(Assignment.model_validate(entry) for entry in json.loads(CATALOG_FILE.read_bytes()))
    if len({item.id for item in assignments}) != len(assignments):
        raise ValueError("Идентификаторы лабораторных должны быть уникальны.")
    return assignments


def _assignments() -> tuple[Assignment, ...]:
    return _load_catalog(CATALOG_FILE.stat().st_mtime_ns)


def _assignment(assignment_id: str) -> Assignment:
    for item in _assignments():
        if item.id == assignment_id:
            return item
    raise HTTPException(404, "Лабораторная не найдена.")


def _versions(assignment: Assignment) -> list[Rubric]:
    with editor_lock:
        approved = [
            draft
            for path in draft_dir().glob("*.json")
            if (draft := Draft.model_validate_json(path.read_bytes())).published
            and draft.published.assignmentId == assignment.id
        ]
    approved.sort(key=lambda draft: draft.publishedAt or datetime.min.replace(tzinfo=timezone.utc))
    return list(assignment.versions) + [draft.published for draft in approved if draft.published]


def _public_criteria(variant: Variant) -> list[dict]:
    return [
        {"id": item.id, "title": item.title, "description": item.description, "required": item.required}
        for item in variant.criteria
    ]


def get_catalog() -> list[dict]:
    catalog = []
    for assignment in _assignments():
        versions = _versions(assignment)
        variants = {
            key: variant.title
            for version in versions
            for key, variant in version.variants.items()
        }
        catalog.append({
            "id": assignment.id,
            "title": assignment.title,
            "source": assignment.source,
            "variants": [{"id": key, "title": title} for key, title in variants.items()],
            "criteriaVersions": [
                {
                    "id": version.id,
                    "title": version.title,
                    "approved": version.approved,
                    "variants": {key: _public_criteria(variant) for key, variant in version.variants.items()},
                }
                for version in versions
            ],
        })
    return catalog


def get_rubric(assignment_id: str, version_id: str, variant_ids: list[str]) -> dict:
    versions = _versions(_assignment(assignment_id))
    rubric = next((version for version in versions if version.id == version_id), None)
    if rubric is None:
        raise HTTPException(422, "Выберите доступную версию критериев.")
    for index, variant_id in enumerate(variant_ids):
        if variant_id not in rubric.variants:
            message = "Вариант недоступен для этой версии критериев."
            raise HTTPException(422, {"detail": message, "code": "invalid_variant", "issues": [
                {"submissionIndex": index, "fileKey": None, "message": message},
            ]})
    return rubric.model_dump(mode="json")


def _read_draft(draft_id: UUID) -> Draft:
    try:
        return Draft.model_validate_json((draft_dir() / f"{draft_id}.json").read_bytes())
    except FileNotFoundError as exc:
        raise HTTPException(404, "Черновик не найден.") from exc


def _write_draft(draft: Draft) -> None:
    target_dir = draft_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target_dir, suffix=".tmp", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(draft.model_dump_json().encode())
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, target_dir / f"{draft.id}.json")
    finally:
        temp.unlink(missing_ok=True)


@editor_router.get("/assignments/{assignment_id}/drafts")
def list_drafts(assignment_id: str) -> dict:
    _assignment(assignment_id)
    drafts = []
    with editor_lock:
        for path in sorted(draft_dir().glob("*.json")):
            draft = Draft.model_validate_json(path.read_bytes())
            if draft.rubric.assignmentId == assignment_id:
                drafts.append({"id": draft.id, "title": draft.rubric.title, "published": draft.published is not None})
    return {"drafts": drafts}


@editor_router.post("/assignments/{assignment_id}/drafts", status_code=201)
async def create_draft(assignment_id: str, request: Request) -> Draft:
    from labs import upload_form

    assignment = _assignment(assignment_id)
    async with upload_form(
        request, max_bytes=MAX_MANUAL_BYTES + 64 * 1024, max_files=1, max_fields=0
    ) as form:
        manual = form.get("manual")
        if not isinstance(manual, UploadFile):
            raise HTTPException(422, "Добавьте файл методички.")
        return await run_in_threadpool(_create_draft, assignment, manual)


def _create_draft(assignment: Assignment, manual: UploadFile) -> Draft:
    from labs_documents import extract_document

    filename = Path(manual.filename or "").name
    extension = Path(filename).suffix.lower()
    if extension not in {".pdf", ".docx", ".txt"}:
        raise HTTPException(422, "Поддерживаются методички в формате PDF, DOCX и TXT.")
    if not manual.size or manual.size > MAX_MANUAL_BYTES:
        raise HTTPException(413, "Добавьте непустую методичку размером до 10 МиБ.")

    draft_id = uuid4()
    with TemporaryDirectory(prefix="labready-manual-") as directory:
        path = Path(directory) / f"manual{extension}"
        with path.open("wb") as target:
            shutil.copyfileobj(manual.file, target, 64 * 1024)
        document = extract_document(path, str(draft_id), filename)

    excerpt_limit = 150_000
    excerpts = []
    for fragment in document.fragments:
        if excerpt_limit <= 0:
            break
        excerpt = fragment.text[:excerpt_limit]
        excerpts.append(DocumentExcerpt(text=excerpt, line=fragment.line, page=fragment.page, section=fragment.section))
        excerpt_limit -= len(excerpt)
    warnings = [getattr(issue, "message", str(issue)) for issue in document.issues]
    if excerpt_limit <= 0:
        warnings.append("В превью показаны первые 150 000 знаков методички.")
    # The draft is based on the latest published criteria. All changes remain editable.
    versions = _versions(assignment)
    base = versions[-1]
    draft = Draft(
        id=draft_id,
        revision=1,
        fileName=filename,
        excerpts=excerpts,
        warnings=warnings,
        rubric=base.model_copy(update={"approved": False, "title": f"{assignment.title} · черновик"}),
    )
    with editor_lock:
        _write_draft(draft)
    return draft


@editor_router.get("/drafts/{draft_id}")
def get_draft(draft_id: UUID) -> Draft:
    with editor_lock:
        return _read_draft(draft_id)


def _check_revision(draft: Draft, revision: int) -> None:
    if draft.revision != revision or draft.published:
        raise HTTPException(409, "Черновик изменился или уже утверждён. Сверьте сохранённую версию.")


@editor_router.put("/drafts/{draft_id}")
def update_draft(draft_id: UUID, update: DraftUpdate) -> Draft:
    with editor_lock:
        draft = _read_draft(draft_id)
        _check_revision(draft, update.revision)
        draft.rubric = update.rubric.model_copy(update={
            "id": draft.rubric.id,
            "assignmentId": draft.rubric.assignmentId,
            "assignmentTitle": draft.rubric.assignmentTitle,
            "approved": False,
        })
        draft.revision += 1
        _write_draft(draft)
        return draft


@editor_router.post("/drafts/{draft_id}/approve")
def approve_draft(draft_id: UUID, approval: Approval) -> Draft:
    with editor_lock:
        draft = _read_draft(draft_id)
        _check_revision(draft, approval.revision)
        version_id = f"v-{draft.id.hex[:12]}"
        draft.published = draft.rubric.model_copy(update={"id": version_id, "approved": True})
        draft.publishedAt = datetime.now(timezone.utc)
        draft.revision += 1
        _write_draft(draft)
        return draft

@editor_router.post("/drafts/{draft_id}/suggest")
async def suggest_criteria(draft_id: UUID, update: SuggestionRequest, request: Request) -> Draft:
    from labs_suggestions import propose_criteria

    with editor_lock:
        draft = _read_draft(draft_id)
        _check_revision(draft, update.revision)
        if update.variantId not in draft.rubric.variants:
            raise HTTPException(422, "Выберите вариант черновика.")
        if len(draft.rubric.variants[update.variantId].criteria) >= 30:
            raise HTTPException(422, "В варианте уже 30 критериев.")

    proposals = await propose_criteria(request.app.state.model_client, draft, update.variantId)
    with editor_lock:
        draft = _read_draft(draft_id)
        _check_revision(draft, update.revision)
        items = draft.rubric.variants[update.variantId].criteria
        titles = {item.title.casefold().strip() for item in items}
        for item in proposals:
            if len(items) >= 30:
                break
            key = item.title.casefold().strip()
            if key not in titles:
                items.append(item)
                titles.add(key)
        draft.revision += 1
        _write_draft(draft)
        return draft
