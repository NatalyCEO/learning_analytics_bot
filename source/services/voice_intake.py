"""Быстрый разбор голосовой/текстовой отметки посещаемости и оценок без LLM."""

from __future__ import annotations

import json
import re
from typing import Any

from source.services.attendance_parser import extract_names_from_free_text, parse_attendance_mode
from source.tools import PrepareAttendanceFromText

ATTENDANCE_MARKERS = (
    "отсутств",
    "присутств",
    "не был",
    "не была",
    "не были",
    "отметь",
    "отметить",
)

GRADE_MARKERS = (
    "оценк",
    "балл",
    "поставь оценку",
    "добавь оценку",
    "выставь",
    "grade",
    "четверк",
    "пятёрк",
    "пятерк",
    "тройк",
    "двойк",
)


def looks_like_grades(text: str) -> bool:
    lowered = (text or "").lower().replace("ё", "е")
    if any(m in lowered for m in GRADE_MARKERS):
        return True
    from source.services.grade_parser import parse_grades_text

    return bool(parse_grades_text(text or ""))


def looks_like_attendance(text: str) -> bool:
    lowered = (text or "").lower()
    if looks_like_grades(lowered):
        return False
    return any(m in lowered for m in ATTENDANCE_MARKERS)


def extract_group_ref(text: str) -> str | None:
    """Достать код группы вроде ИВТ-301 / ивт 301 (не «Сидорова 100»)."""
    raw = text or ""
    # Явный код с дефисом: ИВТ-301
    m = re.search(r"\b([а-яa-z]{2,4})\s*[-–—]\s*(\d{2,4})\b", raw, flags=re.I)
    if not m:
        # Без дефиса, но короткая аббревиатура: «ивт 301» / «ИВТ301»
        m = re.search(r"\b([а-яa-z]{2,4})(?:\s+|)(\d{2,4})\b", raw, flags=re.I)
        if m and len(m.group(1)) > 4:
            return None
    if not m:
        return None
    return f"{m.group(1).upper()}-{m.group(2)}"


def extract_discipline_ref(text: str, allowed_names: list[str] | None = None) -> str | None:
    lowered = (text or "").lower().replace("ё", "е")
    for name in allowed_names or []:
        if name.lower().replace("ё", "е") in lowered:
            return name
    aliases = {
        "программирован": "Программирование",
        "матанализ": "Математический анализ",
        "математическ": "Математический анализ",
        "математ": "Математический анализ",
        "баз данных": "Базы данных",
        "базы данных": "Базы данных",
        "бд": "Базы данных",
    }
    for key, full in aliases.items():
        if key in lowered:
            return full
    return None


def strip_context_tokens(text: str, *, group_ref: str | None, discipline: str | None) -> str:
    cleaned = text or ""
    cleaned = re.sub(
        r"\b([а-яa-z]{2,8})\s*[-\s]?\s*(\d{2,4})\b",
        " ",
        cleaned,
        flags=re.I,
    )
    if discipline:
        cleaned = re.sub(re.escape(discipline), " ", cleaned, flags=re.I)
    for noise in (
        "дисциплина",
        "предмет",
        "группа",
        "занятие",
        "пара",
        "по",
        "на",
    ):
        cleaned = re.sub(rf"\b{noise}\b", " ", cleaned, flags=re.I)
    return re.sub(r"\s+", " ", cleaned).strip()


def format_attendance_draft_reply(result: dict[str, Any], *, transcript: str | None = None) -> str:
    if result.get("error"):
        return f"Не удалось подготовить черновик: {result['error']}"
    if result.get("status") == "needs_clarification":
        questions = result.get("questions") or []
        return "Нужно уточнение:\n- " + "\n- ".join(questions)

    draft = result.get("draft") or {}
    unit = draft
    if not draft.get("discipline_name") and draft.get("drafts"):
        unit = draft["drafts"][0]
    records = draft.get("records") or unit.get("records") or []
    absent = [r["student_name"] for r in records if not r.get("present")]
    present = [r["student_name"] for r in records if r.get("present")]
    present_n = len(present)
    lines = []
    if transcript:
        lines.append(f"Расшифровка: «{transcript}»")
        lines.append("")
    lines.append("Черновик посещаемости (ещё не сохранён):")
    lines.append(f"• Группа: {draft.get('group_name') or unit.get('group_name')}")
    lines.append(
        f"• Дисциплина: {draft.get('discipline_name') or unit.get('discipline_name')}"
    )
    lines.append(f"• Дата: {draft.get('date') or unit.get('date')}")
    lines.append(f"• Присутствуют ({present_n}): " + (", ".join(present) if present else "—"))
    lines.append(
        "• Отсутствуют: " + (", ".join(absent) if absent else "—")
    )
    lines.append("")
    lines.append("Напишите «подтверждаю», чтобы сохранить, или «отмена».")
    return "\n".join(lines)


