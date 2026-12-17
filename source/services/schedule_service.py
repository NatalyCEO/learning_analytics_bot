"""Расписание пар и заметки к занятиям."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any

WEEKDAY_RU = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEKDAY_FULL = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)


def _parse_date(value: str | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    try:
        parts = str(value).strip().split(":")
        return time(int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
    except (ValueError, IndexError):
        return None


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now()


def list_slots(
    store,
    *,
    teacher_id: str | None = None,
    group_id: str | None = None,
    weekday: int | None = None,
    discipline_id: str | None = None,
) -> list[dict[str, Any]]:
    rows = list(store.schedule())
    if teacher_id:
        rows = [r for r in rows if r.get("teacher_id") == teacher_id]
    if group_id:
        rows = [r for r in rows if r.get("group_id") == group_id]
    if weekday is not None:
        rows = [r for r in rows if int(r.get("weekday", -1)) == int(weekday)]
    if discipline_id:
        rows = [r for r in rows if r.get("discipline_id") == discipline_id]
    rows.sort(key=lambda r: (int(r.get("weekday", 0)), str(r.get("start_time") or "")))
    return rows


def enrich_slot(store, slot: dict[str, Any]) -> dict[str, Any]:
    group = store.find_group(slot.get("group_id"))
    discipline = next(
        (d for d in store.disciplines() if d["id"] == slot.get("discipline_id")),
        None,
    )
    teacher = next((s for s in store.staff() if s["id"] == slot.get("teacher_id")), None)
    wd = int(slot.get("weekday", 0))
    return {
        **slot,
        "group_name": group["name"] if group else slot.get("group_id"),
        "discipline_name": discipline["name"] if discipline else slot.get("discipline_id"),
        "teacher_name": teacher["full_name"] if teacher else slot.get("teacher_id"),
        "weekday_label": WEEKDAY_RU[wd] if 0 <= wd < 7 else str(wd),
        "weekday_full": WEEKDAY_FULL[wd] if 0 <= wd < 7 else str(wd),
    }


def slots_for_date(
    store,
    on_date: date | str,
    *,
    group_id: str | None = None,
    teacher_id: str | None = None,
) -> list[dict[str, Any]]:
    """Слоты на дату из расписания групп (опционально фильтр по группе / преподавателю)."""
    d = _parse_date(on_date)
    if not d:
        return []
    slots = list_slots(
        store,
        group_id=group_id,
        teacher_id=teacher_id,
        weekday=d.weekday(),
    )
    return [enrich_slot(store, s) for s in slots]


def find_slot(store, slot_id: str) -> dict[str, Any] | None:
    for row in store.schedule():
        if row.get("id") == slot_id:
            return enrich_slot(store, row)
    return None


def resolve_current_slot(
    store,
    *,
    teacher_id: str | None = None,
    group_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Слот, в который попадает now; иначе ближайший сегодня; иначе последняя пара дня.

    Для преподавателя — фильтр teacher_id (его пары из расписания групп).
    Для куратора — фильтр group_id (полное расписание группы).
    """
    if not teacher_id and not group_id:
        return None
    dt = _now(now)
    today_slots = slots_for_date(
        store, dt.date(), group_id=group_id, teacher_id=teacher_id
    )
    if not today_slots:
        return None

    current_t = dt.time()
    in_window = []
    upcoming = []
    for slot in today_slots:
        start = _parse_time(slot.get("start_time"))
        end = _parse_time(slot.get("end_time"))
        if not start or not end:
            continue
        if start <= current_t <= end:
            in_window.append(slot)
        elif start > current_t:
            upcoming.append(slot)

    if len(in_window) == 1:
        return {**in_window[0], "match": "current"}
    if len(in_window) > 1:
        best = min(in_window, key=lambda s: s.get("start_time") or "")
        return {**best, "match": "current"}
    if upcoming:
        return {**upcoming[0], "match": "next_today"}
    last = today_slots[-1]
    return {**last, "match": "last_today"}


