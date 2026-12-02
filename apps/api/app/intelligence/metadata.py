"""Schema-only observations (Milestone 4.1, privacy-first mode).

No records exist, so nothing here is record-level evidence. Observations come from declared
types, nullability and aggregate statistics (``basis="metadata"``) or from column names alone
(``basis="name_heuristic"``, an unverified hypothesis). Every finding says so in its title,
coverage (``rows_analyzed=0``) and limitations.
"""

from __future__ import annotations

import re
from typing import Any

from app.intelligence.analysis import (
    CURRENCY_TOKENS,
    ID_TOKENS,
    PERCENT_TOKENS,
    QUANTITY_TOKENS,
    name_tokens,
)
from app.intelligence.models import (
    ColumnProfile,
    Coverage,
    DataFinding,
    Evidence,
    IntelligenceReport,
    Semantic,
)
from app.pipelines.validation import DatasetSnapshot

_DATE_NAME = re.compile(r"(date|time|_at$|_on$|timestamp|day)", re.I)
_UNVERIFIED = "Hypothesis from column names only: no records were inspected (schema-only source)."
_DECLARED = "From declared metadata only: no records were inspected (schema-only source)."


def analyze_metadata(snapshot: DatasetSnapshot, profile: dict[str, Any]) -> IntelligenceReport:
    stats: dict[str, dict[str, Any]] = profile.get("columns", {})
    names = {n.lower(): n for n, _, _ in snapshot.columns}
    rows = snapshot.row_count

    def coverage(kind: str) -> Coverage:
        return Coverage(method=kind, rows_total=rows, rows_analyzed=0, sampled=False)

    findings: list[DataFinding] = []
    profiles: list[ColumnProfile] = []
    for name, type_, _nullable in snapshot.columns:
        tokens = set(name_tokens(name))
        info = stats.get(name, {})
        semantic: Semantic | None = None
        if type_ == "string" and _DATE_NAME.search(name):
            semantic = "date_text"
            findings.append(
                DataFinding(
                    id=f"semantic:{name}",
                    kind="semantic_type",
                    title=f"{name} may hold dates stored as text (unverified)",
                    columns=[name],
                    basis="name_heuristic",
                    severity="low",
                    confidence="low",
                    coverage=coverage("names_only"),
                    limitations=[
                        _UNVERIFIED,
                        "The date format is unknown; casts parse ISO-8601 only.",
                    ],
                    suggested_action="Cast to date if the values are ISO dates.",
                    details={"semantic": "date_text"},
                )
            )
        elif tokens & ID_TOKENS:
            semantic = "identifier"
        elif type_ in {"integer", "float", "decimal"} and tokens & PERCENT_TOKENS:
            semantic = "percentage"
            lo, hi = info.get("min"), info.get("max")
            if isinstance(lo, int | float) and isinstance(hi, int | float):
                scale = 1 if lo >= 0 and hi <= 1 else (100 if lo >= 0 and hi <= 100 else None)
                if scale is not None:
                    findings.append(
                        DataFinding(
                            id=f"semantic:{name}",
                            kind="semantic_type",
                            title=f"{name} looks like a percentage (declared range {lo}-{hi})",
                            columns=[name],
                            basis="metadata",
                            severity="info",
                            confidence="low",
                            evidence=[
                                Evidence(label="declared min", value=lo),
                                Evidence(label="declared max", value=hi),
                            ],
                            coverage=coverage("metadata"),
                            limitations=[_DECLARED],
                            suggested_action=f"Optionally enforce the range 0-{scale}.",
                            details={"semantic": "percentage", "scale": scale},
                        )
                    )
        elif type_ in {"integer", "float", "decimal"} and tokens & (
            CURRENCY_TOKENS | QUANTITY_TOKENS
        ):
            semantic = "currency" if tokens & CURRENCY_TOKENS else "measure"
        distinct = info.get("distinct")
        null_pct = info.get("null_pct")
        if distinct == 1:
            findings.append(
                DataFinding(
                    id=f"constant:{name}",
                    kind="constant_column",
                    title=f"{name} is declared to have a single distinct value",
                    columns=[name],
                    basis="metadata",
                    severity="medium",
                    confidence="low",
                    evidence=[Evidence(label="declared distinct count", value=1)],
                    coverage=coverage("metadata"),
                    limitations=[_DECLARED],
                    suggested_action="Drop it if no consumer relies on the constant.",
                )
            )
        if isinstance(null_pct, int | float) and null_pct > 0:
            mostly = null_pct >= 95
            findings.append(
                DataFinding(
                    id=f"{'mostly_missing' if mostly else 'missing'}:{name}",
                    kind="mostly_missing" if mostly else "missing_values",
                    title=f"{name} is declared {null_pct:g}% missing",
                    columns=[name],
                    basis="metadata",
                    severity="high" if mostly else "low",
                    confidence="low",
                    evidence=[Evidence(label="declared missing (%)", value=null_pct)],
                    coverage=coverage("metadata"),
                    limitations=[_DECLARED],
                    suggested_action="Choose a missing-value strategy for the objective.",
                )
            )
        profiles.append(
            ColumnProfile(
                name=name,
                type=type_,
                semantic=semantic,
                semantic_basis="name_heuristic" if semantic else None,
                null_pct=null_pct if isinstance(null_pct, int | float) else None,
                distinct=distinct if isinstance(distinct, int) else None,
            )
        )
        parts = re.split(r"_and_|_&_| and |_by_|_x_|_with_", name, flags=re.I)
        if type_ == "string" and len(parts) >= 2 and all(p.lower() in names for p in parts):
            related = [names[p.lower()] for p in parts]
            findings.append(
                DataFinding(
                    id=f"derived:{name}",
                    kind="derived_composite",
                    title=f"{name} may combine {' and '.join(related)} (unverified)",
                    columns=[name],
                    related=related,
                    basis="name_heuristic",
                    severity="low",
                    confidence="low",
                    coverage=coverage("names_only"),
                    limitations=[
                        _UNVERIFIED,
                        "A combined name does not prove the values are derivable; check the "
                        "source before dropping it.",
                    ],
                    suggested_action=f"Drop {name} only if it is built from {', '.join(related)}.",
                    details={"parts": related},
                )
            )
    return IntelligenceReport(
        source_kind="schema",
        source_name=snapshot.name,
        schema_fingerprint=snapshot.fingerprint,
        rows_total=rows,
        rows_analyzed=0,
        sampled=False,
        sampling="No records: observations come from the declared schema and statistics only.",
        complete=True,
        columns=profiles,
        findings=findings,
    )
