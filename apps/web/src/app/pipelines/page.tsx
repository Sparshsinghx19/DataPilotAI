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
        description="Design data pipelines from natural-language requirements, validate transformations against enterprise policies, and execute approved pipelines in an isolated environment. Generate portable code for pandas, PostgreSQL SQL, PySpark and YAML, with managed execution available for pandas. Code you download runs on your own infrastructure; managed execution runs only after a recorded human approval."
        meta={
          <Badge variant="outline" className="text-xs">
            AI-powered planning, validation and execution
          </Badge>
        }
      />
      <PipelineBuilder />
    </>
  );
}
