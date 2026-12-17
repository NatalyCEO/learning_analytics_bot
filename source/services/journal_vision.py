import base64
import io
import json
import os
import re
from pathlib import Path

from openai import OpenAI
from PIL import Image

from source.core.client import create_client
from source.services.ocr import recognize_image_text


JOURNAL_FORMATS = (
    "present_list_by_groups",
    "present_list_flat",
    "mark_sheet_plus",
    "mark_sheet_n",
    "unknown",
)

FORMAT_LABELS = {
    "present_list_by_groups": "Список присутствующих по группам (несколько блоков на фото)",
    "present_list_flat": "Список присутствующих без разбиения по группам",
    "mark_sheet_plus": "Ведомость группы: галочки/плюсы у присутствующих",
    "mark_sheet_n": "Ведомость группы: «н» у отсутствующих",
    "unknown": "Формат не определён",
}

VLM_JOURNAL_PROMPT = """
Ты анализируешь фото/скан журнала или списка посещаемости студентов вуза.
Определи формат документа и извлеки данные строго в JSON (без markdown).

Возможные format:
1) present_list_by_groups — список присутствующих, РАЗДЕЛЁННЫЙ по группам.
   Типичный вид на фото (может быть 2+ групп):
   Группа 1 / ИВТ-301
   Фамилия
   Фамилия
   Группа 2 / ИВТ-302
   Фамилия
   Фамилия
   Важно: каждый заголовок группы начинает НОВЫЙ блок. Фамилии под заголовком
   относятся ТОЛЬКО к этой группе. Верни отдельный элемент groups[] на каждую группу.
2) present_list_flat — один общий список присутствующих БЕЗ заголовков групп
3) mark_sheet_plus — таблица: строки=студенты, столбцы=даты; присутствие = +, ✓, v, галочка
4) mark_sheet_n — таблица: строки=студенты, столбцы=даты; отсутствие = «н»/«Н»/«нб»

Правила:
- Для списков присутствующих заполняй status="present" у перечисленных фамилий.
- Для ведомостей читай столбец выбранной даты (если дата указана ниже) или самый правый/последний заполненный столбец.
- mark: "+", "н", "✓", "" или null.
- status: "present" | "absent" | "unknown".
- Не выдумывай фамилии, которых нет на изображении.
- Для present_list_by_groups обязательно заполни group_name у КАЖДОГО блока.
- Не смешивай фамилии разных групп в одном блоке.
- ФИО на фото может быть в виде: «Иванов», «Иванов Иван», «Иванов И.И.» —
  сохраняй name как на фото (не разворачивай инициалы самостоятельно).

Целевая дата занятия (если известна): {lesson_date}
Подсказка группы (если известна): {group_hint}

Верни JSON вида:
{{
  "format": "present_list_by_groups|present_list_flat|mark_sheet_plus|mark_sheet_n|unknown",
  "confidence": 0.0,
  "notes": "кратко что увидел",
  "dates_found": ["12.03", "15.03"],
  "selected_date": "15.03",
  "groups": [
    {{
      "group_name": "ИВТ-301",
      "students": [
        {{"name": "Иванов", "status": "present", "mark": null}}
      ]
    }},
    {{
      "group_name": "ИВТ-302",
      "students": [
        {{"name": "Волков", "status": "present", "mark": null}}
      ]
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
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def analyze_journal_with_vlm(
    image_path: str | Path,
    lesson_date: str | None = None,
    group_hint: str | None = None,
    client: OpenAI | None = None,
) -> dict:
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Изображение не найдено: {path}")

    client = client or create_client()
    folder_id = os.environ.get("folder_id")
    vision_model = f"gpt://{folder_id}/qwen3.6-35b-a3b/latest"

    prompt = VLM_JOURNAL_PROMPT.format(
        lesson_date=lesson_date or "не указана",
        group_hint=group_hint or "не указана",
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
    parsed = _extract_json(response.output_text)
    parsed["source"] = "vlm"
    parsed["raw_model_text"] = response.output_text[:2000]
    if parsed.get("format") not in JOURNAL_FORMATS:
        parsed["format"] = "unknown"
    from source.services.attendance_parser import normalize_journal_parsed

    return normalize_journal_parsed(parsed)


def _is_group_header(line: str) -> str | None:
    """Вернуть имя группы, если строка похожа на заголовок группы."""
    line = line.strip()
    patterns = [
        r"^(?:группа|гр\.?)\s*[:\-]?\s*([A-Za-zА-Яа-яЁё0-9\-]+)",
        r"^([A-Za-zА-Яа-яЁё]{2,10}-\d{2,4})$",
        r"^([A-Za-zА-Яа-яЁё]{2,10}\d{2,4})$",
    ]
    for pattern in patterns:
        match = re.match(pattern, line, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def _split_ocr_into_group_blocks(text: str) -> list[dict]:
    """Разбить OCR-текст на блоки 'заголовок группы → фамилии'."""
    blocks: list[dict] = []
    current_group: str | None = None
    current_students: list[dict] = []

    def flush():
        nonlocal current_students
        if current_students or current_group:
            blocks.append(
                {
                    "group_name": current_group,
                    "students": current_students,
                }
            )
            current_students = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.search(r"\d{1,2}[./]\d{1,2}", line):
            continue
        if re.fullmatch(r"[+\-нН✓vVxX×]*", line):
            continue

        header = _is_group_header(line)
        if header:
            flush()
            current_group = header
            continue

        # Убрать префиксы вроде "1." / "1)"
        line = re.sub(r"^\d+[\).:\-]\s*", "", line).strip()
        if len(line) < 2:
            continue
        current_students.append({"name": line, "status": "present", "mark": None})

    flush()
    if not blocks:
        return [{"group_name": None, "students": []}]
    return blocks


def analyze_journal_with_ocr_fallback(image_path: str | Path) -> dict:
    """Грубый fallback: OCR-текст; для списков по группам — разбиение по заголовкам."""
    text = recognize_image_text(image_path)
    blocks = _split_ocr_into_group_blocks(text)
    named_blocks = [b for b in blocks if b.get("group_name")]

    if named_blocks and sum(len(b.get("students") or []) for b in named_blocks) > 0:
        fmt = "present_list_by_groups"
        groups = named_blocks
    elif any(mark in text for mark in ("+", "✓", "√")):
        fmt = "mark_sheet_plus"
        groups = blocks
    elif re.search(r"\bн\b", text.lower()) and any(ch.isdigit() for ch in text):
        fmt = "mark_sheet_n"
        groups = blocks
    else:
        fmt = "present_list_flat"
        # склеить всех в один плоский список
        students = []
        for block in blocks:
            students.extend(block.get("students") or [])
        groups = [{"group_name": None, "students": students}]

    return {
        "format": fmt,
        "confidence": 0.3 if fmt == "present_list_by_groups" else 0.25,
        "notes": "OCR fallback; для списков по группам использовано разбиение по заголовкам",
        "dates_found": [],
        "selected_date": None,
        "groups": groups,
        "source": "ocr_fallback",
        "ocr_text": text[:2000],
    }


def analyze_journal_photo(
    image_path: str | Path,
    lesson_date: str | None = None,
    group_hint: str | None = None,
    prefer_vlm: bool = True,
) -> dict:
    if prefer_vlm:
        try:
            return analyze_journal_with_vlm(
                image_path,
                lesson_date=lesson_date,
                group_hint=group_hint,
            )
        except Exception as exc:
            fallback = analyze_journal_with_ocr_fallback(image_path)
            fallback["vlm_error"] = str(exc)
            return fallback
    return analyze_journal_with_ocr_fallback(image_path)
