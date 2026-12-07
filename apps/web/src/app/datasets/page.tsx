import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/common/page-header";
import { DatasetExplorer } from "@/components/datasets/dataset-explorer";
import { getModule } from "@/lib/navigation";

export const metadata: Metadata = { title: "Datasets" };

export default function DatasetsPage() {
  const platformModule = getModule("/datasets");
  return (
    <>
      <PageHeader
        title={platformModule.label}
        icon={platformModule.icon}
        description="Ingest and profile tabular data: inferred schema, quality profile, intelligence and lineage for every dataset."
      />
      <Suspense>
        <DatasetExplorer />
      </Suspense>
    </>
  );
}
