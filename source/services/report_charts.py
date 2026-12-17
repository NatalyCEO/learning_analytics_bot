"""Графики для PDF/PPTX-отчётов (matplotlib Agg → PNG)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

ROOT = Path(__file__).resolve().parents[2]

# Палитра в тон PPTX-отчётов
DARK = "#1A1A2E"
TEAL = "#4ECBC5"
AMBER = "#FFD700"
BLUE = "#0098DB"
WHITE = "#FFFFFF"
LIGHT = "#BBBBBB"
RED = "#E85D5D"
GREEN = "#5DD39E"
GRAY = "#6B6B8A"

CATEGORY_COLORS = {
    "высокий": RED,
    "средний": AMBER,
    "низкий": GREEN,
}

FACTOR_LABELS = {
    "attendance": "Посещаемость",
    "grade": "Оценки",
    "debt": "Долги",
    "lms": "LMS",
}


def _charts_dir() -> Path:
    path = ROOT / "data" / "reports" / "_charts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _new_path(prefix: str) -> Path:
    return _charts_dir() / f"{prefix}_{uuid.uuid4().hex[:10]}.png"


def _setup_style(ax, *, dark: bool = True) -> None:
    bg = DARK if dark else WHITE
    fg = WHITE if dark else DARK
    ax.set_facecolor(bg)
    ax.figure.set_facecolor(bg)
    ax.tick_params(colors=fg, labelsize=9)
    for spine in ax.spines.values():
        spine.set_color(GRAY)
    ax.xaxis.label.set_color(fg)
    ax.yaxis.label.set_color(fg)
    ax.title.set_color(fg)


def _savefig(fig, path: Path) -> str:
    fig.savefig(path, dpi=140, bbox_inches="tight", facecolor=fig.get_facecolor())
    import matplotlib.pyplot as plt

    plt.close(fig)
    return str(path)


def risk_distribution_pie(profiles: list[dict[str, Any]], *, title: str = "Распределение риска") -> str | None:
    if not profiles:
        return None
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    counts: dict[str, int] = {"высокий": 0, "средний": 0, "низкий": 0}
    for p in profiles:
        cat = p.get("risk_category") or "низкий"
        counts[cat] = counts.get(cat, 0) + 1
    labels = [k for k, v in counts.items() if v > 0]
    sizes = [counts[k] for k in labels]
    colors = [CATEGORY_COLORS.get(k, TEAL) for k in labels]
    if not sizes:
        return None

    fig, ax = plt.subplots(figsize=(5.5, 4.2))
    _setup_style(ax)
    wedges, texts, autotexts = ax.pie(
        sizes,
        labels=labels,
        colors=colors,
        autopct="%1.0f%%",
        startangle=90,
        textprops={"color": WHITE, "fontsize": 10},
    )
    for t in autotexts:
        t.set_color(DARK)
        t.set_fontweight("bold")
    ax.set_title(title, fontsize=12, pad=12)
    return _savefig(fig, _new_path("risk_pie"))


def risk_bar_top(profiles: list[dict[str, Any]], n: int = 8, *, title: str = "Топ риска") -> str | None:
    if not profiles:
        return None
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    top = profiles[:n]
    names = [str(p.get("full_name") or "?")[:22] for p in top]
    scores = [float(p.get("risk_score") or 0) for p in top]
    colors = [CATEGORY_COLORS.get(p.get("risk_category") or "", TEAL) for p in top]

    fig, ax = plt.subplots(figsize=(7.5, max(3.2, 0.45 * len(top) + 1.2)))
    _setup_style(ax)
    y = range(len(names))
    ax.barh(list(y), scores, color=colors, height=0.65)
    ax.set_yticks(list(y))
    ax.set_yticklabels(names)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("Риск-балл")
    ax.set_title(title, fontsize=12, pad=10)
    ax.axvline(60, color=RED, linestyle="--", linewidth=1, alpha=0.7)
    ax.axvline(35, color=AMBER, linestyle="--", linewidth=1, alpha=0.5)
    return _savefig(fig, _new_path("risk_bar"))


def risk_timeseries(
    history: list[dict[str, Any]],
    student_id: str,
    *,
    forecast_score: float | None = None,
    weeks_ahead: int = 4,
    title: str = "Динамика риска и прогноз",
) -> str | None:
    rows = sorted(
        [r for r in history if r.get("student_id") == student_id],
        key=lambda r: r.get("date") or r.get("timestamp") or "",
    )
    if len(rows) < 1:
        return None
    try:
        import matplotlib.pyplot as plt
        from datetime import date, timedelta
    except ImportError:
        return None

    dates = []
    scores = []
    for r in rows:
        try:
            d = date.fromisoformat(str(r.get("date") or "")[:10])
        except ValueError:
            continue
        dates.append(d)
        scores.append(float(r.get("risk_score") or 0))
    if not dates:
        return None

    fig, ax = plt.subplots(figsize=(7.5, 3.8))
    _setup_style(ax)
    ax.plot(dates, scores, color=TEAL, marker="o", linewidth=2, markersize=5, label="Риск")
    ax.fill_between(dates, scores, alpha=0.15, color=TEAL)
    if forecast_score is not None and dates:
        forecast_date = dates[-1] + timedelta(weeks=weeks_ahead)
        ax.plot(
            [dates[-1], forecast_date],
            [scores[-1], float(forecast_score)],
            color=AMBER,
            linestyle="--",
            linewidth=2,
            marker="D",
            markersize=6,
            label=f"Прогноз {weeks_ahead} нед.",
        )
    ax.axhline(60, color=RED, linestyle=":", linewidth=1, alpha=0.6)
    ax.axhline(35, color=AMBER, linestyle=":", linewidth=1, alpha=0.4)
    ax.set_ylim(0, 100)
    ax.set_ylabel("Риск-балл")
    ax.set_title(title, fontsize=12, pad=10)
    ax.legend(facecolor=DARK, edgecolor=GRAY, labelcolor=WHITE, fontsize=9)
    fig.autofmt_xdate()
    return _savefig(fig, _new_path("risk_ts"))


def attendance_vs_grades(
    attendance_half: dict[str, Any] | None = None,
    grade_info: dict[str, Any] | None = None,
    *,
    title: str = "Посещаемость и оценки",
) -> str | None:
    """Сравнительная столбчатая диаграмма половинок посещаемости и оценок."""
    try:
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        return None

    att = attendance_half or {}
    grd = grade_info or {}
    labels: list[str] = []
    values: list[float] = []
    colors: list[str] = []

    if att.get("first_half_percent") is not None:
        labels.append("Посещ. 1-я пол.")
        values.append(float(att["first_half_percent"]))
        colors.append(BLUE)
    if att.get("second_half_percent") is not None:
        labels.append("Посещ. 2-я пол.")
        values.append(float(att["second_half_percent"]))
        colors.append(TEAL)
    if grd.get("first_grade") is not None:
        labels.append("Оценка нач.")
        values.append(float(grd["first_grade"]) * 20)  # 5→100 scale for compare
        colors.append(AMBER)
    if grd.get("latest_grade") is not None:
        labels.append("Оценка кон.")
        values.append(float(grd["latest_grade"]) * 20)
        colors.append(GREEN)

    if len(values) < 2:
        return None

    fig, ax = plt.subplots(figsize=(6.5, 3.6))
    _setup_style(ax)
    x = np.arange(len(labels))
    ax.bar(x, values, color=colors, width=0.6)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylim(0, 100)
    ax.set_ylabel("Индекс (оценки ×20)")
    ax.set_title(title, fontsize=12, pad=10)
    return _savefig(fig, _new_path("att_grades"))


def factor_breakdown_hbar(
    contributions: dict[str, float],
    *,
    title: str = "Вклад факторов риска",
) -> str | None:
    if not contributions:
        return None
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    items = sorted(contributions.items(), key=lambda kv: kv[1], reverse=True)
    labels = [FACTOR_LABELS.get(k, k) for k, _ in items]
    values = [float(v) for _, v in items]
    palette = [TEAL, BLUE, AMBER, RED][: len(values)]

    fig, ax = plt.subplots(figsize=(6.5, 3.2))
    _setup_style(ax)
    y = range(len(labels))
    ax.barh(list(y), values, color=palette, height=0.55)
    ax.set_yticks(list(y))
    ax.set_yticklabels(labels)
    ax.invert_yaxis()
    ax.set_xlabel("Вклад в риск-балл")
    ax.set_title(title, fontsize=12, pad=10)
    return _savefig(fig, _new_path("factors"))


def group_worsening_improving(
    dynamics: dict[str, Any],
    *,
    title: str = "Динамика группы (Δ риска 4 нед.)",
) -> str | None:
    worsening = dynamics.get("worsening") or []
    improving = dynamics.get("improving") or []
    if not worsening and not improving:
        return None
    try:
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError:
        return None

    # Берём топ по |delta|
    left = sorted(worsening, key=lambda r: r.get("delta") or 0, reverse=True)[:6]
    right = sorted(improving, key=lambda r: r.get("delta") or 0)[:6]
    names = [r["full_name"][:18] for r in left] + [r["full_name"][:18] for r in right]
    deltas = [float(r.get("delta") or 0) for r in left] + [float(r.get("delta") or 0) for r in right]
    colors = [RED] * len(left) + [GREEN] * len(right)
    if not names:
        return None

    fig, ax = plt.subplots(figsize=(7.5, max(3.2, 0.42 * len(names) + 1.0)))
    _setup_style(ax)
    y = np.arange(len(names))
    ax.barh(y, deltas, color=colors, height=0.6)
    ax.set_yticks(y)
    ax.set_yticklabels(names)
    ax.invert_yaxis()
    ax.axvline(0, color=LIGHT, linewidth=1)
    ax.set_xlabel("Δ риска за 4 недели")
    ax.set_title(title, fontsize=12, pad=10)
    return _savefig(fig, _new_path("group_dyn"))
