from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _today() -> date:
    return date.today()


def _filter_history(
    history: list[dict],
    student_id: str,
    since: date | None = None,
) -> list[dict]:
    rows = [row for row in history if row.get("student_id") == student_id]
    if since:
        rows = [row for row in rows if (_parse_date(row.get("date")) or _today()) >= since]
    rows.sort(key=lambda item: item.get("timestamp") or item.get("date") or "")
    return rows


def _nearest_snapshot(history: list[dict], student_id: str, target: date) -> dict | None:
    rows = _filter_history(history, student_id)
    if not rows:
        return None
    best = None
    best_delta = None
    for row in rows:
        row_date = _parse_date(row.get("date"))
        if not row_date:
            continue
        delta = abs((row_date - target).days)
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best = row
    return best


def risk_delta(history: list[dict], student_id: str, weeks: int) -> dict[str, Any]:
    today = _today()
    since = today - timedelta(weeks=weeks)
    rows = _filter_history(history, student_id, since=since)
    current = rows[-1] if rows else None
    baseline = _nearest_snapshot(history, student_id, since)
    if not current or not baseline:
        return {
            "weeks": weeks,
            "delta": None,
            "from_score": baseline.get("risk_score") if baseline else None,
            "to_score": current.get("risk_score") if current else None,
            "direction": "unknown",
        }
    delta = round(float(current["risk_score"]) - float(baseline["risk_score"]), 1)
    direction = "stable"
    if delta >= 3:
        direction = "worsening"
    elif delta <= -3:
        direction = "improving"
    return {
        "weeks": weeks,
        "delta": delta,
        "from_score": baseline.get("risk_score"),
        "to_score": current.get("risk_score"),
        "from_date": baseline.get("date"),
        "to_date": current.get("date"),
        "direction": direction,
    }


def attendance_trend(
    attendance_rows: list[dict],
    student_id: str,
    weeks: int = 8,
) -> dict[str, Any]:
    since = _today() - timedelta(weeks=weeks)
    rows = [
        row
        for row in attendance_rows
        if row.get("student_id") == student_id and (_parse_date(row.get("date")) or _today()) >= since
    ]
    if not rows:
        return {"weeks": weeks, "rate_percent": None, "trend": "no_data", "records_count": 0}

    rows.sort(key=lambda item: item.get("date") or "")
    overall = sum(1 for row in rows if row.get("present")) / len(rows)

    # Меньше 2 записей — тренд по половинам не считаем
    if len(rows) < 2:
        return {
            "weeks": weeks,
            "rate_percent": round(overall * 100, 1),
            "first_half_percent": round(overall * 100, 1),
            "second_half_percent": round(overall * 100, 1),
            "trend": "stable",
            "records_count": len(rows),
        }

    midpoint = len(rows) // 2
    first_half = rows[:midpoint] or rows[:1]
    second_half = rows[midpoint:] or rows[-1:]
    first_rate = sum(1 for row in first_half if row.get("present")) / len(first_half)
    second_rate = sum(1 for row in second_half if row.get("present")) / len(second_half)
    trend = "stable"
    if second_rate - first_rate >= 0.1:
        trend = "improving"
    elif first_rate - second_rate >= 0.1:
        trend = "worsening"
    return {
        "weeks": weeks,
        "rate_percent": round(overall * 100, 1),
        "first_half_percent": round(first_rate * 100, 1),
        "second_half_percent": round(second_rate * 100, 1),
        "trend": trend,
        "records_count": len(rows),
    }


def grade_dynamics(grade_rows: list[dict], student_id: str) -> dict[str, Any]:
    rows = [row for row in grade_rows if row.get("student_id") == student_id]
    rows.sort(key=lambda item: item.get("date") or "")
    if not rows:
        return {"trend": "no_data", "rolling_avg": None, "grades_count": 0, "recent": []}

    values = [float(row["grade"]) for row in rows if row.get("grade") is not None]
    window = min(3, len(values))
    rolling = round(sum(values[-window:]) / window, 2)
    trend = "stable"
    if len(values) >= 2:
        if values[-1] - values[0] >= 0.3:
            trend = "improving"
        elif values[0] - values[-1] >= 0.3:
            trend = "worsening"
    return {
        "trend": trend,
        "rolling_avg": rolling,
        "grades_count": len(values),
        "first_grade": values[0],
        "latest_grade": values[-1],
        "recent": rows[-5:],
    }


