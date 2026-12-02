"""PipelineSpec 1.1 quality section: versioned parsing, hash stability of 1.0 documents,
deterministic threshold validation, reserved ids, and the planner's policy resolution."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.pipelines.planner import PlannerInput, resolve_quality
from app.pipelines.prompts import PlanDraft
from app.pipelines.spec import PipelineSpec, PolicyReference, Quality, QualityPolicy
from app.pipelines.validation import DatasetSnapshot

BASE: dict[str, Any] = {
    "metadata": {"name": "abc", "source_requirement": "r", "generated_by": "llm"},
    "source": {"type": "csv", "dataset_id": "d"},
    "schema": {"columns": [{"name": "a", "type": "string", "nullable": True}]},
    "steps": [{"id": "t", "op": "trim_whitespace", "params": {"columns": ["a"]}}],
    "output": {"type": "managed_dataset", "dataset_name": "o"},
}


def test_missing_version_means_legacy_1_0_and_hash_is_unchanged() -> None:
    spec = PipelineSpec.model_validate(BASE)
    assert spec.spec_version == "1.0"
    assert isinstance(spec.quality, Quality)
    assert spec.quality.max_rejected_ratio == 0.05
    stored = spec.model_dump(mode="json", by_alias=True)
    canonical = json.dumps(stored, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert stored["quality"] == {"max_rejected_ratio": 0.05, "rejected_rows_output": True}
    assert spec.content_hash() == hashlib.sha256(canonical.encode()).hexdigest()
    assert PipelineSpec.model_validate(stored).content_hash() == spec.content_hash()


def test_1_1_defaults_to_reject_and_continue() -> None:
    spec = PipelineSpec.model_validate({**BASE, "spec_version": "1.1"})
    assert isinstance(spec.quality, QualityPolicy)
    assert spec.quality.failure_policy == "reject_and_continue"
    partial = PipelineSpec.model_validate(
        {**BASE, "spec_version": "1.1", "quality": {"rejected_rows_output": False}}
    )
    assert isinstance(partial.quality, QualityPolicy)
    assert not partial.quality.rejected_rows_output


@pytest.mark.parametrize(
    ("version", "quality"),
    [
        ("1.1", {"max_rejected_ratio": 0.1}),
        ("1.0", {"failure_policy": "strict"}),
        ("1.1", {"failure_policy": "reject_and_warn"}),
        ("1.1", {"failure_policy": "reject_and_warn", "rejection_threshold_percent": 0.125}),
        ("1.1", {"failure_policy": "strict", "rejection_threshold_percent": 1}),
        (
            "1.1",
            {
                "failure_policy": "reject_and_fail_above_threshold",
                "rejection_threshold_percent": 101,
            },
        ),
        (
            "1.1",
            {
                "failure_policy": "reject_and_fail_above_threshold",
                "rejection_threshold_percent": "5%",
            },
        ),
    ],
)
def test_version_and_threshold_rules(version: str, quality: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate({**BASE, "spec_version": version, "quality": quality})


@pytest.mark.parametrize(
    ("pct", "bp"), [(0, 0), (0.01, 1), (0.29, 29), (2.5, 250), (5, 500), (100, 10000)]
)
def test_basis_points_are_exact(pct: float, bp: int) -> None:
    q = QualityPolicy(failure_policy="reject_and_warn", rejection_threshold_percent=pct)
    assert q.threshold_basis_points == bp


def test_quality_step_id_is_reserved_in_1_1_only() -> None:
    steps = [{"id": "quality", "op": "trim_whitespace", "params": {"columns": ["a"]}}]
    PipelineSpec.model_validate({**BASE, "steps": steps})  # historical 1.0 stays valid
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate({**BASE, "spec_version": "1.1", "steps": steps})


def _input(**kw: Any) -> PlannerInput:
    snap = DatasetSnapshot("d", "x", (("a", "string", True),), 10, "fp")
    return PlannerInput(
        requirement="r",
        snapshot=snap,
        profile={},
        workspace_id=None,  # type: ignore[arg-type]
        document_ids=None,
        use_policies=False,
        **kw,
    )


def _ref(steps: list[str]) -> PolicyReference:
    return PolicyReference(
        source_id="P1",
        origin="provided",
        document_name="n",
        excerpt="e",
        requirement="r",
        applied_in_steps=steps,
    )


def test_resolution_order_and_floors() -> None:
    draft = PlanDraft(status="plan")
    q, findings, note = resolve_quality(_input(), draft, [])
    assert isinstance(q, QualityPolicy)
    assert q.failure_policy == "reject_and_continue"
    assert "default for new pipelines" in note
    assert not findings
    warn = QualityPolicy(failure_policy="reject_and_warn", rejection_threshold_percent=5)
    q, _, note = resolve_quality(_input(failure_policy=warn), draft, [])
    assert q == warn
    assert "your selection" in note
    legacy = {**BASE, "quality": {"max_rejected_ratio": 0.2, "rejected_rows_output": True}}
    q, _, _ = resolve_quality(_input(previous_spec=legacy), draft, [])
    assert q == Quality(max_rejected_ratio=0.2)  # kept exactly, not migrated
    strict = QualityPolicy(failure_policy="strict")
    backed = PlanDraft(status="plan", quality=strict)
    q, findings, _ = resolve_quality(_input(failure_policy=warn), backed, [_ref(["quality"])])
    assert q == strict
    assert findings[0].code == "failure_policy_kept_stricter"
    q, findings, _ = resolve_quality(_input(failure_policy=warn), backed, [_ref(["t"])])
    assert q == warn
    assert findings[0].code == "failure_policy_not_policy_backed"
    q, _, _ = resolve_quality(_input(failure_policy=warn, quality_floor=strict), draft, [])
    assert q == strict
