from __future__ import annotations

import json
from typing import Any

from source.services.attendance_parser import build_attendance_drafts_from_journal, parse_attendance_mode
from source.services.attendance_parser import extract_names_from_free_text
from source.services.grade_ingest import ingest_grades_source
from source.services.grade_parser import build_grades_draft, build_grades_drafts_from_sheet
from source.services.grade_vision import analyze_grade_sheet_photo
from source.services.journal_vision import analyze_journal_photo
from source.services.support_ingest import ingest_support_source
from source.services.support_step import today_iso, validate_support_step
from source.matching import match_many_names


def resolve_lesson_context(store, session_id: str, overrides: dict[str, Any]) -> dict[str, Any]:
    session = store.get_session(session_id)
    group = store.resolve_group_from_session(session_id, overrides.get("group_ref"))
    discipline = store.resolve_discipline_from_session(
        session_id, overrides.get("discipline_name")
    )
    # Если дисциплина известна и у неё одна группа в зоне преподавателя — берём её
    if discipline and not group:
        allowed = set(session.get("allowed_group_ids") or [])
        candidate_ids = [
            gid for gid in (discipline.get("group_ids") or []) if not allowed or gid in allowed
        ]
        if len(candidate_ids) == 1:
            group = store.find_group(candidate_ids[0])

    return {
        "group_ref": (group["name"] if group else None)
        or overrides.get("group_ref")
        or session.get("group_scope"),
        "discipline_name": (discipline["name"] if discipline else None)
        or overrides.get("discipline_name")
        or session.get("discipline_name"),
        "lesson_date": overrides.get("lesson_date") or session.get("lesson_date") or today_iso(),
        "auto_confirm_vlm": overrides.get(
            "auto_confirm_vlm", session.get("auto_confirm_vlm", False)
        ),
        "allowed_groups": session.get("allowed_group_names") or [],
        "allowed_disciplines": session.get("allowed_discipline_names") or [],
    }


def apply_attendance_template(text: str, template: str | None) -> str:
    if not template:
        return text
    template = template.strip().lower()
    if template.startswith("absent:"):
        names = template.split(":", 1)[1].strip()
        return f"отсутствуют: {names}"
    if template.startswith("present_except:"):
        names = template.split(":", 1)[1].strip()
        return f"присутствуют все кроме: {names}"
    return text


def _prepare_attendance(store, session_id: str, context: dict, **kwargs) -> dict:
    discipline_name = context["discipline_name"]
    lesson_date = context["lesson_date"]
    group_ref = kwargs.get("group_ref") or context["group_ref"]

    if kwargs.get("image_path"):
        parsed = analyze_journal_photo(
            kwargs["image_path"],
            lesson_date=lesson_date,
            group_hint=group_ref,
            prefer_vlm=True,
        )
        built = build_attendance_drafts_from_journal(
            store,
            parsed,
            discipline_name=discipline_name,
            lesson_date=lesson_date,
            group_ref=group_ref,
        )
        confidence = parsed.get("confidence", 0)
        if built.get("status") == "needs_clarification":
            return {"status": "needs_clarification", "questions": built.get("questions", []), "confidence": confidence}
        if "error" in built:
            return {"error": built["error"], "confidence": confidence}
        payload = {
            "confidence": confidence,
            "drafts": built["drafts"],
            "unmatched": built.get("unmatched", []),
            "ambiguous": built.get("ambiguous", []),
            "discipline_id": built["drafts"][0]["discipline_id"],
            "date": lesson_date,
        }
        draft_id = store.save_draft(session_id, "attendance", payload)
        return {"status": "awaiting_confirmation", "draft_id": draft_id, "draft": payload, "confidence": confidence}

    text = apply_attendance_template(kwargs.get("text") or "", kwargs.get("template"))
    if kwargs.get("audio_path"):
        from source.services.speech import transcribe_short_audio
        text = transcribe_short_audio(kwargs["audio_path"])

    group = store.find_group(group_ref)
    if not group:
        return {"error": f"Группа не найдена: {group_ref}"}
    discipline = store.find_discipline(discipline_name)
    if not discipline:
        return {"error": f"Дисциплина не найдена: {discipline_name}"}

    mode = parse_attendance_mode(text)
    roster = store.students_in_group(group["id"])
    if mode == "present_list":
        matches = match_many_names(extract_names_from_free_text(text), roster)
        present_ids = {item["student"]["id"] for item in matches if item["student"]}
        records = [
            {"student_id": s["id"], "student_name": s["full_name"], "present": s["id"] in present_ids}
            for s in roster
        ]
    else:
        matches = match_many_names(extract_names_from_free_text(text), roster)
        absent_ids = {item["student"]["id"] for item in matches if item["student"]}
        records = [
            {"student_id": s["id"], "student_name": s["full_name"], "present": s["id"] not in absent_ids}
            for s in roster
        ]
    payload = {
        "group_id": group["id"],
        "group_name": group["name"],
        "discipline_id": discipline["id"],
        "discipline_name": discipline["name"],
        "date": lesson_date,
        "records": records,
    }
    draft_id = store.save_draft(session_id, "attendance", payload)
    return {"status": "awaiting_confirmation", "draft_id": draft_id, "draft": payload, "confidence": 1.0}


