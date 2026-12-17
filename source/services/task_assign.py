"""Быстрая постановка задач из фраз вроде «поставь задачу на Иванову — беседа с Морозовой завтра»."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any


_ASSIGN_RE = re.compile(
    r"(?:поставь|назначь|создай|добавь)\s+задач\w*\s+"
    r"(?:на|для)\s+(?P<assignee>[А-ЯЁа-яёA-Za-z\-\s]{3,40}?)"
    r"(?:\s*[-—,:]\s*|\s+)"
    r"(?P<title>.+?)"
    r"(?:\s+(?:с|со)\s+(?P<student>[А-ЯЁа-яёA-Za-z\-]{3,40}))?"
    r"(?:\s+(?P<when>завтра|послезавтра|в\s+понедельник|в\s+пятницу|\d{4}-\d{2}-\d{2}))?"
    r"\s*\.?\s*$",
    re.IGNORECASE | re.DOTALL,
)

# «беседа с Морозовой завтра» внутри title
_STUDENT_IN_TITLE_RE = re.compile(
    r"(?P<title_core>.+?)\s+(?:с|со)\s+(?P<student>[А-ЯЁа-яёA-Za-z\-]{3,40})"
    r"(?:\s+(?P<when>завтра|послезавтра|в\s+\w+|\d{4}-\d{2}-\d{2}))?\s*$",
    re.IGNORECASE,
)


def _parse_when(token: str | None) -> str | None:
    if not token:
        return None
    t = token.lower().strip()
    today = date.today()
    if t == "завтра":
        return (today + timedelta(days=1)).isoformat()
    if t == "послезавтра":
        return (today + timedelta(days=2)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        return t
    weekdays = {
        "понедельник": 0,
        "вторник": 1,
        "среду": 2,
        "среда": 2,
        "четверг": 3,
        "пятницу": 4,
        "пятница": 4,
        "субботу": 5,
        "суббота": 5,
        "воскресенье": 6,
    }
    m = re.search(r"в\s+(\w+)", t)
    if m:
        key = m.group(1)
        if key in weekdays:
            target = weekdays[key]
            delta = (target - today.weekday()) % 7
            if delta == 0:
                delta = 7
            return (today + timedelta(days=delta)).isoformat()
    return None


def parse_assign_task_utterance(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if "задач" not in raw.lower():
        return None
    if not re.search(r"(поставь|назначь|создай|добавь)", raw, re.I):
        return None

    m = _ASSIGN_RE.search(raw)
    if not m:
        # более мягкий разбор: «задачу на X … с Y»
        soft = re.search(
            r"задач\w*\s+(?:на|для)\s+(?P<assignee>[А-ЯЁа-яё\-]+)"
            r".{0,80}?(?:с|со)\s+(?P<student>[А-ЯЁа-яё\-]+)"
            r".*?(?P<when>завтра|послезавтра|в\s+пятницу|в\s+понедельник|\d{4}-\d{2}-\d{2})?",
            raw,
            re.I | re.S,
        )
        if not soft:
            return None
        assignee = soft.group("assignee").strip()
        student = soft.group("student").strip()
        when = soft.group("when")
        title_m = re.search(
            r"[-—,:]\s*(.+?)(?:\s+с\s+|\s+со\s+)", raw, re.I | re.S
        )
        title = (title_m.group(1).strip() if title_m else "Сопровождение").strip(" -—")
        return {
            "assignee_ref": assignee,
            "student_ref": student,
            "title": title or "Сопровождение",
            "due_date": _parse_when(when),
        }

    assignee = m.group("assignee").strip(" -—")
    title = (m.group("title") or "").strip(" -—")
    student = (m.group("student") or "").strip() or None
    when = m.group("when")

    # если студент ещё в title: «беседа с Морозовой завтра»
    if not student:
        inner = _STUDENT_IN_TITLE_RE.search(title)
        if inner:
            core = inner.group("title_core").strip(" -—")
            student = inner.group("student").strip()
            title = f"{core} с {student}" if core else student
            when = when or inner.group("when")
    elif student and not re.search(rf"\b(?:с|со)\s+{re.escape(student)}\b", title, re.I):
        # «беседа» + student=Морозовой → «беседа с Морозовой»
        title = f"{title} с {student}".strip()

    # when в конце title
    if not when:
        tail = re.search(
            r"\s+(завтра|послезавтра|в\s+пятницу|в\s+понедельник|\d{4}-\d{2}-\d{2})\s*$",
            title,
            re.I,
        )
        if tail:
            when = tail.group(1)
            title = title[: tail.start()].strip(" -—")

    return {
        "assignee_ref": assignee,
        "student_ref": student,
        "title": title or "Задача сопровождения",
        "due_date": _parse_when(when),
    }


def try_handle_assign_task(store, session_id: str, user_text: str) -> str | None:
    """Детерминированная постановка задачи без галлюцинаций LLM про студентов."""
    parsed = parse_assign_task_utterance(user_text)
    if not parsed:
        return None

    session = store.get_session(session_id)
    staff_res = store.resolve_staff_ref(parsed["assignee_ref"])
    if staff_res.get("status") == "self":
        assignee_name = session.get("user_name") or "Пользователь"
    elif staff_res.get("status") == "ok":
        assignee_name = staff_res["staff"]["full_name"]
    elif staff_res.get("status") == "ambiguous":
        return staff_res.get("message") or "Уточните ответственного."
    else:
        # не сотрудник — не выдумываем студента; честно говорим
        return (
            staff_res.get("error")
            or f"Не нашла сотрудника «{parsed['assignee_ref']}». "
            "Укажите, например: «на куратора Иванову»."
        )

    student_name = None
    student_id = None
    if parsed.get("student_ref"):
        st = store.resolve_student(session_id, parsed["student_ref"])
        if st.get("status") == "ok":
            student_id = st["student"]["id"]
            student_name = st["student"]["full_name"]
        elif st.get("status") == "ambiguous":
            return st.get("message") or "Уточните студента."
        else:
            return (
                st.get("error")
                or f"Студент «{parsed['student_ref']}» не найден в данных. "
                "Проверьте фамилию — выдуманных студентов нет."
            )

    title = parsed["title"]
    if student_name and parsed.get("student_ref"):
        # «беседа с Морозовой» → «беседа — Морозова Елена Викторовна»
        replaced = re.sub(
            rf"(?:с|со)\s+{re.escape(parsed['student_ref'])}",
            f"— {student_name}",
            title,
            count=1,
            flags=re.IGNORECASE,
        )
        if replaced != title:
            title = replaced
        elif student_name.split()[0].lower() not in title.lower():
            title = f"{title} — {student_name}"

    task = store.assign_task(
        title=title,
        assignee=assignee_name,
        created_by=session.get("user_name") or "Пользователь",
        student_ref=student_id,
        due_date=parsed.get("due_date"),
        category="continue" if student_id else "general",
        next_step=parsed["title"],
    )
    lines = [
        "Задача создана:",
        f"• Название: {task['title']}",
        f"• Ответственный: {task['assignee']}",
    ]
    if student_name:
        lines.append(f"• Студент: {student_name}")
    if task.get("due_date"):
        lines.append(f"• Срок: {task['due_date']}")
    return "\n".join(lines)
