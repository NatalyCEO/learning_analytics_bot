"""Подтверждение/отмена активного черновика без лишних уточнений."""

from __future__ import annotations

import re
from typing import Any, Literal

from source.services.quick_capture import commit_quick_session_draft

DRAFT_TYPE_LABELS = {
    "attendance": "посещаемости",
    "grades": "оценок",
    "support_notes": "шагов сопровождения",
    "quick_session": "после пары (посещаемость/оценки/сопровождение)",
}

_CONFIRM_RE = re.compile(
    r"^\s*("
    r"подтверждаю|подтвердить|подтверди|подтверждение|"
    r"да[,.]?\s*(сохрани|сохранить|запиши|зафиксируй)|"
    r"сохрани(ть)?|запиши|зафиксируй"
    r")\s*[.!]?\s*$",
    re.IGNORECASE,
)

# Короткие «да/ок/давай» — подтверждение черновика ТОЛЬКО если черновик есть
_SOFT_CONFIRM_RE = re.compile(
    r"^\s*(ок|окей|okay|yes|ага|давай|\+|хорошо)\s*[.!]?\s*$",
    re.IGNORECASE,
)

_FOLLOWUP_RE = re.compile(
    r"^\s*("
    r"да|да[,.]?\s*хочу|хочу|давай|сделай|продолжай|"
    r"да[,.]?\s*сделай(\s+\w+){0,6}|"
    r"давай\s+оба|и\s+то\s+и\s+другое|оба|согласен|"
    r"да[,.]?\s*пожалуйста|конечно|давай\s+план|давай\s+отч[её]т|"
    r"кратк\w*(\s+вер\w*)?|коротк\w*(\s+вер\w*)?"
    r")\s*[.!]?\s*$",
    re.IGNORECASE,
)

_CANCEL_RE = re.compile(
    r"^\s*("
    r"отмена|отменить|отмени|"
    r"нет|не\s*надо|не\s*нужно|не\s*хочу|"
    r"не\s+сохраняй|не\s+сохранять|не\s+надо\s+сохранять|"
    r"удали\s+черновик|cancel|no"
    r")\s*[.!]?\s*$",
    re.IGNORECASE,
)

