from __future__ import annotations

from typing import Any

from source.risk_engine import recommend_action
from source.services.dynamics import build_student_dynamics


def build_intervention_plan(store, student: dict) -> dict[str, Any]:
    profile = store.risk_profile(student)
    dynamics = build_student_dynamics(store, student)
    support = [row for row in store.support_history() if row["student_id"] == student["id"]]
    tasks = [row for row in store.tasks() if row.get("student_id") == student["id"] and row.get("status") == "active"]

    actions = []
    if profile["risk_category"] == "высокий":
        actions.append("Назначить ответственного и зафиксировать план сопровождения в течение 3 рабочих дней.")
        actions.append("Провести личную беседу со студентом и выяснить причины просадки.")
    elif profile["risk_category"] == "средний":
        actions.append("Профилактический контакт и контроль динамики 2 недели.")
    else:
        actions.append("Регулярный мониторинг без срочных мер.")

    if dynamics["attendance_trend"].get("trend") == "worsening":
        actions.append("Сфокусироваться на посещаемости: напоминания, консультации, контроль пар.")
    if dynamics["grade_dynamics"].get("trend") == "worsening":
        actions.append("Организовать консультации по дисциплинам с просадкой оценок.")
    if dynamics["response_speed"].get("status") in {"no_support_step", "slow"}:
        actions.append("Срочно добавить шаг сопровождения — реакция на высокий риск запаздывает.")
    if not support:
        actions.append("Зафиксировать первый шаг сопровождения с обязательными полями регламента.")

    return {
        "student": student["full_name"],
        "risk_score": profile["risk_score"],
        "risk_category": profile["risk_category"],
        "main_factor": profile["main_factor"],
        "recommendation": recommend_action(profile["risk_category"]),
        "dynamics_summary": {
            "risk_4w_delta": dynamics["risk_delta"]["4w"],
            "attendance_trend": dynamics["attendance_trend"].get("trend"),
            "grade_trend": dynamics["grade_dynamics"].get("trend"),
            "forecast_4w": dynamics["forecast_4w"].get("forecast_score"),
        },
        "plan_2_weeks": actions[:4],
        "plan_4_weeks": actions + [
            "Повторно оценить риск и скорректировать меры.",
            "При отсутствии улучшений — эскалация заместителю декана.",
        ],
        "active_tasks_count": len(tasks),
        "support_steps_count": len(support),
        "regulation_hint": "Используй file_search по регламенту сопровождения для уточнения формальных требований.",
    }


def build_conversation_guide(store, student: dict) -> dict[str, Any]:
    plan = build_intervention_plan(store, student)
    questions = [
        "Что мешает регулярно посещать занятия?",
        "Какие дисциплины сейчас вызывают наибольшие трудности?",
        "Какая поддержка от куратора/преподавателя будет для вас полезна?",
    ]
    if plan["dynamics_summary"]["grade_trend"] == "worsening":
        questions.append("Нужна ли помощь с подготовкой к контрольным/лабораторным?")
    return {
        "student": student["full_name"],
        "talking_points": plan["plan_2_weeks"],
        "questions_for_student": questions,
        "avoid": [
            "Не обсуждать лишние персональные данные других студентов.",
            "Не обещать результаты, которые система не подтверждает.",
        ],
    }
