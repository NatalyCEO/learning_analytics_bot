import json
import re
from typing import Any

from source.matching import find_name_candidates, match_student_name
from source.services.grade_step import (
    FIELD_LABELS_RU,
    format_grade_for_display,
    today_iso,
    validate_grade_entry,
)


GRADE_LINE_PATTERNS = [
  # Иванов 4 / Иванов И. 4.5 / Иванов: 5 (лаб 3)
    re.compile(
        r"^(?P<name>[А-ЯЁA-Z][а-яёa-z\-]+(?:\s+[А-ЯЁA-Z]\.?)?(?:\s+[А-ЯЁA-Z]\.?)?)"
        r"\s*[-–—:]\s*(?P<grade>[^\s(]+)"
        r"(?:\s*\((?P<work>[^)]+)\))?\s*$",
        re.UNICODE,
    ),
    re.compile(
        r"^(?P<name>[А-ЯЁA-Z][а-яёa-z\-]+(?:\s+[А-ЯЁA-Z]\.?)?(?:\s+[А-ЯЁA-Z]\.?)?)"
        r"\s+(?P<grade>\d+(?:[.,]\d+)?|отл|хор|уд|неуд|зач(?:ёт|ет)?|незач(?:ёт|ет)?)\s*$",
        re.UNICODE | re.IGNORECASE,
    ),
]

GRADE_TOKEN = (
    r"(?P<grade>"
    r"\d+(?:[.,]\d+)?"
    r"|отл|хор|уд|неуд"
    r"|отлично|хорошо|удовлетворительно|неудовлетворительно"
    r"|зач(?:ёт|ет)?|незач(?:ёт|ет)?"
    r"|пят[её]рк[ауеи]|пять"
    r"|четв[её]рк[ауеи]|четыре"
    r"|тройк[ауеи]|три"
    r"|двойк[ауеи]|два"
    r")"
    r"(?:\s*балл(?:а|ов|ы)?)?"
)

# Голосовые/разговорные формулировки
NL_GRADE_PATTERNS = [
    # «добавь Смирнову четвёрку» / «поставь Иванову оценку 4» / «выставь Петрову 5 баллов»
    re.compile(
        rf"(?:добавь|поставь|выставь|запиши|внеси)\s+"
        rf"(?:студенту\s+|студентке\s+)?"
        rf"(?P<name>[а-яёa-z\-\s]{{3,40}}?)\s+"
        rf"(?:оценк[уиае]\s+)?"
        rf"{GRADE_TOKEN}",
        re.IGNORECASE | re.UNICODE,
    ),
    # «поставь 4 балла Смирнову» / «добавь пятёрку Олегу»
    re.compile(
        rf"(?:добавь|поставь|выставь|запиши|внеси)\s+"
        rf"(?:оценк[уиае]\s+)?"
        rf"{GRADE_TOKEN}\s+"
        rf"(?:студенту\s+|студентке\s+|для\s+)?"
        rf"(?P<name>[а-яёa-z\-\s]{{3,40}})",
        re.IGNORECASE | re.UNICODE,
    ),
    # «оценка для Смирнова — 4» / «балл Иванову 5»
    re.compile(
        rf"(?:оценк[уиае]|балл)\s+"
        rf"(?:для\s+)?"
        rf"(?P<name>[а-яёa-z\-\s]{{3,40}}?)\s+"
        rf"{GRADE_TOKEN}",
        re.IGNORECASE | re.UNICODE,
    ),
    # «Смирнову оценку 4» / «Иванову четвёрку»
    re.compile(
        rf"(?P<name>[а-яёa-z\-]{{3,}}(?:\s+[а-яёa-z\-]{{2,}}){{0,2}})\s+"
        rf"(?:оценк[уиае]\s+)?"
        rf"{GRADE_TOKEN}",
        re.IGNORECASE | re.UNICODE,
    ),
]


