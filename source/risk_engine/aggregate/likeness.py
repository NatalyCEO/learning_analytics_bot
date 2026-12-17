"""Likeness aggregator: risk ≈ 100 * P(negative | factor trajectory).

Frozen logistic regression over standardized factor f-values (att, grade, debt, lms).
Coefficients live in ModelConfig.params (written by calibrate-likeness).
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from source.risk_engine.domain.types import FactorValue, ModelConfig

FACTOR_ORDER = ("att", "grade", "debt", "lms")


def _sigmoid(z: float) -> float:
    if z >= 0:
        ez = math.exp(-z)
        return 1.0 / (1.0 + ez)
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _likeness_params(config: ModelConfig) -> tuple[float, dict[str, float], dict[str, float], dict[str, float]]:
    intercept = float(config.params.get("likeness_intercept", 0.0))
    coef = {k: float(v) for k, v in dict(config.params.get("likeness_coef") or {}).items()}
    mean = {k: float(v) for k, v in dict(config.params.get("likeness_mean") or {}).items()}
    scale = {k: float(v) for k, v in dict(config.params.get("likeness_scale") or {}).items()}
    return intercept, coef, mean, scale


class LikenessAggregator:
    """risk_percent = 100 * sigmoid(intercept + sum coef_k * z_k), z=(f-mean)/scale."""

    def aggregate(
        self,
        factor_values: Sequence[FactorValue],
        config: ModelConfig,
    ) -> tuple[float, dict[str, float], str]:
        intercept, coef, mean, scale = _likeness_params(config)
        if not coef:
            raise ValueError(
                "likeness_logreg aggregator requires params.likeness_coef "
                "(run: python -m risk_engine calibrate-likeness)"
            )

        present = [fv for fv in factor_values if fv.f is not None and fv.name in coef]
        # Missing factors: raw 0.0 — same as calibrate_likeness training matrix
        by_name = {fv.name: float(fv.f) for fv in present}
        labels = {fv.name: fv.explain_label for fv in factor_values if fv.explain_label}

        logit = intercept
        term: dict[str, float] = {}
        for name in FACTOR_ORDER:
            if name not in coef:
                continue
            raw = by_name.get(name, 0.0)
            s = scale.get(name, 1.0) or 1.0
            z = (raw - mean.get(name, 0.0)) / s
            t = coef[name] * z
            term[name] = t
            logit += t

        p = _sigmoid(logit)
        risk = max(0.0, min(100.0, 100.0 * p))

        # Contributions: positive push toward higher logit, scaled to risk pp
        pos = {k: v for k, v in term.items() if v > 0 and k in by_name}
        contributions: dict[str, float] = {}
        pos_sum = sum(pos.values())
        if pos_sum > 0 and risk > 0:
            for k, v in pos.items():
                contributions[k] = round(risk * (v / pos_sum), 4)
        elif by_name:
            # fallback: equal split among present
            share = round(risk / len(by_name), 4)
            contributions = {k: share for k in by_name}

        if contributions:
            top = max(contributions, key=contributions.get)
            main = labels.get(top) or top
        else:
            main = "Нет значимых факторов риска"

        low_max = float(config.category_thresholds.get("low_max", 30))
        if risk <= low_max and (not contributions or all(c <= 0 for c in contributions.values())):
            main = "Нет значимых факторов риска"

        return round(risk, 2), contributions, main


def predict_proba_batch(
    X: Sequence[Mapping[str, float]],
    config: ModelConfig,
) -> list[float]:
    """Helper for offline eval: list of dict factor_f → P(neg)."""
    intercept, coef, mean, scale = _likeness_params(config)
    out: list[float] = []
    for row in X:
        logit = intercept
        for name in FACTOR_ORDER:
            if name not in coef:
                continue
            raw = row.get(name)
            if raw is None:
                z = 0.0
            else:
                s = scale.get(name, 1.0) or 1.0
                z = (float(raw) - mean.get(name, 0.0)) / s
            logit += coef[name] * z
        out.append(_sigmoid(logit))
    return out
