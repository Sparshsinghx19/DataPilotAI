"""Objective-aware recommendations (Milestone 4.1). Deterministic: no model call.

Each recommendation cites the findings it rests on and inherits their evidence basis, so a
recommendation can never be stronger than its evidence. Rules that matter:

* correlation and outlier fences are statistical: they produce advisories, never deletions;
* every change that drops a column, removes/filters rows, imputes, changes a type or adds a
  business constraint has ``requires_approval`` and no preselected answer;
* actions PipelineSpec cannot express are marked ``supported=False`` with the reason, never
  approximated by another operation;
* the objective changes relevance, priority and sometimes the action itself (an identifier is a
  key for reporting but a leakage risk for ML features).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.intelligence.analysis import name_tokens
from app.intelligence.models import (
    Basis,
    Consequence,
    DataFinding,
    Effect,
    IntelligenceReport,
    Level,
    Objective,
    Recommendation,
    RecommendationOption,
    RecommendationSet,
)

_FORECAST = re.compile(r"\b(forecast\w*|time[- ]series|demand planning|projections?)\b", re.I)
_ML = re.compile(
    r"\b(machine learning|ml|model(?:s|ing|ling)?|features?|feature engineering|train(?:ing)?|"
    r"predict(?:ion|ive|ing)?|classif\w*|regression)\b",
    re.I,
)
_REPORTING = re.compile(
    r"\b(report\w*|dashboards?|bi|business intelligence|kpis?|visuali[sz]\w*)\b", re.I
)
_SALES = re.compile(r"\b(sales|revenue|profit\w*|margins?|selling|orders?)\b", re.I)
_ANALYSIS = re.compile(r"\b(analy\w*|insights?|performance|trends?|explor\w*)\b", re.I)
_GENERAL = re.compile(r"\b(clean\w*|tidy|prepar\w*|quality|sanitize|ready)\b", re.I)
_TARGET = re.compile(
    r"\b(?:predict(?:ing)?|target(?:\s+column)?(?:\s+is)?|label(?:\s+is)?)\b", re.I
)

OBJECTIVE_LABELS: dict[str, str] = {
    "general_cleaning": "general data cleaning",
    "sales_analysis": "sales and revenue analysis",
    "forecasting": "forecasting",
    "reporting": "reporting and BI",
    "ml_features": "ML feature preparation",
    "custom": "your objective",
}


def detect_objective(requirement: str) -> Objective | None:
    if _FORECAST.search(requirement):
        return "forecasting"
    if _ML.search(requirement):
        return "ml_features"
    if _REPORTING.search(requirement):
        return "reporting"
    if _SALES.search(requirement) and _ANALYSIS.search(requirement):
        return "sales_analysis"
    if _GENERAL.search(requirement):
        return "general_cleaning"
    return None


def detect_target(requirement: str, columns: Iterable[str]) -> str | None:
    names = sorted(columns, key=len, reverse=True)
    for match in _TARGET.finditer(requirement):
        window = requirement[match.end() : match.end() + 60].lower()
        for name in names:
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name.lower())}(?![A-Za-z0-9_])", window):
                return name
    return None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48] or "x"


def _accept_reject(
    accept_label: str,
    effect: Effect,
    reject_label: str = "Keep as is",
    alternatives: Iterable[RecommendationOption] = (),
) -> list[RecommendationOption]:
    return [
        RecommendationOption(value="accept", label=accept_label, effect=effect),
        *alternatives,
        RecommendationOption(value="reject", label=reject_label, description="Nothing changes."),
    ]


def _weakest(findings: list[DataFinding]) -> tuple[Basis, Level]:
    order: list[Basis] = ["name_heuristic", "metadata", "statistical", "record_verified"]
    basis = min((f.basis for f in findings), key=order.index)
    levels: list[Level] = ["low", "medium", "high"]
    confidence = min((f.confidence for f in findings), key=levels.index)
    return basis, confidence


def _evidence(findings: list[DataFinding]) -> list[str]:
    lines: list[str] = []
    for f in findings:
        lines.extend(f"{e.label}: {e.value}" for e in f.evidence)
    return lines[:8]


class _Builder:
    def __init__(
        self, report: IntelligenceReport, objective: Objective, target: str | None
    ) -> None:
        self.report = report
        self.objective = objective
        self.target = target
        self.recs: list[Recommendation] = []
        self.ids: set[str] = set()
        self.columns = {c.name: c for c in report.columns}
        self.schema_only = report.source_kind == "schema"

    def add(
        self,
        key: str,
        findings: list[DataFinding],
        *,
        title: str,
        why: str,
        action: str,
        impact: str,
        priority: int,
        relevance: Level,
        kind: str = "transformation",
        consequences: list[Consequence] | None = None,
        information_loss: str | None = None,
        options: list[RecommendationOption] | None = None,
        supported: bool = True,
        unsupported_reason: str | None = None,
        schema_change: dict[str, Any] | None = None,
    ) -> None:
        rec_id = f"rec_{_slug(key)}"
        if rec_id in self.ids or not findings:
            return
        self.ids.add(rec_id)
        basis, confidence = _weakest(findings)
        limitations = [lim for f in findings for lim in f.limitations]
        if basis in {"name_heuristic", "metadata"}:
            priority = min(5, priority + 1)
        consequences = consequences or []
        self.recs.append(
            Recommendation(
                id=rec_id,
                kind=kind if supported else "transformation",
                title=title,
                finding_ids=[f.id for f in findings],
                columns=sorted({c for f in findings for c in f.columns}),
                discovered=" ".join(f.title + "." for f in findings)[:600],
                why=why,
                evidence=_evidence(findings),
                action=action,
                impact=impact,
                information_loss=information_loss,
                requires_approval=bool(consequences),
                consequences=consequences,
                supported=supported,
                unsupported_reason=unsupported_reason,
                priority=priority,
                relevance=relevance,
                basis=basis,
                confidence=confidence,
                limitations=list(dict.fromkeys(limitations))[:6],
                schema_change=schema_change or {},
                options=options if supported and kind == "transformation" else [],
            )
        )

    # ------------------------------------------------------------------ helpers
    def by_kind(self, *kinds: str) -> list[DataFinding]:
        return [f for f in self.report.findings if f.kind in kinds]

    def semantic(self, name: str) -> str | None:
        profile = self.columns.get(name)
        return profile.semantic if profile else None

    def label(self) -> str:
        return OBJECTIVE_LABELS[self.objective]


def recommend(
    report: IntelligenceReport,
    objective: Objective,
    target: str | None = None,
) -> list[Recommendation]:
    b = _Builder(report, objective, target)
    ml = objective == "ml_features"
    goal = b.label()
    unverified = (
        " This is a hypothesis from names/metadata; no records were checked."
        if b.schema_only
        else ""
    )

    # Target leakage first (ML with a known target).
    if ml and target:
        _leakage(b, target)

    for f in b.by_kind("derived_composite"):
        column, parts = f.columns[0], f.related
        reporting = objective == "reporting"
        b.add(
            f"drop_{column}",
            [f],
            title=f"Remove the derived column {column}",
            why=(
                (
                    f"In the analysed rows, {column} equals a combination of "
                    f"{' and '.join(parts)}"
                    + (" (with exceptions; see limitations)" if f.limitations else "")
                    + ". "
                    if f.basis == "record_verified"
                    else f"The column names suggest {column} is built from {' and '.join(parts)}. "
                )
                + (
                    f"For {goal}, keeping both gives a model the same information twice "
                    "(redundant features)."
                    if ml
                    else f"For {goal}, removing it reduces redundant information and the risk of "
                    "the copies becoming inconsistent when one is edited."
                )
                + " This is an observed relationship, not proof the column is unneeded: whether "
                "reports or downstream systems rely on it is a business decision."
                + (" Keep it if dashboards use it as a ready-made label." if reporting else "")
                + unverified
            ),
            action=f"Drop {column} (final select_columns).",
            impact="One fewer column; every value stays recoverable from its parts."
            if f.basis == "record_verified"
            else "One fewer column.",
            information_loss=None
            if f.basis == "record_verified" and not f.limitations
            else "None if the hypothesis holds; otherwise the column's own values are lost."
            if f.basis != "record_verified"
            else "Rows that do not follow the pattern (see limitations) would lose their value.",
            priority=3 if reporting else 2,
            relevance="medium" if reporting else "high",
            consequences=["drop_column"],
            options=_accept_reject(
                f"Remove {column}", Effect(drop_columns=[column]), f"Keep {column}"
            ),
            schema_change={"removed": [column]},
        )

    for f in b.by_kind("duplicate_column"):
        column = f.columns[0]
        b.add(
            f"drop_{column}",
            [f],
            title=f"Remove the duplicate column {column}",
            why=f"{column} repeats {f.related[0]} value for value; one copy is enough for {goal}.",
            action=f"Drop {column}.",
            impact="One fewer column.",
            information_loss=None
            if not f.limitations
            else "Rows outside the analysed sample may differ.",
            priority=2,
            relevance="high",
            consequences=["drop_column"],
            options=_accept_reject(
                f"Remove {column}", Effect(drop_columns=[column]), f"Keep {column}"
            ),
            schema_change={"removed": [column]},
        )

    for f in b.by_kind("constant_column", "mostly_missing"):
        column = f.columns[0]
        constant = f.kind == "constant_column"
        relevance: Level = "high" if ml else ("low" if objective == "reporting" else "medium")
        b.add(
            f"drop_{column}",
            [f],
            title=f"Remove {'the constant' if constant else 'the mostly empty'} column {column}",
            why=(
                f"{column} {'has one value' if constant else 'is almost always missing'}, so it "
                "carries "
                f"{'no signal for a model' if ml else 'little information for ' + goal}."
                + unverified
            ),
            action=f"Drop {column}.",
            impact="One fewer column.",
            information_loss="The constant value itself."
            if constant
            else "The few values present.",
            priority=2 if ml else 4,
            relevance=relevance,
            consequences=["drop_column"],
            options=_accept_reject(
                f"Remove {column}", Effect(drop_columns=[column]), f"Keep {column}"
            ),
            schema_change={"removed": [column]},
        )

    _identifiers(b)
    _dates(b)
    _missing(b)
    _rows_and_text(b)
    _ranges(b)
    _advisories(b)

    b.recs.sort(key=lambda r: (not r.supported, r.kind != "transformation", r.priority, r.id))
    return b.recs[:30]


def _leakage(b: _Builder, target: str) -> None:
    suspects: dict[str, list[DataFinding]] = {}
    for f in b.report.findings:
        involved = {*f.columns, *f.related}
        if target not in involved:
            continue
        if f.kind == "high_correlation" and abs(float(f.details.get("r", 0))) < 0.95:
            continue
        if f.kind in {
            "high_correlation",
            "arithmetic_relationship",
            "equivalent_encoding",
            "duplicate_column",
            "derived_composite",
            "functional_dependency",
        }:
            if f.kind == "functional_dependency" and target not in f.columns:
                continue  # target -> X is not leakage; X -> target is
            for column in involved - {target}:
                suspects.setdefault(column, []).append(f)
    for column, findings in sorted(suspects.items()):
        statistical_only = all(f.basis == "statistical" for f in findings)
        b.add(
            f"leakage_{column}",
            findings,
            title=f"Possible target leakage: {column} vs {target}",
            why=f"{column} "
            f"{'is strongly correlated with' if statistical_only else 'reproduces'} the "
            f"target {target} in the analysed rows. If it is not known at prediction time, a model "
            "trained with it will look better than it is.",
            action=f"Drop {column} from the features.",
            impact="Removes a feature that may not exist at prediction time.",
            information_loss=f"{column} is dropped from the output.",
            priority=1,
            relevance="high",
            consequences=["drop_column"],
            options=_accept_reject(
                f"Remove {column}", Effect(drop_columns=[column]), f"Keep {column}"
            ),
            schema_change={"removed": [column]},
        )


def _identifiers(b: _Builder) -> None:
    for profile in b.report.columns:
        if profile.semantic != "identifier" or profile.name == b.target:
            continue
        if b.objective != "ml_features":
            continue  # a key for analysis/reporting; nothing to change
        finding = DataFinding(
            id=f"semantic:{profile.name}",
            kind="semantic_type",
            title=f"{profile.name} looks like a row identifier",
            columns=[profile.name],
            basis=profile.semantic_basis or "name_heuristic",
            severity="low",
            confidence="medium" if profile.semantic_basis == "record_verified" else "low",
            coverage=b.report.findings[0].coverage
            if b.report.findings
            else _empty_coverage(b.report),
            limitations=["Identified by its name and uniqueness; confirm it has no meaning."],
            suggested_action=f"Exclude {profile.name} from model features.",
        )
        b.report.findings.append(finding)
        b.add(
            f"drop_id_{profile.name}",
            [finding],
            title=f"Exclude the identifier {profile.name} from features",
            why="Identifiers carry no generalisable signal and can leak row order into a model; "
            "keep them only for joins.",
            action=f"Drop {profile.name}.",
            impact="One fewer column.",
            information_loss=f"{profile.name} is no longer available for joins downstream.",
            priority=2,
            relevance="high",
            consequences=["drop_column"],
            options=_accept_reject(
                f"Remove {profile.name}",
                Effect(drop_columns=[profile.name]),
                f"Keep {profile.name}",
            ),
            schema_change={"removed": [profile.name]},
        )


def _empty_coverage(report: IntelligenceReport) -> Any:
    from app.intelligence.models import Coverage

    return Coverage(
        method="metadata" if report.source_kind == "schema" else "all_rows",
        rows_total=report.rows_total,
        rows_analyzed=report.rows_analyzed,
        sampled=report.sampled,
    )


def _dates(b: _Builder) -> None:
    priority = {"forecasting": 1, "sales_analysis": 2, "reporting": 2, "ml_features": 3}
    for f in b.by_kind("semantic_type"):
        semantic = f.details.get("semantic")
        if semantic not in {"date_text", "timestamp_text"}:
            continue
        column = f.columns[0]
        to = "timestamp" if semantic == "timestamp_text" else "date"
        unparseable = int(f.details.get("unparseable", 0) or 0)
        step = {
            "id": f"rec_cast_{_slug(column)}",
            "op": "cast_types",
            "params": {"casts": {column: to}, "on_error": "reject_row"},
        }
        nulling = {**step, "params": {"casts": {column: to}, "on_error": "set_null"}}
        forecasting = b.objective == "forecasting"
        b.add(
            f"cast_{column}",
            [f],
            title=f"Convert {column} to a {to}",
            why=(
                f"{column} is text. {'A forecast needs a real time index; ' if forecasting else ''}"
                f"date filters, sorting and period grouping for {b.label()} need a {to} type."
                + (" (Unverified: the values were not inspected.)" if b.schema_only else "")
            ),
            action=f"cast_types {column} → {to}, rejecting unparseable rows.",
            impact=f"{column} becomes a typed {to}.",
            information_loss=f"{unparseable} analysed row(s) would be rejected."
            if unparseable
            else ("Rows whose value is not an ISO date are rejected." if b.schema_only else None),
            priority=priority.get(b.objective, 3),
            relevance="high" if forecasting else "medium",
            consequences=["change_type"],
            options=_accept_reject(
                f"Cast to {to}, reject unparseable rows",
                Effect(steps=[step]),
                "Keep as text",
                [
                    RecommendationOption(
                        value="alt_set_null",
                        label=f"Cast to {to}, set unparseable values to null",
                        description="Keeps every row; bad values become missing.",
                        effect=Effect(steps=[nulling]),
                    )
                ],
            ),
            schema_change={"type_changes": {column: f"string → {to}"}},
        )
    for f in b.by_kind("non_iso_dates"):
        column = f.columns[0]
        b.add(
            f"cast_{column}",
            [f],
            title=f"Convert {column} to a date",
            why=f"{column} holds dates as text in a non-ISO format.",
            action="Parse the custom date format.",
            impact="—",
            priority=2 if b.objective == "forecasting" else 3,
            relevance="medium",
            supported=False,
            unsupported_reason="cast_types parses ISO-8601 dates only, and the day/month order of "
            "these values is ambiguous. Convert the format upstream.",
        )


def _missing(b: _Builder) -> None:
    for f in b.by_kind("missing_values"):
        column = f.columns[0]
        type_ = b.columns[column].type if column in b.columns else "string"
        ml = b.objective == "ml_features"
        drop_rows = {
            "id": f"rec_missing_{_slug(column)}",
            "op": "handle_missing",
            "params": {"columns": [column], "strategy": "drop_row"},
        }
        reject = {
            "id": f"rec_not_null_{_slug(column)}",
            "op": "validate_not_null",
            "params": {"columns": [column], "on_failure": "reject_row"},
        }
        options: list[RecommendationOption] = []
        if ml and type_ == "float":
            fill = {**drop_rows, "params": {"columns": [column], "strategy": "fill_median"}}
            options = _accept_reject(
                "Fill with the median",
                Effect(steps=[fill]),
                "Leave missing",
                [
                    RecommendationOption(
                        value="alt_drop_rows",
                        label="Drop rows where it is missing",
                        effect=Effect(steps=[drop_rows]),
                    ),
                ],
            )
            action, consequences, loss = (
                f"Impute {column} with its median.",
                ["impute"],
                "Imputed values are estimates, not observations.",
            )
        elif ml and type_ in {"string", "integer", "boolean"}:
            fill = {**drop_rows, "params": {"columns": [column], "strategy": "fill_mode"}}
            options = _accept_reject(
                "Fill with the most frequent value",
                Effect(steps=[fill]),
                "Leave missing",
                [
                    RecommendationOption(
                        value="alt_drop_rows",
                        label="Drop rows where it is missing",
                        effect=Effect(steps=[drop_rows]),
                    )
                ],
            )
            action, consequences, loss = (
                f"Impute {column} with its most frequent value.",
                ["impute"],
                "Imputed values are estimates, not observations.",
            )
        else:
            options = _accept_reject(
                "Send rows where it is missing to the rejected output",
                Effect(steps=[reject]),
                "Leave missing",
                [
                    RecommendationOption(
                        value="alt_drop_rows",
                        label="Drop rows where it is missing",
                        effect=Effect(steps=[drop_rows]),
                    )
                ],
            )
            action, consequences, loss = (
                f"Reject rows with a missing {column} (kept in the rejected output).",
                ["remove_rows"],
                "Rows with a missing value leave the main output.",
            )
        critical = b.objective in {"forecasting", "sales_analysis"} and (
            b.semantic(column) in {"date_text", "timestamp_text", "currency"} or column == b.target
        )
        b.add(
            f"missing_{column}",
            [f],
            title=f"Decide how to handle missing {column}",
            why=f"{f.title}. For {b.label()}, "
            + (
                "missing values break the time index or totals."
                if critical
                else (
                    "most models cannot use missing values."
                    if ml
                    else "nulls are excluded from aggregates silently."
                )
            ),
            action=action,
            impact="Every output row has a value."
            if consequences != ["remove_rows"]
            else "Incomplete rows are set aside.",
            information_loss=loss,
            priority=1 if critical else (2 if ml else 3),
            relevance="high" if critical or ml else "medium",
            consequences=consequences,  # type: ignore[arg-type]
            options=options,
        )


def _rows_and_text(b: _Builder) -> None:
    for f in b.by_kind("duplicate_rows"):
        step = {"id": "rec_dedupe_rows", "op": "remove_duplicates", "params": {"subset": None}}
        b.add(
            "dedupe_rows",
            [f],
            title="Remove exact duplicate rows",
            why=f"{f.title}. Duplicates inflate counts and totals for {b.label()}.",
            action="remove_duplicates over all columns (first occurrence kept).",
            impact="Each distinct row appears once.",
            information_loss="Repeated rows are removed (they may be legitimate repeat events).",
            priority=1 if b.objective in {"sales_analysis", "reporting", "ml_features"} else 2,
            relevance="high",
            consequences=["remove_rows"],
            options=_accept_reject("Remove duplicates", Effect(steps=[step]), "Keep duplicates"),
        )
    padded = b.by_kind("whitespace_padding")
    if padded:
        columns = [f.columns[0] for f in padded]
        step = {"id": "rec_trim_text", "op": "trim_whitespace", "params": {"columns": columns}}
        b.add(
            "trim_text",
            padded,
            title=f"Trim whitespace in {len(columns)} text column(s)",
            why="Padded values split one category into several (e.g. in group-bys and joins).",
            action=f"trim_whitespace on {', '.join(columns[:6])}{'…' if len(columns) > 6 else ''}.",
            impact="Values that differ only by surrounding spaces become equal.",
            priority=2,
            relevance="medium",
            options=_accept_reject("Trim whitespace", Effect(steps=[step]), "Keep as is"),
        )
    for f in b.by_kind("inconsistent_case"):
        column = f.columns[0]
        b.add(
            f"case_{column}",
            [f],
            title=f"Normalise letter case in {column}",
            why="Values that differ only by case are counted as different categories.",
            action="Normalise case.",
            impact="—",
            priority=3,
            relevance="medium",
            supported=False,
            unsupported_reason="PipelineSpec has no case-normalisation operation; fix it upstream "
            "or map the values in a later tool.",
        )


def _ranges(b: _Builder) -> None:
    for f in b.by_kind("out_of_range_percentage", "semantic_type"):
        if f.kind == "semantic_type" and f.details.get("semantic") != "percentage":
            continue
        column = f.columns[0]
        scale = f.details.get("scale", 1)
        violations = f.kind == "out_of_range_percentage"
        if not violations and b.objective == "general_cleaning":
            continue
        step = {
            "id": f"rec_range_{_slug(column)}",
            "op": "validate_range",
            "params": {"column": column, "min": 0, "max": scale, "on_failure": "reject_row"},
        }
        b.add(
            f"range_{column}",
            [f],
            title=f"Enforce {column} between 0 and {scale}",
            why=f"{column} behaves like a percentage on a 0-{scale} scale"
            + (
                " but has values outside it."
                if violations
                else "; a range check catches bad loads early."
            ),
            action=f"validate_range {column} in [0, {scale}], rejecting violations.",
            impact="Out-of-range rows go to the rejected output.",
            information_loss="Violating rows leave the main output." if violations else None,
            priority=2 if violations else 4,
            relevance="medium",
            consequences=["constraint"],
            options=_accept_reject("Enforce the range", Effect(steps=[step]), "No range check"),
        )
    for f in b.by_kind("negative_values"):
        column = f.columns[0]
        step = {
            "id": f"rec_non_negative_{_slug(column)}",
            "op": "validate_range",
            "params": {"column": column, "min": 0, "on_failure": "reject_row"},
        }
        b.add(
            f"non_negative_{column}",
            [f],
            title=f"Decide whether negative {column} values are valid",
            why=f"{f.title}. Negatives can be refunds/returns; for {b.label()} they change totals.",
            action=f"validate_range {column} ≥ 0, rejecting negatives.",
            impact="Negative rows go to the rejected output.",
            information_loss="Negative rows (possibly legitimate returns) leave the main output.",
            priority=2 if b.objective in {"sales_analysis", "reporting"} else 3,
            relevance="medium",
            consequences=["constraint"],
            options=_accept_reject(
                "Reject negative values", Effect(steps=[step]), "Negatives are valid"
            ),
        )


def _advisories(b: _Builder) -> None:
    ml = b.objective == "ml_features"
    for f in b.by_kind("arithmetic_relationship"):
        target = f.columns[0]
        expr = " ".join(f.details.get("expression", []))
        if ml:
            b.add(
                f"arith_{target}",
                [f],
                kind="advisory",
                title=f"{target} is computable from other columns",
                why=f"{target} ≈ {expr}. As a feature it adds no information beyond its inputs.",
                action="Review; nothing changes automatically.",
                impact="—",
                priority=3,
                relevance="medium",
            )
        else:
            b.add(
                f"arith_{target}",
                [f],
                title=f"Validate {target} = {expr}",
                why=f"The analysed rows satisfy {target} ≈ {expr}; enforcing it would catch "
                "inconsistent records.",
                action="Cross-column consistency check.",
                impact="—",
                priority=3,
                relevance="medium",
                supported=False,
                unsupported_reason="Cross-column expressions are not allowlisted PipelineSpec "
                "operations; the relationship is reported, not enforced.",
            )
    for f in b.by_kind("high_correlation"):
        a, c = f.columns
        b.add(
            f"corr_{a}_{c}",
            [f],
            kind="advisory",
            title=f"{a} and {c} move together",
            why="Strong correlation is an association, not redundancy: both can be meaningful."
            + (" For linear models consider keeping one (multicollinearity)." if ml else ""),
            action="Informational; nothing is removed.",
            impact="—",
            priority=4,
            relevance="medium" if ml else "low",
        )
    for f in b.by_kind("outliers"):
        column = f.columns[0]
        b.add(
            f"outliers_{column}",
            [f],
            kind="advisory",
            title=f"Inspect extreme values in {column}",
            why="Values far outside the interquartile range can be errors or real large events.",
            action="Inspect; no rows are removed automatically.",
            impact="—",
            priority=4,
            relevance="medium" if b.objective in {"ml_features", "forecasting"} else "low",
        )
    for f in b.by_kind(
        "functional_dependency",
        "equivalent_encoding",
        "co_missing",
        "composite_name_unconfirmed",
        "suspicious_dates",
        "near_constant_column",
    ):
        if f.kind == "near_constant_column" and not ml:
            continue
        if f.kind == "equivalent_encoding" and ml:
            column = f.columns[1]
            b.add(
                f"drop_{column}",
                [f],
                title=f"Remove {column}, an alternative encoding of {f.columns[0]}",
                why="Two columns with a one-to-one mapping give a model the same feature twice.",
                action=f"Drop {column}.",
                impact="One fewer column.",
                information_loss=f"The {column} labels (recoverable via the mapping).",
                priority=3,
                relevance="medium",
                consequences=["drop_column"],
                options=_accept_reject(
                    f"Remove {column}", Effect(drop_columns=[column]), f"Keep {column}"
                ),
                schema_change={"removed": [column]},
            )
            continue
        b.add(
            f"{f.kind}_{'_'.join([*f.related, *f.columns])}",
            [f],
            kind="advisory",
            title=f.title,
            why=f.suggested_action,
            action="Informational; nothing changes.",
            impact="—",
            priority=5,
            relevance="low",
        )


def build_set(
    report: IntelligenceReport,
    requirement: str,
    objective: Objective | None,
    target: str | None,
) -> RecommendationSet:
    """Objective resolution (explicit > inferred from the requirement > general cleaning) and
    recommendations for it."""
    source = "explicit"
    if objective is None:
        inferred = detect_objective(requirement)
        objective, source = (inferred, "inferred") if inferred else ("general_cleaning", "default")
    columns = [c.name for c in report.columns]
    if target is not None and target not in columns:
        target = None
    if target is None and objective == "ml_features":
        target = detect_target(requirement, columns)
    report = report.model_copy(deep=True)
    recs = recommend(report, objective, target)
    return RecommendationSet(
        objective=objective,
        objective_source=source,
        target_column=target,
        recommendations=recs,
        report=report,
    )


def tokens_of(name: str) -> set[str]:
    return set(name_tokens(name))
