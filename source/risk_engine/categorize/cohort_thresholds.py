"""Per-cohort category thresholds (low_max / mid_max) from within-week risk quantiles."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from source.risk_engine.cohort.fallback import cohort_fallback_chain
from source.risk_engine.domain.types import CohortKey, ModelConfig


@dataclass(frozen=True)
class CategoryCuts:
    low_max: float
    mid_max: float
    cohort_key: str
    level: str
    n: int


def suggest_cuts_from_risks(
    risks: Sequence[float],
    *,
    mid_q: float = 0.55,
    high_q: float = 0.75,
) -> tuple[float, float]:
    """Same recipe as calibrate-likeness: HIGH ≈ top (1-high_q), MID above mid_q."""
    arr = np.asarray([float(x) for x in risks if x is not None], dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return 30.0, 60.0
    if arr.size == 1:
        v = float(arr[0])
        return v, v
    high_cut = float(np.quantile(arr, high_q))
    mid_cut = float(np.quantile(arr, mid_q))
    mid_max = round(high_cut, 1)
    low_max = round(mid_cut, 1)
    if low_max >= mid_max:
        low_max = max(0.0, mid_max - 5.0)
    return low_max, mid_max


def global_cuts(config: ModelConfig) -> CategoryCuts:
    return CategoryCuts(
        low_max=float(config.category_thresholds.get("low_max", 30)),
        mid_max=float(config.category_thresholds.get("mid_max", 60)),
        cohort_key="__GLOBAL__",
        level="global",
        n=0,
    )


def resolve_cohort_cuts(
    *,
    cohort: CohortKey,
    risks_by_key: Mapping[str, list[float]],
    config: ModelConfig,
) -> CategoryCuts:
    """Pick quantile cuts from finest cohort bucket with enough peers; else global YAML."""
    n_min = int(config.params.get("n_min_cohort", 30))
    mid_q = float(config.params.get("cohort_cat_mid_quantile", 0.55))
    high_q = float(config.params.get("cohort_cat_high_quantile", 0.75))
    fallback = global_cuts(config)

    for level, key in cohort_fallback_chain(cohort):
        k = key.as_key()
        vals = risks_by_key.get(k) or []
        if len(vals) < n_min and level != "faculty_course":
            continue
        if len(vals) < 2:
            continue
        low_max, mid_max = suggest_cuts_from_risks(vals, mid_q=mid_q, high_q=high_q)
        return CategoryCuts(
            low_max=low_max,
            mid_max=mid_max,
            cohort_key=k,
            level=level,
            n=len(vals),
        )
    return fallback


def index_risks_by_cohort_keys(
    items: Sequence[tuple[CohortKey, float]],
) -> dict[str, list[float]]:
    """Index risk scores under every fallback key for each student cohort."""
    out: dict[str, list[float]] = defaultdict(list)
    for cohort, risk in items:
        for _level, key in cohort_fallback_chain(cohort):
            out[key.as_key()].append(float(risk))
    return dict(out)
