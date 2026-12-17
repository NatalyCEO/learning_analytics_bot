import json
import re
import uuid
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

from source.risk_engine import calculate_student_risk
from source.services.grade_analytics import (
    build_group_grade_summary,
    build_student_grade_summary,
    effective_grade,
)


DATA_DIR = Path("data")


def _ru_surname_stem(value: str) -> str:
    """Грубый стем русской фамилии для сверки падежей (Иванову/Ивановой → иванов)."""
    v = (value or "").lower().replace("ё", "е").strip("- ")
    if len(v) < 3:
        return v
    for suf in (
        "овой",
        "евой",
        "иной",
        "ыной",
        "ого",
        "ему",
        "ому",
        "ой",
        "ей",
        "ым",
        "ом",
        "ую",
        "юю",
        "ая",
        "яя",
        "у",
        "ю",
        "а",
        "я",
        "е",
        "ы",
        "и",
    ):
        if len(v) - len(suf) >= 3 and v.endswith(suf):
            return v[: -len(suf)]
    return v


class DataStore:
    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir or DATA_DIR
        self._drafts: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}

    def _read_json(self, name: str) -> list | dict:
        path = self.data_dir / name
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, name: str, payload: list | dict) -> None:
        path = self.data_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_session(self, session_id: str) -> dict[str, Any]:
        if session_id not in self._sessions:
            self._sessions[session_id] = {
                "role": "teacher",
                "user_name": "Пользователь",
                "staff_id": None,
                "group_scope": None,
                "discipline_name": None,
                "lesson_date": None,
                "schedule_slot_id": None,
                "lesson_type": None,
                "auto_confirm_vlm": False,
                "allowed_group_ids": [],
                "allowed_group_names": [],
                "allowed_discipline_ids": [],
                "allowed_discipline_names": [],
                "scope_source": None,
            }
        return self._sessions[session_id]

    def today_iso(self) -> str:
        return date.today().isoformat()

    def set_session_context(
        self,
        session_id: str,
        role: str | None = None,
        user_name: str | None = None,
        staff_id: str | None = None,
        group_scope: str | None = None,
        discipline_name: str | None = None,
        lesson_date: str | None = None,
        schedule_slot_id: str | None = None,
        lesson_type: str | None = None,
        auto_confirm_vlm: bool | None = None,
        allowed_group_ids: list[str] | None = None,
        allowed_group_names: list[str] | None = None,
        allowed_discipline_ids: list[str] | None = None,
        allowed_discipline_names: list[str] | None = None,
        scope_source: str | None = None,
    ) -> None:
        session = self.get_session(session_id)
        if role:
            session["role"] = role
        if user_name:
            session["user_name"] = user_name
        if staff_id:
            session["staff_id"] = staff_id
        if group_scope:
            session["group_scope"] = group_scope
        if discipline_name:
            session["discipline_name"] = discipline_name
        if lesson_date:
            session["lesson_date"] = lesson_date
        if schedule_slot_id is not None:
            session["schedule_slot_id"] = schedule_slot_id
        if lesson_type is not None:
            session["lesson_type"] = lesson_type
        if auto_confirm_vlm is not None:
            session["auto_confirm_vlm"] = auto_confirm_vlm
        if allowed_group_ids is not None:
            session["allowed_group_ids"] = allowed_group_ids
        if allowed_group_names is not None:
            session["allowed_group_names"] = allowed_group_names
        if allowed_discipline_ids is not None:
            session["allowed_discipline_ids"] = allowed_discipline_ids
        if allowed_discipline_names is not None:
            session["allowed_discipline_names"] = allowed_discipline_names
        if scope_source is not None:
            session["scope_source"] = scope_source

    def students(self) -> list[dict]:
        return self._read_json("students.json")

    def groups(self) -> list[dict]:
        return self._read_json("groups.json")

    def disciplines(self) -> list[dict]:
        return self._read_json("disciplines.json")

    def staff(self) -> list[dict]:
        return self._read_json("staff.json")

    def attendance(self) -> list[dict]:
        return self._read_json("attendance.json")

    def grades(self) -> list[dict]:
        return self._read_json("grades.json")

    def support_history(self) -> list[dict]:
        return self._read_json("support_history.json")

    def tasks(self) -> list[dict]:
        return self._read_json("tasks.json")

    def risk_history(self) -> list[dict]:
        return self._read_json("risk_history.json")

    def write_risk_history(self, payload: list[dict]) -> None:
        self._write_json("risk_history.json", payload)

    def schedule(self) -> list[dict]:
        return self._read_json("schedule.json")

    def lesson_notes(self) -> list[dict]:
        return self._read_json("lesson_notes.json")

    def write_lesson_notes(self, payload: list[dict]) -> None:
        self._write_json("lesson_notes.json", payload)

    def find_group(self, group_ref: str | None = None) -> dict | None:
        groups = self.groups()
        if not group_ref:
            return groups[0] if groups else None
        ref = group_ref.lower().strip()
        ref_compact = re.sub(r"[\s\-]+", "", ref)
        for group in groups:
            name = group["name"].lower()
            gid = group["id"].lower()
            if gid == ref or name == ref:
                return group
            if re.sub(r"[\s\-]+", "", name) == ref_compact:
                return group
            if re.sub(r"[\s\-]+", "", gid) == ref_compact:
                return group
        return None

    def find_staff(
        self,
        *,
        staff_id: str | None = None,
        role: str | None = None,
        user_name: str | None = None,
    ) -> dict | None:
        people = self.staff()
        if staff_id:
            for person in people:
                if person["id"] == staff_id:
                    return person
        if role and user_name:
            name_ref = user_name.lower().strip()
            for person in people:
                if person.get("role") != role:
                    continue
                full = (person.get("full_name") or "").lower()
                if name_ref in full or full in name_ref:
                    return person
        if role:
            role_people = [p for p in people if p.get("role") == role]
            if len(role_people) == 1:
                return role_people[0]
        return None

    def resolve_staff_ref(self, staff_ref: str) -> dict[str, Any]:
        """Найти сотрудника (куратора/преподавателя) по фамилии/ФИО с учётом падежей.

        «на Иванову» / «Ивановой» → Куратор Иванова.
        Не путать со студентами.
        """
        from source.matching import normalize_name

        raw = (staff_ref or "").strip()
        if not raw:
            return {"status": "not_found", "error": "Не указан ответственный"}

        lowered = raw.lower().replace("ё", "е")
        if lowered in {"я", "мне", "себе"}:
            return {"status": "self"}

        cleaned = re.sub(
            r"^(куратор[ауеы]?|преподаватель|препод|зам\.?\s*декана|заместитель)\s+",
            "",
            raw,
            flags=re.IGNORECASE,
        ).strip(" .,")
        query = normalize_name(cleaned)
        query_token = query.split()[-1] if query else ""
        query_stem = _ru_surname_stem(query_token)

        scored: list[tuple[float, dict]] = []
        for person in self.staff():
            full = normalize_name(person.get("full_name") or "")
            surname = full.split()[-1] if full else ""
            stem = _ru_surname_stem(surname)
            score = 0.0
            if query and query in full:
                score = 1.0
            elif query_token and (query_token == surname or surname.startswith(query_token) or query_token.startswith(surname)):
                score = 0.96
            elif query_stem and stem and (query_stem == stem or stem.startswith(query_stem) or query_stem.startswith(stem)):
                score = 0.9
            if score >= 0.9:
                scored.append((score, person))

        if not scored:
            return {
                "status": "not_found",
                "error": (
                    f"Сотрудник «{raw}» не найден. "
                    "Доступны: "
                    + ", ".join(p["full_name"] for p in self.staff())
                ),
            }
        scored.sort(key=lambda item: item[0], reverse=True)
        best = scored[0][0]
        top = [p for s, p in scored if best - s <= 0.05]
        if len(top) > 1:
            return {
                "status": "ambiguous",
                "candidates": [
                    {"id": p["id"], "full_name": p["full_name"], "role": p.get("role")}
                    for p in top
                ],
                "message": (
                    "Несколько сотрудников похожи на «"
                    + raw
                    + "». Уточните: "
                    + "; ".join(p["full_name"] for p in top)
                ),
            }
        return {"status": "ok", "staff": top[0]}

    def resolve_role_scope(self, staff: dict) -> dict[str, Any]:
        """Предметы и группы, закреплённые за сотрудником."""
        role = staff.get("role")
        group_map = {g["id"]: g for g in self.groups()}
        discipline_map = {d["id"]: d for d in self.disciplines()}

        allowed_groups: list[dict] = []
        allowed_disciplines: list[dict] = []

        if role == "teacher":
            discipline_ids = staff.get("discipline_ids") or []
            if not discipline_ids:
                discipline_ids = [
                    d["id"] for d in self.disciplines() if d.get("teacher_id") == staff["id"]
                ]
            for discipline_id in discipline_ids:
                discipline = discipline_map.get(discipline_id)
                if not discipline:
                    continue
                allowed_disciplines.append(discipline)
                for group_id in discipline.get("group_ids") or []:
                    group = group_map.get(group_id)
                    if group and group not in allowed_groups:
                        allowed_groups.append(group)

        elif role == "curator":
            group_ids = staff.get("group_ids") or [
                g["id"] for g in self.groups() if g.get("curator_id") == staff["id"]
            ]
            for group_id in group_ids:
                group = group_map.get(group_id)
                if group:
                    allowed_groups.append(group)

        elif role == "deputy_dean":
            group_ids = staff.get("group_ids")
            if not group_ids:
                faculty = staff.get("faculty_scope")
                group_ids = [
                    g["id"]
                    for g in self.groups()
                    if not faculty or g.get("deputy_dean_scope") == faculty
                ]
            for group_id in group_ids:
                group = group_map.get(group_id)
                if group:
                    allowed_groups.append(group)

        default_group = allowed_groups[0]["name"] if len(allowed_groups) == 1 else None
        default_discipline = (
            allowed_disciplines[0]["name"] if len(allowed_disciplines) == 1 else None
        )
        # Если у преподавателя одна группа по всем предметам — тоже дефолт
        if role == "teacher" and not default_group and len(allowed_groups) == 1:
            default_group = allowed_groups[0]["name"]

        return {
            "staff_id": staff["id"],
            "staff_name": staff.get("full_name"),
            "role": role,
            "allowed_group_ids": [g["id"] for g in allowed_groups],
            "allowed_group_names": [g["name"] for g in allowed_groups],
            "allowed_discipline_ids": [d["id"] for d in allowed_disciplines],
            "allowed_discipline_names": [d["name"] for d in allowed_disciplines],
            "default_group": default_group,
            "default_discipline": default_discipline,
            "ask_group_only_if_ambiguous": len(allowed_groups) > 1,
            "ask_discipline_only_if_ambiguous": len(allowed_disciplines) > 1,
        }

    def apply_staff_scope(
        self,
        session_id: str,
        *,
        role: str,
        staff_id: str | None = None,
        user_name: str | None = None,
        group_scope_override: str | None = None,
        discipline_override: str | None = None,
    ) -> dict[str, Any]:
        """Загрузить закреплённые группы/предметы в сессию."""
        staff = self.find_staff(staff_id=staff_id, role=role, user_name=user_name)
        if not staff:
            self.set_session_context(
                session_id,
                role=role,
                user_name=user_name or "Пользователь",
                group_scope=group_scope_override,
                discipline_name=discipline_override,
                scope_source="manual",
            )
            return {
                "status": "ok",
                "warning": "Профиль сотрудника не найден — используются ручные значения.",
                "session": self.get_session(session_id),
            }

        scope = self.resolve_role_scope(staff)
        group_scope = group_scope_override or scope["default_group"]
        discipline_name = discipline_override or scope["default_discipline"]

        # Если override указан — проверяем, что он в зоне ответственности
        if group_scope_override and scope["allowed_group_names"]:
            group = self.find_group(group_scope_override)
            if group and group["id"] not in scope["allowed_group_ids"]:
                return {
                    "status": "error",
                    "error": (
                        f"Группа {group_scope_override} вне зоны ответственности "
                        f"{scope['staff_name']}. Доступны: {', '.join(scope['allowed_group_names'])}"
                    ),
                }

        self.set_session_context(
            session_id,
            role=role,
            user_name=user_name or scope["staff_name"],
            staff_id=scope["staff_id"],
            group_scope=group_scope,
            discipline_name=discipline_name,
            allowed_group_ids=scope["allowed_group_ids"],
            allowed_group_names=scope["allowed_group_names"],
            allowed_discipline_ids=scope["allowed_discipline_ids"],
            allowed_discipline_names=scope["allowed_discipline_names"],
            scope_source="staff_profile",
        )
        return {
            "status": "ok",
            "scope": scope,
            "session": self.get_session(session_id),
            "message": (
                "Контекст загружен из профиля. Не спрашивай группу/предмет, "
                "если они однозначно заданы в session (group_scope / discipline_name). "
                "Уточняй только при неоднозначности."
            ),
        }

    def resolve_group_from_session(
        self,
        session_id: str,
        group_ref: str | None = None,
    ) -> dict | None:
        session = self.get_session(session_id)
        if not group_ref and not session.get("group_scope"):
            self._maybe_autofill_from_schedule(session_id)
            session = self.get_session(session_id)
        ref = group_ref or session.get("group_scope")
        if not ref:
            allowed = session.get("allowed_group_ids") or []
            if len(allowed) == 1:
                return self.find_group(allowed[0])
            return None
        group = self.find_group(ref)
        if not group:
            return None
        allowed = session.get("allowed_group_ids") or []
        if allowed and group["id"] not in allowed:
            return None
        return group

    def resolve_discipline_from_session(
        self,
        session_id: str,
        discipline_name: str | None = None,
    ) -> dict | None:
        session = self.get_session(session_id)
        if not discipline_name and not session.get("discipline_name"):
            self._maybe_autofill_from_schedule(session_id)
            session = self.get_session(session_id)
        name = discipline_name or session.get("discipline_name")
        if not name:
            allowed = session.get("allowed_discipline_ids") or []
            if len(allowed) == 1:
                return next((d for d in self.disciplines() if d["id"] == allowed[0]), None)
            return None
        discipline = self.find_discipline(name)
        if not discipline:
            return None
        allowed = session.get("allowed_discipline_ids") or []
        if allowed and discipline["id"] not in allowed:
            return None
        return discipline

    def _maybe_autofill_from_schedule(self, session_id: str) -> dict[str, Any]:
        from source.services.schedule_service import try_autofill_session_from_schedule

        return try_autofill_session_from_schedule(self, session_id)

    def schedule_candidates_for_session(self, session_id: str) -> list[dict[str, Any]]:
        """Кандидаты слотов на lesson_date/сегодня из расписания групп."""
        from source.services.schedule_service import (
            resolve_slot_for_context,
            _session_schedule_filter,
        )

        session = self.get_session(session_id)
        filt = _session_schedule_filter(self, session_id)
        result = resolve_slot_for_context(
            self,
            teacher_id=filt.get("teacher_id"),
            group_id=filt.get("group_id"),
            lesson_date=session.get("lesson_date"),
        )
        return result.get("candidates") or []

    def session_scope_summary(self, session_id: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        return {
            "role": session.get("role"),
            "user_name": session.get("user_name"),
            "staff_id": session.get("staff_id"),
            "group_scope": session.get("group_scope"),
            "discipline_name": session.get("discipline_name"),
            "lesson_date": session.get("lesson_date"),
            "schedule_slot_id": session.get("schedule_slot_id"),
            "lesson_type": session.get("lesson_type"),
            "allowed_groups": session.get("allowed_group_names") or [],
            "allowed_disciplines": session.get("allowed_discipline_names") or [],
            "scope_source": session.get("scope_source"),
            "hint": (
                "Не спрашивай группу/дисциплину, если они уже заданы или однозначно "
                "следуют из расписания групп. При нескольких парах сегодня — уточни только среди слотов."
            ),
        }

    def format_scope_block(self, session_id: str) -> str:
        """Текст для LLM: явная зона ответственности пользователя."""
        from source.services.schedule_service import (
            format_schedule_day,
            format_slot_line,
            resolve_current_slot,
            list_notes,
            _session_schedule_filter,
        )

        s = self.session_scope_summary(session_id)
        groups = s["allowed_groups"]
        disciplines = s["allowed_disciplines"]
        lines = [
            "[КОНТЕКСТ ЗОНЫ ОТВЕТСТВЕННОСТИ — уже известно системе, не спрашивай заново]",
            f"Сегодня: {self.today_iso()}",
            f"Роль: {s.get('role')}",
            f"Сотрудник: {s.get('user_name')} ({s.get('staff_id')})",
        ]
        if disciplines:
            lines.append(f"Ваши дисциплины: {', '.join(disciplines)}")
        else:
            lines.append("Ваши дисциплины: — (не преподаватель / не закреплены)")
        if groups:
            lines.append(f"Ваши группы: {', '.join(groups)}")
        else:
            lines.append("Ваши группы: —")
        if s.get("group_scope"):
            lines.append(f"Группа по умолчанию: {s['group_scope']}")
        if s.get("discipline_name"):
            lines.append(f"Дисциплина по умолчанию: {s['discipline_name']}")
        if s.get("schedule_slot_id"):
            lines.append(f"Слот расписания: {s['schedule_slot_id']}")
        if s.get("lesson_date"):
            lines.append(f"Дата пары: {s['lesson_date']}")

        filt = _session_schedule_filter(self, session_id)
        day = format_schedule_day(
            self,
            self.today_iso(),
            group_id=filt.get("group_id"),
            teacher_id=filt.get("teacher_id"),
            include_notes=True,
        )
        if filt.get("group_id"):
            lines.append(
                f"Расписание группы на сегодня ({day['weekday']}) — полный день:"
            )
        else:
            lines.append(
                f"Ваши пары сегодня из расписания групп ({day['weekday']}):"
            )
        for line in day["lines"]:
            lines.append(f"  • {line}")
        current = resolve_current_slot(
            self,
            teacher_id=filt.get("teacher_id"),
            group_id=filt.get("group_id"),
        )
        if current:
            lines.append(
                f"Текущий/ближайший слот: {format_slot_line(current)} "
                f"[{current.get('match')}, id={current.get('id')}]"
            )
        notes_today = list_notes(
            self,
            teacher_id=s.get("staff_id") if s.get("role") == "teacher" else None,
            group_id=filt.get("group_id"),
            on_date=self.today_iso(),
        )
        if notes_today:
            lines.append("Заметки на сегодня:")
            for note in notes_today:
                lines.append(
                    f"  • {note.get('discipline_name')} / {note.get('group_name')}: "
                    f"{note.get('text')}"
                )

        lines.append(
            "Правило: расписание составляется для ГРУПП (день → предметы и преподаватели). "
            "Преподаватель видит свои пары как срез расписания групп. "
            "Не спрашивай группу/дисциплину абстрактно: сначала слоты выше. "
            "Если слот один или есть текущий/ближайший — используй его "
            "(GetMySchedule / ApplyScheduleSlot). Если пар несколько — уточни среди слотов. "
            "СТРОГО: не выдумывай ФИО студентов, задачи и даты — только из инструментов. "
            "Даты в ответах согласуй с «Сегодня» выше."
        )
        return "\n".join(lines)

    def find_student(self, student_ref: str) -> dict | None:
        ref = student_ref.lower().strip()
        for student in self.students():
            if student["id"].lower() == ref:
                return student
            if ref in student["full_name"].lower():
                return student
        return None

    def resolve_student(
        self,
        session_id: str,
        student_ref: str,
        *,
        group_ref: str | None = None,
    ) -> dict[str, Any]:
        """Найти студента с учётом группы сессии (однофамильцы не = «не найден»).

        Возвращает:
          {"status": "ok", "student": {...}}
          {"status": "ambiguous", "candidates": [...], "message": "..."}
          {"status": "not_found", "error": "..."}
        """
        from source.matching import find_name_candidates

        ref = (student_ref or "").strip()
        if not ref:
            return {"status": "not_found", "error": "Не указан студент"}

        # Точный ID
        for student in self.students():
            if student["id"].lower() == ref.lower():
                return {"status": "ok", "student": student}

        session = self.get_session(session_id)
        group = self.resolve_group_from_session(session_id, group_ref)
        group_map = {g["id"]: g["name"] for g in self.groups()}

        def enrich(items: list[dict]) -> list[dict]:
            out = []
            for item in items:
                row = {
                    "id": item["id"],
                    "full_name": item["full_name"],
                    "group_id": item["group_id"],
                    "group_name": group_map.get(item["group_id"], item["group_id"]),
                }
                if "match_score" in item:
                    row["match_score"] = item["match_score"]
                out.append(row)
            return out

        # 1) Сначала в группе сессии / указанной группе
        if group:
            roster = self.students_in_group(group["id"])
            found = find_name_candidates(ref, roster)
            if len(found) == 1:
                return {"status": "ok", "student": found[0]}
            if len(found) > 1:
                cands = enrich(found)
                return {
                    "status": "ambiguous",
                    "candidates": cands,
                    "group": group["name"],
                    "message": (
                        f"В группе {group['name']} несколько совпадений для «{ref}». "
                        "Уточните полное ФИО: "
                        + "; ".join(c["full_name"] for c in cands)
                    ),
                }

        # 2) По зоне ответственности (если группа не сузила)
        allowed_ids = session.get("allowed_group_ids") or []
        if allowed_ids:
            pool = [s for s in self.students() if s["group_id"] in allowed_ids]
        else:
            pool = self.students()

        found = find_name_candidates(ref, pool)
        if len(found) == 1:
            return {"status": "ok", "student": found[0]}
        if len(found) > 1:
            cands = enrich(found)
            # Если среди них ровно один из group_scope — берём его
            if group:
                in_group = [c for c in cands if c["group_id"] == group["id"]]
                if len(in_group) == 1:
                    student = next(s for s in found if s["id"] == in_group[0]["id"])
                    return {"status": "ok", "student": student}
            return {
                "status": "ambiguous",
                "candidates": cands,
                "message": (
                    f"Несколько студентов с фамилией «{ref}». Уточните, кого имеете в виду: "
                    + "; ".join(f'{c["full_name"]} ({c["group_name"]})' for c in cands)
                ),
            }

        # 3) Глобальный fallback (вне scope) — чтобы не врать «нет такого»
        global_found = find_name_candidates(ref, self.students())
        if global_found:
            cands = enrich(global_found)
            where = ", ".join(sorted({c["group_name"] for c in cands}))
            scope_hint = group["name"] if group else "зоне ответственности"
            return {
                "status": "not_found",
                "candidates": cands,
                "error": (
                    f"В {scope_hint} студент «{ref}» не найден, "
                    f"но есть в других группах: "
                    + "; ".join(f'{c["full_name"]} ({c["group_name"]})' for c in cands)
                    + f". Доступные совпадения: {where}."
                ),
            }

        return {"status": "not_found", "error": f"Студент не найден: {ref}"}

    def students_in_group(self, group_id: str) -> list[dict]:
        return [s for s in self.students() if s["group_id"] == group_id]

    def attendance_for_student(self, student_id: str) -> list[dict]:
        return [row for row in self.attendance() if row["student_id"] == student_id]

    def grades_for_student(
        self,
        student_id: str,
        discipline_id: str | None = None,
    ) -> list[dict]:
        rows = [row for row in self.grades() if row["student_id"] == student_id]
        if discipline_id:
            rows = [row for row in rows if row["discipline_id"] == discipline_id]
        return rows

    def discipline_map(self) -> dict[str, str]:
        return {item["id"]: item["name"] for item in self.disciplines()}

    def find_discipline(self, discipline_name: str | None = None) -> dict | None:
        if not discipline_name:
            return None
        ref = discipline_name.lower()
        for discipline in self.disciplines():
            if ref in discipline["name"].lower() or discipline["id"].lower() == ref:
                return discipline
        return None

    def student_grade_summary(self, student: dict) -> dict:
        return build_student_grade_summary(
            student["id"],
            self.grades(),
            self.discipline_map(),
        )

    def risk_profile(self, student: dict) -> dict:
        grade_records = self.grades_for_student(student["id"])
        grade_info = effective_grade(student, grade_records)
        summary = build_student_grade_summary(
            student["id"],
            grade_records,
            self.discipline_map(),
        )
        history = [
            row
            for row in self.risk_history()
            if row.get("student_id") == student["id"] and row.get("risk_score") is not None
        ]
        history.sort(key=lambda row: (row.get("date") or "", row.get("timestamp") or ""))
        prior_scores = [float(row["risk_score"]) for row in reversed(history)]
        profile = calculate_student_risk(
            student,
            self.attendance_for_student(student["id"]),
            grade_records=grade_records,
            grade_analytics={
                **grade_info,
                "by_discipline": summary["by_discipline"],
                "recent_grades": summary["recent_grades"],
            },
            prior_scores=prior_scores,
        )
        return profile

    def all_risk_profiles(self, group_id: str | None = None) -> list[dict]:
        students = self.students()
        if group_id:
            students = [s for s in students if s["group_id"] == group_id]
        profiles = [self.risk_profile(student) for student in students]
        return sorted(profiles, key=lambda item: item["risk_score"], reverse=True)

    def lagging_students(self, discipline_name: str | None = None, threshold: float = 50.0) -> list[dict]:
        result = []
        disciplines = self.disciplines()
        if discipline_name:
            ref = discipline_name.lower()
            discipline_ids = {
                d["id"]
                for d in disciplines
                if ref in d["name"].lower()
            }
        else:
            discipline_ids = {d["id"] for d in disciplines}

        for student in self.students():
            records = [
                row
                for row in self.attendance_for_student(student["id"])
                if row["discipline_id"] in discipline_ids
            ]
            if not records:
                continue
            rate = sum(1 for row in records if row["present"]) / len(records) * 100
            if rate < threshold:
                profile = self.risk_profile(student)
                grade_rows = self.grades_for_student(student["id"])
                discipline_grade_rows = [
                    row
                    for row in grade_rows
                    if not discipline_name or row["discipline_id"] in discipline_ids
                ]
                from source.services.grade_analytics import average_grade

                result.append(
                    {
                        "student_id": student["id"],
                        "full_name": student["full_name"],
                        "group_id": student["group_id"],
                        "attendance_percent": round(rate, 1),
                        "avg_grade": average_grade(discipline_grade_rows),
                        "grades_count": len(discipline_grade_rows),
                        "risk_score": profile["risk_score"],
                        "risk_category": profile["risk_category"],
                        "main_factor": profile["main_factor"],
                    }
                )
        return sorted(result, key=lambda item: item["attendance_percent"])

    def low_grade_students(
        self,
        discipline_name: str | None = None,
        threshold: float = 3.0,
        group_ref: str | None = None,
    ) -> list[dict]:
        discipline = self.find_discipline(discipline_name) if discipline_name else None
        discipline_id = discipline["id"] if discipline else None
        group = self.find_group(group_ref) if group_ref else None

        students = self.students()
        if group:
            students = [s for s in students if s["group_id"] == group["id"]]

        from source.services.grade_analytics import average_grade

        result = []
        for student in students:
            grade_rows = self.grades_for_student(student["id"], discipline_id)
            if not grade_rows:
                continue
            avg = average_grade(grade_rows)
            if avg is None or avg >= threshold:
                continue
            profile = self.risk_profile(student)
            result.append(
                {
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "group_id": student["group_id"],
                    "avg_grade": avg,
                    "grades_count": len(grade_rows),
                    "attendance_percent": profile["attendance_rate"],
                    "risk_score": profile["risk_score"],
                    "risk_category": profile["risk_category"],
                    "main_factor": profile["main_factor"],
                }
            )
        return sorted(result, key=lambda item: item["avg_grade"])

    def group_analytics_summary(
        self,
        group_id: str,
        discipline_name: str | None = None,
    ) -> dict:
        students = self.students_in_group(group_id)
        discipline = self.find_discipline(discipline_name) if discipline_name else None
        grade_summary = build_group_grade_summary(
            students=students,
            grade_records=self.grades(),
            disciplines=self.discipline_map(),
            discipline_id=discipline["id"] if discipline else None,
        )
        profiles = self.all_risk_profiles(group_id)
        return {
            "grade_summary": grade_summary,
            "profiles": profiles,
        }

    def assign_task(
        self,
        *,
        title: str,
        assignee: str,
        created_by: str,
        student_ref: str | None = None,
        due_date: str | None = None,
        category: str = "general",
        next_step: str | None = None,
    ) -> dict:
        student = self.find_student(student_ref) if student_ref else None
        tasks = deepcopy(self.tasks())
        task = {
            "id": f"t{uuid.uuid4().hex[:6]}",
            "student_id": student["id"] if student else None,
            "category": category,
            "status": "active",
            "title": title,
            "created_at": self.today_iso(),
            "created_by": created_by,
            "responsible": assignee,
            "assignee": assignee,
            "due_date": due_date,
            "next_step": next_step or title,
        }
        tasks.append(task)
        self._write_json("tasks.json", tasks)
        return task

    def save_draft(self, session_id: str, draft_type: str, payload: dict) -> str:
        draft_id = str(uuid.uuid4())[:8]
        self._drafts[session_id] = {
            "draft_id": draft_id,
            "draft_type": draft_type,
            "payload": payload,
        }
        return draft_id

    def get_draft(self, session_id: str) -> dict | None:
        return self._drafts.get(session_id)

    def clear_draft(self, session_id: str) -> None:
        self._drafts.pop(session_id, None)

    def clear_pending_photo(self, session_id: str) -> None:
        self.get_session(session_id).pop("pending_photo", None)

    def set_pending_photo(self, session_id: str, payload: dict[str, Any]) -> None:
        self.get_session(session_id)["pending_photo"] = payload

    def get_pending_photo(self, session_id: str) -> dict | None:
        return self.get_session(session_id).get("pending_photo")

    def clear_pending_intake(self, session_id: str) -> None:
        self.get_session(session_id).pop("pending_intake", None)

    def set_pending_intake(self, session_id: str, payload: dict[str, Any]) -> None:
        self.get_session(session_id)["pending_intake"] = payload

    def get_pending_intake(self, session_id: str) -> dict | None:
        return self.get_session(session_id).get("pending_intake")

    def queue_outbound_file(
        self,
        session_id: str,
        file_path: str | Path,
        *,
        caption: str | None = None,
    ) -> None:
        """Файл для отправки пользователю после ответа агента (Telegram и т.п.)."""
        session = self.get_session(session_id)
        files = session.setdefault("outbound_files", [])
        files.append({"path": str(file_path), "caption": caption})

    def pop_outbound_files(self, session_id: str) -> list[dict[str, Any]]:
        session = self.get_session(session_id)
        return list(session.pop("outbound_files", []) or [])

    def group_for_discipline(
        self,
        session_id: str,
        discipline_name: str | None,
    ) -> dict | None:
        """Если у дисциплины в зоне ответственности ровно одна группа — вернуть её."""
        if not discipline_name:
            return None
        discipline = self.resolve_discipline_from_session(session_id, discipline_name)
        if not discipline:
            return None
        session = self.get_session(session_id)
        allowed = set(session.get("allowed_group_ids") or [])
        candidates = [
            gid for gid in (discipline.get("group_ids") or []) if not allowed or gid in allowed
        ]
        if len(candidates) == 1:
            return self.find_group(candidates[0])
        return None

    def commit_attendance_draft(self, session_id: str) -> dict:
        draft = self.get_draft(session_id)
        if not draft or draft["draft_type"] != "attendance":
            raise ValueError("Черновик посещаемости не найден. Сначала подготовьте черновик.")

        payload = draft["payload"]
        group_drafts = payload.get("drafts")
        units = group_drafts if group_drafts else [payload]

        rows = deepcopy(self.attendance())
        touched_student_ids: list[str] = []
        saved_records = 0

        for unit in units:
            for item in unit["records"]:
                rows.append(
                    {
                        "student_id": item["student_id"],
                        "discipline_id": unit["discipline_id"],
                        "date": unit["date"],
                        "present": item["present"],
                        "lesson_type": unit.get("lesson_type", "practice"),
                    }
                )
                saved_records += 1
                touched_student_ids.append(item["student_id"])

        self._write_json("attendance.json", rows)

        all_summaries = []
        for unit in units:
            for item in unit["records"]:
                student = next(s for s in self.students() if s["id"] == item["student_id"])
                profile = self.risk_profile(student)
                all_summaries.append(
                    {
                        "group_name": unit.get("group_name"),
                        "full_name": student["full_name"],
                        "present": item["present"],
                        "attendance_rate": profile["attendance_rate"],
                        "risk_score": profile["risk_score"],
                        "risk_category": profile["risk_category"],
                        "main_factor": profile["main_factor"],
                    }
                )

        from source.services.dynamics import record_risk_snapshots

        record_risk_snapshots(self, list(set(touched_student_ids)), "attendance_commit")
        self.clear_draft(session_id)
        return {
            "saved_records": saved_records,
            "groups": [unit.get("group_name") for unit in units],
            "date": units[0]["date"],
            "discipline_id": units[0]["discipline_id"],
            "students": all_summaries,
        }

    def commit_support_draft(self, session_id: str) -> dict:
        draft = self.get_draft(session_id)
        if not draft or draft["draft_type"] != "support_notes":
            raise ValueError("Черновик заметок сопровождения не найден.")

        from source.services.support_step import validate_support_step

        history = deepcopy(self.support_history())
        tasks = deepcopy(self.tasks())
        created = []

        for note in draft["payload"]["notes"]:
            validation = validate_support_step(note)
            if not validation["ok"]:
                raise ValueError(
                    "Нельзя сохранить шаг без обязательных полей: "
                    + ", ".join(validation["missing_labels"])
                )
            step = validation["step"]
            history.append(
                {
                    "id": f"h{uuid.uuid4().hex[:6]}",
                    "student_id": note["student_id"],
                    "date": step["date"],
                    "responsible": step["responsible"],
                    "author_role": draft["payload"].get("author_role", "curator"),
                    "action": step["action"],
                    "next_step": step["next_step"],
                    "next_responsible": step["next_responsible"],
                    "comment": step["comment"],
                }
            )
            if note.get("create_task"):
                tasks.append(
                    {
                        "id": f"t{uuid.uuid4().hex[:6]}",
                        "student_id": note["student_id"],
                        "category": note.get("task_category", "continue"),
                        "status": "active",
                        "title": note.get(
                            "task_title",
                            f"Сопровождение: {note['student_name']}",
                        ),
                        "created_at": step["date"],
                        "responsible": step["next_responsible"],
                        "next_step": step["next_step"],
                    }
                )
            created.append(
                {
                    "student_name": note["student_name"],
                    "date": step["date"],
                    "responsible": step["responsible"],
                    "action": step["action"],
                    "next_step": step["next_step"],
                    "next_responsible": step["next_responsible"],
                }
            )

        self._write_json("support_history.json", history)
        self._write_json("tasks.json", tasks)
        student_ids = list({note["student_id"] for note in draft["payload"]["notes"]})
        from source.services.dynamics import record_risk_snapshots

        record_risk_snapshots(self, student_ids, "support_commit")
        self.clear_draft(session_id)
        return {"saved_notes": len(created), "steps": created}

    def commit_grades_draft(self, session_id: str) -> dict:
        draft = self.get_draft(session_id)
        if not draft or draft["draft_type"] != "grades":
            raise ValueError("Черновик оценок не найден. Сначала подготовьте черновик.")

        from source.services.grade_step import validate_grade_entry

        payload = draft["payload"]
        units = payload.get("drafts") or [payload]
        rows = deepcopy(self.grades())
        saved_records = 0
        summaries = []
        touched_student_ids: list[str] = []

        for unit in units:
            for item in unit.get("records") or []:
                validation = validate_grade_entry(item)
                if not validation["ok"]:
                    raise ValueError(
                        f"Некорректная оценка для {item.get('student_name')}: "
                        f"{validation.get('error')}"
                    )
                entry = validation["entry"]
                rows.append(
                    {
                        "id": f"gr{uuid.uuid4().hex[:6]}",
                        "student_id": item["student_id"],
                        "discipline_id": unit["discipline_id"],
                        "date": entry["date"],
                        "grade": entry["grade"],
                        "grade_display": entry.get("grade_display"),
                        "grade_scale": entry.get("grade_scale"),
                        "work_name": entry.get("work_name") or unit.get("work_name"),
                        "grade_type": entry.get("grade_type") or unit.get("grade_type", "current"),
                        "comment": entry.get("comment"),
                    }
                )
                saved_records += 1
                touched_student_ids.append(item["student_id"])
                student = next(s for s in self.students() if s["id"] == item["student_id"])
                profile = self.risk_profile(student)
                summaries.append(
                    {
                        "group_name": item.get("group_name") or unit.get("group_name"),
                        "full_name": student["full_name"],
                        "grade": entry["grade_display"] or entry["grade"],
                        "work_name": entry.get("work_name") or unit.get("work_name"),
                        "risk_score": profile["risk_score"],
                        "risk_category": profile["risk_category"],
                    }
                )

        self._write_json("grades.json", rows)
        from source.services.dynamics import record_risk_snapshots

        record_risk_snapshots(self, list(set(touched_student_ids)), "grades_commit")
        self.clear_draft(session_id)
        return {
            "saved_records": saved_records,
            "discipline": units[0].get("discipline_name"),
            "date": units[0].get("date"),
            "students": summaries,
        }


_STORE: DataStore | None = None


def get_store() -> DataStore:
    global _STORE
    if _STORE is None:
        _STORE = DataStore()
    return _STORE
