import { Loader2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { DocumentStatus } from "@/lib/api/knowledge-types";
import { cn } from "@/lib/utils";

const LABELS: Record<DocumentStatus, string> = {
  uploaded: "Queued",
  extracting: "Extracting text",
  extracted: "Extracted",
  chunking: "Chunking",
  indexing: "Indexing",
  indexed: "Indexed",
  failed: "Failed",
  deleting: "Deleting",
};

export function DocumentStatusBadge({ status }: { status: DocumentStatus }) {
  if (status === "indexed") {
    return (
      <Badge
        variant="outline"
        className="border-emerald-500/20 bg-emerald-500/10 text-[10px] text-emerald-700 dark:text-emerald-400"
      >
        {LABELS[status]}
      </Badge>
    );
  }
  if (status === "failed") {
    return (
      <Badge variant="destructive" className="text-[10px]">
        {LABELS[status]}
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className={cn("gap-1 text-[10px] text-muted-foreground")}>
      <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
      {LABELS[status]}
    </Badge>
  );
}
