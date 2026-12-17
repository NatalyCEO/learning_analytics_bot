from __future__ import annotations

from source.services.dynamics import build_early_warnings


def run_watchdog_checks(store) -> list[dict]:
    """Проверки раннего предупреждения (можно запускать по расписанию)."""
    alerts = build_early_warnings(store)

    for task in store.tasks():
        if task.get("status") != "active":
            continue
        student = next((s for s in store.students() if s["id"] == task.get("student_id")), None)
        if not student:
            continue
        profile = store.risk_profile(student)
        if profile["risk_score"] >= 60 and not task.get("responsible"):
            alerts.append(
                {
                    "type": "task_without_owner",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": f"Активная задача без ответственного: {task.get('title')}",
                    "severity": "medium",
                }
            )

    overdue = []
    for task in store.tasks():
        if task.get("status") != "active":
            continue
        due = task.get("due_date")
        if due and due < store.today_iso():
            overdue.append(task)
    for task in overdue:
        student = next((s for s in store.students() if s["id"] == task.get("student_id")), None)
        alerts.append(
            {
                "type": "overdue_task",
                "student_id": task.get("student_id"),
                "full_name": student["full_name"] if student else "—",
                "message": f"Просрочена задача: {task.get('title')}",
                "severity": "high",
            }
        )
    return sorted(alerts, key=lambda item: {"high": 0, "medium": 1, "low": 2}[item["severity"]])
