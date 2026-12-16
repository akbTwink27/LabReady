"""Human-readable copies of the saved assessments, grouped by manual version."""

import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from labs_windows import local_path

VERDICTS = {"ready": "Готово", "revise": "Доработать", "manual_review": "Нужна ручная проверка"}
STATUSES = {"passed": "Выполнено", "failed": "Не выполнено", "manual_review": "Нужна ручная проверка"}


def safe_name(value: str, limit: int) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    return " ".join(name.split())[:limit].strip(" .") or "Без названия"


def citation(source: dict) -> str:
    parts = [source["fileName"]]
    if source.get("fragmentId"):
        parts.insert(0, source["fragmentId"])
    if source.get("section"):
        parts.append(source["section"])
    if source.get("page"):
        parts.append(f'стр. {source["page"]}')
    if source.get("line"):
        parts.append(f'строка {source["line"]}')
    quote = source["excerpt"].replace("\n", "\n    ")
    return f'  • {", ".join(parts)}\n    «{quote}»'


def render_report(run: dict, state: dict, result: dict) -> str:
    lines = [
        f'Проверка работы — {state["variantTitle"]}',
        f'Методичка — {run["manual"]["fileName"]}',
        f'Версия методички — {run["manualVersionId"]}',
    ]
    if state.get("label"):
        lines.append(f'Сдача — {state["label"]}')
    lines.extend([
        "Файлы — " + ", ".join(item["fileName"] for item in state["files"]),
        "", f'Вердикт — {VERDICTS[result["verdict"]]}', result["message"],
    ])
    for index, item in enumerate(result["criteria"], 1):
        score = item.get("score")
        status = STATUSES[item["status"]]
        if score is not None:
            status += f" · {score} из 5"
        lines.extend([
            "", f'{index}. {item.get("title") or item["id"]} — {status}',
            item.get("explanation") or "Пояснение отсутствует.",
        ])
        if item.get("recommendation"):
            lines.append(f'Рекомендация — {item["recommendation"]}')
        references = item.get("manualReferences") or []
        if not references and item.get("manualReference"):
            references = [item["manualReference"]]
        lines.append("Пункты методички")
        lines.extend(citation(source) for source in references)
        if not references:
            lines.append("  Подтверждённых цитат из методички нет.")
        lines.append("Подтверждения из работы")
        lines.extend(citation(source) for source in item["evidence"])
        if not item["evidence"]:
            lines.append("  Подтверждённых цитат из работы нет.")

    issues = [*run["manual"].get("warnings", []), *result.get("extractionIssues", [])]
    if issues:
        lines.extend(["", "Ограничения при чтении файлов"])
        for issue in issues:
            page = f', стр. {issue["page"]}' if issue.get("page") else ""
            lines.append(f'  • {issue["fileName"]}{page} — {issue["message"]}')
    lines.extend(["", f'Запуск — {run["runId"]}', f'Сдача — {state["submissionId"]}'])
    return "\n".join(lines) + "\n"


def export_report(root: Path, run: dict, state: dict, result: dict) -> str:
    name = safe_name(Path(run["manual"]["fileName"]).stem, 36)
    base = local_path(run["workingDirectory"]) if run.get("workingDirectory") else root / "reports"
    folder = base / f'Методичка {name} - {UUID(run["manualVersionId"])}'
    variant = safe_name(state["variantTitle"], 40)
    variant = re.sub(r"^вариант\b\s*", "", variant, flags=re.I) or variant
    path = folder / f'Проверка варианта {variant} - {UUID(state["submissionId"])}.txt'
    if run.get("workingDirectory"):
        local_path(str(path))  # Recheck the destination after restarting or retrying.
    if state["status"] != "completed" or not path.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8-sig", dir=folder, delete=False) as file:
                temporary = Path(file.name)
                file.write(render_report(run, state, result))
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return str(path) if run.get("workingDirectory") else path.relative_to(root).as_posix()
