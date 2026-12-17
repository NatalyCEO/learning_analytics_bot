import re
from typing import Any

from source.matching import find_name_candidates
from source.services.journal_vision import FORMAT_LABELS


PRESENT_MARKS = {"+", "✓", "√", "v", "V", "✔", "☑", "1", "п", "П"}
ABSENT_MARKS = {"н", "Н", "нб", "Нб", "НБ", "-", "–", "—", "×", "x", "X", "0"}


def _collect_photo_students(parsed: dict[str, Any]) -> list[dict]:
    """Собрать студентов с фото из groups[] и корневого students[]."""
    photo_students: list[dict] = []
    for block in parsed.get("groups") or []:
        photo_students.extend(block.get("students") or [])
    photo_students.extend(parsed.get("students") or [])
    return photo_students


def normalize_journal_parsed(parsed: dict[str, Any]) -> dict[str, Any]:
    """Привести ответ VLM/OCR к единому виду с groups[]."""
    parsed = dict(parsed or {})
    groups = list(parsed.get("groups") or [])
    root_students = list(parsed.get("students") or [])
    if root_students and not any(g.get("students") for g in groups):
        groups = [{"group_name": parsed.get("group_name"), "students": root_students}]
    elif root_students:
        if groups:
            first = dict(groups[0])
            first["students"] = list(first.get("students") or []) + root_students
            groups[0] = first
        else:
            groups = [{"group_name": None, "students": root_students}]
    cleaned_groups = []
    for block in groups:
        students = []
        for item in block.get("students") or []:
            name = (item.get("name") or item.get("full_name") or "").strip()
            if not name:
                continue
            students.append({**item, "name": name})
        cleaned_groups.append({**block, "students": students})
    parsed["groups"] = cleaned_groups
    known = {
        "present_list_by_groups",
        "present_list_flat",
        "mark_sheet_plus",
        "mark_sheet_n",
        "unknown",
    }
    if parsed.get("format") not in known:
        if any(b.get("group_name") for b in cleaned_groups) and sum(
            len(b.get("students") or []) for b in cleaned_groups
        ):
            parsed["format"] = "present_list_by_groups"
        else:
            parsed["format"] = "present_list_flat"
    return parsed


ATTENDANCE_STOPWORDS = {
    "сегодня",
    "вчера",
    "завтра",
    "только",
    "лишь",
    "был",
    "была",
    "были",
    "отсутствовал",
    "отсутствовала",
    "отсутствовали",
    "отсутствует",
    "отсутствуют",
    "отсутствующим",
    "отсутствующей",
    "отсутствующих",
    "присутствовал",
    "присутствовала",
    "присутствовали",
    "присутствует",
    "присутствуют",
    "присутствующим",
    "отметить",
    "отметь",
    "отметьте",
    "зафиксируй",
    "запиши",
    "добавь",
    "нужно",
    "надо",
    "пожалуйста",
    "занятие",
    "пара",
    "группа",
    "дисциплина",
    "программирование",
    "матанализ",
    "математический",
    "анализ",
    "базы",
    "данных",
}


