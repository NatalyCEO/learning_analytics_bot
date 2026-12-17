from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Mapping, Optional


NA = "__NA__"


@dataclass(frozen=True)
class CohortKey:
    education_form: str
    faculty: str
    department_code: str
    specialty_code: str
    course: str

    def as_key(self) -> str:
        return "|".join(
            [
                _norm(self.education_form),
                _norm(self.faculty),
                _norm(self.department_code),
                _norm(self.specialty_code),
                _norm(self.course),
            ]
        )

    def drop_department(self) -> "CohortKey":
        return CohortKey(
            self.education_form,
            self.faculty,
            NA,
            self.specialty_code,
            self.course,
        )

    def drop_specialty(self) -> "CohortKey":
        return CohortKey(
            self.education_form,
            self.faculty,
            NA,
            NA,
            self.course,
        )

    def faculty_course(self) -> "CohortKey":
        return CohortKey(self.education_form, self.faculty, NA, NA, self.course)


def _norm(value: object) -> str:
    if value is None:
        return NA
    text = str(value).strip()
    return text if text and text.lower() not in {"nan", "none", "null"} else NA


@dataclass
class FeatureRow:
    student_id_lk: str
    id_obucheniya_lk: str
    week_start: date
    cohort: CohortKey
    # Raw metrics
    A: Optional[float] = None  # cumulative attendance share 0..1 (semester → week)
    G_prev: Optional[float] = None
    D: Optional[float] = None  # debts previous semester
    O: Optional[float] = None  # debts semester before that
    LMS: Optional[float] = None  # 0..1
    attendance_percent: Optional[float] = None  # cumulative % (risk / students / SIP)
    attendance_percent_week: Optional[float] = None  # this week only (snapshots)
    activity_score: Optional[float] = None
    online_score: Optional[float] = None
    # Identity / SIP fields
    last_name: Optional[str] = None
    first_name: Optional[str] = None
    patronymic: Optional[str] = None
    faculty: Optional[str] = None
    group_code: Optional[str] = None
    email: Optional[str] = None
    record_book: Optional[str] = None
    course: Optional[int] = None
    academic_year: Optional[str] = None
    education_period: Optional[str] = None
    funding_status: Optional[str] = None
    student_status: Optional[str] = None
    specialty_code: Optional[str] = None
    specialty: Optional[str] = None
    education_form: Optional[str] = None
    education_level: Optional[str] = None
    record_number_ld: Optional[str] = None
    education_code: Optional[str] = None
    citizenship: Optional[str] = None


@dataclass
class FactorValue:
    name: str
    f: Optional[float]
    raw: Optional[float] = None
    explain_label: str = ""
    cap: Optional[float] = None


@dataclass
class RiskResult:
    student_id_lk: str
    id_obucheniya_lk: str
    week_start: date
    risk_percent: float
    risk_group: str
    risk_main_factor: str
    factor_contributions: dict[str, float]
    model_version: str
    cohort_key: str
    cohort_level_used: str
    computed_at: datetime
    attendance_percent: Optional[float] = None  # cumulative %
    attendance_percent_week: Optional[float] = None  # week-only % → snapshots
    activity_score: Optional[float] = None
    online_score: Optional[float] = None
    # Optional per-cohort category cuts (when use_cohort_category_thresholds)
    category_low_max: Optional[float] = None
    category_mid_max: Optional[float] = None
    # identity passthrough for SIP
    identity: dict[str, Any] = field(default_factory=dict)

    def contributions_json(self) -> dict[str, float]:
        return dict(self.factor_contributions)


@dataclass(frozen=True)
class FactorConfig:
    name: str
    weight: float
    cap: Optional[float] = None


@dataclass(frozen=True)
class ModelConfig:
    model_version: str
    aggregator: str
    factors: tuple[FactorConfig, ...]
    params: Mapping[str, Any]
    category_thresholds: Mapping[str, float]
    expert_tau_clip: Mapping[str, Mapping[str, float]]
    education_form_filter: str = "очн"

    def weight_map(self) -> dict[str, float]:
        return {f.name: f.weight for f in self.factors}

    def cap_map(self) -> dict[str, Optional[float]]:
        return {f.name: f.cap for f in self.factors}

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_version": self.model_version,
            "aggregator": self.aggregator,
            "factors": [asdict(f) for f in self.factors],
            "params": dict(self.params),
            "category_thresholds": dict(self.category_thresholds),
            "expert_tau_clip": {k: dict(v) for k, v in self.expert_tau_clip.items()},
            "education_form_filter": self.education_form_filter,
        }


@dataclass
class CohortNorms:
    """Phase A: expert defaults; phase B fills from risk_cohort_norms."""

    tau_att: float
    tau_lms: float
    grade_mu: float
    grade_sigma: float
    cohort_level: str = "expert"
    n_students: int = 0
