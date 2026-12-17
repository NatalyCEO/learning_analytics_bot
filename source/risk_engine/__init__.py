"""Расчёт академического риска: rule-based скоринг модели rb_v1.0."""

from __future__ import annotations

from datetime import date
from typing import Any

from source.risk_engine.cohort.norms import build_cohort_key
from source.risk_engine.config.loader import load_model_config, monday_of
from source.risk_engine.domain.types import FeatureRow
from source.risk_engine.postprocess.rules import PriorRisk
from source.risk_engine.score import score_features

_CATEGORY = {
    "Низкий риск": "низкий",
    "Средний риск": "средний",
    "Высокий риск": "высокий",
}
_FACTOR_KEY = {
    "att": "attendance",
    "grade": "grade",
    "debt": "debt",
    "lms": "lms",
}


def _attendance_share(records: list[dict]) -> float | None:
    if not records:
        return None
    present = sum(1 for row in records if row.get("present"))
    return present / len(records)


def _grade_for_engine(grade_analytics: dict | None, grade_records: list[dict] | None, student: dict) -> float | None:
    from source.services.grade_analytics import effective_grade
    from source.services.grade_step import grade_for_risk

    info = grade_analytics or effective_grade(student, grade_records or [])
    if info.get("grade_source") == "prev_semester" and info.get("prev_semester_grade") is None:
        return None
    value = info.get("effective_grade")
    if value is None:
        return None
    return float(grade_for_risk(value))


def calculate_student_risk(
    student: dict,
    attendance_records: list[dict],
    grade_records: list[dict] | None = None,
    grade_analytics: dict | None = None,
    prior_scores: list[float] | None = None,
) -> dict[str, Any]:
    """Балл 0–100, категория и вклады факторов по модели rb_v1.0."""
    from source.services.grade_analytics import effective_grade

    grade_info = grade_analytics or effective_grade(student, grade_records or [])
    attendance = _attendance_share(attendance_records)
    grade_value = _grade_for_engine(grade_info, grade_records, student)
    debts_prev = student.get("debts_prev")
    debts_prev2 = student.get("debts_prev2")
    lms = student.get("lms_activity")

    config = load_model_config()
    cohort = build_cohort_key(
        education_form="очн",
        faculty=student.get("program") or "",
        department_code="",
        specialty_code=student.get("program") or "",
        course=student.get("course") or "",
    )
    feature = FeatureRow(
        student_id_lk=str(student["id"]),
        id_obucheniya_lk=str(student["id"]),
        week_start=monday_of(date.today()),
        cohort=cohort,
        A=attendance,
        G_prev=grade_value,
        D=None if debts_prev is None else float(debts_prev),
        O=None if debts_prev2 is None else float(debts_prev2),
        LMS=None if lms is None else float(lms),
        attendance_percent=None if attendance is None else round(attendance * 100, 1),
        last_name=student.get("full_name"),
        course=student.get("course"),
        faculty=student.get("program"),
        group_code=student.get("group_id"),
    )

    history = None
    if prior_scores:
        history = {
            str(student["id"]): PriorRisk(
                prev_risk_percent=float(prior_scores[0]),
                recent_risks=tuple(float(score) for score in prior_scores),
            )
        }
    result = score_features(
        [feature],
        config,
        history=history,
        apply_ops=True,
        verbose=False,
    )[0]

    contributions = {
        _FACTOR_KEY.get(name, name): round(float(value), 1)
        for name, value in result.factor_contributions.items()
    }
    main_factor = max(contributions, key=contributions.get) if contributions else None
    weights = {
        _FACTOR_KEY.get(item.name, item.name): item.weight for item in config.factors
    }
    return {
        "student_id": student["id"],
        "full_name": student["full_name"],
        "risk_score": round(float(result.risk_percent), 1),
        "risk_category": _CATEGORY.get(result.risk_group, result.risk_group),
        "attendance_rate": feature.attendance_percent,
        "grade_analytics": grade_info,
        "contributions": contributions,
        "main_factor": main_factor,
        "weights": weights,
        "model_version": result.model_version,
        "cohort_level": result.cohort_level_used,
    }


def recommend_action(category: str) -> str:
    mapping = {
        "низкий": "Регулярный мониторинг, без срочных мер.",
        "средний": "Профилактика: связаться со студентом, контролировать динамику 2 недели.",
        "высокий": "Инициировать сопровождение, назначить ответственного, зафиксировать план действий.",
    }
    return mapping.get(category, "Уточните статус риска.")
