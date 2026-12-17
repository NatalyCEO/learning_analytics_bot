import json
import re
from pathlib import Path
from typing import Any

from source.core.client import create_client, get_model_uri
from source.services.grade_parser import parse_grades_text
from source.services.grade_step import FIELD_LABELS_RU, today_iso
from source.services.support_ingest import map_header_to_field, read_text_document, read_xlsx_rows


GRADE_COLUMN_ALIASES = {
    "student_ref": [
        "студент",
        "фио",
        "ф.и.о.",
        "фамилия",
        "обучающийся",
        "student",
        "full_name",
        "name",
    ],
    "grade": [
        "оценка",
        "балл",
        "баллы",
        "grade",
        "mark",
        "итог",
        "результат",
    ],
    "work_name": [
        "работа",
        "вид контроля",
        "задание",
        "лабораторная",
        "контрольная",
        "кр",
        "work",
        "assignment",
    ],
    "date": ["дата", "date", "день"],
    "grade_type": ["тип", "тип оценки", "grade_type", "контроль"],
    "comment": ["комментарий", "примечание", "comment"],
}


GRADE_EXTRACT_PROMPT = """
Ты извлекаешь оценки студентов из текста ведомости.
Верни ТОЛЬКО JSON-массив (без markdown). Каждый элемент:
{{
  "student_ref": "ФИО или фамилия",
  "grade": "оценка как в тексте: 2-5, 0-10, 0-100, отл, зачёт и т.д.",
  "work_name": "название работы или null",
  "date": "YYYY-MM-DD или пусто",
  "grade_type": "current|exam|lab|test или пусто",
  "comment": "комментарий или null"
}}

Правила:
- В тексте может быть несколько студентов — отдельный объект на каждого.
- Не выдумывай оценки: если неизвестно — пропусти студента или оставь grade пустым.
- Дата сегодня (ориентир): {today}

Текст:
\"\"\"
{text}
\"\"\"
""".strip()


def map_grade_header_to_field(header: str) -> str | None:
    header_norm = str(header or "").strip().lower().replace("ё", "е")
    header_norm = re.sub(r"\s+", " ", header_norm)
    exact: list[tuple[str, str]] = []
    partial: list[tuple[str, str]] = []
    for field, aliases in GRADE_COLUMN_ALIASES.items():
        for alias in aliases:
            if header_norm == alias:
                exact.append((field, alias))
            elif alias in header_norm:
                partial.append((field, alias))
    if exact:
        exact.sort(key=lambda item: len(item[1]), reverse=True)
        return exact[0][0]
    if partial:
        partial.sort(key=lambda item: len(item[1]), reverse=True)
        return partial[0][0]
    return map_header_to_field(header)


def read_grades_xlsx_rows(path: Path) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError(
            "Для .xlsx установите пакет openpyxl: pip install openpyxl"
        ) from exc

    workbook = load_workbook(str(path), data_only=True)
    sheet = workbook.active
    rows_iter = sheet.iter_rows(values_only=True)
    try:
        headers = next(rows_iter)
    except StopIteration:
        return []

    field_by_idx: dict[int, str] = {}
    for idx, header in enumerate(headers or []):
        field = map_grade_header_to_field(header)
        if field:
            field_by_idx[idx] = field

    if "student_ref" not in field_by_idx.values():
        raise ValueError(
            "В таблице не найден столбец студента (Студент / ФИО / Фамилия)."
        )
    if "grade" not in field_by_idx.values():
        raise ValueError(
            "В таблице не найден столбец оценки (Оценка / Балл / Итог)."
        )

    rows = []
    for row in rows_iter:
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        item: dict[str, Any] = {
            "date": "",
            "work_name": None,
            "grade_type": "current",
            "comment": None,
        }
        for idx, field in field_by_idx.items():
            if idx >= len(row):
                continue
            value = row[idx]
            if value is None:
                continue
            if field == "date" and hasattr(value, "date"):
                item[field] = value.date().isoformat()
            elif field == "date" and hasattr(value, "isoformat"):
                item[field] = value.isoformat()[:10]
            else:
                item[field] = str(value).strip()
        if item.get("student_ref") and item.get("grade"):
            rows.append(item)
    return rows


def extract_grades_from_text_llm(text: str) -> list[dict[str, Any]]:
    client = create_client()
    prompt = GRADE_EXTRACT_PROMPT.format(today=today_iso(), text=text[:12000])
    response = client.responses.create(
        model=get_model_uri(),
        input=prompt,
    )
    raw = (response.output_text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    data = json.loads(raw)
    if isinstance(data, dict) and "grades" in data:
        data = data["grades"]
    if not isinstance(data, list):
        raise ValueError("Модель вернула не список оценок")
    rows = []
    for item in data:
        if not isinstance(item, dict):
            continue
        student_ref = str(item.get("student_ref") or "").strip()
        grade = item.get("grade")
        if not student_ref or grade in (None, ""):
            continue
        rows.append(
            {
                "student_ref": student_ref,
                "grade": str(grade).strip(),
                "work_name": (str(item.get("work_name")).strip() if item.get("work_name") else None),
                "date": str(item.get("date") or "").strip(),
                "grade_type": str(item.get("grade_type") or "current").strip(),
                "comment": (str(item.get("comment")).strip() if item.get("comment") else None),
            }
        )
    return rows


def ingest_grades_source(
    *,
    text: str | None = None,
    file_path: str | Path | None = None,
) -> dict[str, Any]:
    source_type = "text"
    raw_preview = ""
    rows: list[dict[str, Any]] = []

    if file_path:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Файл не найден: {path}")
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xlsm"}:
            source_type = "xlsx"
            rows = read_grades_xlsx_rows(path)
            raw_preview = f"xlsx rows: {len(rows)}"
        elif suffix in {".txt", ".md", ".csv", ".docx", ".pdf"}:
            source_type = f"document:{suffix}"
            text = read_text_document(path)
            raw_preview = text[:2000]
        else:
            raise ValueError(
                f"Неподдерживаемый файл: {suffix}. "
                "Допустимо: .xlsx, .txt, .md, .csv, .docx, .pdf"
            )

    if text and not rows:
        source_type = "chat" if source_type == "text" else source_type
        raw_preview = raw_preview or text[:2000]
        try:
            rows = extract_grades_from_text_llm(text)
        except Exception:
            rows = parse_grades_text(text)

    return {
        "source_type": source_type,
        "raw_preview": raw_preview,
        "rows": rows,
        "required_fields": FIELD_LABELS_RU,
    }