def prepare_attendance_from_transcript(store, session_id: str, transcript: str) -> dict[str, Any]:
    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    group_ref = extract_group_ref(transcript)
    discipline = extract_discipline_ref(transcript, allowed_disc)
    names_text = strip_context_tokens(transcript, group_ref=group_ref, discipline=discipline)
    if not extract_names_from_free_text(names_text):
        names_text = transcript

    raw = PrepareAttendanceFromText(
        group_ref=group_ref,
        discipline_name=discipline,
        names_text=names_text,
        mode=parse_attendance_mode(transcript),
    ).process(session_id)
    return json.loads(raw)


def format_grades_draft_reply(result: dict[str, Any], *, transcript: str | None = None) -> str:
    if result.get("error"):
        lines = [f"Не удалось подготовить черновик оценок: {result['error']}"]
        unmatched = result.get("unmatched") or []
        if unmatched:
            names = ", ".join(
                str(item.get("input") or item) for item in unmatched[:8]
            )
            lines.append(f"Не сопоставлены: {names}")
            lines.append(
                "Проверьте ФИО или укажите группу, например: "
                "«Смирнову Олегу 4 по программированию, группа ИВТ-302»."
            )
        return "\n".join(lines)
    if result.get("status") == "needs_clarification":
        questions = result.get("questions") or []
        lines = ["Нужно уточнение по оценкам:"]
        lines.extend(f"- {q}" for q in questions)
        lines.append("")
        lines.append(
            "Ответьте следующим сообщением (я помню исходную фразу), например: «Программирование»."
        )
        return "\n".join(lines)

    draft = result.get("draft") or {}
    records = draft.get("records") or []
    if not records:
        for unit in draft.get("drafts") or []:
            records.extend(unit.get("records") or [])

    lines = []
    if transcript:
        lines.append(f"Расшифровка: «{transcript}»")
        lines.append("")
    lines.append("Черновик оценок (ещё не сохранён):")
    lines.append(f"• Дисциплина: {draft.get('discipline_name')}")
    group_name = draft.get("group_name")
    if not group_name and records:
        group_name = records[0].get("group_name")
    lines.append(f"• Группа: {group_name or '—'}")
    lines.append(f"• Дата: {draft.get('date')}")
    for item in records[:15]:
        lines.append(
            f"  — {item.get('student_name')}: {item.get('grade_display') or item.get('grade')}"
        )
    if len(records) > 15:
        lines.append(f"  … и ещё {len(records) - 15}")
    lines.append("")
    lines.append("Напишите «подтверждаю», чтобы сохранить, или «отмена».")
    return "\n".join(lines)


def prepare_grades_from_transcript(store, session_id: str, transcript: str) -> dict[str, Any]:
    from source.services.grade_parser import build_grades_draft, parse_grades_text
    from source.tools import _grades_tool_response

    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    allowed_groups = session.get("allowed_group_names") or []
    # Группу из фразы — жёсткий фильтр; group_scope сессии НЕ навязываем:
    # иначе оценка студенту из другой группы (после прошлого фото) не находится.
    explicit_group = extract_group_ref(transcript)
    discipline = extract_discipline_ref(transcript, allowed_disc) or session.get("discipline_name")
    if not discipline or (not explicit_group and not session.get("group_scope")):
        from source.services.schedule_service import try_autofill_session_from_schedule

        try_autofill_session_from_schedule(store, session_id)
        session = store.get_session(session_id)
        discipline = discipline or session.get("discipline_name")
    if not discipline and len(allowed_disc) == 1:
        discipline = allowed_disc[0]
    if discipline and not explicit_group:
        auto = store.group_for_discipline(session_id, discipline)
        if auto:
            explicit_group = auto["name"]

    rows = parse_grades_text(transcript)
    if not rows:
        return {
            "status": "needs_clarification",
            "questions": [
                "Не удалось понять оценку из фразы. "
                "Скажите, например: «добавь Смирнову оценку 4 по базам данных»."
            ],
            "transcript": transcript,
            "kind": "grades",
        }
    if not discipline:
        return {
            "status": "needs_clarification",
            "questions": [
                "Укажите дисциплину. "
                + (f"Доступны: {', '.join(allowed_disc)}" if allowed_disc else "")
            ],
            "transcript": transcript,
            "kind": "grades",
            "parsed_rows": rows,
        }

    built = build_grades_draft(
        store,
        raw_entries=rows,
        discipline_name=discipline,
        group_ref=explicit_group,
        lesson_date=session.get("lesson_date") or store.today_iso(),
        allowed_group_refs=None if explicit_group else (allowed_groups or None),
    )
    # Если явно указанная/авто-группа не нашла студента — расширяем на все доступные группы
    if (
        built.get("error")
        and built.get("unmatched")
        and explicit_group
        and not extract_group_ref(transcript)
        and allowed_groups
    ):
        built = build_grades_draft(
            store,
            raw_entries=rows,
            discipline_name=discipline,
            group_ref=None,
            lesson_date=session.get("lesson_date") or store.today_iso(),
            allowed_group_refs=allowed_groups,
        )
    result = json.loads(_grades_tool_response(store, session_id, built))
    result["transcript"] = transcript
    result["kind"] = "grades"
    return result


