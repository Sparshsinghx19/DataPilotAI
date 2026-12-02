import type { Metadata } from "next";

import { PageHeader } from "@/components/common/page-header";
import { PipelineBuilder } from "@/components/pipelines/pipeline-builder";
import { Badge } from "@/components/ui/badge";
import { getModule } from "@/lib/navigation";

export const metadata: Metadata = { title: "Pipeline Builder" };

export default function PipelineBuilderPage() {
  const platformModule = getModule("/pipelines");
  return (
    <>
      <PageHeader
        title={platformModule.label}
        description="Describe a data requirement; DataPilot analyses the data, proposes evidence-backed recommendations for you to accept or reject, and builds a validated, policy-grounded plan from allowlisted operations. Valid plans compile deterministically to pandas, PostgreSQL SQL, PySpark and YAML and are validated against your requirements, cited policies and synthetic tests before approval. Running pipelines on the platform arrives with M6."
        meta={
          <Badge variant="outline" className="text-xs">
            M3–M5 · execution in M6
          </Badge>
        }
      />
      <PipelineBuilder />
    </>
  );
}
