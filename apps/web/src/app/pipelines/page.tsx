import type { Metadata } from "next";

import { ModulePlaceholder } from "@/components/common/module-placeholder";

export const metadata: Metadata = { title: "Pipeline Builder" };

export default function PipelineBuilderPage() {
  return <ModulePlaceholder href="/pipelines" />;
}