def remember_pending_intake(store, session_id: str, *, kind: str, transcript: str, result: dict[str, Any]) -> None:
    """Сохранить незакрытый ввод (голос/текст), чтобы следующее сообщение продолжило его."""
    store.set_pending_intake(
        session_id,
        {
            "kind": kind,
            "transcript": transcript,
            "questions": result.get("questions") or [],
            "status": result.get("status"),
            "parsed_rows": result.get("parsed_rows"),
        },
    )


def try_resume_pending_intake(store, session_id: str, user_text: str) -> str | None:
    """Продолжить незакрытый ввод оценок/посещаемости после уточнения дисциплины/группы."""
    pending = store.get_pending_intake(session_id)
    if not pending:
        return None

    text = (user_text or "").strip()
    if not text:
        return None

    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    kind = pending.get("kind") or "grades"
    transcript = pending.get("transcript") or ""

    # Отмена незакрытого ввода
    lowered = text.lower()
    if lowered in {"отмена", "отменить", "cancel", "не надо"}:
        store.clear_pending_intake(session_id)
        return "Ок, черновик из голосового/предыдущего ввода отменён."

    # Принимаем короткое уточнение: дисциплина / группа / «программирование»
    discipline = extract_discipline_ref(text, allowed_disc)
    group_ref = extract_group_ref(text)
    looks_like_clarify = bool(discipline or group_ref) or (
        len(text) <= 80
        and any(
            name.lower() in lowered
            for name in (allowed_disc or [])
        )
    )
    if not looks_like_clarify and kind == "grades":
        # всё равно пробуем, если это одно слово из списка дисциплин не поймалось
        if not any(m in lowered for m in ("групп", "дисциплин", "предмет", "ивт", "програм", "матем", "баз")):
            return None

    updates: dict[str, Any] = {}
    if discipline:
        updates["discipline_name"] = discipline
    if group_ref:
        updates["group_scope"] = group_ref
    if updates:
        store.set_session_context(session_id, **updates)

    # склеиваем исходную фразу с уточнением (как история диалога)
    combined = f"{transcript}. Дисциплина/уточнение: {text}".strip()

    if kind == "grades":
        result = prepare_grades_from_transcript(store, session_id, combined)
        # если rows уже были в pending — гарантируем повтор с ними
        if result.get("status") == "needs_clarification" and pending.get("parsed_rows"):
            from source.services.grade_parser import build_grades_draft
            from source.tools import _grades_tool_response

            session = store.get_session(session_id)
            disc = session.get("discipline_name")
            if disc:
                explicit_group = extract_group_ref(text) or extract_group_ref(transcript)
                allowed_groups = session.get("allowed_group_names") or []
                built = build_grades_draft(
                    store,
                    raw_entries=pending["parsed_rows"],
                    discipline_name=disc,
                    group_ref=explicit_group,
                    lesson_date=session.get("lesson_date") or store.today_iso(),
                    allowed_group_refs=None if explicit_group else (allowed_groups or None),
                )
                if built.get("error") and built.get("unmatched") and explicit_group and allowed_groups:
                    built = build_grades_draft(
                        store,
                        raw_entries=pending["parsed_rows"],
                        discipline_name=disc,
                        group_ref=None,
                        lesson_date=session.get("lesson_date") or store.today_iso(),
                        allowed_group_refs=allowed_groups,
                    )
                result = json.loads(_grades_tool_response(store, session_id, built))
                result["transcript"] = transcript
                result["kind"] = "grades"

        if result.get("status") == "awaiting_confirmation":
            store.clear_pending_intake(session_id)
            return format_grades_draft_reply(result, transcript=transcript)

        remember_pending_intake(store, session_id, kind="grades", transcript=transcript, result=result)
        return format_grades_draft_reply(result, transcript=transcript)

    if kind == "attendance":
        result = prepare_attendance_from_transcript(store, session_id, combined)
        if result.get("status") == "awaiting_confirmation":
            store.clear_pending_intake(session_id)
            return format_attendance_draft_reply(result, transcript=transcript)
        remember_pending_intake(store, session_id, kind="attendance", transcript=transcript, result=result)
        return format_attendance_draft_reply(result, transcript=transcript)

    return None


