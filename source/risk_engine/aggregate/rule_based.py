from __future__ import annotations

from typing import Optional, Protocol, Sequence

from source.risk_engine.aggregate.likeness import LikenessAggregator
from source.risk_engine.domain.types import FactorValue, ModelConfig


class Aggregator(Protocol):
    def aggregate(
        self,
        factor_values: Sequence[FactorValue],
        config: ModelConfig,
    ) -> tuple[float, dict[str, float], str]:
        """Return risk_percent, contributions (pp), main_factor_label."""
        ...


class RuleBasedAggregator:
    """R = 100 * sum(w_k * f_k) with renormalization over present factors and caps."""

    def aggregate(
        self,
        factor_values: Sequence[FactorValue],
        config: ModelConfig,
    ) -> tuple[float, dict[str, float], str]:
        weights = config.weight_map()
        present = [fv for fv in factor_values if fv.f is not None]
        if not present:
            return 0.0, {}, "Нет значимых факторов риска"

        weight_sum = sum(weights.get(fv.name, 0.0) for fv in present)
        if weight_sum <= 0:
            return 0.0, {}, "Нет значимых факторов риска"

        contributions: dict[str, float] = {}
        weighted_sum = 0.0
        for fv in present:
            w = weights.get(fv.name, 0.0) / weight_sum
            raw_share = w * float(fv.f)
            cap = fv.cap if fv.cap is not None else config.cap_map().get(fv.name)
            if cap is not None:
                raw_share = min(raw_share, float(cap))
            contributions[fv.name] = round(100.0 * raw_share, 4)
            weighted_sum += raw_share

        risk = max(0.0, min(100.0, 100.0 * weighted_sum))
        # main factor by contribution
        labels = {fv.name: fv.explain_label for fv in present}
        top_name = max(contributions, key=contributions.get)
        main = labels.get(top_name) or top_name
        if risk <= float(config.category_thresholds.get("low_max", 30)):
            if all(c <= 0 for c in contributions.values()):
                main = "Нет значимых факторов риска"
        return round(risk, 2), contributions, main


class MlAggregator:
    """Stub for future ML path — same output contract as rule-based."""

    def aggregate(
        self,
        factor_values: Sequence[FactorValue],
        config: ModelConfig,
    ) -> tuple[float, dict[str, float], str]:
        raise NotImplementedError("MlAggregator is not enabled; use rule_based or likeness_logreg")


def get_aggregator(name: str) -> Aggregator:
    if name in {"rule_based", "rule-based", "rb"}:
        return RuleBasedAggregator()
    if name in {"likeness_logreg", "likeness", "logreg"}:
        return LikenessAggregator()
    if name in {"ml", "ml_aggregator"}:
        return MlAggregator()
    raise KeyError(f"Unknown aggregator: {name}")
