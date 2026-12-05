"""Date detection on text columns: clean, partially invalid, mixed, ambiguous and non-date text."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.intelligence.analysis import _date_profile
from app.intelligence.models import IntelligenceReport
from app.intelligence.recommend import build_set
from evals.data_intelligence import analyse
from evals.intelligence_datasets import Synthetic

N = 200


def _dates(n: int) -> list[str]:
    start = date(2023, 1, 1)
    return [(start + timedelta(days=i % 365)).isoformat() for i in range(n)]


def _report(tmp_path: Path, column: str, values: list[Any]) -> IntelligenceReport:
    rows = [{"row_id": i, column: v, "amount": i % 50} for i, v in enumerate(values)]
    ds = Synthetic(
        name="dates", rows=rows, types={"row_id": "integer", column: "string", "amount": "integer"}
    )
    report, _, _ = analyse(ds, tmp_path)
    return report


def test_clean_iso_dates_keep_the_high_confidence_path(tmp_path: Path) -> None:
    report = _report(tmp_path, "event", _dates(N))
    f = report.finding("semantic:event")
    assert f is not None
    assert f.confidence == "high"
    assert f.details["unparseable"] == 0
    assert f.details["counts"]["valid"] == N
    assert "partial" not in f.details


def test_partially_invalid_dates_are_detected_with_exact_counts(tmp_path: Path) -> None:
    values: list[Any] = ["NOT_A_DATE"] * 30 + ["2023-02-30"] * 5 + _dates(N - 35)
    report = _report(tmp_path, "shipped", values)
    f = report.finding("semantic:shipped")
    assert f is not None
    assert f.details["partial"] is True
    assert f.details["unparseable"] == 35
    counts = f.details["counts"]
    assert counts == {
        "non_null": N,
        "valid": N - 35,
        "invalid_calendar": 5,
        "other_format": 0,
        "ambiguous": 0,
        "non_date": 30,
    }
    assert f.severity == "high"
    assert f.basis == "record_verified"
    # Neutral name: supported by values alone, so confidence follows the valid share (82.5%).
    assert f.confidence == "medium"
    assert "35 of 200" in f.title
    # Invalid values are counted, never shown.
    assert "NOT_A_DATE" not in f.model_dump_json()


def test_partial_dates_offer_user_controlled_actions(tmp_path: Path) -> None:
    values: list[Any] = ["n/a-value"] * 20 + _dates(N - 20)
    report = _report(tmp_path, "order_date", values)
    rec = next(
        r
        for r in build_set(report, "", "sales_analysis", None).recommendations
        if r.id == "rec_cast_order_date"
    )
    values_offered = {o.value for o in rec.options}
    assert {"accept", "alt_set_null", "reject"} <= values_offered
    accept = next(o for o in rec.options if o.value == "accept")
    assert accept.effect is not None
    assert accept.effect.steps[0]["params"]["on_error"] == "reject_row"
    assert rec.information_loss == "20 analysed row(s) would be rejected."


def test_name_is_supporting_evidence_only(tmp_path: Path) -> None:
    """60% valid: a date-like name raises confidence, but a neutral name is still detected."""
    values: list[Any] = ["unknown"] * 80 + _dates(N - 80)
    named = _report(tmp_path, "created_date", values).finding("semantic:created_date")
    neutral = _report(tmp_path, "field_x", values).finding("semantic:field_x")
    assert named is not None
    assert neutral is not None
    assert named.confidence == "medium"
    assert neutral.confidence == "low"


def test_mostly_invalid_text_is_not_a_date_column(tmp_path: Path) -> None:
    values: list[Any] = ["alpha", "beta", "gamma", "delta"] * 45 + _dates(20)
    report = _report(tmp_path, "event_date", values)
    assert report.finding("semantic:event_date") is None
    assert report.finding("non_iso_dates:event_date") is None


def test_categories_and_numeric_identifiers_are_not_dates(tmp_path: Path) -> None:
    cats = _report(tmp_path, "segment", ["North", "South", "East", "West"] * (N // 4))
    assert cats.finding("semantic:segment") is None
    ids = _report(tmp_path, "date_code", [str(20230101 + i) for i in range(N)])
    assert ids.finding("semantic:date_code") is None
    assert ids.finding("non_iso_dates:date_code") is None


def test_mixed_formats_are_reported_as_unsupported_not_castable(tmp_path: Path) -> None:
    values: list[Any] = ["25/12/2023"] * 60 + ["03/04/2023"] * 60 + _dates(80)
    report = _report(tmp_path, "when", values)
    assert report.finding("semantic:when") is None  # only 40% ISO: never offered as a cast
    f = report.finding("non_iso_dates:when")
    assert f is not None
    assert f.details["counts"]["other_format"] == 120
    assert f.details["counts"]["ambiguous"] == 60
    assert "mixed formats" in f.title


def test_profile_counts_each_class() -> None:
    p = _date_profile(
        ["2023-01-05", "2023-01-05 10:00:00", "2023-13-01", "01/02/2023", "31/01/2023", "x"]
    )
    assert p["valid_iso"] == 2
    assert p["valid_ts"] == 1
    assert p["invalid_calendar"] == 1
    assert p["other_format"] == 2
    assert p["ambiguous"] == 1
    assert p["non_date"] == 1