def _prepare_grades(store, session_id: str, context: dict, **kwargs) -> dict:
    discipline_name = context["discipline_name"]
    lesson_date = context["lesson_date"]
    group_ref = kwargs.get("group_ref") or context["group_ref"]

    if kwargs.get("image_path"):
        parsed = analyze_grade_sheet_photo(
            kwargs["image_path"],
            lesson_date=lesson_date,
            group_hint=group_ref,
        )
        built = build_grades_drafts_from_sheet(
            store,
            parsed,
            discipline_name=discipline_name,
            lesson_date=lesson_date,
            group_ref=group_ref,
        )
        confidence = float(parsed.get("confidence") or 0)
        if built.get("status") == "needs_clarification":
            return {"status": "needs_clarification", "questions": built.get("questions", []), "confidence": confidence}
        if "error" in built:
            return {"error": built["error"], "confidence": confidence}
        payload = {"drafts": built["drafts"], "confidence": confidence, **built}
        draft_id = store.save_draft(session_id, "grades", payload)
        return {"status": "awaiting_confirmation", "draft_id": draft_id, "draft": payload, "confidence": confidence}

    if kwargs.get("file_path") or kwargs.get("text"):
        ingested = ingest_grades_source(text=kwargs.get("text"), file_path=kwargs.get("file_path"))
        rows = ingested.get("rows") or []
    else:
        rows = ingest_grades_source(text=kwargs.get("text") or "").get("rows") or []

    built = build_grades_draft(
        store,
        raw_entries=rows,
        discipline_name=discipline_name,
        group_ref=group_ref,
        lesson_date=lesson_date,
    )
    if built.get("status") == "needs_clarification":
        return built
    if "error" in built:
        return built
    payload = built["draft"]
    draft_id = store.save_draft(session_id, "grades", {"drafts": [payload], **payload})
    return {"status": "awaiting_confirmation", "draft_id": draft_id, "draft": payload, "confidence": 1.0}


def _prepare_support(store, session_id: str, author_role: str, **kwargs) -> dict:
    ingested = ingest_support_source(
        text=kwargs.get("text"),
        file_path=kwargs.get("file_path"),
        audio_path=kwargs.get("audio_path"),
    )
    steps = []
    for item in ingested.get("steps") or []:
        resolved = store.resolve_student(session_id, item.get("student_ref", ""))
        if resolved.get("status") != "ok":
            continue
        student = resolved["student"]
        validation = validate_support_step(
            {
                "date": item.get("date") or today_iso(),
                "responsible": item.get("responsible"),
                "action": item.get("action"),
                "next_step": item.get("next_step"),
                "next_responsible": item.get("next_responsible"),
                "comment": item.get("comment"),
            }
        )
        if not validation["ok"]:
            return {
                "status": "needs_clarification",
                "questions": [f"Для {student['full_name']} не хватает обязательных полей."],
            }
        steps.append(
            {
                "student_id": student["id"],
                "student_name": student["full_name"],
                **validation["step"],
                "create_task": True,
            }
        )
    if not steps:
        return {"status": "needs_clarification", "questions": ["Не удалось извлечь шаги сопровождения."]}
    payload = {"author_role": author_role, "notes": steps}
    draft_id = store.save_draft(session_id, "support_notes", payload)
    return {"status": "awaiting_confirmation", "draft_id": draft_id, "draft": payload, "confidence": 1.0}