def extract_names_from_free_text(text: str) -> list[str]:
    """Достать фамилии из списка или разговорной фразы про посещаемость."""
    raw = (text or "").strip()
    if not raw:
        return []

    names: list[str] = []

    # Явные шаблоны: «отсутствовал только Волков», «отметить Волкова отсутствующим»
    patterns = [
        r"отсутствовал[аи]?\s+только\s+([А-ЯЁа-яёA-Za-z\-]+(?:\s+[А-ЯЁа-яёA-Za-z\-]+){0,2})",
        r"присутствовал[аи]?\s+только\s+([А-ЯЁа-яёA-Za-z\-]+(?:\s+[А-ЯЁа-яёA-Za-z\-]+){0,2})",
        r"отметить\s+([А-ЯЁа-яёA-Za-z\-]+(?:\s+[А-ЯЁа-яёA-Za-z\-]+){0,2})\s+отсутствующ",
        r"отметить\s+([А-ЯЁа-яёA-Za-z\-]+(?:\s+[А-ЯЁа-яёA-Za-z\-]+){0,2})\s+присутствующ",
        r"отметь(?:те)?\s+([А-ЯЁа-яёA-Za-z\-]+(?:\s+[А-ЯЁа-яёA-Za-z\-]+){0,2})\s+(?:как\s+)?отсутствующ",
        r"(?:отсутствуют|присутствуют|отсутствует|присутствует)\s*:?\s*([А-ЯЁа-яёA-Za-z\-,\sи]+)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, raw, flags=re.IGNORECASE):
            chunk = match.group(1).strip(" .,;")
            chunk = re.sub(r"\s+и\s+", ", ", chunk, flags=re.IGNORECASE)
            for part in chunk.split(","):
                part = part.strip(" .,;")
                if part:
                    names.append(part)

    # Списки через запятую / «и»
    text = raw.replace(";", ",").replace("\n", ",")
    text = re.sub(r"[.!?]+", ",", text)
    text = re.sub(r"\s+и\s+", ", ", text, flags=re.IGNORECASE)
    chunks = [chunk.strip() for chunk in text.split(",") if chunk.strip()]
    for chunk in chunks:
        chunk = re.sub(
            r"^(отсутствуют|присутствуют|отсутствует|присутствует|нет|есть|"
            r"отметить|отметь|отметьте|сегодня|только)\s*:?\s*",
            "",
            chunk,
            flags=re.IGNORECASE,
        )
        chunk = chunk.split("—")[0].strip()
        if re.fullmatch(r"[а-яa-z]{2,8}\s*\d{2,4}", chunk, flags=re.I):
            continue
        # убрать стоп-слова, оставить ФИО-подобные токены
        tokens = [
            tok
            for tok in re.findall(r"[А-ЯЁа-яёA-Za-z\-]+", chunk)
            if tok.lower().replace("ё", "е") not in ATTENDANCE_STOPWORDS
            and len(tok) >= 3
        ]
        if not tokens:
            continue
        # если много слов — скорее предложение; берём 1–3 подряд как ФИО
        if len(tokens) <= 3:
            names.append(" ".join(tokens))
        else:
            # из длинного куска вытащим отдельные фамилии (слова с заглавной или >=4 букв)
            for tok in tokens:
                if tok[0].isupper() or len(tok) >= 4:
                    names.append(tok)

    # уникальные, порядок сохраняем
    seen = set()
    result = []
    for name in names:
        key = name.lower().replace("ё", "е")
        if key in seen:
            continue
        if key in ATTENDANCE_STOPWORDS:
            continue
        seen.add(key)
        result.append(name)
    return result


def parse_attendance_mode(text: str) -> str:
    lowered = text.lower()
    if "присутств" in lowered and "отсутств" not in lowered:
        return "present_list"
    return "absent_list"


def parse_support_notes_text(text: str) -> list[dict]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    notes = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if "—" in part:
            name, comment = part.split("—", 1)
        elif "-" in part:
            name, comment = part.split("-", 1)
        else:
            continue
        notes.append({"student_name": name.strip(), "comment": comment.strip()})
    return notes


def normalize_mark_status(mark: str | None, status: str | None, journal_format: str) -> str:
    if status in {"present", "absent"}:
        return status

    mark_norm = (mark or "").strip()
    if mark_norm in PRESENT_MARKS:
        return "present"
    if mark_norm in ABSENT_MARKS:
        return "absent"

    if journal_format == "mark_sheet_plus":
        return "absent" if not mark_norm else "unknown"
    if journal_format == "mark_sheet_n":
        return "absent" if mark_norm.lower().startswith("н") else "present"
    if journal_format in {"present_list_by_groups", "present_list_flat"}:
        return "present"
    return "unknown"


def _resolve_group(store, group_name: str | None, fallback_group_ref: str | None):
    if group_name:
        found = store.find_group(group_name)
        if found:
            return found
    if fallback_group_ref:
        return store.find_group(fallback_group_ref)
    return None


def _group_name_by_id(store, group_id: str) -> str:
    for group in store.groups():
        if group["id"] == group_id:
            return group["name"]
    return group_id


def _apply_resolution(raw_name: str, candidates: list[dict], resolutions: dict[str, str]) -> dict | None:
    """resolutions: {'Иванов': 's001'} или {'Иванов': 'ИВТ-301'} или полное ФИО."""
    if not resolutions:
        return None
    key = None
    for variant in (raw_name, raw_name.lower(), normalize_key(raw_name)):
        if variant in resolutions:
            key = variant
            break
    # также ищем по нормализованным ключам
    if key is None:
        for res_key, res_val in resolutions.items():
            if normalize_key(res_key) == normalize_key(raw_name):
                key = res_key
                break
    if key is None:
        return None

    value = resolutions[key].strip()
    value_lower = value.lower()
    for candidate in candidates:
        if candidate["id"].lower() == value_lower:
            return candidate
        if value_lower in candidate["full_name"].lower():
            return candidate
        group_name = candidate.get("group_name") or ""
        if value_lower == group_name.lower() or value_lower == candidate.get("group_id", "").lower():
            return candidate
    return None


def normalize_key(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower().strip())


def _enrich_students_with_group_names(store, students: list[dict]) -> list[dict]:
    return [
        {**student, "group_name": _group_name_by_id(store, student["group_id"])}
        for student in students
    ]


def _build_clarification_payload(
    *,
    journal_format: str,
    parsed: dict,
    discipline: dict,
    lesson_date: str,
    matched_unique: list[dict],
    ambiguous: list[dict],
    unmatched: list[dict],
    detected_groups: list[dict],
    questions: list[str],
) -> dict[str, Any]:
    return {
        "status": "needs_clarification",
        "format": journal_format,
        "format_label": FORMAT_LABELS.get(journal_format, journal_format),
        "confidence": parsed.get("confidence"),
        "notes": parsed.get("notes"),
        "source": parsed.get("source"),
        "discipline_id": discipline["id"],
        "discipline_name": discipline["name"],
        "date": lesson_date,
        "matched_unique": matched_unique,
        "ambiguous": ambiguous,
        "unmatched": unmatched,
        "detected_groups": detected_groups,
        "questions": questions,
        "parsed": parsed,
        "hint": (
            "Повтори вызов PrepareAttendanceFromPhoto с параметрами: "
            "allowed_group_refs (список групп) и/или name_resolutions "
            "(например {\"Иванов\": \"ИВТ-301\"} или {\"Иванов\": \"Иванов Иван Иванович\"})."
        ),
    }


def _build_flat_list_drafts(
    store,
    parsed: dict[str, Any],
    *,
    discipline: dict,
    lesson_date: str,
    group_ref: str | None = None,
    allowed_group_refs: list[str] | None = None,
    name_resolutions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Плоский список присутствующих: поиск по всем группам + уточнения."""
    name_resolutions = name_resolutions or {}
    parsed = normalize_journal_parsed(parsed)
    all_students = _enrich_students_with_group_names(store, store.students())
    photo_students = _collect_photo_students(parsed)

    # Группы, которые пользователь уже выбрал — сразу сужают однофамильцев
    allowed_ids: set[str] | None = None
    if allowed_group_refs:
        allowed_ids = set()
        for ref in allowed_group_refs:
            group = store.find_group(ref)
            if group:
                allowed_ids.add(group["id"])
    elif group_ref:
        group = store.find_group(group_ref)
        if group:
            allowed_ids = {group["id"]}

    matched_unique: list[dict] = []
    ambiguous: list[dict] = []
    unmatched: list[dict] = []
    present_by_group: dict[str, set[str]] = {}

    for item in photo_students:
        raw_name = (item.get("name") or "").strip()
        if not raw_name:
            continue
        status = normalize_mark_status(item.get("mark"), item.get("status"), "present_list_flat")
        if status != "present":
            continue

        candidates = find_name_candidates(raw_name, all_students)
        if allowed_ids and candidates:
            narrowed = [c for c in candidates if c.get("group_id") in allowed_ids]
            if narrowed:
                candidates = narrowed

        resolved = _apply_resolution(raw_name, candidates or all_students, name_resolutions)
        if resolved:
            candidates = [resolved]

        if not candidates:
            unmatched.append({"input": raw_name, "reason": "not_found"})
            continue

        if len(candidates) > 1:
            ambiguous.append(
                {
                    "input": raw_name,
                    "reason": "same_surname_or_close_match",
                    "options": [
                        {
                            "student_id": c["id"],
                            "full_name": c["full_name"],
                            "group_id": c["group_id"],
                            "group_name": c.get("group_name"),
                            "match_score": c.get("match_score"),
                        }
                        for c in candidates
                    ],
                    "ask": (
                        f"Уточните, кого имели в виду под «{raw_name}»: "
                        + "; ".join(
                            f"{c['full_name']} ({c.get('group_name')})"
                            for c in candidates
                        )
                    ),
                }
            )
            continue

        student = candidates[0]
        matched_unique.append(
            {
                "input": raw_name,
                "student_id": student["id"],
                "full_name": student["full_name"],
                "group_id": student["group_id"],
                "group_name": student.get("group_name"),
                "match_score": student.get("match_score"),
            }
        )
        present_by_group.setdefault(student["group_id"], set()).add(student["id"])

    detected_group_ids = sorted(present_by_group.keys())
    detected_groups = [
        {
            "group_id": gid,
            "group_name": _group_name_by_id(store, gid),
            "matched_present_count": len(present_by_group[gid]),
        }
        for gid in detected_group_ids
    ]

    questions: list[str] = []
    if ambiguous:
        questions.extend(item["ask"] for item in ambiguous)

    if not allowed_ids:
        if len(detected_group_ids) > 1:
            names = ", ".join(g["group_name"] for g in detected_groups)
            questions.append(
                f"В списке студенты из нескольких групп: {names}. "
                "Подтвердите, для каких групп сохранять посещаемость "
                "(можно все, или перечислите группы)."
            )
        elif len(detected_group_ids) == 1:
            pass
        elif not matched_unique and not ambiguous:
            questions.append(
                "Не удалось сопоставить фамилии со студентами. "
                "Уточните группу или пришлите более чёткое фото."
            )
        else:
            questions.append(
                "Укажите группу(ы) для сохранения посещаемости "
                "(на фото список без разбиения по группам)."
            )

    # Если есть неоднозначности — не сохраняем черновик
    if ambiguous or (not allowed_ids and len(detected_group_ids) != 1):
        if not questions and not allowed_ids and len(detected_group_ids) != 1:
            questions.append("Уточните группы для сохранения посещаемости.")
        return _build_clarification_payload(
            journal_format="present_list_flat",
            parsed=parsed,
            discipline=discipline,
            lesson_date=lesson_date,
            matched_unique=matched_unique,
            ambiguous=ambiguous,
            unmatched=unmatched,
            detected_groups=detected_groups,
            questions=questions,
        )

    # allowed_ids заданы или ровно одна группа
    target_group_ids = allowed_ids if allowed_ids is not None else set(detected_group_ids)
    warnings = []
    cross_group = [
        item for item in matched_unique if item["group_id"] not in target_group_ids
    ]
    for item in cross_group:
        warnings.append(
            f"«{item['input']}» найден(а) в группе {item['group_name']}, "
            f"но эта группа не выбрана для сохранения — пропущено."
        )

    drafts = []
    for group_id in sorted(target_group_ids):
        group = next(g for g in store.groups() if g["id"] == group_id)
        roster = store.students_in_group(group_id)
        present_ids = present_by_group.get(group_id, set())
        if not present_ids and allowed_ids is not None:
            warnings.append(
                f"В выбранной группе {group['name']} никто из списка не найден."
            )
        records = [
            {
                "student_id": student["id"],
                "student_name": student["full_name"],
                "present": student["id"] in present_ids,
            }
            for student in roster
        ]
        matched_inputs = [
            item for item in matched_unique if item["group_id"] == group_id
        ]
        drafts.append(
            {
                "group_id": group["id"],
                "group_name": group["name"],
                "discipline_id": discipline["id"],
                "discipline_name": discipline["name"],
                "date": lesson_date,
                "lesson_type": discipline.get("lesson_type", "practice"),
                "mode": "present_list",
                "journal_format": "present_list_flat",
                "journal_format_label": FORMAT_LABELS["present_list_flat"],
                "selected_date_from_photo": parsed.get("selected_date"),
                "matched_from_photo": matched_inputs,
                "records": records,
            }
        )

    # Список присутствующих без ни одного match — это ошибка, не «все отсутствуют»
    photo_name_count = len([s for s in photo_students if (s.get("name") or "").strip()])
    matched_in_target = sum(len(present_by_group.get(gid, set())) for gid in target_group_ids)
    if photo_name_count > 0 and matched_in_target == 0:
        names_preview = [
            (s.get("name") or "").strip() for s in photo_students if (s.get("name") or "").strip()
        ][:15]
        return _build_clarification_payload(
            journal_format="present_list_flat",
            parsed=parsed,
            discipline=discipline,
            lesson_date=lesson_date,
            matched_unique=matched_unique,
            ambiguous=ambiguous,
            unmatched=unmatched
            or [{"input": n, "reason": "not_matched_in_selected_group"} for n in names_preview],
            detected_groups=detected_groups,
            questions=[
                "На фото есть фамилии, но никого не удалось сопоставить с выбранной группой "
                f"({', '.join(_group_name_by_id(store, gid) for gid in sorted(target_group_ids)) or '—'}).",
                "Распознанные имена: " + ", ".join(names_preview),
                "Уточните группу или напишите фамилии текстом.",
            ],
        )

    if not drafts:
        return {
            "error": "Не удалось собрать черновик для плоского списка",
            "unmatched": unmatched,
            "ambiguous": ambiguous,
            "warnings": warnings,
            "questions": questions,
        }

    return {
        "format": "present_list_flat",
        "format_label": FORMAT_LABELS["present_list_flat"],
        "confidence": parsed.get("confidence"),
        "notes": parsed.get("notes"),
        "source": parsed.get("source"),
        "dates_found": parsed.get("dates_found") or [],
        "selected_date_from_photo": parsed.get("selected_date"),
        "drafts": drafts,
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        "warnings": warnings,
        "detected_groups": detected_groups,
        "questions": questions,
    }


def _build_grouped_list_drafts(
    store,
    parsed: dict[str, Any],
    *,
    discipline: dict,
    lesson_date: str,
    group_ref: str | None = None,
    name_resolutions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Список присутствующих с заголовками групп (несколько блоков на одном фото)."""
    name_resolutions = name_resolutions or {}
    groups_payload = parsed.get("groups") or []
    drafts = []
    unmatched = []
    warnings = []
    ambiguous = []

    if not groups_payload:
        return {
            "error": "На фото не найдены блоки групп",
            "parsed_preview": {
                "format": "present_list_by_groups",
                "notes": parsed.get("notes"),
            },
        }

    for block in groups_payload:
        group_name = block.get("group_name")
        group = store.find_group(group_name) if group_name else None
        # Заголовок на фото часто = название дисциплины, а не группы
        if not group and group_name and store.find_discipline(group_name):
            warnings.append(
                f"Заголовок «{group_name}» похож на дисциплину, а не на группу — "
                "использую группу из контекста запроса."
            )
            if group_ref:
                group = store.find_group(group_ref)
            elif len(discipline.get("group_ids") or []) == 1:
                group = store.find_group(discipline["group_ids"][0])
        if not group and group_ref:
            group = store.find_group(group_ref)
        if not group:
            warnings.append(
                f"Не удалось сопоставить заголовок группы на фото: «{group_name or '—'}»"
            )
            continue

        roster = _enrich_students_with_group_names(
            store, store.students_in_group(group["id"])
        )
        if not roster:
            warnings.append(f"В группе {group['name']} нет студентов в данных")
            continue

        presence: dict[str, bool] = {}
        matched_inputs = []

        for item in block.get("students") or []:
            raw_name = (item.get("name") or "").strip()
            if not raw_name:
                continue
            status = normalize_mark_status(
                item.get("mark"),
                item.get("status"),
                "present_list_by_groups",
            )
            if status != "present":
                continue

            # Сначала ищем внутри группы с фото — это снимает межгрупповых однофамильцев
            candidates = find_name_candidates(raw_name, roster)
            resolved = _apply_resolution(raw_name, candidates or roster, name_resolutions)
            if resolved:
                candidates = [resolved]

            if not candidates:
                unmatched.append(
                    {
                        "input": raw_name,
                        "group": group["name"],
                        "reason": "not_found_in_group",
                    }
                )
                continue

            if len(candidates) > 1:
                ambiguous.append(
                    {
                        "input": raw_name,
                        "group": group["name"],
                        "options": [
                            {
                                "student_id": c["id"],
                                "full_name": c["full_name"],
                                "group_name": group["name"],
                                "match_score": c.get("match_score"),
                            }
                            for c in candidates
                        ],
                        "ask": (
                            f"В группе {group['name']} несколько совпадений для «{raw_name}». "
                            "Уточните полное ФИО."
                        ),
                    }
                )
                continue

            student = candidates[0]
            presence[student["id"]] = True
            matched_inputs.append(
                {
                    "input": raw_name,
                    "student": student["full_name"],
                    "present": True,
                    "match_score": student.get("match_score"),
                }
            )

        records = [
            {
                "student_id": student["id"],
                "student_name": student["full_name"],
                "present": presence.get(student["id"], False),
            }
            for student in roster
        ]
        drafts.append(
            {
                "group_id": group["id"],
                "group_name": group["name"],
                "discipline_id": discipline["id"],
                "discipline_name": discipline["name"],
                "date": lesson_date,
                "lesson_type": discipline.get("lesson_type", "practice"),
                "mode": "present_list",
                "journal_format": "present_list_by_groups",
                "journal_format_label": FORMAT_LABELS["present_list_by_groups"],
                "selected_date_from_photo": parsed.get("selected_date"),
                "matched_from_photo": matched_inputs,
                "records": records,
            }
        )

    if ambiguous:
        return {
            "status": "needs_clarification",
            "format": "present_list_by_groups",
            "format_label": FORMAT_LABELS["present_list_by_groups"],
            "ambiguous": ambiguous,
            "unmatched": unmatched,
            "warnings": warnings,
            "questions": [item["ask"] for item in ambiguous],
            "partial_drafts": drafts,
            "hint": (
                "Повтори PrepareAttendanceFromPhoto с name_resolutions, "
                'например {"Иванов": "Иванов Иван Иванович"}.'
            ),
        }

    if not drafts:
        headers = [b.get("group_name") for b in groups_payload]
        return {
            "status": "needs_clarification",
            "error": "Не удалось собрать черновики по группам с фото",
            "warnings": warnings,
            "unmatched": unmatched,
            "questions": [
                "Укажите группу для списка на фото "
                f"(распознанные заголовки: {', '.join(str(h) for h in headers if h) or '—'}).",
                f"Подтвердите дисциплину: сейчас «{discipline['name']}».",
            ],
            "parsed_preview": {
                "format": "present_list_by_groups",
                "notes": parsed.get("notes"),
                "confidence": parsed.get("confidence"),
                "groups_on_photo": headers,
            },
        }

    return {
        "format": "present_list_by_groups",
        "format_label": FORMAT_LABELS["present_list_by_groups"],
        "confidence": parsed.get("confidence"),
        "notes": parsed.get("notes"),
        "source": parsed.get("source"),
        "dates_found": parsed.get("dates_found") or [],
        "selected_date_from_photo": parsed.get("selected_date"),
        "drafts": drafts,
        "unmatched": unmatched,
        "warnings": warnings,
        "detected_groups": [
            {
                "group_id": d["group_id"],
                "group_name": d["group_name"],
                "matched_present_count": sum(1 for r in d["records"] if r["present"]),
            }
            for d in drafts
        ],
    }


def build_attendance_drafts_from_journal(
    store,
    parsed: dict[str, Any],
    *,
    discipline_name: str,
    lesson_date: str,
    group_ref: str | None = None,
    allowed_group_refs: list[str] | None = None,
    name_resolutions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Преобразует результат VLM/OCR в черновики посещаемости по группам."""
    parsed = normalize_journal_parsed(parsed)
    discipline = next(
        (d for d in store.disciplines() if discipline_name.lower() in d["name"].lower()),
        None,
    )
    if not discipline:
        return {"error": f"Дисциплина не найдена: {discipline_name}"}

    journal_format = parsed.get("format", "unknown")
    if journal_format == "present_list_flat":
        return _build_flat_list_drafts(
            store,
            parsed,
            discipline=discipline,
            lesson_date=lesson_date,
            group_ref=group_ref,
            allowed_group_refs=allowed_group_refs,
            name_resolutions=name_resolutions,
        )
    if journal_format == "present_list_by_groups":
        return _build_grouped_list_drafts(
            store,
            parsed,
            discipline=discipline,
            lesson_date=lesson_date,
            group_ref=group_ref,
            name_resolutions=name_resolutions,
        )

    groups_payload = parsed.get("groups") or []
    drafts = []
    unmatched = []
    warnings = []
    ambiguous = []

    for block in groups_payload:
        group = _resolve_group(store, block.get("group_name"), group_ref)
        if not group:
            warnings.append(
                f"Не удалось сопоставить группу: {block.get('group_name') or group_ref or '—'}"
            )
            continue

        roster = store.students_in_group(group["id"])
        if not roster:
            warnings.append(f"В группе {group['name']} нет студентов в данных")
            continue

        presence: dict[str, bool] = {}
        matched_inputs = []

        for item in block.get("students") or []:
            raw_name = (item.get("name") or "").strip()
            if not raw_name:
                continue
            status = normalize_mark_status(
                item.get("mark"),
                item.get("status"),
                journal_format,
            )
            candidates = find_name_candidates(raw_name, roster)
            if name_resolutions:
                resolved = _apply_resolution(raw_name, candidates or roster, name_resolutions)
                if resolved:
                    candidates = [resolved]

            if not candidates:
                unmatched.append(
                    {
                        "input": raw_name,
                        "group": group["name"],
                        "status_from_photo": status,
                    }
                )
                continue

            if len(candidates) > 1:
                ambiguous.append(
                    {
                        "input": raw_name,
                        "group": group["name"],
                        "options": [
                            {
                                "student_id": c["id"],
                                "full_name": c["full_name"],
                                "match_score": c.get("match_score"),
                            }
                            for c in candidates
                        ],
                        "ask": (
                            f"В группе {group['name']} несколько совпадений для «{raw_name}». "
                            "Уточните полное ФИО."
                        ),
                    }
                )
                continue

            matched = candidates[0]
            if status == "present":
                presence[matched["id"]] = True
            elif status == "absent":
                presence[matched["id"]] = False
            else:
                unmatched.append(
                    {
                        "input": raw_name,
                        "group": group["name"],
                        "status_from_photo": "unknown",
                        "matched_student": matched["full_name"],
                    }
                )
                continue

            matched_inputs.append(
                {
                    "input": raw_name,
                    "student": matched["full_name"],
                    "present": presence[matched["id"]],
                    "match_score": matched.get("match_score"),
                }
            )

        records = []
        for student in roster:
            if student["id"] in presence:
                present = presence[student["id"]]
            else:
                present = False
                warnings.append(
                    f"{group['name']}: не найдена отметка для {student['full_name']} "
                    f"(в черновике отмечен отсутствующим — проверьте)"
                )
            records.append(
                {
                    "student_id": student["id"],
                    "student_name": student["full_name"],
                    "present": present,
                }
            )

        drafts.append(
            {
                "group_id": group["id"],
                "group_name": group["name"],
                "discipline_id": discipline["id"],
                "discipline_name": discipline["name"],
                "date": lesson_date,
                "lesson_type": discipline.get("lesson_type", "practice"),
                "mode": "mark_sheet",
                "journal_format": journal_format,
                "journal_format_label": FORMAT_LABELS.get(journal_format, journal_format),
                "selected_date_from_photo": parsed.get("selected_date"),
                "matched_from_photo": matched_inputs,
                "records": records,
            }
        )

    if ambiguous:
        return {
            "status": "needs_clarification",
            "format": journal_format,
            "format_label": FORMAT_LABELS.get(journal_format, journal_format),
            "ambiguous": ambiguous,
            "unmatched": unmatched,
            "warnings": warnings,
            "questions": [item["ask"] for item in ambiguous],
            "hint": (
                "Повтори PrepareAttendanceFromPhoto с name_resolutions, "
                'например {"Иванов": "Иванов Иван Иванович"}.'
            ),
            "partial_drafts": drafts,
        }

    if not drafts:
        return {
            "error": "Не удалось собрать черновик посещаемости из фото",
            "warnings": warnings,
            "unmatched": unmatched,
            "parsed_preview": {
                "format": journal_format,
                "notes": parsed.get("notes"),
                "confidence": parsed.get("confidence"),
            },
        }

    return {
        "format": journal_format,
        "format_label": FORMAT_LABELS.get(journal_format, journal_format),
        "confidence": parsed.get("confidence"),
        "notes": parsed.get("notes"),
        "source": parsed.get("source"),
        "dates_found": parsed.get("dates_found") or [],
        "selected_date_from_photo": parsed.get("selected_date"),
        "drafts": drafts,
        "unmatched": unmatched,
        "warnings": warnings,
    }
