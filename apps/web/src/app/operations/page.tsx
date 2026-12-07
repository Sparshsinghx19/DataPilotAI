import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/common/page-header";
import { OperationsCenter } from "@/components/operations/operations-center";
import { getModule } from "@/lib/navigation";

export const metadata: Metadata = { title: "Operations Center" };

export default function OperationsPage() {
  const platformModule = getModule("/operations");
  return (
    <>
      <PageHeader
        title={platformModule.label}
        description="Monitor pipeline runs, schedule approved pipelines, trace lineage, watch data quality and respond to alerts. Every figure comes from recorded runs; values that were not measured are shown as unavailable."
        icon={platformModule.icon}
      />
      {/* OperationsCenter reads ?tab= and deep-link targets with useSearchParams. */}
      <Suspense fallback={<p className="text-muted-foreground text-sm">Loading…</p>}>
        <OperationsCenter />
      </Suspense>
    </>
  );
}
