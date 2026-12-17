from __future__ import annotations

from typing import Optional

from source.risk_engine.domain.types import ModelConfig

LOW = "Низкий риск"
MID = "Средний риск"
HIGH = "Высокий риск"


def categorize(
    risk_percent: float,
    config: ModelConfig,
    *,
    low_max: Optional[float] = None,
    mid_max: Optional[float] = None,
) -> str:
    lo = float(config.category_thresholds.get("low_max", 30) if low_max is None else low_max)
    mid = float(config.category_thresholds.get("mid_max", 60) if mid_max is None else mid_max)
    if risk_percent <= lo:
        return LOW
    if risk_percent <= mid:
        return MID
    return HIGH
