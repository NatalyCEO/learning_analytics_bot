from __future__ import annotations

import math
from typing import Protocol

from source.risk_engine.domain.types import CohortNorms, FactorValue, FeatureRow, ModelConfig


def clip01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


class Factor(Protocol):
    name: str

    def compute(
        self,
        features: FeatureRow,
        norms: CohortNorms,
        config: ModelConfig,
    ) -> FactorValue: ...


class AttendanceFactor:
    name = "att"

    def compute(self, features: FeatureRow, norms: CohortNorms, config: ModelConfig) -> FactorValue:
        cap = config.cap_map().get(self.name)
        if features.A is None:
            return FactorValue(self.name, None, None, "Нет данных о посещаемости", cap)
        tau = max(norms.tau_att, 1e-6)
        f = clip01(1.0 - float(features.A) / tau)
        label = f"Низкая посещаемость ({float(features.A) * 100:.1f}% при норме {tau * 100:.0f}%)"
        return FactorValue(self.name, f, float(features.A), label if f > 0 else "Посещаемость в норме", cap)


class GradeFactor:
    name = "grade"

    def compute(self, features: FeatureRow, norms: CohortNorms, config: ModelConfig) -> FactorValue:
        cap = config.cap_map().get(self.name)
        if features.G_prev is None:
            return FactorValue(self.name, None, None, "Нет данных об успеваемости", cap)
        params = config.params
        z_crit = float(params.get("z_crit", -1.0))
        z_span = float(params.get("z_span", 2.0)) or 2.0
        sigma = max(float(norms.grade_sigma), 1e-6)
        z = (float(features.G_prev) - float(norms.grade_mu)) / sigma
        f = clip01((z_crit - z) / z_span)
        label = f"Низкий средний балл ({float(features.G_prev):.2f})"
        return FactorValue(self.name, f, float(features.G_prev), label if f > 0 else "Успеваемость в норме", cap)


class DebtFactor:
    name = "debt"

    def compute(self, features: FeatureRow, norms: CohortNorms, config: ModelConfig) -> FactorValue:
        del norms  # unused in v1 formula
        cap = config.cap_map().get(self.name)
        d = float(features.D or 0.0)
        o = float(features.O or 0.0)
        if features.D is None and features.O is None:
            return FactorValue(self.name, None, None, "Нет данных о задолженностях", cap)
        alpha = float(config.params.get("alpha", 0.35))
        beta = float(config.params.get("beta", 0.50))
        f = clip01(1.0 - math.exp(-alpha * d - beta * o))
        total = int(d + o)
        label = f"Академические долги ({total} шт.)" if total > 0 else "Нет задолженностей"
        return FactorValue(self.name, f, float(total), label, cap)


class LmsFactor:
    name = "lms"

    def compute(self, features: FeatureRow, norms: CohortNorms, config: ModelConfig) -> FactorValue:
        cap = config.cap_map().get(self.name)
        if features.LMS is None:
            return FactorValue(self.name, None, None, "Нет данных LMS", cap)
        tau = max(norms.tau_lms, 1e-6)
        f = clip01(1.0 - float(features.LMS) / tau)
        label = f"Низкая активность в LMS ({float(features.LMS) * 100:.0f}% от шкалы)"
        return FactorValue(self.name, f, float(features.LMS), label if f > 0 else "LMS-активность в норме", cap)