def _clean_grade_name(name: str) -> str:
    name = (name or "").strip(" ,.-")
    name = re.sub(
        r"\b("
        r"оценк[уиае]|балл(?:а|ов|ы)?|студенту|студентке|для|"
        r"добавь|поставь|выставь|запиши|внеси|"
        r"пят[её]рк[ауеи]|четв[её]рк[ауеи]|тройк[ауеи]|двойк[ауеи]|"
        r"пять|четыре|три|два"
        r")\b",
        " ",
        name,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", name).strip()


def parse_grades_text(text: str) -> list[dict[str, Any]]:
    """Простой парсер строк «Фамилия — оценка» и разговорных фраз."""
    rows = []
    raw = (text or "").strip()
    if not raw:
        return rows

    # Сначала целые разговорные фразы
    for pattern in NL_GRADE_PATTERNS:
        for match in pattern.finditer(raw):
            name = _clean_grade_name(match.group("name") or "")
            grade = (match.group("grade") or "").strip()
            if name and grade and len(name) >= 3:
                rows.append(
                    {
                        "student_ref": name,
                        "grade": grade,
                        "work_name": None,
                    }
                )
        if rows:
            return rows

    grade_token_re = re.compile(
        r"^\d+(?:[.,]\d+)?$"
        r"|^отл$|^хор$|^уд$|^неуд$"
        r"|^отлично$|^хорошо$|^удовлетворительно$|^неудовлетворительно$"
        r"|^зач(?:ёт|ет)?$|^незач(?:ёт|ет)?$"
        r"|^пят[её]рк[ауеи]$|^пять$"
        r"|^четв[её]рк[ауеи]$|^четыре$"
        r"|^тройк[ауеи]$|^три$"
        r"|^двойк[ауеи]$|^два$",
        re.IGNORECASE,
    )

    for line in re.split(r"[\n;]+", raw):
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^\d+[\).\]]\s*", "", line)
        matched = None
        for pattern in GRADE_LINE_PATTERNS:
            match = pattern.match(line)
            if match:
                matched = match.groupdict()
                break
        if not matched:
            # fallback: последнее слово — оценка / «четвёрка» / «4 балла»
            cleaned = re.sub(r"\s+балл(?:а|ов|ы)?\s*$", "", line, flags=re.IGNORECASE).strip()
            parts = cleaned.rsplit(None, 1)
            if len(parts) == 2 and grade_token_re.match(parts[1]):
                matched = {"name": parts[0], "grade": parts[1], "work": None}
        if not matched:
            continue
        rows.append(
            {
                "student_ref": matched["name"].strip(),
                "grade": matched["grade"].strip(),
                "work_name": (matched.get("work") or "").strip() or None,
            }
        )
    return rows


