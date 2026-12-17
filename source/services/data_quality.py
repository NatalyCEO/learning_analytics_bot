from __future__ import annotations

from datetime import date, timedelta
from typing import Any


def run_data_quality_checks(store) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    today = date.today()
    disciplines = store.disciplines()

    for student in store.students():
        if not store.grades_for_student(student["id"]) and not student.get("prev_semester_grade"):
            issues.append(
                {
                    "type": "missing_grade_baseline",
                    "severity": "low",
                    "entity": student["full_name"],
                    "message": "Нет ни текущих оценок, ни балла прошлого семестра.",
                }
            )
        if student.get("support_status") == "active":
            steps = [row for row in store.support_history() if row["student_id"] == student["id"]]
            if not steps:
                issues.append(
                    {
                        "type": "active_support_without_history",
                        "severity": "high",
                        "entity": student["full_name"],
                        "message": "Статус active, но история сопровождения пуста.",
                    }
                )

    for group in store.groups():
        students = store.students_in_group(group["id"])
        for discipline in disciplines:
            if group["id"] not in discipline.get("group_ids", []):
                continue
            dated_rows = [
                row
                for row in store.attendance()
                if row["discipline_id"] == discipline["id"]
                and row["student_id"] in {s["id"] for s in students}
            ]
            if not dated_rows:
                issues.append(
                    {
                        "type": "no_attendance_data",
                        "severity": "medium",
                        "entity": f"{group['name']} / {discipline['name']}",
                        "message": "Нет записей посещаемости по дисциплине.",
                    }
                )
            recent_cutoff = today - timedelta(days=21)
            recent_grades = [
                row
                for row in store.grades()
                if row["discipline_id"] == discipline["id"]
                and row["student_id"] in {s["id"] for s in students}
                and date.fromisoformat(str(row["date"])[:10]) >= recent_cutoff
            ]
            if not recent_grades:
                issues.append(
                    {
                        "type": "stale_grades",
                        "severity": "low",
                        "entity": f"{group['name']} / {discipline['name']}",
                        "message": "Нет оценок за последние 3 недели.",
                    }
                )

    for task in store.tasks():
        if task.get("status") == "active" and not task.get("responsible"):
            issues.append(
                {
                    "type": "task_missing_responsible",
                    "severity": "medium",
                    "entity": task.get("title"),
                    "message": "Активная задача без ответственного.",
                }
            )

    return sorted(issues, key=lambda item: {"high": 0, "medium": 1, "low": 2}[item["severity"]])
