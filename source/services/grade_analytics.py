from collections import defaultdict
from typing import Any


def average_grade(records: list[dict]) -> float | None:
    values = [float(row["grade"]) for row in records if row.get("grade") is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def effective_grade(student: dict, grade_records: list[dict]) -> dict[str, Any]:
    """Текущий средний балл из загруженных оценок или прошлый семестр."""
    current_avg = average_grade(grade_records)
    prev = student.get("prev_semester_grade")
    if current_avg is not None:
        return {
            "effective_grade": current_avg,
            "grade_source": "current_semester",
            "current_semester_avg": current_avg,
            "prev_semester_grade": prev,
            "grades_count": len(grade_records),
        }
    fallback = float(prev) if prev is not None else 3.5
    return {
        "effective_grade": fallback,
        "grade_source": "prev_semester",
        "current_semester_avg": None,
        "prev_semester_grade": prev,
        "grades_count": 0,
    }


def enrich_grade_row(row: dict, disciplines: dict[str, str]) -> dict[str, Any]:
    discipline_id = row.get("discipline_id")
    return {
        "id": row.get("id"),
        "date": row.get("date"),
        "grade": row.get("grade"),
        "grade_display": row.get("grade_display") or row.get("grade"),
        "work_name": row.get("work_name"),
        "grade_type": row.get("grade_type"),
        "comment": row.get("comment"),
        "discipline_id": discipline_id,
        "discipline_name": disciplines.get(discipline_id, discipline_id),
    }


def build_student_grade_summary(
    student_id: str,
    grade_records: list[dict],
    disciplines: dict[str, str],
) -> dict[str, Any]:
    student_rows = [row for row in grade_records if row.get("student_id") == student_id]
    by_discipline: dict[str, list[dict]] = defaultdict(list)
    for row in student_rows:
        by_discipline[row.get("discipline_id", "unknown")].append(row)

    discipline_stats = []
    for discipline_id, rows in by_discipline.items():
        discipline_stats.append(
            {
                "discipline_id": discipline_id,
                "discipline_name": disciplines.get(discipline_id, discipline_id),
                "grades_count": len(rows),
                "avg_grade": average_grade(rows),
                "latest_grade": enrich_grade_row(
                    sorted(rows, key=lambda item: item.get("date") or "", reverse=True)[0],
                    disciplines,
                )
                if rows
                else None,
            }
        )
    discipline_stats.sort(key=lambda item: item.get("discipline_name") or "")

    recent = [
        enrich_grade_row(row, disciplines)
        for row in sorted(
            student_rows,
            key=lambda item: item.get("date") or "",
            reverse=True,
        )[:8]
    ]

    return {
        "grades_count": len(student_rows),
        "current_semester_avg": average_grade(student_rows),
        "by_discipline": discipline_stats,
        "recent_grades": recent,
    }


def build_group_grade_summary(
    *,
    students: list[dict],
    grade_records: list[dict],
    disciplines: dict[str, str],
    discipline_id: str | None = None,
) -> dict[str, Any]:
    student_ids = {student["id"] for student in students}
    rows = [
        row
        for row in grade_records
        if row.get("student_id") in student_ids
        and (discipline_id is None or row.get("discipline_id") == discipline_id)
    ]

    per_student: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        per_student[row["student_id"]].append(row)

    student_avgs = []
    for student in students:
        avg = average_grade(per_student.get(student["id"], []))
        if avg is not None:
            student_avgs.append(
                {
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "avg_grade": avg,
                    "grades_count": len(per_student.get(student["id"], [])),
                }
            )

    group_avg = average_grade(rows)
    low_threshold = 3.0
    low_grade_students = [item for item in student_avgs if item["avg_grade"] < low_threshold]

    return {
        "grades_total": len(rows),
        "students_with_grades": len(student_avgs),
        "avg_grade": group_avg,
        "low_grade_count": len(low_grade_students),
        "low_grade_students": sorted(low_grade_students, key=lambda item: item["avg_grade"]),
        "top_students": sorted(student_avgs, key=lambda item: item["avg_grade"], reverse=True)[:5],
        "bottom_students": sorted(student_avgs, key=lambda item: item["avg_grade"])[:5],
    }