def response_speed(
    history: list[dict],
    support_rows: list[dict],
    student_id: str,
    risk_threshold: float = 60.0,
) -> dict[str, Any]:
    high_risk_dates: list[date] = []
    for row in _filter_history(history, student_id):
        if float(row.get("risk_score", 0)) >= risk_threshold:
            row_date = _parse_date(row.get("date"))
            if row_date:
                high_risk_dates.append(row_date)
    if not high_risk_dates:
        return {
            "entered_high_risk": False,
            "days_to_first_support": None,
            "status": "not_in_high_risk",
        }

    first_high = min(high_risk_dates)
    support_dates = []
    for row in support_rows:
        if row.get("student_id") != student_id:
            continue
        row_date = _parse_date(row.get("date"))
        if row_date and row_date >= first_high:
            support_dates.append(row_date)
    if not support_dates:
        return {
            "entered_high_risk": True,
            "first_high_risk_date": first_high.isoformat(),
            "days_to_first_support": None,
            "status": "no_support_step",
        }
    first_support = min(support_dates)
    return {
        "entered_high_risk": True,
        "first_high_risk_date": first_high.isoformat(),
        "first_support_date": first_support.isoformat(),
        "days_to_first_support": (first_support - first_high).days,
        "status": "ok" if (first_support - first_high).days <= 7 else "slow",
    }


def forecast_risk(
    history: list[dict],
    student_id: str,
    weeks_ahead: int = 4,
) -> dict[str, Any]:
    deltas = [risk_delta(history, student_id, weeks) for weeks in (2, 4, 8)]
    usable = [item for item in deltas if item.get("delta") is not None]
    if not usable:
        return {"weeks_ahead": weeks_ahead, "forecast_score": None, "confidence": "low"}

    avg_weekly_change = sum(item["delta"] for item in usable) / sum(item["weeks"] for item in usable)
    current = _filter_history(history, student_id)[-1]
    projected = round(
        max(0.0, min(100.0, float(current["risk_score"]) + avg_weekly_change * weeks_ahead)),
        1,
    )
    direction = "stable"
    if avg_weekly_change >= 0.5:
        direction = "worsening"
    elif avg_weekly_change <= -0.5:
        direction = "improving"
    return {
        "weeks_ahead": weeks_ahead,
        "current_score": current.get("risk_score"),
        "forecast_score": projected,
        "weekly_change": round(avg_weekly_change, 2),
        "direction": direction,
        "confidence": "medium" if len(usable) >= 2 else "low",
        "note": "Простой rule-based прогноз по истории снапшотов риска.",
    }


def build_student_dynamics(store, student: dict) -> dict[str, Any]:
    history = store.risk_history()
    profile = store.risk_profile(student)
    return {
        "student_id": student["id"],
        "full_name": student["full_name"],
        "current_risk": {
            "risk_score": profile["risk_score"],
            "risk_category": profile["risk_category"],
            "main_factor": profile["main_factor"],
        },
        "risk_delta": {
            "2w": risk_delta(history, student["id"], 2),
            "4w": risk_delta(history, student["id"], 4),
            "8w": risk_delta(history, student["id"], 8),
        },
        "attendance_trend": attendance_trend(store.attendance(), student["id"]),
        "grade_dynamics": grade_dynamics(store.grades(), student["id"]),
        "response_speed": response_speed(history, store.support_history(), student["id"]),
        "forecast_4w": forecast_risk(history, student["id"], 4),
    }


def build_group_dynamics(store, group_id: str, weeks: int = 4) -> dict[str, Any]:
    students = store.students_in_group(group_id)
    profiles = []
    worsening = []
    improving = []
    for student in students:
        item = build_student_dynamics(store, student)
        delta = item["risk_delta"]["4w"].get("delta")
        if delta is not None:
            if delta >= 3:
                worsening.append(
                    {"full_name": student["full_name"], "delta": delta, "risk_score": item["current_risk"]["risk_score"]}
                )
            elif delta <= -3:
                improving.append(
                    {"full_name": student["full_name"], "delta": delta, "risk_score": item["current_risk"]["risk_score"]}
                )
        profiles.append(item)
    return {
        "group_id": group_id,
        "weeks": weeks,
        "students_total": len(students),
        "worsening": sorted(worsening, key=lambda row: row["delta"], reverse=True),
        "improving": sorted(improving, key=lambda row: row["delta"]),
        "students": profiles,
    }


