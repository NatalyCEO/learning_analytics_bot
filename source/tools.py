import json
from typing import Literal

from pydantic import BaseModel, Field

from source.matching import match_many_names, match_student_name
from source.services.attendance_parser import (
    build_attendance_drafts_from_journal,
    extract_names_from_free_text,
    parse_attendance_mode,
    parse_support_notes_text,
)
from source.services.journal_vision import analyze_journal_photo
from source.services.speech import transcribe_short_audio
from source.services.grade_ingest import ingest_grades_source
from source.services.grade_parser import build_grades_draft, build_grades_drafts_from_sheet
from source.services.grade_step import FIELD_LABELS_RU as GRADE_FIELD_LABELS
from source.services.grade_vision import analyze_grade_sheet_photo
from source.services.support_ingest import ingest_support_source
from source.multi_tools import MULTI_TOOLS
from source.services.support_step import (
    FIELD_LABELS_RU,
    format_step_for_display,
    today_iso,
    validate_support_step,
)
from source.store import get_store


def _resolve_student_json(
    store,
    session_id: str,
    student_ref: str,
    *,
    group_ref: str | None = None,
) -> tuple[dict | None, str | None]:
    """Вернуть (student, None) или (None, json_error_payload)."""
    result = store.resolve_student(session_id, student_ref, group_ref=group_ref)
    if result.get("status") == "ok":
        return result["student"], None
    return None, json.dumps(result, ensure_ascii=False)


