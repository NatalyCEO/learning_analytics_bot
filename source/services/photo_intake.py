"""Прямой разбор фото журнала/ведомости без ожидания LLM."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from source.services.attendance_parser import build_attendance_drafts_from_journal
from source.services.voice_intake import (
    extract_discipline_ref,
    extract_group_ref,
    format_attendance_draft_reply,
)
from source.tools import PrepareAttendanceFromPhoto, PrepareGradesFromPhoto

GRADE_MARKERS = (
    "оценк",
    "балл",
    "ведомост",
    "grade",
    "поставил",
    "поставила",
    "выставил",
)
ATTENDANCE_MARKERS = (
    "посещаем",
    "отметь",
    "отметить",
    "присутств",
    "отсутств",
    "журнал",
    "attendance",
)
CLARIFICATION_MARKERS = (
    "групп",
    "дисциплин",
    "предмет",
    "ивт",
    "матанализ",
    "математ",
    "программирован",
    "баз",
    "это ",
    "для ",
    "иванов",
    "петров",
    "сидоров",
    "волков",
)


def caption_says_attendance(caption: str | None) -> bool:
    """Явная просьба отметить посещаемость в подписи/тексте."""
    lowered = (caption or "").lower().replace("ё", "е")
    return any(m in lowered for m in ATTENDANCE_MARKERS)


def caption_says_grades(caption: str | None) -> bool:
    lowered = (caption or "").lower().replace("ё", "е")
    return any(m in lowered for m in GRADE_MARKERS)


def detect_photo_intent(caption: str | None) -> Literal["grades", "attendance"]:
    if caption_says_grades(caption) and not caption_says_attendance(caption):
        return "grades"
    if caption_says_attendance(caption):
        return "attendance"
    return "attendance"


def ocr_looks_like_grades(text: str) -> bool:
    """Эвристика: на листке «Фамилия 4» / «Фамилия — 5» скорее оценки, чем журнал."""
    from source.services.grade_parser import parse_grades_text

    text = (text or "").strip()
    if not text:
        return False
    if parse_grades_text(text):
        return True
    # «Волков 3», «Иванов 4.5»
    if re.search(
        r"(?m)^[А-ЯЁA-Z][а-яёa-z\-]{2,}(?:\s+[А-ЯЁA-Z]\.?){0,2}\s+[1-5](?:[.,]\d)?\s*$",
        text,
    ):
        return True
    if re.search(
        r"[А-ЯЁA-Z][а-яёa-z\-]{2,}\s*[-–—:]\s*[1-5](?:[.,]\d)?",
        text,
    ):
        return True
    return False


def looks_like_photo_clarification(text: str, pending: dict | None = None) -> bool:
    lowered = (text or "").lower().strip()
    if not lowered or len(lowered) > 220:
        return False
    if detect_photo_intent(lowered) == "grades":
        return True
    if pending and (pending.get("ambiguous") or pending.get("last_status") == "needs_clarification"):
        return True
    if extract_group_ref(lowered) or extract_discipline_ref(lowered):
        return True
    return any(m in lowered for m in CLARIFICATION_MARKERS)


def _resolve_defaults(store, session_id: str, caption: str | None) -> dict[str, str | None]:
    session = store.get_session(session_id)
    text = caption or ""
    allowed_disc = session.get("allowed_discipline_names") or []
    group_ref = extract_group_ref(text) or session.get("group_scope")
    discipline = extract_discipline_ref(text, allowed_disc) or session.get("discipline_name")

    # Автоподстановка из расписания, если контекст пуст
    if not group_ref or not discipline:
        from source.services.schedule_service import try_autofill_session_from_schedule

        try_autofill_session_from_schedule(store, session_id)
        session = store.get_session(session_id)
        group_ref = group_ref or session.get("group_scope")
        discipline = discipline or session.get("discipline_name")

    if not discipline and len(allowed_disc) == 1:
        discipline = allowed_disc[0]
    if discipline and not group_ref:
        auto_group = store.group_for_discipline(session_id, discipline)
        if auto_group:
            group_ref = auto_group["name"]
    if not group_ref:
        allowed_groups = session.get("allowed_group_names") or []
        if len(allowed_groups) == 1:
            group_ref = allowed_groups[0]
    return {
        "group_ref": group_ref,
        "discipline_name": discipline,
        "lesson_date": session.get("lesson_date") or store.today_iso(),
    }


def build_name_resolutions_from_reply(
    user_text: str,
    ambiguous: list[dict[str, Any]] | None,
    *,
    group_ref: str | None = None,
) -> dict[str, str]:
    """Собрать name_resolutions из ответа пользователя и списка ambiguous."""
    resolutions: dict[str, str] = {}
    ambiguous = ambiguous or []
    text = (user_text or "").strip()
    lowered = text.lower()
    group_from_text = extract_group_ref(text) or group_ref

    for item in ambiguous:
        raw = (item.get("input") or "").strip()
        if not raw:
            continue
        options = item.get("options") or []

        # «Иванов — Иванов Иван» / «Иванов: ИВТ-301»
        for opt in options:
            full = (opt.get("full_name") or "").lower()
            if full and full in lowered:
                resolutions[raw] = opt["full_name"]
                break
            sid = (opt.get("student_id") or "").lower()
            if sid and sid in lowered:
                resolutions[raw] = opt["student_id"]
                break
        if raw in resolutions:
            continue

        # Ответ только группой: «ИВТ-301» → кандидат из этой группы
        if group_from_text:
            g_compact = re.sub(r"[\s\-]+", "", group_from_text.lower())
            matches = []
            for opt in options:
                og = re.sub(r"[\s\-]+", "", (opt.get("group_name") or "").lower())
                if og == g_compact or group_from_text.lower() in (opt.get("group_name") or "").lower():
                    matches.append(opt)
            if len(matches) == 1:
                resolutions[raw] = matches[0].get("full_name") or matches[0]["student_id"]
                continue
            if matches:
                resolutions[raw] = group_from_text

        # Если одна неоднозначность и пользователь назвал только группу — уже обработано
        # Если пользователь написал только ФИО без фамилии-ключа
        if len(ambiguous) == 1 and text and ":" not in text and "—" not in text:
            for opt in options:
                if (opt.get("full_name") or "").lower() == lowered:
                    resolutions[raw] = opt["full_name"]
                    break

    return resolutions


def format_grades_draft_reply(result: dict[str, Any], *, caption: str | None = None) -> str:
    if result.get("error"):
        return f"Не удалось разобрать оценки с фото: {result['error']}"
    if result.get("status") == "needs_clarification":
        questions = result.get("questions") or []
        body = "Нужно уточнение по фото оценок:\n- " + "\n- ".join(questions)
        return body + "\n\nОтветьте коротко, например: «группа ИВТ-301»."

    draft = result.get("draft") or {}
    records = draft.get("records") or []
    if not records:
        for unit in draft.get("drafts") or []:
            records.extend(unit.get("records") or [])

    lines = ["Черновик оценок (ещё не сохранён):"]
    lines.append(f"• Дисциплина: {draft.get('discipline_name')}")
    lines.append(f"• Дата: {draft.get('date')}")
    lines.append(f"• Группа: {draft.get('group_name')}")
    if draft.get("journal_format_label"):
        lines.append(f"• Формат: {draft['journal_format_label']}")
    preview = records[:12]
    for item in preview:
        lines.append(
            f"  — {item.get('student_name')}: {item.get('grade_display') or item.get('grade')}"
        )
    if len(records) > len(preview):
        lines.append(f"  … и ещё {len(records) - len(preview)}")
    unmatched = draft.get("unmatched") or result.get("unmatched") or []
    if unmatched:
        lines.append("Не сопоставлены: " + ", ".join(str(x) for x in unmatched[:8]))
    lines.append("")
    lines.append("Напишите «подтверждаю», чтобы сохранить, или «отмена».")
    return "\n".join(lines)


def format_photo_attendance_reply(result: dict[str, Any]) -> str:
    if result.get("status") == "needs_clarification":
        questions = result.get("questions") or []
        lines = ["Нужно уточнение по фото посещаемости:"]
        lines.extend(f"- {q}" for q in questions)
        if result.get("error"):
            lines.append(f"- {result['error']}")
        lines.append("")
        ambiguous = result.get("ambiguous") or []
        if ambiguous:
            examples = []
            for item in ambiguous[:2]:
                raw = item.get("input") or "Фамилия"
                opts = item.get("options") or []
                if opts:
                    g = opts[0].get("group_name") or "ИВТ-301"
                    fio = opts[0].get("full_name") or ""
                    examples.append(f"«{raw} — {g}»" + (f" или «{fio}»" if fio else ""))
            lines.append("Ответьте, например: " + "; ".join(examples) if examples else "Укажите группу или полное ФИО.")
        else:
            lines.append(
                "Ответьте, например: «группа ИВТ-302». "
                "Если это оценки, а не посещаемость — напишите «это оценки»."
            )
        return "\n".join(lines)

    if result.get("error"):
        preview = result.get("parsed_preview") or {}
        groups = preview.get("groups_on_photo") or []
        lines = [f"Не удалось собрать черновик: {result['error']}"]
        if groups:
            lines.append("На фото распознаны заголовки: " + ", ".join(str(g) for g in groups))
        lines.append("")
        lines.append(
            "Уточните дисциплину и группу — я повторно разберу то же фото.\n"
            "Пример: «математический анализ, ИВТ-301»"
        )
        return "\n".join(lines)

    base = format_attendance_draft_reply(result)
    draft = result.get("draft") or {}
    extras = []
    if draft.get("journal_format_label"):
        extras.append(f"Формат фото: {draft['journal_format_label']}")
    if draft.get("source"):
        extras.append(f"Источник распознавания: {draft['source']}")
    unmatched = draft.get("unmatched") or []
    warnings = draft.get("warnings") or []
    if unmatched:
        extras.append("Не сопоставлены: " + ", ".join(str(x) for x in unmatched[:10]))
    if warnings:
        extras.append("Замечания: " + "; ".join(str(x) for x in warnings[:5]))
    if not extras:
        return base
    parts = base.rsplit("\n\n", 1)
    if len(parts) == 2:
        return parts[0] + "\n" + "\n".join(extras) + "\n\n" + parts[1]
    return base + "\n" + "\n".join(extras)


def photo_result_ready(result: dict[str, Any]) -> bool:
    if result.get("status") != "awaiting_confirmation":
        return False
    draft = result.get("draft") or {}
    return bool(draft.get("drafts") or draft.get("records"))


def remember_pending_photo(
    store,
    session_id: str,
    *,
    image_path: str,
    kind: str,
    caption: str | None,
    prefer_vlm: bool,
    result: dict[str, Any],
    name_resolutions: dict[str, str] | None = None,
    allowed_group_refs: list[str] | None = None,
) -> None:
    prev = store.get_pending_photo(session_id) or {}
    merged_resolutions = dict(prev.get("name_resolutions") or {})
    merged_resolutions.update(name_resolutions or {})
    merged_groups = list(allowed_group_refs or prev.get("allowed_group_refs") or [])
    parsed = result.get("parsed") or (result.get("draft") or {}).get("parsed") or prev.get("parsed")
    ocr_text = result.get("ocr_text") or prev.get("ocr_text")
    store.set_pending_photo(
        session_id,
        {
            "image_path": image_path,
            "kind": kind,
            "caption": caption,
            "prefer_vlm": prefer_vlm,
            "last_status": result.get("status"),
            "questions": result.get("questions") or [],
            "error": result.get("error"),
            "ambiguous": result.get("ambiguous") or [],
            "name_resolutions": merged_resolutions,
            "allowed_group_refs": merged_groups,
            "parsed": parsed,
            "ocr_text": ocr_text,
        },
    )


def _wrap_attendance_built(
    store,
    session_id: str,
    built: dict[str, Any],
    *,
    lesson_date: str,
    parsed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if built.get("status") == "needs_clarification":
        return {**built, "parsed": built.get("parsed") or parsed}
    if "error" in built:
        return {**built, "parsed": parsed}
    drafts = built["drafts"]
    payload = {
        "journal_format": built["format"],
        "journal_format_label": built["format_label"],
        "confidence": built.get("confidence"),
        "notes": built.get("notes"),
        "source": built.get("source"),
        "dates_found": built.get("dates_found"),
        "selected_date_from_photo": built.get("selected_date_from_photo"),
        "unmatched": built.get("unmatched", []),
        "ambiguous": built.get("ambiguous", []),
        "warnings": built.get("warnings", []),
        "detected_groups": built.get("detected_groups", []),
        "drafts": drafts,
        "records": drafts[0]["records"] if len(drafts) == 1 else [],
        "discipline_id": drafts[0]["discipline_id"],
        "discipline_name": drafts[0].get("discipline_name"),
        "date": lesson_date or drafts[0].get("date"),
        "group_name": (
            drafts[0]["group_name"] if len(drafts) == 1 else "несколько групп"
        ),
        "parsed": parsed,
    }
    draft_id = store.save_draft(session_id, "attendance", payload)
    return {
        "draft_id": draft_id,
        "status": "awaiting_confirmation",
        "draft": payload,
        "parsed": parsed,
    }


def prepare_attendance_from_cached_parsed(
    store,
    session_id: str,
    parsed: dict[str, Any],
    *,
    caption: str | None = None,
    name_resolutions: dict[str, str] | None = None,
    allowed_group_refs: list[str] | None = None,
) -> dict[str, Any]:
    defaults = _resolve_defaults(store, session_id, caption)
    if not defaults["discipline_name"]:
        allowed = store.get_session(session_id).get("allowed_discipline_names") or []
        return {
            "status": "needs_clarification",
            "questions": [
                "Укажите дисциплину. "
                + (f"Доступны: {', '.join(allowed)}" if allowed else "")
            ],
            "parsed": parsed,
        }
    groups = list(allowed_group_refs or [])
    if defaults["group_ref"] and defaults["group_ref"] not in groups:
        groups = [defaults["group_ref"], *groups]
    built = build_attendance_drafts_from_journal(
        store,
        parsed,
        discipline_name=defaults["discipline_name"],
        lesson_date=defaults["lesson_date"],
        group_ref=defaults["group_ref"],
        allowed_group_refs=groups or None,
        name_resolutions=name_resolutions,
    )
    return _wrap_attendance_built(
        store,
        session_id,
        built,
        lesson_date=defaults["lesson_date"],
        parsed=parsed,
    )


def prepare_attendance_from_ocr_text(
    store,
    session_id: str,
    ocr_text: str,
    *,
    caption: str | None = None,
    group_ref: str | None = None,
    discipline_name: str | None = None,
    lesson_date: str | None = None,
) -> dict[str, Any] | None:
    """OCR-список ФИО → черновик посещаемости (present_list). None — имён нет."""
    from source.services.attendance_parser import extract_names_from_free_text
    from source.tools import PrepareAttendanceFromText

    text = ocr_text or ""
    cleaned = re.sub(
        r"(?m)([А-ЯЁA-Z][а-яёa-z\-]+(?:\s+[А-ЯЁA-Z][а-яёa-z\-]*){0,2})"
        r"\s*[-–—:]?\s*[1-5](?:[.,]\d)?\s*$",
        r"\1",
        text,
    )
    names = extract_names_from_free_text(cleaned)
    if not names:
        return None

    defaults = _resolve_defaults(store, session_id, caption)
    raw = PrepareAttendanceFromText(
        group_ref=group_ref or defaults["group_ref"],
        discipline_name=discipline_name or defaults["discipline_name"],
        lesson_date=lesson_date or defaults["lesson_date"],
        names_text="\n".join(names),
        mode="present_list",
    ).process(session_id)
    result = json.loads(raw)
    result["ocr_text"] = text
    result["source"] = "ocr_attendance_names"
    return result


def prepare_grades_from_ocr_text(
    store,
    session_id: str,
    ocr_text: str,
    *,
    caption: str | None = None,
    name_resolutions: dict[str, str] | None = None,
    allowed_group_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Простой путь: OCR-текст → черновик оценок (для листков «Фамилия оценка»)."""
    from source.services.grade_parser import build_grades_draft, parse_grades_text
    from source.tools import _grades_tool_response

    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    combined = f"{caption or ''}\n{ocr_text or ''}"
    defaults = _resolve_defaults(store, session_id, combined)
    if not defaults["discipline_name"]:
        defaults["discipline_name"] = extract_discipline_ref(combined, allowed_disc)
    # если дисциплина есть только в OCR и не в session defaults
    if not defaults["discipline_name"]:
        return {
            "status": "needs_clarification",
            "questions": [
                "Укажите дисциплину для оценок. "
                + (f"Доступны: {', '.join(allowed_disc)}" if allowed_disc else "")
            ],
            "ocr_text": ocr_text,
        }

    if defaults["discipline_name"] and not defaults["group_ref"]:
        auto_group = store.group_for_discipline(session_id, defaults["discipline_name"])
        if auto_group:
            defaults["group_ref"] = auto_group["name"]

    rows = parse_grades_text(ocr_text)
    if not rows:
        return {
            "status": "needs_clarification",
            "questions": [
                "Не удалось найти строки «фамилия — оценка» на фото. "
                "Напишите оценки текстом, например: «Волков 3»."
            ],
            "ocr_text": ocr_text,
        }

    groups = list(allowed_group_refs or [])
    if defaults["group_ref"] and defaults["group_ref"] not in groups:
        groups = [defaults["group_ref"], *groups]

    built = build_grades_draft(
        store,
        raw_entries=rows,
        discipline_name=defaults["discipline_name"],
        group_ref=defaults["group_ref"],
        lesson_date=defaults["lesson_date"],
        allowed_group_refs=groups or None,
        name_resolutions=name_resolutions,
    )
    raw = _grades_tool_response(store, session_id, built)
    result = json.loads(raw)
    result["ocr_text"] = ocr_text
    result["source"] = "ocr_grades_text"
    return result


