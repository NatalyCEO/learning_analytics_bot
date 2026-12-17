"""Скоринг одного среза: факторы, агрегация, категория, EWMA и подтверждение."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping, Sequence

from source.risk_engine.aggregate import get_aggregator
from source.risk_engine.categorize import categorize
from source.risk_engine.categorize.cohort_thresholds import (
    global_cuts,
    index_risks_by_cohort_keys,
    resolve_cohort_cuts,
)
from source.risk_engine.cohort import resolve_norms_for_cohort
from source.risk_engine.domain.types import FeatureRow, ModelConfig, RiskResult
from source.risk_engine.factors import get_factor
from source.risk_engine.postprocess.rules import PriorRisk, apply_postprocess


def score_features(
    features: Sequence[FeatureRow],
    config: ModelConfig,
    *,
    calibrated: Mapping[str, object] | None = None,
    history: Mapping[str, PriorRisk] | None = None,
    apply_ops: bool = True,
    verbose: bool = False,
) -> list[RiskResult]:
    aggregator = get_aggregator(config.aggregator)
    now = datetime.now(timezone.utc)
    use_cohort_cat = bool(config.params.get("use_cohort_category_thresholds", False))
    level_counts: dict[str, int] = {}
    drafts: list[tuple] = []
    for feat in features:
        norms, level = resolve_norms_for_cohort(feat.cohort, config, calibrated=calibrated)  # type: ignore[arg-type]
        level_counts[level] = level_counts.get(level, 0) + 1
        factor_values = []
        for fc in config.factors:
            factor = get_factor(fc.name)
            fv = factor.compute(feat, norms, config)
            if fv.cap is None:
                fv.cap = fc.cap
            factor_values.append(fv)
        risk_raw, contributions, main = aggregator.aggregate(factor_values, config)
        drafts.append((feat, level, risk_raw, contributions, main, factor_values))

    risks_by_key = (
        index_risks_by_cohort_keys([(feat.cohort, risk) for feat, _, risk, _, _, _ in drafts])
        if use_cohort_cat
        else {}
    )

    results: list[RiskResult] = []
    for feat, level, risk_raw, contributions, main, _factor_values in drafts:
        if use_cohort_cat:
            cuts = resolve_cohort_cuts(
                cohort=feat.cohort, risks_by_key=risks_by_key, config=config
            )
        else:
            cuts = global_cuts(config)
        group = categorize(
            risk_raw, config, low_max=cuts.low_max, mid_max=cuts.mid_max
        )
        identity = {
            "last_name": feat.last_name,
            "first_name": feat.first_name,
            "course": feat.course,
            "faculty": feat.faculty,
            "group_code": feat.group_code,
        }
        results.append(
            RiskResult(
                student_id_lk=feat.student_id_lk,
                id_obucheniya_lk=feat.id_obucheniya_lk,
                week_start=feat.week_start,
                risk_percent=risk_raw,
                risk_group=group,
                risk_main_factor=main,
                factor_contributions=contributions,
                model_version=config.model_version,
                cohort_key=feat.cohort.as_key(),
                cohort_level_used=level,
                computed_at=now,
                attendance_percent=feat.attendance_percent,
                attendance_percent_week=feat.attendance_percent_week,
                activity_score=feat.activity_score,
                online_score=feat.online_score,
                category_low_max=cuts.low_max,
                category_mid_max=cuts.mid_max,
                identity=identity,
            )
        )
    if apply_ops:
        results = apply_postprocess(results, config, history)
    if verbose and level_counts:
        print(f"[risk] cohort levels used: {level_counts}", flush=True)
    return results
