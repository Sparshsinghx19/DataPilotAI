import { Badge } from "@/components/ui/badge";
import type { DatasetSchemaColumn } from "@/lib/api/types";

interface DatasetSchemaTableProps {
  columns: DatasetSchemaColumn[];
}

function typeBadgeVariant(type: string): "default" | "secondary" | "outline" {
  switch (type.toLowerCase()) {
    case "integer":
    case "float":
      return "secondary";
    case "datetime":
      return "default";
    default:
      return "outline";
  }
}

export function DatasetSchemaTable({ columns }: DatasetSchemaTableProps) {
  if (columns.length === 0) {
    return (
      <div className="p-8 text-center text-sm text-muted-foreground">
        No schema columns available.
      </div>
    );
  }

  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-card">
      <table className="w-full text-left text-xs border-collapse">
        <thead>
          <tr className="border-b border-border bg-muted/50 font-medium text-muted-foreground">
            <th className="py-2.5 px-3">Column Name</th>
            <th className="py-2.5 px-3">Inferred Type</th>
            <th className="py-2.5 px-3">Nullable</th>
            <th className="py-2.5 px-3">Sample Values</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border/60">
          {columns.map((col) => (
            <tr key={col.name} className="hover:bg-muted/30 transition-colors">
              <td className="py-2 px-3 font-mono font-medium text-foreground">{col.name}</td>
              <td className="py-2 px-3">
                <Badge variant={typeBadgeVariant(col.inferred_type)} className="text-[11px] font-mono">
                  {col.inferred_type}
                </Badge>
              </td>
              <td className="py-2 px-3">
                {col.nullable ? (
                  <span className="text-amber-600 dark:text-amber-400 font-medium">Yes</span>
                ) : (
                  <span className="text-muted-foreground">No</span>
                )}
              </td>
              <td className="py-2 px-3 font-mono text-[11px] text-muted-foreground">
                {col.sample_values && col.sample_values.length > 0 ? (
                  <div className="flex flex-wrap gap-1">
                    {col.sample_values.map((val, i) => (
                      <span key={i} className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                        {String(val)}
                      </span>
                    ))}
                  </div>
                ) : (
                  <span className="italic font-sans text-muted-foreground/60">None</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