def prepare_from_photo(
    store,
    session_id: str,
    image_path: str,
    caption: str | None = None,
    *,
    prefer_vlm: bool = True,
    force_kind: str | None = None,
    name_resolutions: dict[str, str] | None = None,
    allowed_group_refs: list[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Вернуть (kind, result_dict). kind = attendance|grades."""
    from source.services.ocr import recognize_image_text

    ocr_text = ""
    try:
        ocr_text = recognize_image_text(image_path)
    except Exception:
        ocr_text = ""

    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    # дисциплина/группа могут быть только на фото
    if ocr_text:
        disc_from_ocr = extract_discipline_ref(ocr_text, allowed_disc)
        if disc_from_ocr and not session.get("discipline_name"):
            store.set_session_context(session_id, discipline_name=disc_from_ocr)
            auto_group = store.group_for_discipline(session_id, disc_from_ocr)
            if auto_group and not session.get("group_scope"):
                store.set_session_context(session_id, group_scope=auto_group["name"])

    # Приоритет: force_kind > явная подпись > OCR-эвристика > default attendance.
    # force_kind="attendance" нельзя перебивать OCR («Фамилия 4» бывает и в журнале).
    if force_kind in {"attendance", "grades"}:
        intent = force_kind
    elif caption_says_attendance(caption):
        intent = "attendance"
    elif caption_says_grades(caption):
        intent = "grades"
    elif ocr_looks_like_grades(ocr_text):
        intent = "grades"
    else:
        intent = "attendance"

    keep_attendance = intent == "attendance" and (
        force_kind == "attendance" or caption_says_attendance(caption)
    )

    defaults = _resolve_defaults(
        store,
        session_id,
        f"{caption or ''}\n{ocr_text or ''}".strip() or caption,
    )

    if intent == "grades":
        # сначала быстрый разбор OCR-текста (листок «Волков 3»)
        if ocr_text:
            quick = prepare_grades_from_ocr_text(
                store,
                session_id,
                ocr_text,
                caption=caption,
                name_resolutions=name_resolutions,
                allowed_group_refs=allowed_group_refs,
            )
            if photo_result_ready(quick):
                return "grades", quick
            if quick.get("status") == "needs_clarification" and not prefer_vlm:
                return "grades", quick

        if not defaults["discipline_name"]:
            return (
                "grades",
                {
                    "status": "needs_clarification",
                    "questions": [
                        "Укажите дисциплину для оценок. "
                        + (
                            f"Доступны: {', '.join(allowed_disc)}"
                            if allowed_disc
                            else ""
                        )
                    ],
                    "ocr_text": ocr_text,
                },
            )

        groups = list(allowed_group_refs or [])
        if defaults["group_ref"] and defaults["group_ref"] not in groups:
            groups = [defaults["group_ref"], *groups]
        raw = PrepareGradesFromPhoto(
            image_path=image_path,
            discipline_name=defaults["discipline_name"],
            lesson_date=defaults["lesson_date"],
            group_ref=defaults["group_ref"],
            prefer_vlm=prefer_vlm,
            name_resolutions=name_resolutions,
            allowed_group_refs=groups or None,
        ).process(session_id)
        result = json.loads(raw)
        if ocr_text:
            result["ocr_text"] = ocr_text
        # если VLM не справился, а OCR-текст похож на оценки — fallback
        if not photo_result_ready(result) and ocr_text and ocr_looks_like_grades(ocr_text):
            quick = prepare_grades_from_ocr_text(
                store,
                session_id,
                ocr_text,
                caption=caption,
                name_resolutions=name_resolutions,
                allowed_group_refs=groups or None,
            )
            if photo_result_ready(quick) or quick.get("status") == "needs_clarification":
                return "grades", quick
        return "grades", result

    if not defaults["discipline_name"]:
        # для посещаемости без дисциплины — но если OCR похож на оценки, уже ушли выше
        return (
            "attendance",
            {
                "status": "needs_clarification",
                "questions": [
                    "Укажите дисциплину. "
                    + (f"Доступны: {', '.join(allowed_disc)}" if allowed_disc else "")
                    + " Если это оценки — напишите «это оценки»."
                ],
                "ocr_text": ocr_text,
            },
        )

    groups = list(allowed_group_refs or [])
    if defaults["group_ref"] and defaults["group_ref"] not in groups:
        groups = [defaults["group_ref"], *groups]

    raw = PrepareAttendanceFromPhoto(
        image_path=image_path,
        discipline_name=defaults["discipline_name"],
        lesson_date=defaults["lesson_date"],
        group_ref=defaults["group_ref"],
        prefer_vlm=prefer_vlm,
        name_resolutions=name_resolutions,
        allowed_group_refs=groups or None,
    ).process(session_id)
    result = json.loads(raw)
    if ocr_text:
        result["ocr_text"] = ocr_text

    # Явный режим посещаемости + OCR со списком ФИО (часто «Фамилия 4»):
    # журнал-VLM может не сработать — соберём present_list из имён.
    if keep_attendance and not photo_result_ready(result) and ocr_text:
        att = prepare_attendance_from_ocr_text(
            store,
            session_id,
            ocr_text,
            caption=caption,
            group_ref=defaults["group_ref"],
            discipline_name=defaults["discipline_name"],
            lesson_date=defaults["lesson_date"],
        )
        if att and (
            photo_result_ready(att) or att.get("status") == "needs_clarification"
        ):
            return "attendance", att

    # Attendance провалился, а OCR похож на оценки → переключаемся
    # только если пользователь НЕ просил посещаемость явно / через force_kind.
    if (
        not photo_result_ready(result)
        and not keep_attendance
        and ocr_text
        and ocr_looks_like_grades(ocr_text)
    ):
        grades_result = prepare_grades_from_ocr_text(
            store,
            session_id,
            ocr_text,
            caption=caption,
            name_resolutions=name_resolutions,
            allowed_group_refs=groups or None,
        )
        if photo_result_ready(grades_result) or grades_result.get("status") == "needs_clarification":
            return "grades", grades_result

    return "attendance", result


def try_resume_pending_photo(store, session_id: str, user_text: str) -> str | None:
    """Если ждём уточнение по фото — применить ответ и переразобрать то же изображение."""
    pending = store.get_pending_photo(session_id)
    if not pending:
        return None
    if not looks_like_photo_clarification(user_text, pending):
        return None

    session = store.get_session(session_id)
    allowed_disc = session.get("allowed_discipline_names") or []
    group_ref = extract_group_ref(user_text)
    discipline = extract_discipline_ref(user_text, allowed_disc)

    updates: dict[str, Any] = {}
    if discipline:
        updates["discipline_name"] = discipline
    if group_ref:
        updates["group_scope"] = group_ref
    if updates:
        store.set_session_context(session_id, **updates)

    disc_name = updates.get("discipline_name") or session.get("discipline_name")
    if disc_name and not (updates.get("group_scope") or session.get("group_scope")):
        auto_group = store.group_for_discipline(session_id, disc_name)
        if auto_group:
            store.set_session_context(session_id, group_scope=auto_group["name"])
            group_ref = group_ref or auto_group["name"]

    session = store.get_session(session_id)
    effective_group = group_ref or session.get("group_scope")

    resolutions = dict(pending.get("name_resolutions") or {})
    resolutions.update(
        build_name_resolutions_from_reply(
            user_text,
            pending.get("ambiguous") or [],
            group_ref=effective_group,
        )
    )

    allowed_groups = list(pending.get("allowed_group_refs") or [])
    if effective_group and effective_group not in allowed_groups:
        allowed_groups.append(effective_group)

    caption_bits = []
    if pending.get("caption"):
        caption_bits.append(pending["caption"])
    caption_bits.append(user_text)
    caption = ", ".join(caption_bits)

    # Пользователь сказал, что это оценки — переключаем режим
    switch_to_grades = detect_photo_intent(user_text) == "grades"
    kind = "grades" if switch_to_grades else (pending.get("kind") or "attendance")

    if switch_to_grades:
        ocr_text = pending.get("ocr_text") or ""
        if ocr_text and ocr_looks_like_grades(ocr_text):
            result = prepare_grades_from_ocr_text(
                store,
                session_id,
                ocr_text,
                caption=caption,
                name_resolutions=resolutions or None,
                allowed_group_refs=allowed_groups or None,
            )
        else:
            kind, result = prepare_from_photo(
                store,
                session_id,
                pending["image_path"],
                caption,
                prefer_vlm=True,
                force_kind="grades",
                name_resolutions=resolutions or None,
                allowed_group_refs=allowed_groups or None,
            )
    elif pending.get("parsed") and kind != "grades":
        # не гоняем Vision повторно — берём закэшированный разбор посещаемости
        result = prepare_attendance_from_cached_parsed(
            store,
            session_id,
            pending["parsed"],
            caption=caption,
            name_resolutions=resolutions or None,
            allowed_group_refs=allowed_groups or None,
        )
        kind = "attendance"
        # Не переключаемся на оценки сами: для смены пользователь пишет «это оценки».
    elif kind == "attendance" and (pending.get("ocr_text") or ""):
        # После уточнения дисциплины/группы собираем посещаемость из OCR,
        # не отдавая управление эвристике оценок.
        ocr_text = pending.get("ocr_text") or ""
        result = prepare_attendance_from_ocr_text(
            store,
            session_id,
            ocr_text,
            caption=caption,
            group_ref=effective_group,
            discipline_name=session.get("discipline_name"),
        )
        if result and (
            photo_result_ready(result)
            or result.get("status") == "needs_clarification"
            or result.get("error")
        ):
            kind = "attendance"
        else:
            kind, result = prepare_from_photo(
                store,
                session_id,
                pending["image_path"],
                caption,
                prefer_vlm=bool(pending.get("prefer_vlm", True)),
                force_kind="attendance",
                name_resolutions=resolutions or None,
                allowed_group_refs=allowed_groups or None,
            )
    else:
        kind, result = prepare_from_photo(
            store,
            session_id,
            pending["image_path"],
            caption,
            prefer_vlm=bool(pending.get("prefer_vlm", True)),
            force_kind=kind,
            name_resolutions=resolutions or None,
            allowed_group_refs=allowed_groups or None,
        )

    if photo_result_ready(result):
        store.clear_pending_photo(session_id)
    else:
        remember_pending_photo(
            store,
            session_id,
            image_path=pending["image_path"],
            kind=kind,
            caption=caption,
            prefer_vlm=bool(pending.get("prefer_vlm", True)),
            result=result,
            name_resolutions=resolutions,
            allowed_group_refs=allowed_groups,
        )

    if kind == "grades":
        return format_grades_draft_reply(result, caption=caption)
    return format_photo_attendance_reply(result)
