from datetime import date
from typing import Any


REQUIRED_SUPPORT_STEP_FIELDS = (
    "date",
    "responsible",
    "action",
    "next_step",
    "next_responsible",
)

OPTIONAL_SUPPORT_STEP_FIELDS = ("comment",)

FIELD_LABELS_RU = {
    "date": "Дата",
    "responsible": "Ответственный",
    "action": "Что было сделано",
    "next_step": "Дальнейший шаг",
    "next_responsible": "Новый ответственный",
    "comment": "Комментарий",
}


def today_iso() -> str:
    return date.today().isoformat()


def missing_required_fields(step: dict[str, Any]) -> list[str]:
    missing = []
    for field in REQUIRED_SUPPORT_STEP_FIELDS:
        value = step.get(field)
        if value is None or str(value).strip() == "":
            missing.append(field)
    return missing


def validate_support_step(step: dict[str, Any]) -> dict[str, Any]:
    """Проверка и нормализация шага сопровождения."""
    normalized = {
        "date": (step.get("date") or "").strip(),
        "responsible": (step.get("responsible") or "").strip(),
        "action": (step.get("action") or "").strip(),
        "next_step": (step.get("next_step") or "").strip(),
        "next_responsible": (step.get("next_responsible") or "").strip(),
        "comment": (step.get("comment") or "").strip() or None,
    }
    missing = missing_required_fields(normalized)
    return {
        "ok": not missing,
        "missing": missing,
        "missing_labels": [FIELD_LABELS_RU[f] for f in missing],
        "step": normalized,
    }


def format_step_for_display(step: dict[str, Any]) -> dict[str, Any]:
    return {
        FIELD_LABELS_RU["date"]: step.get("date"),
        FIELD_LABELS_RU["responsible"]: step.get("responsible"),
        FIELD_LABELS_RU["action"]: step.get("action"),
        FIELD_LABELS_RU["next_step"]: step.get("next_step"),
        FIELD_LABELS_RU["next_responsible"]: step.get("next_responsible"),
        FIELD_LABELS_RU["comment"]: step.get("comment") or "—",
    }
