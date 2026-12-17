from __future__ import annotations

import math
import re
from typing import Mapping, Optional

import numpy as np

from source.risk_engine.cohort.fallback import cohort_fallback_chain
from source.risk_engine.domain.types import CohortKey, CohortNorms, ModelConfig

# Pure numeric tokens (course / dept codes like 3, 3.0, 17) → "3.0" / "17.0"
# so operational int course and hist float course share one key.
_NUMERIC_TOKEN = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def canon_cohort_token(value: object) -> str:
    """Normalize a cohort key part for stable matching across roster sources."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value}.0"
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        if value.is_integer():
            return f"{int(value)}.0"
        return str(value)
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "null", "<na>"}:
        return ""
    if _NUMERIC_TOKEN.fullmatch(text):
        f = float(text)
        if f.is_integer():
            return f"{int(f)}.0"
        return str(f)
    return text


def build_cohort_key(
    *,
    education_form: object,
    faculty: object,
    department_code: object,
    specialty_code: object,
    course: object,
) -> CohortKey:
    return CohortKey(
        education_form=canon_cohort_token(education_form),
        faculty=canon_cohort_token(faculty),
        department_code=canon_cohort_token(department_code),
        specialty_code=canon_cohort_token(specialty_code),
        course=canon_cohort_token(course),
    )


def clip_tau(value: float, metric: str, config: ModelConfig) -> float:
    clip = (config.expert_tau_clip or {}).get(metric) or {}
    lo = float(clip.get("min", 0.0))
    hi = float(clip.get("max", 1.0))
    return min(max(float(value), lo), hi)


def tau_from_values(values: np.ndarray, lam: float) -> Optional[float]:
    """τ = Q50 − λ·IQR; None if fewer than 2 finite points."""
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 2:
        return None
    q50 = float(np.median(arr))
    q25 = float(np.percentile(arr, 25))
    q75 = float(np.percentile(arr, 75))
    return q50 - float(lam) * (q75 - q25)


def grade_moments(values: np.ndarray) -> tuple[Optional[float], Optional[float]]:
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 2:
        return None, None
    mu = float(np.mean(arr))
    sigma = float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0
    if sigma < 1e-6:
        sigma = 1e-6
    return mu, sigma


def expert_norms(config: ModelConfig) -> CohortNorms:
    params = config.params
    tau_att = float(params.get("expert_tau_att", 0.75))
    tau_lms = float(params.get("expert_tau_lms", 0.50))
    tau_att = clip_tau(tau_att, "att", config)
    tau_lms = clip_tau(tau_lms, "lms", config)
    return CohortNorms(
        tau_att=tau_att,
        tau_lms=tau_lms,
        grade_mu=float(params.get("expert_grade_mu", 4.0)),
        grade_sigma=float(params.get("expert_grade_sigma", 0.8)),
        cohort_level="expert",
        n_students=0,
    )


def resolve_norms_for_cohort(
    cohort: CohortKey,
    config: ModelConfig,
    *,
    calibrated: Mapping[str, CohortNorms] | None = None,
) -> tuple[CohortNorms, str]:
    """Lookup calibrated norms with cohort fallback; else expert defaults."""
    n_min = int(config.params.get("n_min_cohort", 30))
    if calibrated:
        for level, key in cohort_fallback_chain(cohort):
            hit = calibrated.get(key.as_key())
            if hit is None:
                continue
            if hit.n_students and hit.n_students < n_min and level != "faculty_course":
                # Prefer coarser level if this bucket is thin; still allow faculty_course.
                continue
            return hit, hit.cohort_level or level
        # Last chance: accept any hit even if thin
        for level, key in cohort_fallback_chain(cohort):
            hit = calibrated.get(key.as_key())
            if hit is not None:
                return hit, hit.cohort_level or level
    norms = expert_norms(config)
    return norms, norms.cohort_level
