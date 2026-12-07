import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/common/page-header";
import {
  KnowledgeWorkspace,
  KnowledgeWorkspaceFallback,
} from "@/components/knowledge/knowledge-workspace";
import { getModule } from "@/lib/navigation";

export const metadata: Metadata = { title: "Knowledge Assistant" };

export default function KnowledgeAssistantPage() {
  const platformModule = getModule("/knowledge");
  return (
    <>
      <PageHeader
        title={platformModule.label}
        description={platformModule.summary}
        icon={platformModule.icon}
      />
      {/* The workspace reads ?conversation= with useSearchParams, which needs a Suspense boundary. */}
      <Suspense fallback={<KnowledgeWorkspaceFallback />}>
        <KnowledgeWorkspace />
      </Suspense>
    </>
  );
}