def build_grades_draft(
    store,
    *,
    raw_entries: list[dict[str, Any]],
    discipline_name: str,
    group_ref: str | None = None,
    lesson_date: str | None = None,
    work_name: str | None = None,
    grade_type: str = "current",
    allowed_group_refs: list[str] | None = None,
    name_resolutions: dict[str, str] | None = None,
) -> dict[str, Any]:
    discipline = next(
        (d for d in store.disciplines() if discipline_name.lower() in d["name"].lower()),
        None,
    )
    if not discipline:
        return {"error": f"Дисциплина не найдена: {discipline_name}"}

    group = store.find_group(group_ref) if group_ref else None
    if group_ref and not group:
        return {"error": f"Группа не найдена: {group_ref}"}

    allowed_group_ids: set[str] | None = None
    if allowed_group_refs:
        allowed_group_ids = set()
        for ref in allowed_group_refs:
            found = store.find_group(ref)
            if found:
                allowed_group_ids.add(found["id"])

    if group:
        roster = store.students_in_group(group["id"])
    elif allowed_group_ids:
        roster = [s for s in store.students() if s["group_id"] in allowed_group_ids]
    else:
        roster = store.students()

    roster_enriched = []
    for student in roster:
        group_name = next(
            (g["name"] for g in store.groups() if g["id"] == student["group_id"]),
            student["group_id"],
        )
        roster_enriched.append({**student, "group_name": group_name})

    ready = []
    ambiguous = []
    unmatched = []
    invalid = []
    questions: list[str] = []

    for raw in raw_entries:
        student_ref = (raw.get("student_ref") or raw.get("name") or "").strip()
        if not student_ref:
            continue

        resolved = None
        if name_resolutions:
            for key, value in name_resolutions.items():
                if key.lower() == student_ref.lower():
                    resolved = store.find_student(value) or match_student_name(
                        value, roster_enriched
                    )
                    break

        if resolved:
            student = resolved
        else:
            candidates = find_name_candidates(student_ref, roster_enriched)
            if len(candidates) == 1:
                student = candidates[0]
            elif len(candidates) > 1:
                ambiguous.append(
                    {
                        "input": student_ref,
                        "grade": raw.get("grade"),
                        "candidates": [
                            {
                                "id": c["id"],
                                "full_name": c["full_name"],
                                "group_name": c.get("group_name"),
                            }
                            for c in candidates
                        ],
                    }
                )
                questions.append(
                    f"Кого из однофамильцев имели в виду для «{student_ref}»?"
                )
                continue
            else:
                unmatched.append({"input": student_ref, "grade": raw.get("grade")})
                continue

        validation = validate_grade_entry(
            {
                "date": raw.get("date") or lesson_date or today_iso(),
                "grade": raw.get("grade"),
                "work_name": raw.get("work_name") or work_name,
                "grade_type": raw.get("grade_type") or grade_type,
                "comment": raw.get("comment"),
            }
        )
        if not validation["ok"]:
            invalid.append(
                {
                    "student_ref": student_ref,
                    "student_name": student["full_name"],
                    "error": validation.get("error"),
                    "raw_grade": raw.get("grade"),
                }
            )
            continue

        entry = validation["entry"]
        ready.append(
            {
                "student_id": student["id"],
                "student_name": student["full_name"],
                "group_id": student["group_id"],
                "group_name": student.get("group_name"),
                **entry,
                "display": format_grade_for_display(entry, student["full_name"]),
            }
        )

    if ambiguous and not ready:
        return {
            "status": "needs_clarification",
            "questions": questions,
            "ambiguous": ambiguous,
            "unmatched": unmatched,
            "invalid": invalid,
        }

    if not ready:
        return {
            "error": "Не удалось сопоставить ни одной оценки со студентами",
            "unmatched": unmatched,
            "ambiguous": ambiguous,
            "invalid": invalid,
        }

    payload = {
        "discipline_id": discipline["id"],
        "discipline_name": discipline["name"],
        "group_id": group["id"] if group else None,
        "group_name": group["name"] if group else None,
        "date": lesson_date or (ready[0]["date"] if ready else today_iso()),
        "work_name": work_name,
        "grade_type": grade_type,
        "records": ready,
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        "invalid": invalid,
        "warnings": [],
    }
    if unmatched:
        payload["warnings"].append(
            f"Не сопоставлено строк: {len(unmatched)} — проверьте фамилии."
        )
    if ambiguous:
        payload["warnings"].append(
            f"Неоднозначных фамилий: {len(ambiguous)} — уточните name_resolutions."
        )

    return {
        "status": "ready",
        "draft": payload,
        "needs_clarification": bool(ambiguous),
        "questions": questions if ambiguous else [],
    }


