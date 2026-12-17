import base64
import io
import json
import os
import re
from pathlib import Path

from PIL import Image

from source.core.client import create_client
from source.services.ocr import recognize_image_text


GRADE_SHEET_FORMATS = (
    "grade_list",
    "grade_list_by_groups",
    "grade_table",
    "grade_table_by_groups",
    "unknown",
)

FORMAT_LABELS = {
    "grade_list": "Список «фамилия — оценка» без разбиения по группам",
    "grade_list_by_groups": "Списки оценок по группам (несколько блоков на фото)",
    "grade_table": "Таблица: строки=студенты, столбцы=работы/даты с оценками",
    "grade_table_by_groups": "Таблицы оценок по группам",
    "unknown": "Формат не определён",
}

VLM_GRADE_PROMPT = """
Ты анализируешь фото/скан ведомости с оценками студентов вуза.
Определи формат документа и извлеки данные строго в JSON (без markdown).

Возможные format:
1) grade_list — простой список: фамилия/ФИО и оценка в строке
   (Иванов 4, Петров — 5, Сидорова: отл)
2) grade_list_by_groups — несколько блоков «Группа → список оценок»
3) grade_table — таблица: строки=студенты, столбцы=работы или даты, ячейки=оценки
4) grade_table_by_groups — несколько таблиц по группам

Правила:
- Оценки: 2-5, 0-10, 0-100, 4.5, отл/хор/уд/неуд, зачёт/незачёт — сохраняй как на фото (grade).
- Не выдумывай студентов и оценки, которых нет на изображении.
- ФИО может быть: «Иванов», «Иванов Иван», «Иванов И.И.» — сохраняй name как на фото.
- Для таблиц верни columns[] (заголовки столбцов с оценками) и у каждого студента grades: {{"Лаб 1": "4", ...}}.
- selected_column — столбец, который логичнее всего для загрузки (последний заполненный или указанный ниже).

Подсказка группы: {group_hint}
Подсказка работы/столбца: {work_hint}
Целевая дата (если известна): {lesson_date}

Верни JSON вида:
{{
  "format": "grade_list|grade_list_by_groups|grade_table|grade_table_by_groups|unknown",
  "confidence": 0.0,
  "notes": "кратко что увидел",
  "group_name": "ИВТ-301 или null",
  "columns": ["Лаб 1", "Лаб 2", "КР"],
  "selected_column": "КР",
  "selected_date": "15.03",
  "students": [
    {{"name": "Иванов", "grade": "4", "work_name": null, "grades": {{"Лаб 1": "5", "КР": "4"}}}}
  ],
  "groups": [
    {{
      "group_name": "ИВТ-301",
      "students": [{{"name": "Иванов", "grade": "4"}}]
    }}
  ]
}}
""".strip()


def _image_to_data_url(path: Path) -> str:
    image = Image.open(path).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
    return f"data:image/png;base64,{encoded}"


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("VLM вернул не объект JSON")
    fmt = data.get("format", "unknown")
    if fmt not in GRADE_SHEET_FORMATS:
        data["format"] = "unknown"
    data["format_label"] = FORMAT_LABELS.get(data["format"], FORMAT_LABELS["unknown"])
    return data


def _ocr_fallback_grade_sheet(
    image_path: str,
    *,
    group_hint: str | None,
    work_hint: str | None,
) -> dict:
    text = recognize_image_text(image_path)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    students = []
    current_group = group_hint
    groups: list[dict] = []
    group_students: list[dict] = []

    grade_tail = re.compile(
        r"^(?P<name>.+?)\s+[-–—:]?\s*(?P<grade>\d+(?:[.,]\d+)?|отл|хор|уд|неуд)\s*$",
        re.IGNORECASE,
    )
    group_header = re.compile(
        r"^(группа|group)\s*[\d.:]?\s*(?P<g>.+)$",
        re.IGNORECASE,
    )

    for line in lines:
        group_match = group_header.match(line)
        if group_match:
            if group_students and current_group:
                groups.append({"group_name": current_group, "students": group_students})
            current_group = group_match.group("g").strip()
            group_students = []
            continue
        row_match = grade_tail.match(line)
        if row_match:
            item = {
                "name": row_match.group("name").strip(),
                "grade": row_match.group("grade").strip(),
            }
            students.append(item)
            group_students.append(item)

    if group_students and current_group:
        groups.append({"group_name": current_group, "students": group_students})

    if groups:
        return {
            "format": "grade_list_by_groups",
            "format_label": FORMAT_LABELS["grade_list_by_groups"],
            "confidence": 0.45,
            "notes": "OCR fallback: списки по группам",
            "groups": groups,
            "students": [],
            "source": "ocr",
        }

    return {
        "format": "grade_list" if students else "unknown",
        "format_label": FORMAT_LABELS["grade_list" if students else "unknown"],
        "confidence": 0.4 if students else 0.1,
        "notes": "OCR fallback: простой список" if students else "OCR не распознал оценки",
        "group_name": group_hint,
        "students": students,
        "work_name": work_hint,
        "source": "ocr",
    }


def analyze_grade_sheet_photo(
    image_path: str,
    *,
    lesson_date: str | None = None,
    group_hint: str | None = None,
    work_hint: str | None = None,
    prefer_vlm: bool = True,
) -> dict:
    path = Path(image_path)
    if not path.exists():
        return {"error": f"Файл не найден: {image_path}"}

    if prefer_vlm:
        try:
            client = create_client()
            folder_id = os.environ.get("folder_id")
            vision_model = f"gpt://{folder_id}/qwen3.6-35b-a3b/latest"
            prompt = VLM_GRADE_PROMPT.format(
                group_hint=group_hint or "не указана",
                work_hint=work_hint or "не указана",
                lesson_date=lesson_date or "не указана",
            )
            response = client.responses.create(
                model=vision_model,
                input=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": prompt},
                            {
                                "type": "input_image",
                                "image_url": _image_to_data_url(path),
                                "detail": "auto",
                            },
                        ],
                    }
                ],
            )
            parsed = _extract_json(response.output_text or "")
            parsed["source"] = "vlm"
            return parsed
        except Exception as exc:
            fallback = _ocr_fallback_grade_sheet(
                image_path,
                group_hint=group_hint,
                work_hint=work_hint,
            )
            fallback["vlm_error"] = str(exc)
            return fallback

    return _ocr_fallback_grade_sheet(
        image_path,
        group_hint=group_hint,
        work_hint=work_hint,
    )
