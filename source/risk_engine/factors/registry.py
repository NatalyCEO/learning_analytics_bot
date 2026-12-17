from __future__ import annotations

from source.risk_engine.factors.base import AttendanceFactor, DebtFactor, Factor, GradeFactor, LmsFactor

_FACTORS: dict[str, Factor] = {
    AttendanceFactor.name: AttendanceFactor(),
    GradeFactor.name: GradeFactor(),
    DebtFactor.name: DebtFactor(),
    LmsFactor.name: LmsFactor(),
}


def get_factor(name: str) -> Factor:
    try:
        return _FACTORS[name]
    except KeyError as exc:
        raise KeyError(f"Unknown factor: {name}. Registered: {sorted(_FACTORS)}") from exc


def registered_factor_names() -> list[str]:
    return sorted(_FACTORS)


def register_factor(factor: Factor) -> None:
    """Extension point for new factors without changing aggregator code."""
    _FACTORS[factor.name] = factor