def build_early_warnings(store) -> list[dict[str, Any]]:
    warnings = []
    for student in store.students():
        dynamics = build_student_dynamics(store, student)
        delta4 = dynamics["risk_delta"]["4w"]
        forecast = dynamics["forecast_4w"]
        attendance = dynamics["attendance_trend"]
        grades = dynamics["grade_dynamics"]
        response = dynamics["response_speed"]

        if delta4.get("direction") == "worsening" and float(dynamics["current_risk"]["risk_score"]) < 60:
            warnings.append(
                {
                    "type": "risk_rising",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": f"Риск растёт (+{delta4.get('delta')} за 4 нед.), пока категория {dynamics['current_risk']['risk_category']}.",
                    "severity": "medium",
                }
            )
        if forecast.get("forecast_score") and float(forecast["forecast_score"]) >= 60:
            warnings.append(
                {
                    "type": "forecast_high_risk",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": f"Прогноз риска через 4 нед.: {forecast['forecast_score']}.",
                    "severity": "high",
                }
            )
        if attendance.get("trend") == "worsening":
            warnings.append(
                {
                    "type": "attendance_drop",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": "Посещаемость снижается во второй половине периода.",
                    "severity": "medium",
                }
            )
        if grades.get("trend") == "worsening":
            warnings.append(
                {
                    "type": "grades_drop",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": "Динамика оценок ухудшается.",
                    "severity": "medium",
                }
            )
        if response.get("status") in {"no_support_step", "slow"} and dynamics["current_risk"]["risk_score"] >= 60:
            warnings.append(
                {
                    "type": "slow_support_response",
                    "student_id": student["id"],
                    "full_name": student["full_name"],
                    "message": "Высокий риск без своевременного шага сопровождения.",
                    "severity": "high",
                }
            )
    return sorted(warnings, key=lambda item: {"high": 0, "medium": 1, "low": 2}[item["severity"]])


def compare_periods(
    store,
    group_id: str,
    period_a: tuple[str, str],
    period_b: tuple[str, str],
) -> dict[str, Any]:
    start_a, end_a = map(_parse_date, period_a)
    start_b, end_b = map(_parse_date, period_b)
    students = store.students_in_group(group_id)

    def period_stats(start: date | None, end: date | None) -> dict[str, Any]:
        if not start or not end:
            return {"avg_attendance": None, "avg_grade": None, "avg_risk": None}
        attendance_rows = [
            row
            for row in store.attendance()
            if row.get("student_id") in {s["id"] for s in students}
            and start <= (_parse_date(row.get("date")) or _today()) <= end
        ]
        grade_rows = [
            row
            for row in store.grades()
            if row.get("student_id") in {s["id"] for s in students}
            and start <= (_parse_date(row.get("date")) or _today()) <= end
        ]
        history_rows = [
            row
            for row in store.risk_history()
            if row.get("student_id") in {s["id"] for s in students}
            and start <= (_parse_date(row.get("date")) or _today()) <= end
        ]
        att = (
            round(
                sum(1 for row in attendance_rows if row.get("present")) / len(attendance_rows) * 100,
                1,
            )
            if attendance_rows
            else None
        )
        grades = (
            round(sum(float(row["grade"]) for row in grade_rows) / len(grade_rows), 2)
            if grade_rows
            else None
        )
        risk = (
            round(sum(float(row["risk_score"]) for row in history_rows) / len(history_rows), 1)
            if history_rows
            else None
        )
        return {"avg_attendance": att, "avg_grade": grades, "avg_risk": risk}

    stats_a = period_stats(start_a, end_a)
    stats_b = period_stats(start_b, end_b)
    return {
        "group_id": group_id,
        "period_a": {"from": period_a[0], "to": period_a[1], **stats_a},
        "period_b": {"from": period_b[0], "to": period_b[1], **stats_b},
        "delta": {
            "attendance": _diff(stats_b.get("avg_attendance"), stats_a.get("avg_attendance")),
            "grade": _diff(stats_b.get("avg_grade"), stats_a.get("avg_grade")),
            "risk": _diff(stats_b.get("avg_risk"), stats_a.get("avg_risk")),
        },
    }


def _diff(new: float | None, old: float | None) -> float | None:
    if new is None or old is None:
        return None
    return round(new - old, 2)


def record_risk_snapshots(store, student_ids: list[str], trigger: str) -> None:
    history = store.risk_history()
    today = _today().isoformat()
    timestamp = datetime.now().isoformat(timespec="seconds")
    for student_id in student_ids:
        student = next((item for item in store.students() if item["id"] == student_id), None)
        if not student:
            continue
        profile = store.risk_profile(student)
        ga = profile.get("grade_analytics", {})
        history.append(
            {
                "id": f"rh{uuid.uuid4().hex[:6]}",
                "student_id": student_id,
                "timestamp": timestamp,
                "date": today,
                "risk_score": profile["risk_score"],
                "risk_category": profile["risk_category"],
                "attendance_rate": profile["attendance_rate"],
                "effective_grade": ga.get("effective_grade"),
                "trigger": trigger,
            }
        )
    store.write_risk_history(history)