def resolve_slot_for_context(
    store,
    *,
    teacher_id: str | None = None,
    group_id: str | None = None,
    lesson_date: str | date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Автовыбор слота для контекста сессии из расписания групп.

    Returns:
      status: ok | ambiguous | none
      slot / candidates
    """
    if not teacher_id and not group_id:
        return {"status": "none", "slot": None, "candidates": []}

    dt = _now(now)
    on_date = _parse_date(lesson_date) or dt.date()
    day_slots = slots_for_date(
        store, on_date, group_id=group_id, teacher_id=teacher_id
    )

    if on_date == dt.date():
        current = resolve_current_slot(
            store, teacher_id=teacher_id, group_id=group_id, now=dt
        )
        if current and current.get("match") == "current":
            return {"status": "ok", "slot": current, "candidates": day_slots}
        if len(day_slots) == 1:
            return {
                "status": "ok",
                "slot": {**day_slots[0], "match": "only_today"},
                "candidates": day_slots,
            }
        if current and current.get("match") == "next_today":
            return {"status": "ok", "slot": current, "candidates": day_slots}
        if len(day_slots) > 1:
            return {"status": "ambiguous", "slot": None, "candidates": day_slots}
        if current and current.get("match") == "last_today":
            return {"status": "ok", "slot": current, "candidates": day_slots}
        return {"status": "none", "slot": None, "candidates": []}

    if len(day_slots) == 1:
        return {
            "status": "ok",
            "slot": {**day_slots[0], "match": "only_on_date"},
            "candidates": day_slots,
        }
    if len(day_slots) > 1:
        return {"status": "ambiguous", "slot": None, "candidates": day_slots}
    return {"status": "none", "slot": None, "candidates": []}


def apply_slot_to_session(
    store,
    session_id: str,
    slot: dict[str, Any],
    lesson_date: str | date | None = None,
) -> dict[str, Any]:
    d = _parse_date(lesson_date) or date.today()
    group_name = slot.get("group_name")
    if not group_name:
        group = store.find_group(slot.get("group_id"))
        group_name = group["name"] if group else slot.get("group_id")
    discipline_name = slot.get("discipline_name")
    if not discipline_name:
        disc = next(
            (x for x in store.disciplines() if x["id"] == slot.get("discipline_id")),
            None,
        )
        discipline_name = disc["name"] if disc else slot.get("discipline_id")

    store.set_session_context(
        session_id,
        group_scope=group_name,
        discipline_name=discipline_name,
        lesson_date=d.isoformat(),
        schedule_slot_id=slot.get("id"),
        lesson_type=slot.get("lesson_type"),
    )
    return {
        "schedule_slot_id": slot.get("id"),
        "group": group_name,
        "discipline": discipline_name,
        "teacher": slot.get("teacher_name") or slot.get("teacher_id"),
        "lesson_date": d.isoformat(),
        "lesson_type": slot.get("lesson_type"),
        "start_time": slot.get("start_time"),
        "end_time": slot.get("end_time"),
        "room": slot.get("room"),
        "match": slot.get("match"),
    }


def _session_schedule_filter(store, session_id: str) -> dict[str, str | None]:
    """Фильтр слотов для роли: teacher → свои пары; curator/deputy → группа(ы)."""
    session = store.get_session(session_id)
    role = session.get("role") or "teacher"
    staff_id = session.get("staff_id")
    if role == "teacher":
        return {"teacher_id": staff_id, "group_id": None}
    # куратор / замдекана — расписание группы
    group = None
    if session.get("group_scope"):
        group = store.find_group(session["group_scope"])
    if not group:
        allowed = session.get("allowed_group_ids") or []
        if len(allowed) == 1:
            group = store.find_group(allowed[0])
    return {"teacher_id": None, "group_id": group["id"] if group else None}


def try_autofill_session_from_schedule(
    store,
    session_id: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Если в сессии нет группы/дисциплины — слот из расписания групп."""
    session = store.get_session(session_id)
    if session.get("group_scope") and session.get("discipline_name"):
        return {"status": "already_set", "applied": False}
    filt = _session_schedule_filter(store, session_id)
    result = resolve_slot_for_context(
        store,
        teacher_id=filt.get("teacher_id"),
        group_id=filt.get("group_id"),
        lesson_date=session.get("lesson_date"),
        now=now,
    )
    if result["status"] == "ok" and result.get("slot"):
        applied = apply_slot_to_session(
            store,
            session_id,
            result["slot"],
            lesson_date=session.get("lesson_date") or _now(now).date(),
        )
        return {"status": "ok", "applied": True, **applied, "candidates": result.get("candidates")}
    return {
        "status": result["status"],
        "applied": False,
        "candidates": [
            {
                "id": c.get("id"),
                "group": c.get("group_name"),
                "discipline": c.get("discipline_name"),
                "teacher": c.get("teacher_name"),
                "lesson_type": c.get("lesson_type"),
                "time": f"{c.get('start_time')}-{c.get('end_time')}",
                "room": c.get("room"),
            }
            for c in (result.get("candidates") or [])
        ],
    }


def format_slot_line(
    slot: dict[str, Any],
    *,
    with_weekday: bool = False,
    show_teacher: bool = True,
) -> str:
    prefix = f"{slot.get('weekday_label', '')} " if with_weekday else ""
    room = f", ауд. {slot['room']}" if slot.get("room") else ""
    teacher = ""
    if show_teacher and slot.get("teacher_name"):
        teacher = f", {slot['teacher_name']}"
    return (
        f"{prefix}{slot.get('start_time')}-{slot.get('end_time')}: "
        f"{slot.get('discipline_name')} ({slot.get('lesson_type') or 'пара'}) / "
        f"{slot.get('group_name')}{teacher}{room}"
    )


def format_schedule_day(
    store,
    on_date: date | str,
    *,
    group_id: str | None = None,
    teacher_id: str | None = None,
    include_notes: bool = True,
    show_teacher: bool = True,
) -> dict[str, Any]:
    """Расписание на день: по группе (полное) и/или фильтр преподавателя (его пары)."""
    d = _parse_date(on_date) or date.today()
    slots = slots_for_date(store, d, group_id=group_id, teacher_id=teacher_id)
    notes_by_slot: dict[str, list] = {}
    if include_notes:
        for note in list_notes(
            store,
            teacher_id=teacher_id if not group_id else None,
            group_id=group_id,
            on_date=d,
        ):
            notes_by_slot.setdefault(note["schedule_slot_id"], []).append(note)

    lines = []
    items = []
    for slot in slots:
        line = format_slot_line(slot, show_teacher=show_teacher)
        slot_notes = notes_by_slot.get(slot["id"], [])
        note_texts = [n.get("text") for n in slot_notes]
        if note_texts:
            line += " | заметки: " + "; ".join(note_texts)
        lines.append(line)
        items.append({**slot, "notes": slot_notes})

    scope = "group" if group_id and not teacher_id else (
        "teacher" if teacher_id and not group_id else "filtered"
    )
    return {
        "date": d.isoformat(),
        "weekday": WEEKDAY_FULL[d.weekday()],
        "scope": scope,
        "group_id": group_id,
        "teacher_id": teacher_id,
        "slots_count": len(slots),
        "lines": lines or ["Пар нет"],
        "slots": items,
    }


def format_schedule_week(
    store,
    *,
    group_id: str | None = None,
    teacher_id: str | None = None,
    week_start: date | str | None = None,
) -> dict[str, Any]:
    start = _parse_date(week_start) or date.today()
    start = start - timedelta(days=start.weekday())
    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        days.append(
            format_schedule_day(
                store,
                d,
                group_id=group_id,
                teacher_id=teacher_id,
                include_notes=True,
            )
        )
    return {
        "week_start": start.isoformat(),
        "week_end": (start + timedelta(days=6)).isoformat(),
        "group_id": group_id,
        "teacher_id": teacher_id,
        "days": days,
    }


# --- Notes ---

def list_notes(
    store,
    *,
    teacher_id: str | None = None,
    schedule_slot_id: str | None = None,
    on_date: date | str | None = None,
    group_id: str | None = None,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
) -> list[dict[str, Any]]:
    rows = list(store.lesson_notes())
    if teacher_id:
        rows = [r for r in rows if r.get("author_id") == teacher_id]
    if schedule_slot_id:
        rows = [r for r in rows if r.get("schedule_slot_id") == schedule_slot_id]
    d = _parse_date(on_date)
    if d:
        rows = [r for r in rows if _parse_date(r.get("date")) == d]
    d_from = _parse_date(date_from)
    d_to = _parse_date(date_to)
    if d_from:
        rows = [r for r in rows if (_parse_date(r.get("date")) or d_from) >= d_from]
    if d_to:
        rows = [r for r in rows if (_parse_date(r.get("date")) or d_to) <= d_to]
    if group_id:
        slot_ids = {
            s["id"] for s in store.schedule() if s.get("group_id") == group_id
        }
        rows = [r for r in rows if r.get("schedule_slot_id") in slot_ids]

    enriched = []
    for note in rows:
        slot = find_slot(store, note.get("schedule_slot_id") or "")
        enriched.append(
            {
                **note,
                "group_name": slot.get("group_name") if slot else None,
                "discipline_name": slot.get("discipline_name") if slot else None,
                "slot_time": (
                    f"{slot.get('start_time')}-{slot.get('end_time')}" if slot else None
                ),
            }
        )
    enriched.sort(key=lambda r: (r.get("date") or "", r.get("slot_time") or ""))
    return enriched


def upsert_note(
    store,
    *,
    schedule_slot_id: str,
    note_date: str | date,
    author_id: str,
    text: str,
    note_id: str | None = None,
) -> dict[str, Any]:
    d = _parse_date(note_date)
    if not d:
        raise ValueError("Некорректная дата заметки")
    if not text or not str(text).strip():
        raise ValueError("Текст заметки пуст")
    slot = find_slot(store, schedule_slot_id)
    if not slot:
        raise ValueError(f"Слот не найден: {schedule_slot_id}")

    notes = list(store.lesson_notes())
    now_iso = datetime.now().isoformat(timespec="seconds")
    existing = None
    if note_id:
        existing = next((n for n in notes if n.get("id") == note_id), None)
    if not existing:
        existing = next(
            (
                n
                for n in notes
                if n.get("schedule_slot_id") == schedule_slot_id
                and _parse_date(n.get("date")) == d
                and n.get("author_id") == author_id
            ),
            None,
        )

    if existing:
        existing["text"] = str(text).strip()
        existing["updated_at"] = now_iso
        store.write_lesson_notes(notes)
        return {**existing, "created": False}

    row = {
        "id": f"note_{uuid.uuid4().hex[:6]}",
        "schedule_slot_id": schedule_slot_id,
        "date": d.isoformat(),
        "author_id": author_id,
        "text": str(text).strip(),
        "updated_at": now_iso,
    }
    notes.append(row)
    store.write_lesson_notes(notes)
    return {**row, "created": True}


def delete_note(store, note_id: str) -> bool:
    notes = list(store.lesson_notes())
    new_notes = [n for n in notes if n.get("id") != note_id]
    if len(new_notes) == len(notes):
        return False
    store.write_lesson_notes(new_notes)
    return True


def match_slot_ref(
    store,
    slot_ref: str,
    *,
    teacher_id: str | None = None,
    group_id: str | None = None,
    on_date: date | str | None = None,
) -> dict[str, Any] | None:
    """Найти слот по id, номеру пары («2», «вторая») или фрагменту дисциплины/группы."""
    ref = (slot_ref or "").strip().lower()
    if not ref:
        return None
    direct = find_slot(store, slot_ref.strip())
    if direct:
        if teacher_id and direct.get("teacher_id") != teacher_id:
            return None
        if group_id and direct.get("group_id") != group_id:
            return None
        return direct

    d = _parse_date(on_date) or date.today()
    day_slots = slots_for_date(store, d, group_id=group_id, teacher_id=teacher_id)
    pool = day_slots or [
        enrich_slot(store, s)
        for s in list_slots(store, teacher_id=teacher_id, group_id=group_id)
    ]

    ordinals = {
        "1": 0, "первая": 0, "первую": 0, "первый": 0,
        "2": 1, "вторая": 1, "вторую": 1, "второй": 1,
        "3": 2, "третья": 2, "третью": 2, "третий": 2,
        "4": 3, "четвёртая": 3, "четвертая": 3, "четвёртую": 3,
    }
    if ref in ordinals and ordinals[ref] < len(day_slots):
        return day_slots[ordinals[ref]]

    for slot in pool:
        blob = " ".join(
            str(slot.get(k) or "")
            for k in (
                "id",
                "discipline_name",
                "group_name",
                "teacher_name",
                "room",
                "start_time",
                "lesson_type",
            )
        ).lower()
        if ref in blob:
            return slot
    return None
