"""Pipeline-level data quality and failure policy semantics (spec v1.1, legacy v1.0).

Two separate concepts (docs/pipeline-specification.md §Data quality and failure policy):

* Row-level validation is decided by the steps: ``on_failure`` / ``on_error`` say whether a
  violating record is rejected (removed from the flow and written to the rejected output), set
  to null (casts) or stops the run (``fail_pipeline``). An invalid record is never kept because
  of a pipeline-level setting.
* The pipeline-level failure policy only decides whether the run as a whole succeeds, succeeds
  with a machine-readable warning, or fails, from the number of distinct rejected input records.

Precedence: (1) an operation-level ``fail_pipeline`` always stops the run at that step, under
every pipeline policy; (2) the pipeline policy is evaluated once, after all steps and before any
output is written; (3) a policy-backed failure policy (a policy reference applied to
``quality``) is a floor: a more permissive selection never replaces it (``stricter``).

Thresholds use exact integer arithmetic in basis points (0.01 %): the threshold is exceeded when
``rejected * 10000 > rows_read * basis_points``. The largest permitted rejected count is
``floor(rows_read * basis_points / 10000)``. The same formula is used by the API, the UI and every
compiled runtime, so boundaries agree everywhere (no floating point).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.pipelines.spec import (
    QUALITY_POLICY_REF,
    THRESHOLD_MODES,
    PipelineSpec,
    Quality,
    QualityPolicy,
)

BASIS = 10_000  # basis points per 100 %
LEGACY_MODE = "legacy_max_ratio"
LABELS = {
    "reject_and_continue": "Reject and continue",
    "reject_and_warn": "Reject and warn",
    "reject_and_fail_above_threshold": "Reject and fail above threshold",
    "strict": "Strict validation",
    LEGACY_MODE: "Fail above rejected-row ratio (spec 1.0)",
}


def rejection_limit(rows_read: int, basis_points: int) -> int:
    """The largest rejected-record count that does not exceed the threshold (rounded down: a
    fractional allowance never permits an extra record)."""
    return (rows_read * basis_points) // BASIS


def legacy_rejection_limit(rows_read: int, max_ratio: float) -> int:
    """Spec 1.0: the largest rejected count the runtimes accept. They fail when
    ``rejected / total > max_ratio`` (float division), so this mirrors that exact comparison
    instead of re-deriving it in basis points."""
    if rows_read <= 0:
        return 0
    limit = min(rows_read, max(0, math.floor(max_ratio * rows_read)))
    while limit < rows_read and (limit + 1) / rows_read <= max_ratio:
        limit += 1
    while limit > 0 and limit / rows_read > max_ratio:
        limit -= 1
    return limit


def legacy_basis_points(max_ratio: float) -> int | None:
    """The ratio as basis points when it is exactly representable (0.05 -> 500), else None."""
    bp = round(max_ratio * BASIS)
    return bp if abs(bp / BASIS - max_ratio) < 1e-12 else None


def threshold_exceeded(rejected: int, rows_read: int, basis_points: int) -> bool:
    return rejected * BASIS > rows_read * basis_points


def percent_text(basis_points: int) -> str:
    """Basis points as a percent string without float artefacts (525 -> '5.25', 500 -> '5')."""
    whole, frac = divmod(basis_points, 100)
    return f"{whole}.{frac:02d}".rstrip("0").rstrip(".") if frac else str(whole)


@dataclass(frozen=True)
class EffectivePolicy:
    mode: str
    basis_points: int | None = None
    legacy_ratio: float | None = None

    def runtime_literal(self) -> dict[str, Any]:
        """The policy as embedded (as a literal) in generated code."""
        if self.mode == LEGACY_MODE:
            return {"mode": LEGACY_MODE, "max_ratio": float(self.legacy_ratio or 0.0)}
        literal: dict[str, Any] = {"mode": self.mode}
        if self.basis_points is not None:
            literal["threshold_basis_points"] = self.basis_points
            literal["threshold_percent"] = percent_text(self.basis_points)
        return literal

    @property
    def rank(self) -> tuple[int, float]:
        """Strictness order: strict > fail (lower threshold stricter) > warn > continue."""
        if self.mode == "strict":
            return (3, 0.0)
        if self.mode == LEGACY_MODE:
            return (2, -float(self.legacy_ratio or 0.0) * BASIS)
        if self.mode == "reject_and_fail_above_threshold":
            return (2, -float(self.basis_points or 0))
        if self.mode == "reject_and_warn":
            return (1, -float(self.basis_points or 0))
        return (0, 0.0)


def effective(quality: Quality | QualityPolicy) -> EffectivePolicy:
    if isinstance(quality, Quality):
        return EffectivePolicy(LEGACY_MODE, legacy_ratio=quality.max_rejected_ratio)
    return EffectivePolicy(quality.failure_policy, basis_points=quality.threshold_basis_points)


def at_least_as_strict(new: Quality | QualityPolicy, floor: Quality | QualityPolicy) -> bool:
    return effective(new).rank >= effective(floor).rank


def stricter(
    a: Quality | QualityPolicy, b: Quality | QualityPolicy | None
) -> Quality | QualityPolicy:
    """The stricter of two policies (``a`` on a tie)."""
    if b is None or at_least_as_strict(a, b):
        return a
    return b


def policy_backed(spec: PipelineSpec) -> bool:
    """True when a policy reference backs the pipeline-level failure policy."""
    return any(QUALITY_POLICY_REF in r.applied_in_steps for r in spec.policy_references)


def describe(quality: Quality | QualityPolicy) -> str:
    policy = effective(quality)
    if policy.mode == LEGACY_MODE:
        ratio = float(policy.legacy_ratio or 0.0)
        return f"{LABELS[LEGACY_MODE]}: fails when more than {ratio:.2%} of rows are rejected"
    if policy.mode in THRESHOLD_MODES and policy.basis_points is not None:
        return f"{LABELS[policy.mode]} ({percent_text(policy.basis_points)}%)"
    return LABELS[policy.mode]


def summary(quality: Quality | QualityPolicy, rows: int | None) -> dict[str, Any]:
    """Configured behaviour for a known (profiled) row count; never an estimate of invalid
    rows. ``rows`` None: schema-only / unknown input, counts are decided at runtime."""
    policy = effective(quality)
    out: dict[str, Any] = {
        "mode": policy.mode,
        "label": LABELS[policy.mode],
        "threshold_basis_points": policy.basis_points,
        "rows_basis": rows,
        "rejection_limit": None,
        "triggered_at": None,
    }
    if policy.mode == LEGACY_MODE:
        # Spec 1.0 records a ratio, not basis points: show it, and compute the counts with the
        # legacy runtime comparison (never applies to spec 1.1 policies).
        ratio = float(policy.legacy_ratio or 0.0)
        out["threshold_basis_points"] = legacy_basis_points(ratio)
        out["threshold_ratio"] = ratio
        if rows is not None:
            limit = legacy_rejection_limit(rows, ratio)
            out["rejection_limit"] = limit
            out["triggered_at"] = limit + 1 if limit < rows else None
        return out
    if policy.basis_points is not None and rows is not None:
        limit = rejection_limit(rows, policy.basis_points)
        out["rejection_limit"] = limit
        out["triggered_at"] = limit + 1 if limit < rows else None  # None: cannot be exceeded
    return out
