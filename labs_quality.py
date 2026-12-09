import argparse
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

INSTRUCTOR_VERDICTS = ("ready", "revise")
RESULT_VERDICTS = (*INSTRUCTOR_VERDICTS, "manual_review")
CATEGORIES = (
    "match", "false_ready", "false_revise", "manual_review",
    "technical_failure", "pending", "missing", "invalid_data",
)
CONFIG_FIELDS = ("model", "criteriaVersionId", "promptVersion")
THRESHOLD_PERCENT = 75


@dataclass(frozen=True)
class InstructorLabel:
    run_id: str
    submission_id: str
    verdict: str


def canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def load_labels(path: Path) -> list[InstructorLabel]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    entries = data.get("submissions") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("Ожидается непустой массив submissions.")

    labels = []
    seen = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"Сдача {index} должна быть объектом JSON.")
        run_id = entry.get("runId")
        submission_id = entry.get("submissionId")
        verdict = entry.get("instructorVerdict")
        if not canonical_uuid(run_id) or not canonical_uuid(submission_id):
            raise ValueError(f"Сдача {index}. Укажите UUID запуска и сдачи из LabReady.")
        if verdict not in INSTRUCTOR_VERDICTS:
            raise ValueError(f"Сдача {index}. instructorVerdict должен быть ready или revise.")
        key = (run_id, submission_id)
        if key in seen:
            raise ValueError(f"Сдача {index} повторяет предыдущую пару runId и submissionId.")
        seen.add(key)
        labels.append(InstructorLabel(run_id, submission_id, verdict))
    return labels


def read_saved_json(path: Path, root: Path) -> dict | None:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Путь к записи выходит за пределы каталога результатов.")
    try:
        if not resolved.is_file():
            if not resolved.exists():
                return None
            raise ValueError("Запись должна быть обычным файлом.")
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("Запись должна быть объектом JSON.")
    return data


def matches_identity(record: dict, label: InstructorLabel) -> bool:
    attempt = record.get("attempt")
    return (
        record.get("runId") == label.run_id
        and record.get("submissionId") == label.submission_id
        and type(attempt) is int
        and attempt >= 1
    )


def compare_submission(root: Path, label: InstructorLabel) -> dict:
    item = {
        "runId": label.run_id,
        "submissionId": label.submission_id,
        "instructorVerdict": label.verdict,
        "labReadyVerdict": None,
    }
    directory = root / "runs" / label.run_id / label.submission_id
    try:
        state = read_saved_json(directory / "state.json", root)
        if state is not None:
            status = state.get("status")
            if not matches_identity(state, label) or status not in ("failed", "queued", "running", "completed"):
                return {**item, "category": "invalid_data", "reason": "invalid_state"}
            if status == "failed":
                error = state.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                return {**item, "category": "technical_failure", "reason": code if isinstance(code, str) else "failed"}
            if status in ("queued", "running"):
                return {**item, "category": "pending", "reason": status}

        result = read_saved_json(directory / "result.json", root)
    except (OSError, ValueError, RuntimeError):
        return {**item, "category": "invalid_data", "reason": "unreadable_record"}

    if result is None:
        return {**item, "category": "missing", "reason": "missing_result"}

    verdict = result.get("verdict")
    if (
        not matches_identity(result, label)
        or verdict not in RESULT_VERDICTS
        or any(not isinstance(result.get(field), str) or not result[field] for field in CONFIG_FIELDS)
    ):
        return {**item, "category": "invalid_data", "reason": "invalid_result"}
    if state is not None and any(result.get(key) != state.get(key) for key in ("attempt", "verdict", "variantId")):
        return {**item, "category": "invalid_data", "reason": "result_does_not_match_current_state"}

    if verdict == label.verdict:
        category = "match"
    elif verdict == "manual_review":
        category = "manual_review"
    else:
        category = f"false_{verdict}"
    return {
        **item,
        "labReadyVerdict": verdict,
        "category": category,
        "configuration": {field: result[field] for field in CONFIG_FIELDS},
    }


def build_report(data_dir: Path, labels: list[InstructorLabel]) -> dict:
    root = data_dir.resolve()
    if root.exists() and not root.is_dir():
        raise ValueError("Каталог результатов должен быть папкой.")
    comparisons = [compare_submission(root, label) for label in labels]
    counted = Counter(item["category"] for item in comparisons)
    configurations = Counter(
        tuple(item["configuration"][field] for field in CONFIG_FIELDS)
        for item in comparisons
        if "configuration" in item
    )
    total = len(comparisons)
    matches = counted["match"]
    required = (THRESHOLD_PERCENT * total + 99) // 100
    return {
        "total": total,
        "counts": {category: counted[category] for category in CATEGORIES},
        "agreementPercent": round(100 * matches / total, 2),
        "thresholdPercent": THRESHOLD_PERCENT,
        "requiredMatches": required,
        "passed": matches >= required,
        "configurations": [
            {**dict(zip(CONFIG_FIELDS, config, strict=True)), "count": count}
            for config, count in sorted(configurations.items())
        ],
        "submissions": comparisons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Сравнить сохранённые результаты LabReady с вердиктами преподавателя.")
    parser.add_argument("labels", type=Path, help="JSON с массивом submissions и полями runId, submissionId и instructorVerdict.")
    parser.add_argument(
        "--data-dir", type=Path,
        default=Path(os.environ.get("LABREADY_DATA_DIR") or Path(__file__).resolve().parent / ".labready-data"),
        help="Каталог данных LabReady. По умолчанию LABREADY_DATA_DIR или .labready-data в корне проекта.",
    )
    args = parser.parse_args()
    try:
        report = build_report(args.data_dir, load_labels(args.labels))
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
