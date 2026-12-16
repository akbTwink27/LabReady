"""Immutable manuals and the assignment that uses the manual as its only rubric."""

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from fastapi import HTTPException
from starlette.datastructures import UploadFile

from labs_catalog import MAX_MANUAL_BYTES
from labs_documents import TEXT_EXTENSIONS, extract_document
from labs_runs import read_json, save_original, write_json

MANUAL_ASSIGNMENT = "manual"
MANUAL_CRITERIA = "manual-v1"
MANUAL_TITLE = "Проверка по методичке"
MANUAL_EXTENSIONS = (".txt", ".pdf", ".docx")
WORK_EXTENSIONS = (*TEXT_EXTENSIONS, ".pdf", ".docx")


def manual_rubric(version: str, variants: list[str]) -> dict:
    if version != MANUAL_CRITERIA:
        raise HTTPException(422, "Выберите версию критериев проверки по методичке.")
    criterion = {
        "id": "requirements",
        "title": "Выполнение требований методички",
        "description": "Проверь все обязательные требования для указанного варианта.",
        "reference": "Методичка, загруженная для проверки",
        "required": True,
        "materials": ["report"],
        "expected": "Все обязательные требования подтверждены материалами работы.",
        "accepted": ["Любое решение, удовлетворяющее условиям методички."],
        "passingScore": 5,
        "scale": {
            "1": "Нет выполнения задания.", "2": "Выполнена малая часть.",
            "3": "Выполнена часть требований.", "4": "Есть отдельные невыполненные требования.",
            "5": "Все обязательные требования выполнены.",
        },
    }
    return {
        "id": version, "assignmentId": MANUAL_ASSIGNMENT, "assignmentTitle": MANUAL_TITLE,
        "variants": {variant: {"title": variant, "criteria": [criterion]} for variant in variants},
    }


def save_manual(root: Path, assignment_id: str, criteria_id: str, upload: UploadFile) -> dict:
    name = Path(upload.filename or "").name
    if Path(name).suffix.lower() not in MANUAL_EXTENSIONS:
        raise HTTPException(422, "Загрузите методичку в формате PDF, DOCX или TXT.")
    if not upload.size:
        raise HTTPException(422, "Методичка пуста. Загрузите файл с текстом.")
    if upload.size > MAX_MANUAL_BYTES:
        raise HTTPException(413, "Размер методички превышает 10 МиБ.")

    version = str(uuid4())
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root, prefix=".upload-") as directory:
        staged = Path(directory) / "manual"
        staged.mkdir()
        original = staged / "original"
        digest = save_original(upload, original)
        document = extract_document(original, version, name)
        if not document.fragments:
            raise HTTPException(422, "Не удалось извлечь текст методички. Загрузите текстовую версию.")
        incomplete = {"document_limit", "page_limit", "pdf_unreadable", "page_unreadable", "docx_unreadable"}
        if any(issue.code in incomplete for issue in document.issues):
            raise HTTPException(422, "Не удалось прочитать методичку целиком. Загрузите текстовую версию.")

        metadata = {
            "manualVersionId": version, "assignmentId": assignment_id, "criteriaVersionId": criteria_id,
            "fileName": name, "createdAt": datetime.now(timezone.utc).isoformat(),
            "warnings": [issue.as_dict() for issue in document.issues],
        }
        fragments = [
            {"text": fragment.text, "line": fragment.line, "page": fragment.page, "section": fragment.section}
            for fragment in document.fragments
        ]
        write_json(staged / "metadata.json", metadata)
        write_json(staged / "text.json", {"sha256": digest, "fragments": fragments})
        staged.rename(root / version)
    return metadata


def list_manuals(root: Path) -> list[dict]:
    records = [read_json(path) for path in root.glob("*/metadata.json")]
    return sorted(records, key=lambda record: record["createdAt"], reverse=True)


def load_manual(root: Path, version: UUID, rubric: dict) -> dict:
    directory = root / str(version)
    try:
        metadata = read_json(directory / "metadata.json")
        if (metadata["manualVersionId"] != str(version)
                or metadata["assignmentId"] != rubric["assignmentId"]
                or metadata["criteriaVersionId"] != rubric["id"]):
            raise HTTPException(409, "Методичка относится к другому заданию или версии критериев.")
        return {**metadata, **read_json(directory / "text.json")}
    except FileNotFoundError as exc:
        raise HTTPException(422, "Выберите доступную версию методички.") from exc
