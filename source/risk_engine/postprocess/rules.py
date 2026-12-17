"""Phase C operational rules: EWMA smoothing and high-risk confirmation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from source.risk_engine.categorize.categories import HIGH, MID, categorize
from source.risk_engine.domain.types import ModelConfig, RiskResult


@dataclass(frozen=True)
class PriorRisk:
    """Prior snapshot state for one student (most recent week first in recent_risks)."""

    prev_risk_percent: float | None = None
    # risk_percent for weeks strictly before current, newest first
    recent_risks: tuple[float, ...] = ()


def ewma_risk(current: float, previous: float | None, alpha: float) -> float:
    """Standard EWMA: α·current + (1−α)·previous; no history → current."""
    if previous is None:
        return float(current)
    a = max(0.0, min(1.0, float(alpha)))
    return a * float(current) + (1.0 - a) * float(previous)


def factors_confirm_high(contributions: Mapping[str, float], *, min_factors: int, min_pp: float) -> bool:
    """True if ≥ min_factors factors each contribute at least min_pp percentage points."""
    strong = sum(1 for v in contributions.values() if float(v) >= min_pp)
    return strong >= min_factors


def weeks_confirm_high(
    smoothed_risk: float,
    prior: PriorRisk,
    config: ModelConfig,
    *,
    confirmation_weeks: int,
    mid_max: float | None = None,
) -> bool:
    """
    High signal must hold for confirmation_weeks consecutive weeks (incl. current).
    Prior weeks counted if their stored risk_percent already exceeds mid_max.
    """
    cut = float(
        config.category_thresholds.get("mid_max", 60) if mid_max is None else mid_max
    )
    need_prior = max(0, int(confirmation_weeks) - 1)
    if need_prior <= 0:
        return smoothed_risk > cut
    if smoothed_risk <= cut:
        return False
    priors = prior.recent_risks[:need_prior]
    if len(priors) < need_prior:
        return False
    return all(r > cut for r in priors)


def confirm_risk_group(
    provisional_group: str,
    smoothed_risk: float,
    contributions: Mapping[str, float],
    prior: PriorRisk,
    config: ModelConfig,
    *,
    mid_max: float | None = None,
) -> str:
    """
    Promote to HIGH only if confirmed by consecutive weeks OR by ≥2 strong factors.
    Otherwise demote provisional HIGH → MID.
    """
    if provisional_group != HIGH:
        return provisional_group

    weeks = int(config.params.get("confirmation_weeks", 2))
    min_factors = int(config.params.get("confirmation_min_factors", 2))
    min_pp = float(config.params.get("confirmation_factor_pp", 15.0))

    by_weeks = weeks_confirm_high(
        smoothed_risk,
        prior,
        config,
        confirmation_weeks=weeks,
        mid_max=mid_max,
    )
    by_factors = factors_confirm_high(contributions, min_factors=min_factors, min_pp=min_pp)
    if by_weeks or by_factors:
        return HIGH
    return MID


def apply_postprocess(
    results: Sequence[RiskResult],
    config: ModelConfig,
    history: Mapping[str, PriorRisk] | None = None,
) -> list[RiskResult]:
    """Apply EWMA then confirmation; returns new RiskResult list."""
    alpha = float(config.params.get("ewma_alpha", 0.35))
    hist = history or {}
    out: list[RiskResult] = []
    for r in results:
        prior = hist.get(str(r.student_id_lk).strip(), PriorRisk())
        smoothed = ewma_risk(r.risk_percent, prior.prev_risk_percent, alpha)
        provisional = categorize(
            smoothed,
            config,
            low_max=r.category_low_max,
            mid_max=r.category_mid_max,
        )
        group = confirm_risk_group(
            provisional,
            smoothed,
            r.factor_contributions,
            prior,
            config,
            mid_max=r.category_mid_max,
        )
        out.append(replace(r, risk_percent=round(smoothed, 4), risk_group=group))
    return out
