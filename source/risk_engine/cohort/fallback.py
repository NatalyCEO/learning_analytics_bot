from __future__ import annotations

from typing import Iterable

from source.risk_engine.domain.types import CohortKey

# Ordered from finest to coarsest (then caller falls back to expert).
FALLBACK_LEVELS: tuple[str, ...] = (
    "full",
    "no_department",
    "no_specialty",
    "faculty_course",
)


def cohort_fallback_chain(cohort: CohortKey) -> list[tuple[str, CohortKey]]:
    return [
        ("full", cohort),
        ("no_department", cohort.drop_department()),
        ("no_specialty", cohort.drop_specialty()),
        ("faculty_course", cohort.faculty_course()),
    ]


def key_at_level(cohort: CohortKey, level: str) -> CohortKey:
    mapping = {
        "full": cohort,
        "no_department": cohort.drop_department(),
        "no_specialty": cohort.drop_specialty(),
        "faculty_course": cohort.faculty_course(),
    }
    if level not in mapping:
        raise KeyError(f"Unknown cohort level: {level}")
    return mapping[level]


def iter_levels() -> Iterable[str]:
    return FALLBACK_LEVELS
