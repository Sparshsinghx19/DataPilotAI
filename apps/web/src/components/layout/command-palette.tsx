"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import {
  Bell,
  CalendarClock,
  CornerDownLeft,
  FileSpreadsheet,
  FileText,
  GitBranch,
  Loader2,
  Monitor,
  Moon,
  Plus,
  Search,
  Sun,
  Upload,
  UserRound,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import { useTheme } from "@/components/layout/theme";
import { listDatasets } from "@/lib/api/datasets";
import { listDocuments } from "@/lib/api/knowledge";
import { listPipelines } from "@/lib/api/pipelines";
import { navigationItems } from "@/lib/navigation";
import { cn } from "@/lib/utils";

interface Command {
  id: string;
  group: "Pages" | "Actions" | "Pipelines" | "Datasets" | "Documents" | "Appearance";
  label: string;
  hint?: string;
  icon: LucideIcon;
  keywords?: string;
  run: () => void;
}

export function useCommandPalette() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  return { open, setOpen };
}

/** Lower is better; null excludes the command. Prefix and word-start matches rank first. */
function score(text: string, query: string): number | null {
  if (!query) return 0;
  const t = text.toLowerCase();
  const q = query.toLowerCase().trim();
  if (!q) return 0;
  if (t.startsWith(q)) return 0;
  if (t.split(/[\s_\-./]+/).some((w) => w.startsWith(q))) return 1;
  if (t.includes(q)) return 2;
  // Subsequence: every query character appears in order.
  let i = 0;
  for (const ch of t) if (ch === q[i]) i++;
  return i === q.length ? 3 : null;
}

type Resources = {
  pipelines: { id: string; name: string; version: number; status: string | null }[];
  datasets: { id: string; name: string; rows: number | null }[];
  documents: { id: string; name: string; status: string }[];
};

/**
 * Global search and navigation. Searches only what the workspace actually contains (pipelines,
 * datasets and documents from the list APIs, fetched when the palette opens) plus real routes
 * and actions. Nothing is executed from here: every command navigates or changes the theme.
 */
export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="data-[state=open]:animate-fade-in fixed inset-0 z-50 bg-black/25 backdrop-blur-[2px] dark:bg-black/50" />
        {/* Content unmounts when closed, so every opening starts with a fresh query and fresh data. */}
        <PaletteBody onOpenChange={onOpenChange} />
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

