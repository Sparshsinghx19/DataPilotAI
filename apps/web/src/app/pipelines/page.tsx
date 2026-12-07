import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/common/page-header";
import { PipelineBuilder } from "@/components/pipelines/pipeline-builder";
import { getModule } from "@/lib/navigation";

export const metadata: Metadata = { title: "Pipeline Studio" };

export default function PipelineStudioPage() {
  const platformModule = getModule("/pipelines");
  return (
    <>
      <PageHeader
        title={platformModule.label}
        icon={platformModule.icon}
        description="Plan from a requirement, inspect the workflow, validate it against your policies, then approve and run it in an isolated sandbox. Nothing runs without your recorded approval."
      />
      <Suspense>
        <PipelineBuilder />
      </Suspense>
    </>
  );
}
