import {
  Activity,
  BookOpen,
  Database,
  LayoutDashboard,
  Workflow,
  type LucideIcon,
} from "lucide-react";

export type ModuleStatus = "available" | "planned";

export interface PlatformModule {
  href: string;
  label: string;
  icon: LucideIcon;
  summary: string;
  status: ModuleStatus;
  /** Roadmap milestone that delivers the module (docs/implementation-roadmap.md). */
  milestone: number;
  /** Planned capabilities, shown on the module's empty state. Keep honest and specific. */
  capabilities: string[];
}

export const dashboardModule: PlatformModule = {
  href: "/",
  label: "Dashboard",
  icon: LayoutDashboard,
  summary: "Platform status and entry points to each module.",
  status: "available",
  milestone: 0,
  capabilities: [],
};

export const platformModules: PlatformModule[] = [
  {
    href: "/datasets",
    label: "Datasets",
    icon: Database,
    summary: "Upload CSV datasets, profile their schemas, and review data quality.",
    status: "available",
    milestone: 1,
    capabilities: [
      "Upload and validate CSV files",
      "Register datasets with versioned metadata",
      "Infer column types and profile schemas",
      "Preview rows and summarise basic data quality",
    ],
  },
  {
    href: "/knowledge",
    label: "Knowledge Assistant",
    icon: BookOpen,
    summary:
      "Upload documentation, index it for retrieval, and ask questions answered only from cited sources.",
    status: "available",
    milestone: 2,
    capabilities: [
      "Upload PDF, Markdown, and text documents with background extraction and indexing",
      "Chunk, embed, and index documents in ChromaDB; re-index or delete them",
      "Ask questions in saved conversations, optionally limited to selected documents",
      "Inspect the cited passages behind every answer",
    ],
  },
  {
    href: "/pipelines",
    label: "Pipeline Builder",
    icon: Workflow,
    summary: "Describe a requirement in plain language and review a validated pipeline plan.",
    status: "planned",
    milestone: 3,
    capabilities: [
      "Turn natural-language requirements into a structured pipeline specification",
      "Restrict transformations to an allowlisted set of operations",
      "Generate SQL, Python, and YAML from validated specifications",
      "Require explicit human approval before any execution",
    ],
  },
  {
    href: "/monitoring",
    label: "Monitoring",
    icon: Activity,
    summary: "Track pipeline executions, failures, durations, and data quality.",
    status: "planned",
    milestone: 7,
    capabilities: [
      "Execution history with logs and outcomes",
      "Duration, throughput, and rejected-record metrics",
      "Data quality and distribution change indicators",
      "API latency and error tracking",
    ],
  },
];

export const navigationItems: PlatformModule[] = [dashboardModule, ...platformModules];

export function getModule(href: string): PlatformModule {
  const found = navigationItems.find((item) => item.href === href);
  if (!found) {
    throw new Error(`Unknown module route: ${href}`);
  }
  return found;
}