function PaletteBody({ onOpenChange }: { onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const { setPreference } = useTheme();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [resources, setResources] = useState<Resources | null>(null);
  const [loading, setLoading] = useState(true);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    Promise.allSettled([
      listPipelines(controller.signal),
      listDatasets({ limit: 100 }, controller.signal),
      listDocuments({ limit: 100 }, controller.signal),
    ]).then(([p, d, k]) => {
      if (controller.signal.aborted) return;
      setResources({
        pipelines: p.status === "fulfilled" ? p.value.items.map((x) => ({ id: x.id, name: x.name, version: x.latest_version, status: x.latest_status })) : [],
        datasets: d.status === "fulfilled" ? d.value.items.map((x) => ({ id: x.id, name: x.name, rows: x.row_count })) : [],
        documents: k.status === "fulfilled" ? k.value.items.map((x) => ({ id: x.id, name: x.name, status: x.status })) : [],
      });
      setLoading(false);
    });
    return () => controller.abort();
  }, []);

  const commands = useMemo<Command[]>(() => {
    const go = (href: string) => () => {
      onOpenChange(false);
      router.push(href);
    };
    const list: Command[] = [
      ...navigationItems.map((m) => ({ id: `page-${m.href}`, group: "Pages" as const, label: m.label, hint: m.summary, icon: m.icon, run: go(m.href) })),
      { id: "a-plan", group: "Actions", label: "New pipeline plan", hint: "Pipeline Studio", icon: Plus, keywords: "create build", run: go("/pipelines?new=1") },
      { id: "a-upload", group: "Actions", label: "Upload a dataset", hint: "CSV ingestion and profiling", icon: Upload, keywords: "csv import", run: go("/datasets?upload=1") },
      { id: "a-alerts", group: "Actions", label: "Review open alerts", hint: "Operations", icon: Bell, run: go("/operations?tab=alerts") },
      { id: "a-schedules", group: "Actions", label: "Manage schedules", hint: "Operations", icon: CalendarClock, run: go("/operations?tab=schedules") },
      { id: "a-lineage", group: "Actions", label: "Explore lineage", hint: "Operations", icon: GitBranch, run: go("/operations?tab=lineage") },
      { id: "a-account", group: "Actions", label: "Account settings", hint: "Profile, sessions and usage", icon: UserRound, run: go("/account") },
      { id: "t-light", group: "Appearance", label: "Light theme", icon: Sun, keywords: "theme appearance", run: () => { setPreference("light"); onOpenChange(false); } },
      { id: "t-dark", group: "Appearance", label: "Dark theme", icon: Moon, keywords: "theme appearance", run: () => { setPreference("dark"); onOpenChange(false); } },
      { id: "t-system", group: "Appearance", label: "System theme", icon: Monitor, keywords: "theme appearance", run: () => { setPreference("system"); onOpenChange(false); } },
    ];
    for (const p of resources?.pipelines ?? []) {
      list.push({ id: `p-${p.id}`, group: "Pipelines", label: p.name, hint: `v${p.version}${p.status ? ` · ${p.status.replace(/_/g, " ")}` : ""}`, icon: Workflow, run: go(`/pipelines?pipeline=${p.id}`) });
    }
    for (const d of resources?.datasets ?? []) {
      list.push({ id: `d-${d.id}`, group: "Datasets", label: d.name, hint: d.rows != null ? `${d.rows.toLocaleString()} rows` : "Dataset", icon: FileSpreadsheet, run: go(`/datasets?dataset=${d.id}`) });
    }
    for (const k of resources?.documents ?? []) {
      list.push({ id: `k-${k.id}`, group: "Documents", label: k.name, hint: `Document · ${k.status} · opens the Knowledge Assistant`, icon: FileText, run: go("/knowledge") });
    }
    return list;
  }, [resources, router, onOpenChange, setPreference]);

  const results = useMemo(() => {
    const scored = commands
      .map((c) => ({ c, s: score(`${c.label} ${c.keywords ?? ""}`, query) }))
      .filter((x): x is { c: Command; s: number } => x.s !== null);
    if (!query) {
      // Without a query: pages and actions, then the most recent resources.
      return scored.filter((x) => x.c.group !== "Documents" && x.c.group !== "Appearance").slice(0, 18).map((x) => x.c);
    }
    return scored.sort((a, b) => a.s - b.s).slice(0, 40).map((x) => x.c);
  }, [commands, query]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => Math.min(results.length - 1, i + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(0, i - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      results[active]?.run();
    }
  }

  let lastGroup = "";
  return (
        <DialogPrimitive.Content
          className="glass shadow-overlay data-[state=open]:animate-scale-in fixed top-[12vh] left-1/2 z-50 w-[min(40rem,calc(100vw-2rem))] -translate-x-1/2 overflow-hidden rounded-2xl border outline-none"
          onKeyDown={onKeyDown}
        >
          <DialogPrimitive.Title className="sr-only">Search and commands</DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            Search pipelines, datasets, documents and pages. Use the arrow keys and Enter.
          </DialogPrimitive.Description>
          <div className="flex items-center gap-3 border-b px-4">
            <Search className="text-muted-foreground size-4 shrink-0" aria-hidden />
            <input
              autoFocus
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setActive(0);
              }}
              placeholder="Search pipelines, datasets, documents, pages…"
              aria-label="Search"
              role="combobox"
              aria-expanded="true"
              aria-controls="command-results"
              aria-activedescendant={results[active] ? `cmd-${results[active].id}` : undefined}
              className="placeholder:text-muted-foreground h-14 flex-1 bg-transparent text-[15px] outline-none"
            />
            {loading ? <Loader2 className="text-muted-foreground size-4 animate-spin" aria-label="Loading workspace resources" /> : null}
            <kbd className="bg-muted text-muted-foreground rounded px-1.5 py-0.5 font-mono text-[10px]">Esc</kbd>
          </div>
          <div ref={listRef} id="command-results" role="listbox" className="max-h-[min(26rem,60vh)] overflow-y-auto p-2">
            {results.length === 0 ? (
              <p className="text-muted-foreground px-3 py-10 text-center text-sm">
                {loading ? "Loading workspace resources…" : `No pipelines, datasets, documents or pages match “${query}”.`}
              </p>
            ) : (
              results.map((c, i) => {
                const header = c.group !== lastGroup ? c.group : null;
                lastGroup = c.group;
                const Icon = c.icon;
                return (
                  <div key={c.id}>
                    {header ? <p className="eyebrow px-3 pt-3 pb-1.5 first:pt-1">{header}</p> : null}
                    <div
                      id={`cmd-${c.id}`}
                      role="option"
                      aria-selected={i === active}
                      data-index={i}
                      onMouseMove={() => setActive(i)}
                      onClick={() => c.run()}
                      className={cn(
                        "flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2 transition-colors",
                        i === active ? "bg-primary/10 text-foreground" : "text-foreground/90",
                      )}
                    >
                      <span
                        className={cn(
                          "flex size-7 shrink-0 items-center justify-center rounded-md border transition-colors",
                          i === active ? "border-primary/30 bg-background text-primary" : "bg-muted/60 text-muted-foreground",
                        )}
                      >
                        <Icon className="size-3.5" aria-hidden />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className={cn("block truncate text-sm", (c.group === "Pipelines" || c.group === "Datasets") && "font-mono text-[13px]")}>{c.label}</span>
                        {c.hint ? <span className="text-muted-foreground block truncate text-xs">{c.hint}</span> : null}
                      </span>
                      {i === active ? <CornerDownLeft className="text-muted-foreground size-3.5 shrink-0" aria-hidden /> : null}
                    </div>
                  </div>
                );
              })
            )}
          </div>
          <div className="text-muted-foreground flex items-center gap-4 border-t px-4 py-2 text-[11px]">
            <span><kbd className="font-mono">↑↓</kbd> navigate</span>
            <span><kbd className="font-mono">Enter</kbd> open</span>
            <span className="ml-auto">Results come from this workspace only</span>
          </div>
        </DialogPrimitive.Content>
  );
}
