import {
  Activity,
  BookOpen,
  Database,
  LayoutDashboard,
  Workflow,
  type LucideIcon,
} from "lucide-react";

export type ModuleStatus = "available" | "planned";

/** Sidebar grouping: the order of a data engineering workflow. */
export type ModuleGroup = "Workspace" | "Data" | "Build" | "Operate";
export const MODULE_GROUPS: ModuleGroup[] = ["Workspace", "Data", "Build", "Operate"];

export interface PlatformModule {
  href: string;
  label: string;
  icon: LucideIcon;
  summary: string;
  status: ModuleStatus;
  /** Roadmap milestone that delivers the module (docs/implementation-roadmap.md). */
  milestone: number;
  group: ModuleGroup;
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
  group: "Workspace",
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
    group: "Data",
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
    group: "Data",
    capabilities: [
      "Upload PDF, Markdown, and text documents with background extraction and indexing",
      "Chunk, embed, and index documents in ChromaDB; re-index or delete them",
      "Ask questions in saved conversations, optionally limited to selected documents",
      "Inspect the cited passages behind every answer",
    ],
  },
  {
    href: "/pipelines",
    label: "Pipeline Studio",
    icon: Workflow,
    summary: "Describe a requirement, decide on evidence-backed recommendations, validate the plan, then approve and run it or export the code.",
    status: "available",
    milestone: 3,
    group: "Build",
    capabilities: [
      "Proactive data intelligence with evidence-backed recommendations",
      "Human-in-the-loop planning: you accept or reject every consequential change",
      "Deterministic validation of allowlisted operations and data quality policies",
      "Multi-target compilation to pandas, PostgreSQL SQL, PySpark and YAML",
      "Requirement, policy, semantic and synthetic validation with a readiness gate",
      "Managed pandas execution in an isolated sandbox after recorded human approval",
    ],
  },
  {
    href: "/operations",
    label: "Operations Center",
    icon: Activity,
    summary:
      "Monitor runs, schedule approved pipelines, trace lineage, watch data quality and respond to alerts.",
    status: "available",
    milestone: 7,
    group: "Operate",
    capabilities: [
      "Execution history with filters, stage timings and measured row counts",
      "Durable schedules that never bypass approval: blocked on expiry, revocation or changed input",
      "Dataset, run and column-level lineage from recorded provenance",
      "Quality trends, schema drift and monitoring rules separate from failure policies",
      "In-app alerts with deduplication, acknowledgement and automatic resolution",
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