def build_grades_drafts_from_sheet(
    store,
    parsed: dict[str, Any],
    *,
    discipline_name: str,
    lesson_date: str | None = None,
    group_ref: str | None = None,
    work_name: str | None = None,
    grade_type: str = "current",
    allowed_group_refs: list[str] | None = None,
    name_resolutions: dict[str, str] | None = None,
    selected_column: str | None = None,
) -> dict[str, Any]:
    """Сборка черновиков из VLM/OCR разбора ведомости с оценками."""
    sheet_format = parsed.get("format", "unknown")
    raw_entries: list[dict[str, Any]] = []

    if sheet_format == "grade_list_by_groups":
        for block in parsed.get("groups") or []:
            group_name = block.get("group_name")
            for row in block.get("students") or []:
                raw_entries.append(
                    {
                        "student_ref": row.get("name"),
                        "grade": row.get("grade"),
                        "work_name": row.get("work_name") or work_name,
                        "group_hint": group_name,
                    }
                )
        # если несколько групп — обрабатываем по блокам
        if parsed.get("groups") and len(parsed["groups"]) > 1:
            drafts = []
            all_unmatched = []
            all_ambiguous = []
            questions = []
            for block in parsed["groups"]:
                block_entries = [
                    {
                        "student_ref": row.get("name"),
                        "grade": row.get("grade"),
                        "work_name": row.get("work_name") or work_name,
                    }
                    for row in block.get("students") or []
                    if row.get("name")
                ]
                built = build_grades_draft(
                    store,
                    raw_entries=block_entries,
                    discipline_name=discipline_name,
                    group_ref=block.get("group_name") or group_ref,
                    lesson_date=lesson_date,
                    work_name=work_name,
                    grade_type=grade_type,
                    name_resolutions=name_resolutions,
                )
                if built.get("status") == "ready":
                    drafts.append(built["draft"])
                elif built.get("status") == "needs_clarification":
                    all_ambiguous.extend(built.get("ambiguous", []))
                    questions.extend(built.get("questions", []))
                else:
                    all_unmatched.extend(built.get("unmatched", []))
            if not drafts and questions:
                return {
                    "status": "needs_clarification",
                    "format": sheet_format,
                    "questions": questions,
                    "ambiguous": all_ambiguous,
                }
            if not drafts:
                return {
                    "error": "Не удалось распознать оценки по группам",
                    "format": sheet_format,
                    "unmatched": all_unmatched,
                }
            return {
                "status": "ready",
                "format": sheet_format,
                "format_label": parsed.get("format_label"),
                "drafts": drafts,
                "unmatched": all_unmatched,
                "ambiguous": all_ambiguous,
                "warnings": parsed.get("notes"),
                "source": parsed.get("source"),
            }

    if sheet_format in {"grade_table", "grade_table_by_groups"}:
        columns = parsed.get("columns") or []
        target_col = selected_column or parsed.get("selected_column")
        if not target_col and columns:
            target_col = columns[-1]
        for row in parsed.get("students") or []:
            grade_value = None
            if isinstance(row.get("grades"), dict) and target_col:
                grade_value = row["grades"].get(target_col)
            else:
                grade_value = row.get("grade")
            raw_entries.append(
                {
                    "student_ref": row.get("name"),
                    "grade": grade_value,
                    "work_name": target_col or work_name,
                }
            )
    else:
        for row in parsed.get("students") or []:
            raw_entries.append(
                {
                    "student_ref": row.get("name"),
                    "grade": row.get("grade"),
                    "work_name": row.get("work_name") or work_name,
                }
            )
        for block in parsed.get("groups") or []:
            for row in block.get("students") or []:
                raw_entries.append(
                    {
                        "student_ref": row.get("name"),
                        "grade": row.get("grade"),
                        "work_name": row.get("work_name") or work_name,
                    }
                )

    built = build_grades_draft(
        store,
        raw_entries=raw_entries,
        discipline_name=discipline_name,
        group_ref=group_ref or parsed.get("group_name"),
        lesson_date=lesson_date or parsed.get("selected_date"),
        work_name=work_name,
        grade_type=grade_type,
        allowed_group_refs=allowed_group_refs,
        name_resolutions=name_resolutions,
    )
    if built.get("status") == "needs_clarification":
        return {
            **built,
            "format": sheet_format,
            "format_label": parsed.get("format_label"),
            "source": parsed.get("source"),
        }
    if "error" in built:
        return {
            **built,
            "format": sheet_format,
            "parsed_preview": json.dumps(parsed, ensure_ascii=False)[:1500],
        }

    return {
        "status": "ready",
        "format": sheet_format,
        "format_label": parsed.get("format_label"),
        "confidence": parsed.get("confidence"),
        "notes": parsed.get("notes"),
        "source": parsed.get("source"),
        "columns_found": parsed.get("columns"),
        "selected_column": parsed.get("selected_column"),
        "drafts": [built["draft"]],
        "unmatched": built["draft"].get("unmatched", []),
        "ambiguous": built["draft"].get("ambiguous", []),
        "warnings": built["draft"].get("warnings", []),
        "required_fields": FIELD_LABELS_RU,
    }
