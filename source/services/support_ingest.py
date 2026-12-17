import json
import re
from pathlib import Path
from typing import Any

from source.core.client import create_client, get_model_uri
from source.services.support_step import FIELD_LABELS_RU, today_iso


COLUMN_ALIASES = {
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
    "date": ["дата", "date", "день"],
    "responsible": [
        "ответственный",
        "кто сделал",
        "автор",
        "куратор",
        "responsible",
        "author",
    ],
    "action": [
        "что было сделано",
        "что сделано",
        "действие",
        "мероприятие",
        "action",
        "сделано",
    ],
    "next_step": [
        "дальнейший шаг",
        "следующий шаг",
        "план",
        "next_step",
        "далее",
    ],
    "next_responsible": [
        "новый ответственный",
        "следующий ответственный",
        "ответственный далее",
        "next_responsible",
    ],
    "comment": ["комментарий", "примечание", "comment", "заметка"],
}


SUPPORT_EXTRACT_PROMPT = """
Ты извлекаешь шаги сопровождения студентов зоны риска из текста.
Верни ТОЛЬКО JSON-массив (без markdown). Каждый элемент:
{{
  "student_ref": "ФИО или фамилия",
  "date": "YYYY-MM-DD или пусто",
  "responsible": "кто сделал",
  "action": "что было сделано",
  "next_step": "дальнейший шаг",
  "next_responsible": "новый ответственный",
  "comment": "комментарий или null"
}}

Правила:
- В тексте может быть несколько студентов — верни отдельный объект на каждого.
- Не выдумывай поля: если неизвестно — оставь пустую строку или null.
- Дата сегодня (если нужно ориентироваться): {today}
- Обязательные поля: date, responsible, action, next_step, next_responsible.
- comment опционален.

Текст:
\"\"\"
{text}
\"\"\"
""".strip()


def _normalize_header(value: Any) -> str:
    text = str(value or "").strip().lower().replace("ё", "е")
    text = re.sub(r"\s+", " ", text)
    return text


def map_header_to_field(header: str) -> str | None:
    header_norm = _normalize_header(header)
    # Сначала точные совпадения (чтобы «Новый ответственный» не ушёл в responsible)
    exact: list[tuple[str, str]] = []
    partial: list[tuple[str, str]] = []
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if header_norm == alias:
                exact.append((field, alias))
            elif alias in header_norm:
                partial.append((field, alias))
    if exact:
        # более длинный alias приоритетнее
        exact.sort(key=lambda item: len(item[1]), reverse=True)
        return exact[0][0]
    if partial:
        partial.sort(key=lambda item: len(item[1]), reverse=True)
        return partial[0][0]
    return None


def read_text_document(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md", ".csv"}:
        return path.read_text(encoding="utf-8")

    if suffix == ".docx":
        try:
            from docx import Document
        except ImportError as exc:
            raise RuntimeError(
                "Для .docx установите пакет python-docx: pip install python-docx"
            ) from exc
        doc = Document(str(path))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError(
                "Для .pdf установите пакет pypdf: pip install pypdf"
            ) from exc
        reader = PdfReader(str(path))
        chunks = []
        for page in reader.pages:
            chunks.append(page.extract_text() or "")
        return "\n".join(chunks)

    raise ValueError(f"Неподдерживаемый тип документа: {suffix}")


def read_xlsx_rows(path: Path) -> list[dict[str, Any]]:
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
        field = map_header_to_field(header)
        if field:
            field_by_idx[idx] = field

    if "student_ref" not in field_by_idx.values():
        raise ValueError(
            "В таблице не найден столбец студента (Студент / ФИО / Фамилия)."
        )

    steps = []
    for row in rows_iter:
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        item: dict[str, Any] = {
            "date": "",
            "responsible": "",
            "action": "",
            "next_step": "",
            "next_responsible": "",
            "comment": None,
        }
        for idx, field in field_by_idx.items():
            if idx >= len(row):
                continue
            value = row[idx]
            if value is None:
                continue
            if field == "date":
                # openpyxl may return datetime
                if hasattr(value, "date"):
                    item[field] = value.date().isoformat()
                elif hasattr(value, "isoformat"):
                    item[field] = value.isoformat()[:10]
                else:
                    item[field] = str(value).strip()
            else:
                item[field] = str(value).strip()
        if item.get("student_ref"):
            steps.append(item)
    return steps


def extract_support_steps_from_text_llm(text: str) -> list[dict[str, Any]]:
    client = create_client()
    prompt = SUPPORT_EXTRACT_PROMPT.format(today=today_iso(), text=text[:12000])
    response = client.responses.create(
        model=get_model_uri(),
        input=prompt,
    )
    raw = (response.output_text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    data = json.loads(raw)
    if isinstance(data, dict) and "steps" in data:
        data = data["steps"]
    if not isinstance(data, list):
        raise ValueError("Модель вернула не список шагов")
    steps = []
    for item in data:
        if not isinstance(item, dict):
            continue
        steps.append(
            {
                "student_ref": str(item.get("student_ref") or "").strip(),
                "date": str(item.get("date") or "").strip(),
                "responsible": str(item.get("responsible") or "").strip(),
                "action": str(item.get("action") or "").strip(),
                "next_step": str(item.get("next_step") or "").strip(),
                "next_responsible": str(item.get("next_responsible") or "").strip(),
                "comment": (str(item.get("comment")).strip() if item.get("comment") else None),
            }
        )
    return [s for s in steps if s.get("student_ref")]


def ingest_support_source(
    *,
    text: str | None = None,
    file_path: str | Path | None = None,
    audio_path: str | Path | None = None,
) -> dict[str, Any]:
    """Единая точка входа: чат / документ / xlsx / голос → список steps."""
    source_type = "text"
    raw_preview = ""
    steps: list[dict[str, Any]] = []

    if audio_path:
        from source.services.speech import transcribe_short_audio

        source_type = "audio"
        text = transcribe_short_audio(audio_path)
        raw_preview = text[:2000]

    if file_path:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Файл не найден: {path}")
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xlsm"}:
            source_type = "xlsx"
            steps = read_xlsx_rows(path)
            raw_preview = f"xlsx rows: {len(steps)}"
        elif suffix in {".txt", ".md", ".csv", ".docx", ".pdf"}:
            source_type = f"document:{suffix}"
            text = read_text_document(path)
            raw_preview = text[:2000]
        else:
            raise ValueError(
                f"Неподдерживаемый файл: {suffix}. "
                "Допустимо: .xlsx, .txt, .md, .csv, .docx, .pdf, .wav"
            )

    if text and not steps:
        source_type = source_type if source_type != "text" or not file_path else source_type
        if source_type == "text":
            source_type = "chat"
        raw_preview = raw_preview or text[:2000]
        # Сначала LLM-извлечение (лучше для нескольких студентов),
        # при ошибке — простой парсер "Фамилия — ..."
        try:
            steps = extract_support_steps_from_text_llm(text)
        except Exception as exc:
            from source.services.attendance_parser import parse_support_notes_text

            parsed = parse_support_notes_text(text)
            steps = [
                {
                    "student_ref": item["student_name"],
                    "date": today_iso(),
                    "responsible": "",
                    "action": item.get("comment") or "",
                    "next_step": "",
                    "next_responsible": "",
                    "comment": None,
                }
                for item in parsed
            ]
            if not steps:
                raise RuntimeError(
                    f"Не удалось извлечь шаги из текста ({exc})"
                ) from exc

    return {
        "source_type": source_type,
        "raw_preview": raw_preview,
        "steps": steps,
        "required_fields": FIELD_LABELS_RU,
    }
