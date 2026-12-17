from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import yaml

from source.risk_engine.domain.types import FactorConfig, ModelConfig

MODELS_DIR = Path(__file__).resolve().parents[1] / "models"
DEFAULT_MODEL_FILE = "rb_v1.0.yaml"
CALENDAR_FILE = "semester_calendar.yaml"


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}")
    return data


@lru_cache(maxsize=4)
def load_model_config(name: str = DEFAULT_MODEL_FILE) -> ModelConfig:
    path = MODELS_DIR / name
    if not path.exists():
        # allow bare model_version stem
        alt = MODELS_DIR / f"{name}.yaml" if not name.endswith(".yaml") else path
        path = alt
    raw = _load_yaml(path)
    factors = tuple(
        FactorConfig(
            name=str(item["name"]),
            weight=float(item["weight"]),
            cap=float(item["cap"]) if item.get("cap") is not None else None,
        )
        for item in raw["factors"]
    )
    return ModelConfig(
        model_version=str(raw["model_version"]),
        aggregator=str(raw.get("aggregator", "rule_based")),
        factors=factors,
        params=dict(raw.get("params") or {}),
        category_thresholds=dict(raw.get("category_thresholds") or {"low_max": 30, "mid_max": 60}),
        expert_tau_clip=dict(raw.get("expert_tau_clip") or {}),
        education_form_filter=str(raw.get("education_form_filter", "очн")),
    )


@lru_cache(maxsize=1)
def load_semester_calendar() -> list[dict[str, Any]]:
    raw = _load_yaml(MODELS_DIR / CALENDAR_FILE)
    return list(raw.get("semesters") or [])


def resolve_semester_window(on_day: date) -> tuple[date, date, str]:
    """Return (start, end, semester_id) containing on_day; fallback to nearest past start."""
    windows = []
    for item in load_semester_calendar():
        start = date.fromisoformat(str(item["start"]))
        end = date.fromisoformat(str(item["end"]))
        windows.append((start, end, str(item["id"])))
    for start, end, sid in windows:
        if start <= on_day <= end:
            return start, end, sid
    past = [w for w in windows if w[0] <= on_day]
    if past:
        start, end, sid = max(past, key=lambda w: w[0])
        return start, end, sid
    if windows:
        start, end, sid = min(windows, key=lambda w: w[0])
        return start, end, sid
    # hard fallback: academic-ish year around on_day
    start = date(on_day.year if on_day.month >= 9 else on_day.year - 1, 9, 1)
    end = date(start.year + 1, 6, 30)
    return start, end, f"fallback-{start.year}"


def monday_of(day: date) -> date:
    return day.fromordinal(day.toordinal() - day.weekday())


def iter_week_starts(start: date, end: date) -> list[date]:
    cur = monday_of(start)
    weeks: list[date] = []
    while cur <= end:
        if cur >= start:
            weeks.append(cur)
        cur = date.fromordinal(cur.toordinal() + 7)
    return weeks