class SetUserRole(BaseModel):
    """Установить роль и загрузить закреплённые группы/предметы из профиля сотрудника.

    Не спрашивай группу/предмет заново, если они пришли в session после этого вызова.
    """

    role: Literal["teacher", "curator", "deputy_dean"] = Field(
        description="Роль пользователя в системе"
    )
    user_name: str = Field(default="Пользователь", description="Имя пользователя")
    staff_id: str | None = Field(
        default=None,
        description="ID сотрудника: teacher_01, curator_01, deputy_01",
    )
    group_scope: str | None = Field(
        default=None,
        description="Переопределить группу по умолчанию (только из зоны ответственности)",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        result = store.apply_staff_scope(
            session_id,
            role=self.role,
            staff_id=self.staff_id,
            user_name=self.user_name,
            group_scope_override=self.group_scope,
        )
        return json.dumps(result, ensure_ascii=False)


class ExplainStudentRisk(BaseModel):
    """Объяснить риск отчисления конкретного студента с факторной расшифровкой."""

    student_ref: str = Field(description="ID или фамилия студента")

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err
        profile = store.risk_profile(student)
        from source.risk_engine import recommend_action

        ga = profile.get("grade_analytics", {})
        if ga.get("grade_source") == "current_semester":
            profile["grade_explanation"] = (
                f"В расчёте риска используется средний балл текущего семестра: "
                f"{ga.get('current_semester_avg')} по {ga.get('grades_count')} оценкам."
            )
        else:
            profile["grade_explanation"] = (
                "Загруженных оценок текущего семестра нет; "
                f"в расчёте риска используется прошлый семестр: "
                f"{ga.get('prev_semester_grade')}."
            )
        profile["recommendation"] = recommend_action(profile["risk_category"])
        return json.dumps(profile, ensure_ascii=False)


class GetHighRiskStudents(BaseModel):
    """Получить список студентов с высоким риском."""

    group_ref: str | None = Field(
        default=None,
        description="Группа. Если не указана — берётся из зоны ответственности сессии",
    )
    min_risk: float = Field(default=60.0, description="Минимальный риск")

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        group = store.resolve_group_from_session(session_id, self.group_ref)
        allowed = session.get("allowed_group_ids") or []

        if self.group_ref and not group:
            return json.dumps(
                {
                    "error": f"Группа недоступна или не найдена: {self.group_ref}",
                    "allowed_groups": session.get("allowed_group_names") or [],
                },
                ensure_ascii=False,
            )

        if group:
            profiles = [
                p
                for p in store.all_risk_profiles(group["id"])
                if p["risk_score"] >= self.min_risk
            ]
        elif allowed:
            profiles = []
            for group_id in allowed:
                profiles.extend(
                    [
                        p
                        for p in store.all_risk_profiles(group_id)
                        if p["risk_score"] >= self.min_risk
                    ]
                )
            profiles.sort(key=lambda item: item["risk_score"], reverse=True)
        else:
            profiles = [
                p for p in store.all_risk_profiles() if p["risk_score"] >= self.min_risk
            ]
        return json.dumps(
            {
                "scope_used": {
                    "group": group["name"] if group else None,
                    "allowed_groups": session.get("allowed_group_names") or [],
                },
                "students": profiles,
            },
            ensure_ascii=False,
        )


class GetLaggingStudents(BaseModel):
    """Найти отстающих студентов по посещаемости (с контекстом оценок)."""

    discipline_name: str | None = Field(
        default=None,
        description="Дисциплина. Если не указана — из сессии преподавателя",
    )
    threshold_percent: float = Field(default=50.0, description="Порог посещаемости в процентах")
    group_ref: str | None = Field(
        default=None,
        description="Группа. Если не указана — из зоны ответственности",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        discipline = store.resolve_discipline_from_session(session_id, self.discipline_name)
        group = store.resolve_group_from_session(session_id, self.group_ref)
        result = store.lagging_students(
            discipline["name"] if discipline else self.discipline_name,
            self.threshold_percent,
        )
        allowed = session.get("allowed_group_ids") or []
        if group:
            result = [row for row in result if row["group_id"] == group["id"]]
        elif allowed:
            result = [row for row in result if row["group_id"] in allowed]
        return json.dumps(
            {
                "scope_used": {
                    "group": group["name"] if group else None,
                    "discipline": discipline["name"] if discipline else None,
                },
                "students": result,
            },
            ensure_ascii=False,
        )


class GetLowGradeStudents(BaseModel):
    """Найти студентов с низким средним баллом по загруженным оценкам."""

    discipline_name: str | None = Field(default=None, description="Дисциплина")
    threshold: float = Field(default=3.0, description="Порог среднего балла")
    group_ref: str | None = Field(default=None, description="Группа, например ИВТ-301")

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        discipline = store.resolve_discipline_from_session(session_id, self.discipline_name)
        group = store.resolve_group_from_session(session_id, self.group_ref)
        result = store.low_grade_students(
            discipline_name=discipline["name"] if discipline else self.discipline_name,
            threshold=self.threshold,
            group_ref=group["name"] if group else self.group_ref,
        )
        allowed = session.get("allowed_group_ids") or []
        if not group and allowed:
            result = [row for row in result if row["group_id"] in allowed]
        return json.dumps(
            {
                "scope_used": {
                    "group": group["name"] if group else None,
                    "discipline": discipline["name"] if discipline else None,
                },
                "students": result,
            },
            ensure_ascii=False,
        )


class GetStudentGrades(BaseModel):
    """Получить загруженные оценки студента с разбивкой по дисциплинам."""

    student_ref: str = Field(description="ID или фамилия студента")
    discipline_name: str | None = Field(default=None, description="Фильтр по дисциплине")

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err

        discipline = store.find_discipline(self.discipline_name) if self.discipline_name else None
        summary = store.student_grade_summary(student)
        if discipline:
            summary["by_discipline"] = [
                item
                for item in summary["by_discipline"]
                if item["discipline_id"] == discipline["id"]
            ]
            summary["recent_grades"] = [
                item
                for item in summary["recent_grades"]
                if item["discipline_id"] == discipline["id"]
            ]

        profile = store.risk_profile(student)
        return json.dumps(
            {
                "student": student["full_name"],
                "grade_summary": summary,
                "risk_context": {
                    "risk_score": profile["risk_score"],
                    "risk_category": profile["risk_category"],
                    "grade_analytics": profile.get("grade_analytics"),
                    "main_factor": profile.get("main_factor"),
                },
            },
            ensure_ascii=False,
        )


class GetCuratorTasks(BaseModel):
    """Получить активные задачи сопровождения в зоне ответственности пользователя.

    Всегда вызывай этот инструмент для запросов «мои задачи», «что сделать»,
    «открытые задачи». Не выдумывай студентов и сроки.
    """

    category: Literal["all", "start", "continue"] = Field(default="all")

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        allowed = set(session.get("allowed_group_ids") or [])
        today = store.today_iso()
        group_map = {g["id"]: g["name"] for g in store.groups()}

        tasks = [task for task in store.tasks() if task.get("status") == "active"]
        if self.category != "all":
            tasks = [task for task in tasks if task.get("category") == self.category]

        enriched = []
        for task in tasks:
            student = next(
                (s for s in store.students() if s["id"] == task.get("student_id")),
                None,
            )
            if not student:
                continue
            if allowed and student["group_id"] not in allowed:
                continue
            profile = store.risk_profile(student)
            due = task.get("due_date")
            enriched.append(
                {
                    **task,
                    "student_name": student["full_name"],
                    "group_name": group_map.get(student["group_id"], student["group_id"]),
                    "risk_score": profile["risk_score"],
                    "risk_category": profile["risk_category"],
                    "overdue": bool(due and due < today),
                }
            )

        enriched.sort(key=lambda t: (t.get("due_date") or "9999", t.get("created_at") or ""))
        return json.dumps(
            {
                "today": today,
                "scope_groups": session.get("allowed_group_names") or [],
                "tasks_count": len(enriched),
                "tasks": enriched,
            },
            ensure_ascii=False,
        )


class GetSupportHistory(BaseModel):
    """Получить историю сопровождения студента (таймлайн шагов)."""

    student_ref: str = Field(description="ID или фамилия студента")

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err
        history = [row for row in store.support_history() if row["student_id"] == student["id"]]
        timeline = []
        for row in history:
            timeline.append(
                {
                    "id": row.get("id"),
                    "display": format_step_for_display(
                        {
                            "date": row.get("date"),
                            "responsible": row.get("responsible") or row.get("author_name"),
                            "action": row.get("action"),
                            "next_step": row.get("next_step"),
                            "next_responsible": row.get("next_responsible"),
                            "comment": row.get("comment"),
                        }
                    ),
                    "raw": row,
                }
            )
        return json.dumps(
            {
                "student": student["full_name"],
                "required_fields": list(FIELD_LABELS_RU.values()),
                "history": timeline,
            },
            ensure_ascii=False,
        )


class GetGroupRiskSummary(BaseModel):
    """Сводка по рискам, посещаемости и оценкам для группы."""

    group_ref: str | None = Field(
        default=None,
        description="Группа. Если не указана — group_scope из сессии",
    )
    discipline_name: str | None = Field(
        default=None,
        description="Дисциплина для сводки по оценкам (опционально)",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        group = store.resolve_group_from_session(session_id, self.group_ref)
        if not group:
            allowed = session.get("allowed_group_names") or []
            if len(allowed) > 1:
                return json.dumps(
                    {
                        "status": "needs_clarification",
                        "questions": [
                            f"Укажите группу. В вашей зоне: {', '.join(allowed)}"
                        ],
                        "allowed_groups": allowed,
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"error": f"Группа не найдена: {self.group_ref or session.get('group_scope')}"},
                ensure_ascii=False,
            )
        discipline = store.resolve_discipline_from_session(session_id, self.discipline_name)
        analytics = store.group_analytics_summary(
            group["id"],
            discipline["name"] if discipline else self.discipline_name,
        )
        profiles = analytics["profiles"]
        grade_summary = analytics["grade_summary"]
        high = [p for p in profiles if p["risk_category"] == "высокий"]
        medium = [p for p in profiles if p["risk_category"] == "средний"]
        attendance_values = [
            p["attendance_rate"] for p in profiles if p.get("attendance_rate") is not None
        ]
        avg_attendance = round(
            sum(attendance_values) / len(attendance_values),
            1,
        ) if attendance_values else 0
        return json.dumps(
            {
                "group": group["name"],
                "students_total": len(profiles),
                "high_risk_count": len(high),
                "medium_risk_count": len(medium),
                "avg_attendance_percent": avg_attendance,
                "grades": {
                    "avg_grade": grade_summary.get("avg_grade"),
                    "students_with_grades": grade_summary.get("students_with_grades"),
                    "grades_total": grade_summary.get("grades_total"),
                    "low_grade_count": grade_summary.get("low_grade_count"),
                    "bottom_students": grade_summary.get("bottom_students"),
                    "top_students": grade_summary.get("top_students"),
                },
                "top_risk_students": profiles[:5],
            },
            ensure_ascii=False,
        )


class GetWeeklyDigest(BaseModel):
    """Сформировать управленческий дайджест для заместителя декана."""

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        allowed = session.get("allowed_group_ids") or []
        groups = store.groups()
        if allowed:
            groups = [g for g in groups if g["id"] in allowed]

        profiles = []
        for group in groups:
            profiles.extend(store.all_risk_profiles(group["id"]))
        high = [p for p in profiles if p["risk_category"] == "высокий"]
        active_tasks = [t for t in store.tasks() if t["status"] == "active"]
        group_stats = []
        for group in groups:
            group_profiles = store.all_risk_profiles(group["id"])
            grade_summary = store.group_analytics_summary(group["id"])["grade_summary"]
            group_stats.append(
                {
                    "group": group["name"],
                    "high_risk": len([p for p in group_profiles if p["risk_category"] == "высокий"]),
                    "avg_risk": round(
                        sum(p["risk_score"] for p in group_profiles) / len(group_profiles),
                        1,
                    )
                    if group_profiles
                    else 0,
                    "avg_grade": grade_summary.get("avg_grade"),
                    "low_grade_count": grade_summary.get("low_grade_count"),
                }
            )
        low_grade_total = len(store.low_grade_students())
        if allowed:
            low_grade_total = len(
                [row for row in store.low_grade_students() if row["group_id"] in allowed]
            )
        return json.dumps(
            {
                "scope_used": {"allowed_groups": session.get("allowed_group_names") or []},
                "high_risk_total": len(high),
                "low_grade_total": low_grade_total,
                "active_support_tasks": len(active_tasks),
                "groups": sorted(group_stats, key=lambda item: item["high_risk"], reverse=True),
                "top_students": sorted(high, key=lambda item: item["risk_score"], reverse=True)[:10],
            },
            ensure_ascii=False,
        )


class PrepareAttendanceFromText(BaseModel):
    """Подготовить черновик посещаемости из текста или распознанной речи.

    group_ref / discipline_name можно не передавать, если они уже в сессии.
    """

    group_ref: str | None = Field(default=None, description="Группа; иначе из сессии")
    discipline_name: str | None = Field(default=None, description="Дисциплина; иначе из сессии")
    lesson_date: str | None = Field(default=None, description="Дата YYYY-MM-DD; иначе сегодня")
    names_text: str = Field(description="Список фамилий или фраза с фамилиями")
    mode: Literal["absent_list", "present_list", "auto"] = Field(
        default="auto",
        description="Режим: absent_list, present_list или auto",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        if self.lesson_date:
            store.set_session_context(session_id, lesson_date=self.lesson_date)
        group = store.resolve_group_from_session(session_id, self.group_ref)
        discipline = store.resolve_discipline_from_session(session_id, self.discipline_name)
        lesson_date = self.lesson_date or store.get_session(session_id).get("lesson_date") or store.today_iso()
        session = store.get_session(session_id)

        def _schedule_hint() -> str:
            candidates = store.schedule_candidates_for_session(session_id)
            if not candidates:
                return ""
            lines = []
            for c in candidates:
                lines.append(
                    f"{c.get('id')}: {c.get('start_time')}-{c.get('end_time')} "
                    f"{c.get('discipline_name')} / {c.get('group_name')}"
                )
            return " Пары сегодня: " + "; ".join(lines) + ". Уточните слот (ApplyScheduleSlot) или группу/дисциплину."

        if not group:
            allowed = session.get("allowed_group_names") or []
            hint = _schedule_hint()
            if hint or len(allowed) > 1:
                q = hint.strip() if hint else f"Укажите группу. Доступны: {', '.join(allowed)}"
                if hint and allowed:
                    q = hint.strip()
                return json.dumps(
                    {
                        "status": "needs_clarification",
                        "questions": [q],
                        "schedule_candidates": [
                            {
                                "id": c.get("id"),
                                "group": c.get("group_name"),
                                "discipline": c.get("discipline_name"),
                                "time": f"{c.get('start_time')}-{c.get('end_time')}",
                            }
                            for c in store.schedule_candidates_for_session(session_id)
                        ],
                    },
                    ensure_ascii=False,
                )
            return json.dumps({"error": "Группа не найдена / не задана в сессии"}, ensure_ascii=False)
        if not discipline:
            allowed = session.get("allowed_discipline_names") or []
            hint = _schedule_hint()
            if hint or len(allowed) > 1:
                q = hint.strip() if hint else f"Укажите дисциплину. Доступны: {', '.join(allowed)}"
                return json.dumps(
                    {
                        "status": "needs_clarification",
                        "questions": [q],
                        "schedule_candidates": [
                            {
                                "id": c.get("id"),
                                "group": c.get("group_name"),
                                "discipline": c.get("discipline_name"),
                                "time": f"{c.get('start_time')}-{c.get('end_time')}",
                            }
                            for c in store.schedule_candidates_for_session(session_id)
                        ],
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"error": "Дисциплина не найдена / не задана в сессии"},
                ensure_ascii=False,
            )

        roster = store.students_in_group(group["id"])
        mode = self.mode
        if mode == "auto":
            mode = parse_attendance_mode(self.names_text)

        if mode == "present_list":
            named = extract_names_from_free_text(self.names_text)
            matches = match_many_names(named, roster)
            present_ids = {item["student"]["id"] for item in matches if item["student"]}
            records = [
                {"student_id": student["id"], "student_name": student["full_name"], "present": student["id"] in present_ids}
                for student in roster
            ]
        else:
            named = extract_names_from_free_text(self.names_text)
            matches = match_many_names(named, roster)
            absent_ids = {item["student"]["id"] for item in matches if item["student"]}
            records = [
                {
                    "student_id": student["id"],
                    "student_name": student["full_name"],
                    "present": student["id"] not in absent_ids,
                }
                for student in roster
            ]

        payload = {
            "group_id": group["id"],
            "group_name": group["name"],
            "discipline_id": discipline["id"],
            "discipline_name": discipline["name"],
            "date": lesson_date,
            "lesson_type": discipline.get("lesson_type", "practice"),
            "mode": mode,
            "records": records,
        }
        draft_id = store.save_draft(session_id, "attendance", payload)
        return json.dumps(
            {
                "draft_id": draft_id,
                "status": "awaiting_confirmation",
                "message": "Покажи пользователю черновик и спроси подтверждение перед сохранением.",
                "draft": payload,
            },
            ensure_ascii=False,
        )


class PrepareAttendanceFromPhoto(BaseModel):
    """Распознать фото журнала/списка посещаемости и подготовить черновик.

    Поддерживаемые форматы фото:
    1) список присутствующих, разбитый по группам
       (на фото может быть несколько блоков: Группа → фамилии → Группа → фамилии);
    2) список присутствующих без разбиения по группам
       (студенты могут быть из разных групп — агент уточнит);
    3) ведомость группы: строки=студенты, столбцы=даты, отметки +/✓;
    4) ведомость группы: у отсутствующих стоит «н».

    Если нужны уточнения (несколько групп / одинаковые фамилии), инструмент
    вернёт status=needs_clarification и questions — задай их пользователю,
    затем вызови инструмент снова с allowed_group_refs и/или name_resolutions.
    """

    image_path: str = Field(description="Путь к изображению журнала или списка")
    discipline_name: str = Field(description="Дисциплина")
    lesson_date: str = Field(description="Дата занятия YYYY-MM-DD")
    group_ref: str | None = Field(
        default=None,
        description="Одна целевая группа (если список относится только к ней)",
    )
    allowed_group_refs: list[str] | None = Field(
        default=None,
        description="Список групп для сохранения, например ['ИВТ-301','ИВТ-302']",
    )
    name_resolutions: dict[str, str] | None = Field(
        default=None,
        description=(
            "Разрешение неоднозначных фамилий: "
            '{"Иванов": "ИВТ-301"} или {"Иванов": "Иванов Иван Иванович"}'
        ),
    )
    prefer_vlm: bool = Field(
        default=True,
        description="True — разбор через VLM, False — только OCR fallback",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        parsed = analyze_journal_photo(
            self.image_path,
            lesson_date=self.lesson_date,
            group_hint=self.group_ref,
            prefer_vlm=self.prefer_vlm,
        )
        built = build_attendance_drafts_from_journal(
            store,
            parsed,
            discipline_name=self.discipline_name,
            lesson_date=self.lesson_date,
            group_ref=self.group_ref,
            allowed_group_refs=self.allowed_group_refs,
            name_resolutions=self.name_resolutions,
        )
        if built.get("status") == "needs_clarification":
            return json.dumps(
                {
                    **built,
                    "parsed": built.get("parsed") or parsed,
                    "message": (
                        "Не сохраняй черновик. Задай пользователю questions "
                        "(группы и/или однофамильцы), затем повтори вызов "
                        "с allowed_group_refs и/или name_resolutions."
                    ),
                },
                ensure_ascii=False,
            )
        if "error" in built:
            built["parsed_raw"] = {
                "format": parsed.get("format"),
                "notes": parsed.get("notes"),
                "source": parsed.get("source"),
                "vlm_error": parsed.get("vlm_error"),
            }
            return json.dumps(built, ensure_ascii=False)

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
            "drafts": built["drafts"],
            "records": built["drafts"][0]["records"] if len(built["drafts"]) == 1 else [],
            "discipline_id": built["drafts"][0]["discipline_id"],
            "discipline_name": built["drafts"][0].get("discipline_name"),
            "date": self.lesson_date or built["drafts"][0].get("date"),
            "group_name": (
                built["drafts"][0]["group_name"]
                if len(built["drafts"]) == 1
                else "несколько групп"
            ),
            "parsed": parsed,
        }
        draft_id = store.save_draft(session_id, "attendance", payload)
        return json.dumps(
            {
                "draft_id": draft_id,
                "status": "awaiting_confirmation",
                "message": (
                    "Покажи пользователю распознанный формат, список присутствующих/"
                    "отсутствующих и попроси подтвердить перед сохранением. "
                    "Если есть unmatched/warnings — отдельно выдели их."
                ),
                "draft": payload,
            },
            ensure_ascii=False,
        )


class PrepareAttendanceFromAudio(BaseModel):
    """Распознать голосовой ввод фамилий и подготовить черновик посещаемости."""

    audio_path: str = Field(description="Путь к аудиофайлу WAV")
    group_ref: str | None = Field(default=None, description="Группа; иначе из сессии")
    discipline_name: str | None = Field(default=None, description="Дисциплина; иначе из сессии")
    lesson_date: str | None = Field(default=None, description="Дата занятия YYYY-MM-DD")
    mode: Literal["absent_list", "present_list", "auto"] = Field(default="auto")

    def process(self, session_id: str) -> str:
        transcript = transcribe_short_audio(self.audio_path)
        tool = PrepareAttendanceFromText(
            group_ref=self.group_ref,
            discipline_name=self.discipline_name,
            lesson_date=self.lesson_date,
            names_text=transcript,
            mode=self.mode,
        )
        result = json.loads(tool.process(session_id))
        result["transcript"] = transcript
        return json.dumps(result, ensure_ascii=False)


class ConfirmAttendanceDraft(BaseModel):
    """Подтвердить и сохранить черновик посещаемости."""

    confirm: bool = Field(description="True — сохранить, False — отменить")

    def process(self, session_id: str) -> str:
        store = get_store()
        if not self.confirm:
            store.clear_draft(session_id)
            return json.dumps({"status": "cancelled"}, ensure_ascii=False)
        result = store.commit_attendance_draft(session_id)
        return json.dumps({"status": "saved", **result}, ensure_ascii=False)


class ConfirmPendingDraft(BaseModel):
    """Сохранить или отменить АКТИВНЫЙ черновик сессии (любой тип).

    Вызывай при «подтверждаю» / «сохрани» / «ок» / «отмена», если в контексте
    есть [АКТИВНЫЙ ЧЕРНОВИК]. Не спрашивай пользователя, что именно подтверждать —
    тип черновика уже известен системе.
    """

    confirm: bool = Field(description="True — сохранить активный черновик, False — отменить")

    def process(self, session_id: str) -> str:
        from source.services.draft_confirm import cancel_pending_draft, commit_pending_draft

        store = get_store()
        if not self.confirm:
            return json.dumps(cancel_pending_draft(store, session_id), ensure_ascii=False)
        try:
            result = commit_pending_draft(store, session_id)
            return json.dumps({"status": "saved", **result}, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)


class PrepareSupportSteps(BaseModel):
    """Подготовить черновик шагов сопровождения студентов зоны риска.

    Для КАЖДОГО студента обязательны поля:
    - date (Дата)
    - responsible (Ответственный)
    - action (Что было сделано)
    - next_step (Дальнейший шаг)
    - next_responsible (Новый ответственный)
    comment (Комментарий) — опционально.

    Если чего-то не хватает — вернётся needs_clarification, не сохраняй.
    """

    steps: list[dict] = Field(
        description=(
            "Список шагов. Каждый элемент: "
            "student_ref, date, responsible, action, next_step, next_responsible, "
            "comment (опционально), create_task (опционально bool)"
        )
    )
    author_role: Literal["curator", "deputy_dean", "teacher"] = Field(default="curator")

    def process(self, session_id: str) -> str:
        store = get_store()
        ready = []
        incomplete = []
        unmatched = []

        for raw in self.steps:
            student_ref = (raw.get("student_ref") or raw.get("student_name") or "").strip()
            if not student_ref:
                incomplete.append(
                    {
                        "input": raw,
                        "missing_labels": ["Студент"] + list(FIELD_LABELS_RU.values())[:-1],
                        "ask": "Укажите студента и все обязательные поля шага.",
                    }
                )
                continue

            student = match_student_name(student_ref, store.students())
            if not student:
                resolved = store.resolve_student(session_id, student_ref)
                if resolved.get("status") == "ok":
                    student = resolved["student"]
                elif resolved.get("status") == "ambiguous":
                    unmatched.append(
                        {
                            "student_ref": student_ref,
                            "reason": "ambiguous",
                            "candidates": resolved.get("candidates"),
                            "ask": resolved.get("message"),
                        }
                    )
                    continue
            if not student:
                unmatched.append({"student_ref": student_ref, "reason": "not_found"})
                continue

            validation = validate_support_step(
                {
                    "date": raw.get("date") or today_iso(),
                    "responsible": raw.get("responsible"),
                    "action": raw.get("action"),
                    "next_step": raw.get("next_step"),
                    "next_responsible": raw.get("next_responsible"),
                    "comment": raw.get("comment"),
                }
            )
            if not validation["ok"]:
                # date defaulted above; re-check without inventing other fields
                incomplete.append(
                    {
                        "student_ref": student_ref,
                        "student_name": student["full_name"],
                        "missing": validation["missing"],
                        "missing_labels": validation["missing_labels"],
                        "partial": validation["step"],
                        "ask": (
                            f"Для {student['full_name']} не хватает полей: "
                            + ", ".join(validation["missing_labels"])
                        ),
                    }
                )
                continue

            step = validation["step"]
            create_task = bool(raw.get("create_task", True))
            ready.append(
                {
                    "student_id": student["id"],
                    "student_name": student["full_name"],
                    **step,
                    "create_task": create_task,
                    "task_category": "continue",
                    "task_title": (
                        f"{step['next_step']} — {student['full_name']} "
                        f"(отв.: {step['next_responsible']})"
                    ),
                    "display": format_step_for_display(step),
                }
            )

        if incomplete or unmatched:
            return json.dumps(
                {
                    "status": "needs_clarification",
                    "required_fields": {
                        key: FIELD_LABELS_RU[key]
                        for key in (
                            "date",
                            "responsible",
                            "action",
                            "next_step",
                            "next_responsible",
                        )
                    },
                    "optional_fields": {"comment": FIELD_LABELS_RU["comment"]},
                    "incomplete": incomplete,
                    "unmatched": unmatched,
                    "ready_preview": ready,
                    "questions": [item.get("ask") for item in incomplete if item.get("ask")],
                    "message": (
                        "Не сохраняй. Спроси недостающие обязательные поля "
                        "и повтори PrepareSupportSteps с полным steps[]."
                    ),
                },
                ensure_ascii=False,
            )

        if not ready:
            return json.dumps(
                {"error": "Нет шагов для сохранения", "unmatched": unmatched},
                ensure_ascii=False,
            )

        payload = {
            "author_role": self.author_role,
            "notes": ready,
            "unmatched": unmatched,
        }
        draft_id = store.save_draft(session_id, "support_notes", payload)
        return json.dumps(
            {
                "draft_id": draft_id,
                "status": "awaiting_confirmation",
                "message": (
                    "Покажи пользователю таблицу шагов "
                    "(Дата / Ответственный / Что сделано / Дальнейший шаг / "
                    "Новый ответственный / Комментарий) и попроси подтверждение."
                ),
                "draft": payload,
            },
            ensure_ascii=False,
        )


class PrepareSupportNotesBatch(BaseModel):
    """Шаги сопровождения из сообщения в чате (один или несколько студентов)."""

    notes_text: str = Field(description="Текст сообщения в чате")
    author_role: Literal["curator", "deputy_dean", "teacher"] = Field(default="curator")
    responsible: str | None = Field(default=None, description="Ответственный по умолчанию")
    next_responsible: str | None = Field(
        default=None, description="Новый ответственный по умолчанию"
    )
    step_date: str | None = Field(default=None, description="Дата YYYY-MM-DD по умолчанию")

    def process(self, session_id: str) -> str:
        return PrepareSupportFromInput(
            text=self.notes_text,
            author_role=self.author_role,
            responsible=self.responsible,
            next_responsible=self.next_responsible,
            step_date=self.step_date,
        ).process(session_id)


class PrepareSupportFromInput(BaseModel):
    """Единый ввод шагов сопровождения из чата / голоса / документа / xlsx.

    Передайте один из источников:
    - text: сообщение в чате
    - audio_path: голосовая заметка (WAV)
    - file_path: .xlsx / .txt / .md / .csv / .docx / .pdf

    В источнике может быть сразу несколько студентов.
    """

    text: str | None = Field(default=None, description="Текст из чата")
    file_path: str | None = Field(default=None, description="Путь к документу или xlsx")
    audio_path: str | None = Field(
        default=None, description="Путь к WAV с голосовой заметкой"
    )
    author_role: Literal["curator", "deputy_dean", "teacher"] = Field(default="curator")
    responsible: str | None = Field(default=None, description="Ответственный по умолчанию")
    next_responsible: str | None = Field(
        default=None, description="Новый ответственный по умолчанию"
    )
    step_date: str | None = Field(default=None, description="Дата по умолчанию YYYY-MM-DD")

    def process(self, session_id: str) -> str:
        if not self.text and not self.file_path and not self.audio_path:
            return json.dumps(
                {
                    "error": "Укажите text, file_path или audio_path",
                    "supported": {
                        "chat": "text",
                        "voice": "audio_path (.wav)",
                        "document": "file_path (.txt/.md/.csv/.docx/.pdf)",
                        "table": "file_path (.xlsx)",
                    },
                },
                ensure_ascii=False,
            )

        try:
            ingested = ingest_support_source(
                text=self.text,
                file_path=self.file_path,
                audio_path=self.audio_path,
            )
        except Exception as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

        steps = []
        for item in ingested.get("steps") or []:
            steps.append(
                {
                    "student_ref": item.get("student_ref"),
                    "date": item.get("date") or self.step_date or today_iso(),
                    "responsible": item.get("responsible") or self.responsible,
                    "action": item.get("action"),
                    "next_step": item.get("next_step"),
                    "next_responsible": item.get("next_responsible")
                    or self.next_responsible,
                    "comment": item.get("comment"),
                    "create_task": True,
                }
            )

        if not steps:
            return json.dumps(
                {
                    "status": "needs_clarification",
                    "source_type": ingested.get("source_type"),
                    "raw_preview": ingested.get("raw_preview"),
                    "questions": [
                        "Не удалось извлечь студентов. Пришлите текст/таблицу с полями: "
                        "Студент, Дата, Ответственный, Что сделано, Дальнейший шаг, "
                        "Новый ответственный (+ Комментарий)."
                    ],
                },
                ensure_ascii=False,
            )

        result = json.loads(
            PrepareSupportSteps(
                steps=steps, author_role=self.author_role
            ).process(session_id)
        )
        result["source_type"] = ingested.get("source_type")
        result["raw_preview"] = ingested.get("raw_preview")
        result["extracted_count"] = len(steps)
        return json.dumps(result, ensure_ascii=False)


class ConfirmSupportNotesDraft(BaseModel):
    """Подтвердить и сохранить шаги сопровождения."""

    confirm: bool = Field(description="True — сохранить, False — отменить")

    def process(self, session_id: str) -> str:
        store = get_store()
        if not self.confirm:
            store.clear_draft(session_id)
            return json.dumps({"status": "cancelled"}, ensure_ascii=False)
        result = store.commit_support_draft(session_id)
        return json.dumps({"status": "saved", **result}, ensure_ascii=False)


class PrepareGradesFromText(BaseModel):
    """Подготовить черновик оценок из текста (список фамилий/ФИО с оценками)."""

    group_ref: str | None = Field(
        default=None,
        description="Группа, например ИВТ-301 (если список только по одной группе)",
    )
    discipline_name: str = Field(description="Дисциплина")
    lesson_date: str = Field(description="Дата в формате YYYY-MM-DD")
    grades_text: str = Field(
        description="Текст: «Иванов 4», «Петров — 5», «Сидорова: отл (лаб 3)»"
    )
    work_name: str | None = Field(
        default=None, description="Название работы, если одно для всего списка"
    )
    grade_type: Literal["current", "exam", "module", "practice", "lab", "test", "other"] = Field(
        default="current"
    )
    allowed_group_refs: list[str] | None = Field(
        default=None,
        description="Группы для сопоставления при смешанном списке",
    )
    name_resolutions: dict[str, str] | None = Field(
        default=None,
        description='Разрешение однофамильцев: {"Иванов": "ИВТ-301"}',
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        ingested = ingest_grades_source(text=self.grades_text)
        built = build_grades_draft(
            store,
            raw_entries=ingested["rows"],
            discipline_name=self.discipline_name,
            group_ref=self.group_ref,
            lesson_date=self.lesson_date,
            work_name=self.work_name,
            grade_type=self.grade_type,
            allowed_group_refs=self.allowed_group_refs,
            name_resolutions=self.name_resolutions,
        )
        return _grades_tool_response(store, session_id, built)


class PrepareGradesFromPhoto(BaseModel):
    """Распознать фото/скан ведомости с оценками и подготовить черновик.

    Форматы:
    1) список «фамилия — оценка»;
    2) списки по группам (несколько блоков на фото);
    3) таблица: строки=студенты, столбцы=работы/даты;
    4) таблицы по группам.

    При неоднозначности вернёт needs_clarification — уточни группы/однофамильцев
    и повтори вызов с allowed_group_refs и/или name_resolutions.
    """

    image_path: str = Field(description="Путь к изображению ведомости")
    discipline_name: str = Field(description="Дисциплина")
    lesson_date: str = Field(description="Дата YYYY-MM-DD")
    group_ref: str | None = Field(default=None, description="Группа, если известна")
    work_name: str | None = Field(
        default=None, description="Работа/столбец, если нужен конкретный"
    )
    selected_column: str | None = Field(
        default=None,
        description="Столбец таблицы для загрузки (например «КР»)",
    )
    grade_type: Literal["current", "exam", "module", "practice", "lab", "test", "other"] = Field(
        default="current"
    )
    allowed_group_refs: list[str] | None = Field(default=None)
    name_resolutions: dict[str, str] | None = Field(default=None)
    prefer_vlm: bool = Field(default=True)

    def process(self, session_id: str) -> str:
        store = get_store()
        parsed = analyze_grade_sheet_photo(
            self.image_path,
            lesson_date=self.lesson_date,
            group_hint=self.group_ref,
            work_hint=self.work_name or self.selected_column,
            prefer_vlm=self.prefer_vlm,
        )
        if "error" in parsed:
            return json.dumps(parsed, ensure_ascii=False)

        built = build_grades_drafts_from_sheet(
            store,
            parsed,
            discipline_name=self.discipline_name,
            lesson_date=self.lesson_date,
            group_ref=self.group_ref,
            work_name=self.work_name,
            grade_type=self.grade_type,
            allowed_group_refs=self.allowed_group_refs,
            name_resolutions=self.name_resolutions,
            selected_column=self.selected_column,
        )
        if built.get("status") == "needs_clarification":
            return json.dumps(
                {
                    **built,
                    "message": (
                        "Не сохраняй. Задай questions, затем повтори вызов "
                        "с allowed_group_refs и/или name_resolutions."
                    ),
                },
                ensure_ascii=False,
            )
        return _grades_tool_response(store, session_id, built, parsed_meta=parsed)


class PrepareGradesFromInput(BaseModel):
    """Единый ввод оценок из чата или файла (.xlsx/.txt/.md/.csv/.docx/.pdf)."""

    text: str | None = Field(default=None, description="Текст со списком оценок")
    file_path: str | None = Field(default=None, description="Путь к файлу ведомости")
    group_ref: str | None = Field(default=None)
    discipline_name: str = Field(description="Дисциплина")
    lesson_date: str = Field(description="Дата YYYY-MM-DD")
    work_name: str | None = Field(default=None)
    grade_type: Literal["current", "exam", "module", "practice", "lab", "test", "other"] = Field(
        default="current"
    )
    allowed_group_refs: list[str] | None = Field(default=None)
    name_resolutions: dict[str, str] | None = Field(default=None)

    def process(self, session_id: str) -> str:
        if not self.text and not self.file_path:
            return json.dumps(
                {
                    "error": "Укажите text или file_path",
                    "supported": {
                        "chat": "text",
                        "document": "file_path (.txt/.md/.csv/.docx/.pdf)",
                        "table": "file_path (.xlsx)",
                    },
                },
                ensure_ascii=False,
            )
        store = get_store()
        try:
            ingested = ingest_grades_source(text=self.text, file_path=self.file_path)
        except Exception as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

        if not ingested.get("rows"):
            return json.dumps(
                {
                    "status": "needs_clarification",
                    "source_type": ingested.get("source_type"),
                    "raw_preview": ingested.get("raw_preview"),
                    "questions": [
                        "Не удалось извлечь оценки. Пришлите список вида "
                        "«Фамилия — оценка» или таблицу со столбцами "
                        "Студент | Оценка | Работа | Дата."
                    ],
                },
                ensure_ascii=False,
            )

        built = build_grades_draft(
            store,
            raw_entries=ingested["rows"],
            discipline_name=self.discipline_name,
            group_ref=self.group_ref,
            lesson_date=self.lesson_date,
            work_name=self.work_name,
            grade_type=self.grade_type,
            allowed_group_refs=self.allowed_group_refs,
            name_resolutions=self.name_resolutions,
        )
        result = json.loads(_grades_tool_response(store, session_id, built))
        result["source_type"] = ingested.get("source_type")
        result["raw_preview"] = ingested.get("raw_preview")
        result["extracted_count"] = len(ingested.get("rows") or [])
        return json.dumps(result, ensure_ascii=False)


class ConfirmGradesDraft(BaseModel):
    """Подтвердить и сохранить черновик оценок."""

    confirm: bool = Field(description="True — сохранить, False — отменить")

    def process(self, session_id: str) -> str:
        store = get_store()
        if not self.confirm:
            store.clear_draft(session_id)
            return json.dumps({"status": "cancelled"}, ensure_ascii=False)
        result = store.commit_grades_draft(session_id)
        return json.dumps({"status": "saved", **result}, ensure_ascii=False)


def _grades_tool_response(
    store,
    session_id: str,
    built: dict,
    parsed_meta: dict | None = None,
) -> str:
    if built.get("status") == "needs_clarification":
        return json.dumps(built, ensure_ascii=False)
    if "error" in built:
        return json.dumps(built, ensure_ascii=False)

    drafts = built.get("drafts")
    if not drafts and built.get("draft"):
        drafts = [built["draft"]]

    if not drafts:
        return json.dumps({"error": "Черновик оценок пуст"}, ensure_ascii=False)

    payload = {
        "journal_format": built.get("format"),
        "journal_format_label": built.get("format_label"),
        "confidence": built.get("confidence"),
        "notes": built.get("notes"),
        "source": built.get("source"),
        "columns_found": built.get("columns_found"),
        "selected_column": built.get("selected_column"),
        "unmatched": built.get("unmatched", []),
        "ambiguous": built.get("ambiguous", []),
        "warnings": built.get("warnings", []),
        "drafts": drafts,
        "records": drafts[0]["records"] if len(drafts) == 1 else [],
        "discipline_id": drafts[0]["discipline_id"],
        "discipline_name": drafts[0]["discipline_name"],
        "date": drafts[0]["date"],
        "group_name": (
            drafts[0].get("group_name") if len(drafts) == 1 else "несколько групп"
        ),
        "required_fields": GRADE_FIELD_LABELS,
    }
    if parsed_meta:
        payload["parsed_raw"] = {
            "format": parsed_meta.get("format"),
            "notes": parsed_meta.get("notes"),
            "source": parsed_meta.get("source"),
            "vlm_error": parsed_meta.get("vlm_error"),
        }

    draft_id = store.save_draft(session_id, "grades", payload)
    return json.dumps(
        {
            "draft_id": draft_id,
            "status": "awaiting_confirmation",
            "message": (
                "Покажи пользователю распознанные оценки (студент / оценка / работа / дата), "
                "отдельно выдели unmatched/warnings и попроси подтверждение."
            ),
            "draft": payload,
        },
        ensure_ascii=False,
    )


ALL_TOOLS = [
    SetUserRole,
    ExplainStudentRisk,
    GetHighRiskStudents,
    GetLaggingStudents,
    GetLowGradeStudents,
    GetStudentGrades,
    GetCuratorTasks,
    GetSupportHistory,
    GetGroupRiskSummary,
    GetWeeklyDigest,
    PrepareAttendanceFromText,
    PrepareAttendanceFromPhoto,
    PrepareAttendanceFromAudio,
    ConfirmAttendanceDraft,
    ConfirmPendingDraft,
    PrepareSupportSteps,
    PrepareSupportFromInput,
    PrepareSupportNotesBatch,
    ConfirmSupportNotesDraft,
    PrepareGradesFromText,
    PrepareGradesFromPhoto,
    PrepareGradesFromInput,
    ConfirmGradesDraft,
] + MULTI_TOOLS