# Короткие отказы — отмена черновика только если черновик есть
_SOFT_CANCEL_RE = re.compile(
    r"^\s*(нет|неа|не\s*а|не\s*сейчас|потом|cancel|no)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def classify_draft_reply(text: str) -> Literal["confirm", "cancel", None]:
    """Короткий ответ пользователя про активный черновик."""
    cleaned = (text or "").strip()
    if not cleaned or len(cleaned) > 80:
        return None
    # Убираем служебные блоки, если вдруг пришли целиком
    if "Запрос пользователя:" in cleaned:
        cleaned = cleaned.split("Запрос пользователя:", 1)[-1].strip()
    if _CANCEL_RE.match(cleaned):
        return "cancel"
    if _CONFIRM_RE.match(cleaned):
        return "confirm"
    return None


def is_soft_confirm(text: str) -> bool:
    cleaned = (text or "").strip()
    if "Запрос пользователя:" in cleaned:
        cleaned = cleaned.split("Запрос пользователя:", 1)[-1].strip()
    return bool(_SOFT_CONFIRM_RE.match(cleaned))


def is_soft_cancel(text: str) -> bool:
    cleaned = (text or "").strip()
    if "Запрос пользователя:" in cleaned:
        cleaned = cleaned.split("Запрос пользователя:", 1)[-1].strip()
    return bool(_SOFT_CANCEL_RE.match(cleaned) or _CANCEL_RE.match(cleaned))


def is_dialog_followup(text: str) -> bool:
    """Короткое согласие продолжить предыдущее предложение агента (не черновик)."""
    cleaned = (text or "").strip()
    if "Запрос пользователя:" in cleaned:
        cleaned = cleaned.split("Запрос пользователя:", 1)[-1].strip()
    if not cleaned or len(cleaned) > 80:
        return False
    if _FOLLOWUP_RE.match(cleaned) or _SOFT_CONFIRM_RE.match(cleaned):
        return True
    # «Да, сделай краткую версию…» 
    if re.match(r"^\s*да[,.]?\s*сделай\b", cleaned, flags=re.IGNORECASE):
        return True
    if re.search(r"кратк\w*\s+вер", cleaned, flags=re.IGNORECASE) and len(cleaned) <= 80:
        return True
    return False


def format_pending_draft_block(store, session_id: str) -> str:
    draft = store.get_draft(session_id)
    if not draft:
        return ""
    dtype = draft.get("draft_type", "unknown")
    label = DRAFT_TYPE_LABELS.get(dtype, dtype)
    payload = draft.get("payload") or {}
    summary_bits: list[str] = []
    if dtype == "attendance":
        units = payload.get("drafts") or [payload]
        for unit in units:
            absent = [
                r.get("student_name") or r.get("full_name") or r.get("student_id")
                for r in unit.get("records") or []
                if not r.get("present", True)
            ]
            group = unit.get("group_name") or "?"
            disc = unit.get("discipline_name") or unit.get("discipline_id") or "?"
            summary_bits.append(
                f"{group} / {disc}: отсутствуют {', '.join(absent) if absent else '—'}"
            )
    elif dtype == "grades":
        units = payload.get("drafts") or [payload]
        summary_bits.append(f"записей: {sum(len(u.get('records') or []) for u in units)}")
    elif dtype == "support_notes":
        notes = payload.get("notes") or []
        names = [n.get("student_name") for n in notes if n.get("student_name")]
        summary_bits.append(f"студенты: {', '.join(names) if names else len(notes)}")
    elif dtype == "quick_session":
        sections = list((payload.get("sections") or {}).keys())
        summary_bits.append(f"секции: {', '.join(sections) if sections else '—'}")

    lines = [
        "[АКТИВНЫЙ ЧЕРНОВИК — ждёт подтверждения]",
        f"Тип: {label} ({dtype})",
        f"draft_id: {draft.get('draft_id')}",
    ]
    if summary_bits:
        lines.append("Кратко: " + "; ".join(summary_bits))
    lines.append(
        "Правило: если пользователь пишет «подтверждаю» / «сохрани» — "
        "сразу сохрани ЭТОТ черновик (ConfirmPendingDraft или Confirm*Draft). "
        "НЕ спрашивай, что именно подтверждать. "
        "Если «нет» / «отмена» — очисти черновик и кратко подтверди отмену "
        "(не начинай диалог заново с приветствием)."
    )
    return "\n".join(lines)


def commit_pending_draft(store, session_id: str) -> dict[str, Any]:
    draft = store.get_draft(session_id)
    if not draft:
        raise ValueError("Активный черновик не найден. Сначала подготовьте данные.")

    dtype = draft["draft_type"]
    if dtype == "attendance":
        result = store.commit_attendance_draft(session_id)
    elif dtype == "grades":
        result = store.commit_grades_draft(session_id)
    elif dtype == "support_notes":
        result = store.commit_support_draft(session_id)
    elif dtype == "quick_session":
        result = commit_quick_session_draft(store, session_id)
    else:
        raise ValueError(f"Неизвестный тип черновика: {dtype}")
    return {"draft_type": dtype, **result}


def cancel_pending_draft(store, session_id: str) -> dict[str, Any]:
    draft = store.get_draft(session_id)
    if not draft:
        return {"status": "cancelled", "message": "Активного черновика не было."}
    dtype = draft["draft_type"]
    label = DRAFT_TYPE_LABELS.get(dtype, dtype)
    payload = draft.get("payload") or {}
    hint = ""
    if dtype == "support_notes":
        notes = payload.get("notes") or payload.get("steps") or []
        names = [n.get("student_name") for n in notes if n.get("student_name")]
        if names:
            hint = f" ({', '.join(names)})"
    elif dtype == "attendance":
        units = payload.get("drafts") or [payload]
        groups = [u.get("group_name") for u in units if u.get("group_name")]
        if groups:
            hint = f" ({', '.join(groups)})"
    store.clear_draft(session_id)
    return {
        "status": "cancelled",
        "draft_type": dtype,
        "message": (
            f"Черновик {label}{hint} не сохранён — отменила.\n"
            "Можете поправить данные и прислать снова или спросить другое "
            "(задачи, риск, история по студенту)."
        ),
    }


def format_commit_reply(result: dict[str, Any]) -> str:
    dtype = result.get("draft_type")
    label = DRAFT_TYPE_LABELS.get(dtype, dtype or "данных")

    if dtype == "attendance":
        lines = [
            f"Готово — посещаемость сохранена ({result.get('saved_records', 0)} записей).",
            f"Дата: {result.get('date')}, группы: {', '.join(g for g in (result.get('groups') or []) if g)}.",
        ]
        students = result.get("students") or []
        absent = [s for s in students if not s.get("present")]
        if absent:
            names = ", ".join(s.get("full_name", "?") for s in absent)
            lines.append(f"Отсутствовали: {names}.")
        return "\n".join(lines)

    if dtype == "grades":
        return (
            f"Готово — оценки сохранены ({result.get('saved_records', 0)} записей).\n"
            f"Дисциплина: {result.get('discipline')}, дата: {result.get('date')}."
        )

    if dtype == "support_notes":
        steps = result.get("steps") or []
        names = ", ".join(s.get("student_name", "?") for s in steps)
        return (
            f"Готово — шаги сопровождения сохранены ({result.get('saved_notes', 0)}).\n"
            f"Студенты: {names or '—'}."
        )

    if dtype == "quick_session":
        saved = result.get("saved") or result
        parts = []
        if saved.get("attendance"):
            parts.append("посещаемость")
        if saved.get("grades"):
            parts.append("оценки")
        if saved.get("support"):
            parts.append("сопровождение")
        what = ", ".join(parts) if parts else "данные"
        return f"Готово — сохранено после пары: {what}."

    return f"Готово — черновик {label} сохранён."


def last_message_asks_confirmation(text: str) -> bool:
    """Предыдущий ответ агента просит подтвердить создание/сохранение."""
    t = (text or "").lower()
    markers = (
        "подтверд",
        "согласны",
        "сохранить",
        "сохраняем",
        "создать шаг",
        "создать задач",
        "подтвердить создание",
        "создаём",
        "записать",
        "зафиксир",
        "шаг сопровождения",
        "подготовить черновик",
        "написать «подтверждаю»",
        "напишите «подтверждаю»",
    )
    return any(m in t for m in markers)


def try_handle_proposal_reply(store, session_id: str, user_text: str) -> str | None:
    """Отказ/согласие на текстовое предложение агента (без formal draft в store).

    Типичный сбой: агент спросил «Подтвердить создание?» без Prepare*/draft,
    пользователь пишет «нет» → раньше уходило в LLM и начиналось с приветствия.
    """
    if store.get_draft(session_id):
        return None

    session = store.get_session(session_id)
    prev = session.get("last_bot_reply") or ""
    if not prev or not last_message_asks_confirmation(prev):
        return None

    action = classify_draft_reply(user_text)
    declining = action == "cancel" or is_soft_cancel(user_text)
    accepting = (
        action == "confirm"
        or is_soft_confirm(user_text)
        or bool(re.match(r"^\s*да\s*[.!]?\s*$", (user_text or "").strip(), re.I))
    )

    if declining:
        msg = (
            "Хорошо, не создаю и не сохраняю.\n"
            "Можете переформулировать (например, другую дату или ответственного) "
            "или спросить другое: открытые задачи, риск, история по студенту."
        )
        session["last_bot_reply"] = msg
        return msg

    if accepting:
        # Не отвечаем здесь текстом — агент подставит прошлый оффер и доведёт через tools.
        session["pending_proposal_accept"] = True
        return None

    return None


def try_handle_draft_reply(store, session_id: str, user_text: str) -> str | None:
    """Если это короткое подтверждение/отмена при активном черновике — обработать без LLM."""
    action = classify_draft_reply(user_text)
    draft = store.get_draft(session_id)

    # «ок» / «давай» подтверждают только при живом черновике
    if action is None and draft and is_soft_confirm(user_text):
        action = "confirm"
    # «нет» отменяет только при живом черновике
    if action is None and draft and is_soft_cancel(user_text):
        action = "cancel"

    if not action:
        return None

    if action == "confirm":
        if not draft:
            # Не перехватываем: это может быть «да» на предложение агента
            return None
        try:
            result = commit_pending_draft(store, session_id)
            return format_commit_reply(result)
        except ValueError as exc:
            return str(exc)

    if action == "cancel":
        if not draft:
            return None
        result = cancel_pending_draft(store, session_id)
        return result["message"]

    return None
