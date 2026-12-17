import re
from datetime import date
from typing import Any

REQUIRED_GRADE_FIELDS = ("grade",)
OPTIONAL_GRADE_FIELDS = ("work_name", "comment", "grade_type")

GRADE_TYPE_LABELS = {
    "current": "текущая",
    "exam": "экзамен",
    "module": "модуль",
    "practice": "практика",
    "lab": "лабораторная",
    "test": "контрольная",
    "other": "другое",
}

FIELD_LABELS_RU = {
    "grade": "Оценка",
    "work_name": "Работа / вид контроля",
    "date": "Дата",
    "grade_type": "Тип оценки",
    "comment": "Комментарий",
}


def today_iso() -> str:
    return date.today().isoformat()


def normalize_grade_value(raw: Any) -> dict[str, Any]:
    """Нормализация оценки: 2–5, 0–10, 0–100, зачёт/незачёт, отл/хор/уд/неуд, «четвёрка».

    Число сохраняется как введено (100 остаётся 100). Словесные оценки
    («отлично», «пятёрка») мапятся в 5-балльную шкалу.
    """
    if raw is None:
        return {"ok": False, "error": "пустая оценка"}

    text = str(raw).strip().lower().replace("ё", "е")
    if not text:
        return {"ok": False, "error": "пустая оценка"}

    # «4 балла», «пять баллов» → сначала вытащим число/слово
    text = re.sub(r"\bбалл(?:а|ов|ы)?\b", " ", text).strip()
    text = re.sub(r"\s+", " ", text)

    word_map = {
        "отл": 5.0,
        "отлично": 5.0,
        "хор": 4.0,
        "хорошо": 4.0,
        "уд": 3.0,
        "удовл": 3.0,
        "удовлетворительно": 3.0,
        "неуд": 2.0,
        "неудовлетворительно": 2.0,
        "зачет": 5.0,
        "зачёт": 5.0,
        "зач": 5.0,
        "незачет": 2.0,
        "незачёт": 2.0,
        "н/з": 2.0,
        # разговорные «пятёрка / четвёрка / …»
        "пятерка": 5.0,
        "пятерку": 5.0,
        "пятерки": 5.0,
        "пять": 5.0,
        "пятеркою": 5.0,
        "четверка": 4.0,
        "четверку": 4.0,
        "четверки": 4.0,
        "четыре": 4.0,
        "тройка": 3.0,
        "тройку": 3.0,
        "тройки": 3.0,
        "три": 3.0,
        "двойка": 2.0,
        "двойку": 2.0,
        "двойки": 2.0,
        "два": 2.0,
        "единица": 1.0,
        "единицу": 1.0,
    }
    if text in word_map:
        return {
            "ok": True,
            "grade": word_map[text],
            "display": str(raw).strip(),
            "scale": "five_point",
        }

    number_match = re.fullmatch(r"(\d+(?:[.,]\d+)?)", text)
    if number_match:
        value = float(number_match.group(1).replace(",", "."))
        if value < 0 or value > 100:
            return {"ok": False, "error": f"оценка вне диапазона 0–100: {raw}"}
        if value > 10:
            # 100-балльная (и промежуточные >10) — храним как есть
            return {
                "ok": True,
                "grade": value,
                "display": str(raw).strip(),
                "scale": "hundred_point",
            }
        if value > 5:
            # 10-балльная
            return {
                "ok": True,
                "grade": value,
                "display": str(raw).strip(),
                "scale": "ten_point",
            }
        # 0–5 (включая 0, 1 и классическую 2–5)
        return {
            "ok": True,
            "grade": value,
            "display": str(raw).strip(),
            "scale": "five_point",
        }

    return {"ok": False, "error": f"не распознана оценка: {raw}"}


def grade_for_risk(value: float | int | None) -> float:
    """Привести оценку к ~5-балльной шкале для риск-движка (не меняет сохранённое значение)."""
    if value is None:
        return 3.5
    v = float(value)
    if v > 10:
        # 0–100 → 0–5
        return round(max(0.0, min(5.0, v / 20.0)), 2)
    if v > 5:
        # 0–10 → 0–5
        return round(max(0.0, min(5.0, v / 2.0)), 2)
    return v


def validate_grade_entry(entry: dict[str, Any]) -> dict[str, Any]:
    grade_norm = normalize_grade_value(entry.get("grade"))
    normalized = {
        "date": (entry.get("date") or "").strip() or today_iso(),
        "grade": grade_norm.get("grade") if grade_norm.get("ok") else None,
        "grade_display": grade_norm.get("display") if grade_norm.get("ok") else str(
            entry.get("grade") or ""
        ),
        "grade_scale": grade_norm.get("scale") if grade_norm.get("ok") else None,
        "work_name": (entry.get("work_name") or "").strip() or None,
        "grade_type": (entry.get("grade_type") or "current").strip() or "current",
        "comment": (entry.get("comment") or "").strip() or None,
    }
    if not grade_norm.get("ok"):
        return {
            "ok": False,
            "error": grade_norm.get("error", "некорректная оценка"),
            "entry": normalized,
        }
    return {"ok": True, "entry": normalized}


def format_grade_for_display(entry: dict[str, Any], student_name: str) -> dict[str, Any]:
    return {
        "Студент": student_name,
        FIELD_LABELS_RU["grade"]: entry.get("grade_display") or entry.get("grade"),
        FIELD_LABELS_RU["work_name"]: entry.get("work_name") or "—",
        FIELD_LABELS_RU["date"]: entry.get("date"),
        FIELD_LABELS_RU["grade_type"]: GRADE_TYPE_LABELS.get(
            entry.get("grade_type", "current"), entry.get("grade_type")
        ),
        FIELD_LABELS_RU["comment"]: entry.get("comment") or "—",
    }
