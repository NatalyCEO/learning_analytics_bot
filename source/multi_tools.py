"""Дополнительные инструменты мультиагентной системы."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from source.services.advisor_service import build_conversation_guide, build_intervention_plan
from source.services.data_quality import run_data_quality_checks
from source.services.dynamics import (
    build_group_dynamics,
    build_student_dynamics,
    compare_periods,
)
from source.services.quick_capture import build_quick_session_capture, commit_quick_session_draft
from source.services.report_generator import generate_report
from source.services.watchdog import run_watchdog_checks
from source.store import get_store
from source.services.dynamics import build_early_warnings


def _resolve_student_json(store, session_id: str, student_ref: str) -> tuple[dict | None, str | None]:
    result = store.resolve_student(session_id, student_ref)
    if result.get("status") == "ok":
        return result["student"], None
    return None, json.dumps(result, ensure_ascii=False)


class SetLessonContext(BaseModel):
    """Задать/уточнить контекст пары. Если группа и дисциплина уже в зоне ответственности —
    можно не вызывать: они подставляются автоматически.
    """

    group_ref: str | None = Field(default=None, description="Группа, например ИВТ-301")
    discipline_name: str | None = Field(default=None, description="Дисциплина")
    lesson_date: str | None = Field(default=None, description="Дата YYYY-MM-DD, по умолчанию сегодня")
    auto_confirm_vlm: bool | None = Field(
        default=None,
        description="True — предлагать автосохранение при confidence VLM >= 0.9",
    )

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)
        allowed_groups = session.get("allowed_group_ids") or []
        allowed_disciplines = session.get("allowed_discipline_ids") or []

        if self.group_ref:
            group = store.find_group(self.group_ref)
            if not group:
                return json.dumps({"error": f"Группа не найдена: {self.group_ref}"}, ensure_ascii=False)
            if allowed_groups and group["id"] not in allowed_groups:
                return json.dumps(
                    {
                        "error": f"Группа {self.group_ref} вне вашей зоны ответственности",
                        "allowed_groups": session.get("allowed_group_names") or [],
                    },
                    ensure_ascii=False,
                )

        if self.discipline_name:
            discipline = store.find_discipline(self.discipline_name)
            if not discipline:
                return json.dumps(
                    {"error": f"Дисциплина не найдена: {self.discipline_name}"},
                    ensure_ascii=False,
                )
            if allowed_disciplines and discipline["id"] not in allowed_disciplines:
                return json.dumps(
                    {
                        "error": f"Дисциплина {self.discipline_name} не закреплена за вами",
                        "allowed_disciplines": session.get("allowed_discipline_names") or [],
                    },
                    ensure_ascii=False,
                )

        store.set_session_context(
            session_id,
            group_scope=self.group_ref,
            discipline_name=self.discipline_name,
            lesson_date=self.lesson_date or store.today_iso(),
            auto_confirm_vlm=self.auto_confirm_vlm,
        )
        # Если группа+дисциплина совпали со слотом — привязать schedule_slot_id
        session = store.get_session(session_id)
        if session.get("staff_id") and (self.group_ref or self.discipline_name):
            from source.services.schedule_service import slots_for_date, apply_slot_to_session

            day = self.lesson_date or store.today_iso()
            group = store.find_group(self.group_ref) if self.group_ref else None
            candidates = slots_for_date(
                store,
                day,
                group_id=group["id"] if group else None,
                teacher_id=session.get("staff_id") if not group else None,
            )
            matched = []
            for slot in candidates:
                group_ok = not self.group_ref or (
                    self.group_ref.lower() in (slot.get("group_name") or "").lower()
                    or (group and group["id"] == slot.get("group_id"))
                )
                disc_ok = not self.discipline_name or self.discipline_name.lower() in (
                    slot.get("discipline_name") or ""
                ).lower()
                type_ok = True
                if group_ok and disc_ok and type_ok:
                    matched.append(slot)
            if len(matched) == 1:
                apply_slot_to_session(store, session_id, matched[0], lesson_date=day)
            elif len(matched) > 1 and session.get("staff_id"):
                mine = [s for s in matched if s.get("teacher_id") == session.get("staff_id")]
                if len(mine) == 1:
                    apply_slot_to_session(store, session_id, mine[0], lesson_date=day)
        return json.dumps(
            {"status": "ok", "context": store.session_scope_summary(session_id)},
            ensure_ascii=False,
        )


class GetMySchedule(BaseModel):
    """Расписание групп (день/неделя). Для преподавателя по умолчанию — его пары;
    с group_ref — полное расписание группы со всеми преподавателями.
    """

    period: Literal["today", "date", "week"] = Field(
        default="today",
        description="today | date | week",
    )
    on_date: str | None = Field(default=None, description="YYYY-MM-DD для period=date/week")
    group_ref: str | None = Field(
        default=None,
        description="Группа (ИВТ-301). Если указана — полное расписание группы",
    )
    mine_only: bool = Field(
        default=True,
        description="True — только пары текущего преподавателя; False/group_ref — день группы",
    )

    def process(self, session_id: str) -> str:
        from source.services.schedule_service import (
            format_schedule_day,
            format_schedule_week,
            _session_schedule_filter,
        )

        store = get_store()
        session = store.get_session(session_id)
        filt = _session_schedule_filter(store, session_id)
        group_id = None
        teacher_id = None

        if self.group_ref:
            group = store.find_group(self.group_ref)
            if not group:
                return json.dumps(
                    {"error": f"Группа не найдена: {self.group_ref}"},
                    ensure_ascii=False,
                )
            allowed = session.get("allowed_group_ids") or []
            if allowed and group["id"] not in allowed:
                return json.dumps(
                    {
                        "error": f"Группа {self.group_ref} вне зоны ответственности",
                        "allowed_groups": session.get("allowed_group_names") or [],
                    },
                    ensure_ascii=False,
                )
            group_id = group["id"]
            # полное расписание группы — всех преподавателей
            teacher_id = None
        elif self.mine_only and (session.get("role") or "teacher") == "teacher":
            teacher_id = session.get("staff_id")
        else:
            group_id = filt.get("group_id")
            teacher_id = filt.get("teacher_id")

        if self.period == "week":
            payload = format_schedule_week(
                store,
                group_id=group_id,
                teacher_id=teacher_id,
                week_start=self.on_date,
            )
        else:
            day = self.on_date or store.today_iso()
            payload = format_schedule_day(
                store,
                day,
                group_id=group_id,
                teacher_id=teacher_id,
                include_notes=True,
            )
        return json.dumps(
            {
                "status": "ok",
                "note": "Расписание ведётся по группам; teacher_id в слоте — кто ведёт пару",
                **payload,
            },
            ensure_ascii=False,
        )


class ApplyScheduleSlot(BaseModel):
    """Выбрать пару из расписания групп и выставить контекст сессии."""

    slot_ref: str = Field(
        description="id слота (slot_g301_wed_1), номер пары сегодня (1/2/первая) или фрагмент"
    )
    lesson_date: str | None = Field(default=None, description="YYYY-MM-DD, по умолчанию сегодня")

    def process(self, session_id: str) -> str:
        from source.services.schedule_service import (
            apply_slot_to_session,
            match_slot_ref,
            slots_for_date,
            _session_schedule_filter,
        )

        store = get_store()
        session = store.get_session(session_id)
        day = self.lesson_date or session.get("lesson_date") or store.today_iso()
        filt = _session_schedule_filter(store, session_id)
        slot = match_slot_ref(
            store,
            self.slot_ref,
            teacher_id=filt.get("teacher_id"),
            group_id=filt.get("group_id"),
            on_date=day,
        )
        if not slot:
            candidates = slots_for_date(
                store,
                day,
                teacher_id=filt.get("teacher_id"),
                group_id=filt.get("group_id"),
            )
            return json.dumps(
                {
                    "status": "not_found",
                    "error": f"Слот не найден: {self.slot_ref}",
                    "candidates": [
                        {
                            "id": c["id"],
                            "line": (
                                f"{c.get('start_time')}-{c.get('end_time')} "
                                f"{c.get('discipline_name')} ({c.get('lesson_type')}) / "
                                f"{c.get('group_name')} — {c.get('teacher_name')}"
                            ),
                        }
                        for c in candidates
                    ],
                },
                ensure_ascii=False,
            )
        applied = apply_slot_to_session(store, session_id, slot, lesson_date=day)
        return json.dumps({"status": "ok", "applied": applied}, ensure_ascii=False)


class UpsertLessonNote(BaseModel):
    """Добавить или обновить заметку к конкретной паре группы (слот + дата)."""

    text: str = Field(description="Текст заметки, например «подготовить тест»")
    slot_ref: str | None = Field(
        default=None,
        description="id слота или ссылка на пару; если пусто — текущий слот сессии / ближайший",
    )
    lesson_date: str | None = Field(default=None, description="YYYY-MM-DD")
    note_id: str | None = Field(default=None, description="id существующей заметки для обновления")

    def process(self, session_id: str) -> str:
        from source.services.schedule_service import (
            apply_slot_to_session,
            match_slot_ref,
            resolve_current_slot,
            upsert_note,
            _session_schedule_filter,
        )

        store = get_store()
        session = store.get_session(session_id)
        author_id = session.get("staff_id")
        if not author_id:
            return json.dumps({"error": "Не определён staff_id сессии"}, ensure_ascii=False)

        day = self.lesson_date or session.get("lesson_date") or store.today_iso()
        filt = _session_schedule_filter(store, session_id)
        slot = None
        if self.slot_ref:
            slot = match_slot_ref(
                store,
                self.slot_ref,
                teacher_id=filt.get("teacher_id"),
                group_id=filt.get("group_id"),
                on_date=day,
            )
        elif session.get("schedule_slot_id"):
            slot = match_slot_ref(store, session["schedule_slot_id"], on_date=day)
        else:
            slot = resolve_current_slot(
                store,
                teacher_id=filt.get("teacher_id"),
                group_id=filt.get("group_id"),
            )

        if not slot:
            return json.dumps(
                {
                    "error": "Не удалось определить пару для заметки. Укажите slot_ref или выберите пару.",
                },
                ensure_ascii=False,
            )

        try:
            note = upsert_note(
                store,
                schedule_slot_id=slot["id"],
                note_date=day,
                author_id=author_id,
                text=self.text,
                note_id=self.note_id,
            )
        except ValueError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

        apply_slot_to_session(store, session_id, slot, lesson_date=day)
        return json.dumps(
            {
                "status": "ok",
                "note": note,
                "slot": {
                    "id": slot["id"],
                    "group": slot.get("group_name"),
                    "discipline": slot.get("discipline_name"),
                    "teacher": slot.get("teacher_name"),
                    "lesson_type": slot.get("lesson_type"),
                    "time": f"{slot.get('start_time')}-{slot.get('end_time')}",
                },
            },
            ensure_ascii=False,
        )


class ListLessonNotes(BaseModel):
    """Список заметок к парам групп за дату/период."""

    on_date: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    group_ref: str | None = None
    slot_ref: str | None = None
    mine_only: bool = Field(
        default=False,
        description="True — только заметки текущего сотрудника",
    )

    def process(self, session_id: str) -> str:
        from source.services.schedule_service import list_notes, match_slot_ref

        store = get_store()
        session = store.get_session(session_id)
        author_id = session.get("staff_id") if self.mine_only else None
        group_id = None
        if self.group_ref:
            group = store.find_group(self.group_ref)
            group_id = group["id"] if group else None
        slot_id = None
        if self.slot_ref:
            slot = match_slot_ref(
                store,
                self.slot_ref,
                on_date=self.on_date or store.today_iso(),
            )
            slot_id = slot["id"] if slot else None

        notes = list_notes(
            store,
            teacher_id=author_id,
            schedule_slot_id=slot_id,
            on_date=self.on_date,
            group_id=group_id,
            date_from=self.date_from,
            date_to=self.date_to,
        )
        return json.dumps(
            {"status": "ok", "notes_count": len(notes), "notes": notes},
            ensure_ascii=False,
        )


class QuickSessionCapture(BaseModel):
    """Быстрый ввод после пары: посещаемость + оценки + сопровождение в одном вызове."""

    group_ref: str | None = None
    discipline_name: str | None = None
    lesson_date: str | None = None
    attendance_text: str | None = None
    attendance_image_path: str | None = None
    attendance_audio_path: str | None = None
    attendance_template: str | None = Field(
        default=None,
        description="Шаблон: absent:Иванов,Петров или present_except:Сидоров",
    )
    grades_text: str | None = None
    grades_file_path: str | None = None
    grades_image_path: str | None = None
    support_text: str | None = None
    support_file_path: str | None = None
    support_audio_path: str | None = None
    session_note: str | None = None
    auto_confirm_vlm: bool | None = None
    author_role: Literal["teacher", "curator", "deputy_dean"] = "teacher"

    def process(self, session_id: str) -> str:
        store = get_store()
        result = build_quick_session_capture(
            store,
            session_id,
            group_ref=self.group_ref,
            discipline_name=self.discipline_name,
            lesson_date=self.lesson_date,
            attendance_text=self.attendance_text,
            attendance_image_path=self.attendance_image_path,
            attendance_audio_path=self.attendance_audio_path,
            attendance_template=self.attendance_template,
            grades_text=self.grades_text,
            grades_file_path=self.grades_file_path,
            grades_image_path=self.grades_image_path,
            support_text=self.support_text,
            support_file_path=self.support_file_path,
            support_audio_path=self.support_audio_path,
            session_note=self.session_note,
            auto_confirm_vlm=self.auto_confirm_vlm,
            author_role=self.author_role,
        )
        return json.dumps(result, ensure_ascii=False)


class ConfirmQuickSessionDraft(BaseModel):
    """Подтвердить объединённый черновик после пары."""

    confirm: bool = Field(description="True — сохранить всё, False — отменить")

    def process(self, session_id: str) -> str:
        store = get_store()
        if not self.confirm:
            store.clear_draft(session_id)
            return json.dumps({"status": "cancelled"}, ensure_ascii=False)
        result = commit_quick_session_draft(store, session_id)
        return json.dumps({"status": "saved", **result}, ensure_ascii=False)


class GetStudentDynamics(BaseModel):
    """Динамика студента: Δ риска, тренды, прогноз, скорость реакции."""

    student_ref: str = Field(description="ID или фамилия студента")

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err
        return json.dumps(build_student_dynamics(store, student), ensure_ascii=False)


class GetGroupDynamics(BaseModel):
    """Динамика группы: кто улучшается / ухудшается за период."""

    group_ref: str | None = Field(
        default=None,
        description="Группа. Если не указана — из сессии",
    )
    weeks: int = Field(default=4, description="Период в неделях")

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
                        "questions": [f"Укажите группу. Доступны: {', '.join(allowed)}"],
                    },
                    ensure_ascii=False,
                )
            return json.dumps({"error": "Группа не найдена"}, ensure_ascii=False)
        return json.dumps(build_group_dynamics(store, group["id"], self.weeks), ensure_ascii=False)


class GetEarlyWarnings(BaseModel):
    """Ранние предупреждения: рост риска, падение посещаемости/оценок, задержка реакции."""

    def process(self, session_id: str) -> str:
        store = get_store()
        return json.dumps(build_early_warnings(store), ensure_ascii=False)


class ComparePeriods(BaseModel):
    """Сравнить два периода по группе (посещаемость, оценки, риск)."""

    group_ref: str
    period_a_from: str = Field(description="YYYY-MM-DD")
    period_a_to: str = Field(description="YYYY-MM-DD")
    period_b_from: str = Field(description="YYYY-MM-DD")
    period_b_to: str = Field(description="YYYY-MM-DD")

    def process(self, session_id: str) -> str:
        store = get_store()
        group = store.find_group(self.group_ref)
        if not group:
            return json.dumps({"error": f"Группа не найдена: {self.group_ref}"}, ensure_ascii=False)
        result = compare_periods(
            store,
            group["id"],
            (self.period_a_from, self.period_a_to),
            (self.period_b_from, self.period_b_to),
        )
        return json.dumps(result, ensure_ascii=False)


class SuggestInterventionPlan(BaseModel):
    """План сопровождения студента на 2–4 недели с опорой на данные."""

    student_ref: str

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err
        return json.dumps(build_intervention_plan(store, student), ensure_ascii=False)


class DraftConversationGuide(BaseModel):
    """Подсказки для разговора со студентом."""

    student_ref: str

    def process(self, session_id: str) -> str:
        store = get_store()
        student, err = _resolve_student_json(store, session_id, self.student_ref)
        if err:
            return err
        return json.dumps(build_conversation_guide(store, student), ensure_ascii=False)


class AssignTask(BaseModel):
    """Поставить задачу сотруднику (куратору/преподавателю), не студенту.

    Пример: «поставь задачу на Иванову — беседа с Морозовой завтра»
    - assignee = Иванова (сотрудник из staff)
    - student_ref = Морозова (студент из students)
    Никогда не выдумывай ФИО: только resolve через данные.
    """

    title: str = Field(description="Название / суть задачи")
    assignee: str = Field(
        description="Ответственный СОТРУДНИК: фамилия куратора/преподавателя или «я»"
    )
    student_ref: str | None = Field(
        default=None,
        description="Студент, о котором задача (если есть). Не путать с assignee.",
    )
    due_date: str | None = Field(default=None, description="Срок YYYY-MM-DD")
    category: Literal["general", "start", "continue"] = "general"
    next_step: str | None = None

    def process(self, session_id: str) -> str:
        store = get_store()
        session = store.get_session(session_id)

        staff_res = store.resolve_staff_ref(self.assignee)
        if staff_res.get("status") == "self":
            assignee_name = session.get("user_name", "Пользователь")
        elif staff_res.get("status") == "ok":
            assignee_name = staff_res["staff"]["full_name"]
        elif staff_res.get("status") == "ambiguous":
            return json.dumps(staff_res, ensure_ascii=False)
        else:
            return json.dumps(staff_res, ensure_ascii=False)

        student_id = None
        student_name = None
        if self.student_ref:
            resolved = store.resolve_student(session_id, self.student_ref)
            if resolved.get("status") == "ok":
                student_id = resolved["student"]["id"]
                student_name = resolved["student"]["full_name"]
            else:
                return json.dumps(resolved, ensure_ascii=False)

        task = store.assign_task(
            title=self.title,
            assignee=assignee_name,
            created_by=session.get("user_name", "Пользователь"),
            student_ref=student_id,
            due_date=self.due_date,
            category=self.category if student_id else self.category,
            next_step=self.next_step or self.title,
        )
        return json.dumps(
            {
                "status": "created",
                "task": task,
                "assignee_resolved": assignee_name,
                "student_resolved": student_name,
            },
            ensure_ascii=False,
        )


class GenerateReport(BaseModel):
    """Сгенерировать PDF или PPTX отчёт. Вызывай сразу, не обещай «сейчас подготовлю» без вызова.

    brief=true — краткая версия (меньше слайдов) для совещания.
    """

    report_type: Literal["group_semester", "student_support", "management_digest"] = Field(
        description="Тип отчёта"
    )
    output_format: Literal["pdf", "pptx"] = "pdf"
    brief: bool = Field(default=False, description="Краткая версия (для совещания)")
    group_ref: str | None = None
    student_ref: str | None = None
    discipline_name: str | None = None

    def process(self, session_id: str) -> str:
        store = get_store()
        try:
            result = generate_report(
                store,
                report_type=self.report_type,
                output_format=self.output_format,
                brief=self.brief,
                group_ref=self.group_ref,
                student_ref=self.student_ref,
                discipline_name=self.discipline_name,
                session_id=session_id,
            )
        except Exception as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
        store.queue_outbound_file(
            session_id,
            result["file_path"],
            caption=result.get("title") or Path(result["file_path"]).name,
        )
        session = store.get_session(session_id)
        session["last_report"] = {
            "report_type": self.report_type,
            "format": self.output_format,
            "brief": self.brief,
            "group_ref": self.group_ref,
            "student_ref": self.student_ref,
            "discipline_name": self.discipline_name,
            "file_path": result["file_path"],
            "title": result.get("title"),
        }
        return json.dumps(result, ensure_ascii=False)


class RunWatchdogCheck(BaseModel):
    """Запустить проверки раннего предупреждения (можно по расписанию)."""

    def process(self, session_id: str) -> str:
        store = get_store()
        alerts = run_watchdog_checks(store)
        return json.dumps(
            {"alerts_count": len(alerts), "alerts": alerts},
            ensure_ascii=False,
        )


class CheckDataQuality(BaseModel):
    """Проверить полноту и качество данных в системе."""

    def process(self, session_id: str) -> str:
        store = get_store()
        issues = run_data_quality_checks(store)
        return json.dumps(
            {"issues_count": len(issues), "issues": issues},
            ensure_ascii=False,
        )


INTAKE_TOOLS = [
    SetLessonContext,
    GetMySchedule,
    ApplyScheduleSlot,
    UpsertLessonNote,
    ListLessonNotes,
    QuickSessionCapture,
    ConfirmQuickSessionDraft,
]

ANALYTICS_TOOLS = [
    GetStudentDynamics,
    GetGroupDynamics,
    GetEarlyWarnings,
    ComparePeriods,
    GetMySchedule,
    ListLessonNotes,
]

ADVISOR_TOOLS = [
    SuggestInterventionPlan,
    DraftConversationGuide,
    AssignTask,
]

REPORTER_TOOLS = [
    GenerateReport,
]

WATCHDOG_TOOLS = [
    RunWatchdogCheck,
]

DATA_QUALITY_TOOLS = [
    CheckDataQuality,
]

MULTI_TOOLS = (
    INTAKE_TOOLS
    + ANALYTICS_TOOLS
    + ADVISOR_TOOLS
    + REPORTER_TOOLS
    + WATCHDOG_TOOLS
    + DATA_QUALITY_TOOLS
)
