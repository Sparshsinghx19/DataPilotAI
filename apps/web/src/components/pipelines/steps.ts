import type { SpecStep } from "@/lib/api/pipelines";

export const OP_LABELS: Record<string, string> = {
  select_columns: "Select columns",
  rename_columns: "Rename columns",
  remove_duplicates: "Remove duplicates",
  handle_missing: "Handle missing values",
  cast_types: "Cast types",
  trim_whitespace: "Trim whitespace",
  filter_rows: "Filter rows",
  validate_not_null: "Validate not null",
  validate_range: "Validate range",
  validate_unique: "Validate unique",
  validate_allowed_values: "Validate allowed values",
};

function list(value: unknown): string {
  return Array.isArray(value) ? value.map((v) => JSON.stringify(v)).join(", ") : JSON.stringify(value);
}

/** Human-readable one-liner for a step's typed parameters. */
export function describeStep(step: SpecStep): string {
  const p = step.params;
  switch (step.op) {
    case "select_columns":
    case "trim_whitespace":
      return `Columns: ${list(p.columns)}`;
    case "rename_columns":
      return Object.entries((p.mapping as Record<string, string>) ?? {})
        .map(([a, b]) => `${a} → ${b}`)
        .join(", ");
    case "remove_duplicates":
      return `By ${p.subset ? list(p.subset) : "all columns"}, keep ${String(p.keep ?? "first")}`;
    case "handle_missing":
      return `${list(p.columns)}: ${String(p.strategy)}${p.value !== undefined && p.value !== null ? ` = ${JSON.stringify(p.value)}` : ""}`;
    case "cast_types":
      return `${Object.entries((p.casts as Record<string, string>) ?? {})
        .map(([c, t]) => `${c} → ${t}`)
        .join(", ")} (on error: ${String(p.on_error ?? "reject_row")})`;
    case "filter_rows":
      return ((p.conditions as { column: string; operator: string; value?: unknown }[]) ?? [])
        .map((c) => `${c.column} ${c.operator}${c.value !== undefined ? ` ${JSON.stringify(c.value)}` : ""}`)
        .join(` ${String(p.combine ?? "and")} `);
    case "validate_not_null":
    case "validate_unique":
      return `${list(p.columns)} (on failure: ${String(p.on_failure ?? "reject_row")})`;
    case "validate_range":
      return `${String(p.column)} in [${p.min ?? "−∞"}, ${p.max ?? "∞"}] (on failure: ${String(p.on_failure ?? "reject_row")})`;
    case "validate_allowed_values":
      return `${String(p.column)} ∈ {${list(p.values)}} (on failure: ${String(p.on_failure ?? "reject_row")})`;
    default:
      return JSON.stringify(p);
  }
}