def build_quick_session_capture(store, session_id: str, **kwargs) -> dict[str, Any]:
    context = resolve_lesson_context(store, session_id, kwargs)
    if not context["discipline_name"]:
        return {
            "status": "needs_clarification",
            "questions": ["Укажите дисциплину или вызовите SetLessonContext."],
        }

    sections: dict[str, Any] = {}
    warnings: list[str] = []
    needs_clarification: list[str] = []
    auto_confirm_ready = True
    max_confidence = 0.0

    has_attendance = any(
        kwargs.get(key)
        for key in ("attendance_text", "attendance_image_path", "attendance_audio_path")
    )
    has_grades = any(kwargs.get(key) for key in ("grades_text", "grades_file_path", "grades_image_path"))
    has_support = any(kwargs.get(key) for key in ("support_text", "support_file_path", "support_audio_path"))

    if has_attendance:
        result = _prepare_attendance(
            store,
            session_id,
            context,
            text=kwargs.get("attendance_text"),
            image_path=kwargs.get("attendance_image_path"),
            audio_path=kwargs.get("attendance_audio_path"),
            template=kwargs.get("attendance_template"),
            group_ref=context["group_ref"],
        )
        max_confidence = max(max_confidence, float(result.get("confidence") or 0))
        if result.get("status") == "needs_clarification":
            needs_clarification.extend(result.get("questions", []))
            auto_confirm_ready = False
        elif result.get("status") == "awaiting_confirmation":
            store._drafts[session_id] = store.get_draft(session_id)  # keep last subdraft id
            sections["attendance"] = result
            draft = result.get("draft", {})
            if draft.get("ambiguous") or draft.get("unmatched"):
                auto_confirm_ready = False
        elif result.get("error"):
            warnings.append(f"Посещаемость: {result['error']}")

    if has_grades:
        result = _prepare_grades(
            store,
            session_id,
            context,
            text=kwargs.get("grades_text"),
            file_path=kwargs.get("grades_file_path"),
            image_path=kwargs.get("grades_image_path"),
            group_ref=context["group_ref"],
        )
        max_confidence = max(max_confidence, float(result.get("confidence") or 0))
        if result.get("status") == "needs_clarification":
            needs_clarification.extend(result.get("questions", []))
            auto_confirm_ready = False
        elif result.get("status") == "awaiting_confirmation":
            sections["grades"] = result
        elif result.get("error"):
            warnings.append(f"Оценки: {result['error']}")

    if has_support:
        result = _prepare_support(
            store,
            session_id,
            kwargs.get("author_role", "teacher"),
            text=kwargs.get("support_text"),
            file_path=kwargs.get("support_file_path"),
            audio_path=kwargs.get("support_audio_path"),
        )
        if result.get("status") == "needs_clarification":
            needs_clarification.extend(result.get("questions", []))
            auto_confirm_ready = False
        elif result.get("status") == "awaiting_confirmation":
            sections["support"] = result
        elif result.get("error"):
            warnings.append(f"Сопровождение: {result['error']}")

    if needs_clarification:
        return {"status": "needs_clarification", "questions": needs_clarification, "context_used": context}

    if not sections:
        return {
            "status": "needs_clarification",
            "questions": ["Передайте посещаемость, оценки или шаг сопровождения."],
            "context_used": context,
        }

    payload = {
        "context": context,
        "sections": sections,
        "warnings": warnings,
        "note": kwargs.get("session_note"),
        "auto_confirm_suggested": context["auto_confirm_vlm"] and auto_confirm_ready and max_confidence >= 0.9,
        "vlm_confidence": max_confidence,
    }
    draft_id = store.save_draft(session_id, "quick_session", payload)
    status = "auto_confirm_suggested" if payload["auto_confirm_suggested"] else "awaiting_confirmation"
    return {
        "draft_id": draft_id,
        "status": status,
        "message": "Покажи объединённый черновик и спроси подтверждение (ConfirmQuickSessionDraft).",
        "draft": payload,
    }


def commit_quick_session_draft(store, session_id: str) -> dict[str, Any]:
    draft = store.get_draft(session_id)
    if not draft or draft["draft_type"] != "quick_session":
        raise ValueError("Черновик быстрой сессии не найден.")

    saved: dict[str, Any] = {}
    sections = draft["payload"]["sections"]

    if "attendance" in sections:
        att = sections["attendance"]["draft"]
        store._drafts[session_id] = {"draft_id": "tmp", "draft_type": "attendance", "payload": att}
        saved["attendance"] = store.commit_attendance_draft(session_id)

    if "grades" in sections:
        gr = sections["grades"]["draft"]
        if "drafts" in gr:
            payload = gr
        else:
            payload = {"drafts": [gr], **gr}
        store._drafts[session_id] = {"draft_id": "tmp", "draft_type": "grades", "payload": payload}
        saved["grades"] = store.commit_grades_draft(session_id)

    if "support" in sections:
        sp = sections["support"]["draft"]
        store._drafts[session_id] = {"draft_id": "tmp", "draft_type": "support_notes", "payload": sp}
        saved["support"] = store.commit_support_draft(session_id)

    store.clear_draft(session_id)
    return saved