def set_awaiting_input(store, session_id: str, kind: str | None) -> None:
    """kind: grades | attendance | None."""
    session = store.get_session(session_id)
    if kind:
        session["awaiting_input"] = kind
    else:
        session.pop("awaiting_input", None)


def _last_reply_asks_grades(last_reply: str) -> bool:
    text = (last_reply or "").lower()
    return any(
        m in text
        for m in (
            "внеси оценки",
            "внести оценки",
            "фамилия + оценка",
            "отправьте",
            "хотите внести оценки",
            "оценки по этой паре",
            "оценки по текущей",
            "пример текста",
            "фото ведомости",
        )
    )


def _last_reply_asks_attendance(last_reply: str) -> bool:
    text = (last_reply or "").lower()
    return any(
        m in text
        for m in (
            "посещаемост",
            "отсутствующ",
            "отметить посещаемост",
            "список отсутствующ",
            "кто отсутствовал",
            "фото журнала",
        )
    )


def try_handle_awaiting_lesson_input(store, session_id: str, user_text: str) -> str | None:
    """Продолжить ввод оценок/посещаемости после кнопки или явного запроса бота — без LLM.

    Пример: бот спросил оценки по паре → пользователь «Сидорова 100».
    """
    text = (user_text or "").strip()
    if not text or text.startswith("/"):
        return None

    session = store.get_session(session_id)
    awaiting = session.get("awaiting_input")
    last_reply = str(session.get("last_bot_reply") or "")

    kind: str | None = None
    if awaiting in {"grades", "attendance"}:
        kind = awaiting
    elif looks_like_grades(text) and (
        _last_reply_asks_grades(last_reply)
        or (
            session.get("discipline_name")
            and session.get("group_scope")
            and session.get("schedule_slot_id")
        )
    ):
        kind = "grades"
    elif looks_like_attendance(text) and _last_reply_asks_attendance(last_reply):
        kind = "attendance"
    elif (
        awaiting is None
        and looks_like_grades(text)
        and session.get("discipline_name")
        and session.get("group_scope")
    ):
        # контекст пары уже в сессии (после кнопки «Оценки»)
        kind = "grades"

    if not kind:
        return None

    lowered = text.lower()
    if lowered in {"отмена", "отменить", "cancel", "не надо"}:
        set_awaiting_input(store, session_id, None)
        store.clear_pending_intake(session_id)
        return "Ок, ввод отменён. Можете начать заново или выбрать другую кнопку."

    if not session.get("group_scope") or not session.get("discipline_name"):
        from source.services.schedule_service import try_autofill_session_from_schedule

        try_autofill_session_from_schedule(store, session_id)
        session = store.get_session(session_id)

    if kind == "grades":
        if not looks_like_grades(text):
            return None
        if not session.get("discipline_name"):
            set_awaiting_input(store, session_id, "grades")
            return (
                "Контекст пары ещё не задан. Укажите дисциплину (и группу, если нужно), "
                "например: «Программирование, ИВТ-301», затем снова список оценок."
            )
        result = prepare_grades_from_transcript(store, session_id, text)
        if result.get("status") == "needs_clarification":
            remember_pending_intake(store, session_id, kind="grades", transcript=text, result=result)
            set_awaiting_input(store, session_id, "grades")
            return format_grades_draft_reply(result, transcript=text)
        if result.get("error") and not result.get("draft"):
            set_awaiting_input(store, session_id, "grades")
            return format_grades_draft_reply(result, transcript=text)
        store.clear_pending_intake(session_id)
        set_awaiting_input(store, session_id, None)
        reply = format_grades_draft_reply(result, transcript=text)
        session["last_bot_reply"] = reply
        session["last_agent"] = "intake"
        return reply

    if kind == "attendance":
        names_text = text
        if not looks_like_attendance(text) and not any(
            m in lowered for m in ("отсут", "не был", "прогул")
        ):
            names_text = f"отсутствуют {text}"
        result = prepare_attendance_from_transcript(store, session_id, names_text)
        if result.get("status") == "needs_clarification" or result.get("error"):
            remember_pending_intake(
                store, session_id, kind="attendance", transcript=names_text, result=result
            )
            set_awaiting_input(store, session_id, "attendance")
            return format_attendance_draft_reply(result, transcript=text)
        store.clear_pending_intake(session_id)
        set_awaiting_input(store, session_id, None)
        reply = format_attendance_draft_reply(result, transcript=text)
        session["last_bot_reply"] = reply
        session["last_agent"] = "intake"
        return reply

    return None
