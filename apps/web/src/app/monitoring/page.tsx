import type { Metadata } from "next";

import { ModulePlaceholder } from "@/components/common/module-placeholder";

export const metadata: Metadata = { title: "Monitoring" };

export default function MonitoringPage() {
  return <ModulePlaceholder href="/monitoring" />;
}
