import Link from "next/link";

import { ApiError } from "@/lib/api/client";
import { LIMIT_ERROR_CODES } from "@/lib/api/usage";

/** Shown under limit errors: points to the workspace usage overview. */
export function QuotaHint({ error }: { error: unknown }) {
  if (!(error instanceof ApiError) || !LIMIT_ERROR_CODES.has(error.code)) return null;
  return (
    <p className="text-muted-foreground">
      <Link href="/account#usage" className="text-foreground font-medium underline underline-offset-2">
        View workspace usage and limits
      </Link>
    </p>
  );
}
