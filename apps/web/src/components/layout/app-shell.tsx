"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  Building2,
  ChevronRight,
  ChevronsUpDown,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  Sun,
  Upload,
  Menu,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { UserMenu } from "@/components/auth/user-menu";
import { BrandMark } from "@/components/layout/brand";
import { Toaster } from "@/components/common/feedback";
import { CommandPalette, useCommandPalette } from "@/components/layout/command-palette";
import { useStoredFlag, useTheme, type ThemePreference } from "@/components/layout/theme";
import { AlertBell } from "@/components/operations/alert-bell";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { MODULE_GROUPS, navigationItems, type PlatformModule } from "@/lib/navigation";
import { cn } from "@/lib/utils";

// ------------------------------------------------------------------------------ breadcrumbs

/** Pages may add one contextual crumb (a pipeline or dataset name) after the module crumb. */
const CrumbContext = createContext<(crumb: string | null) => void>(() => undefined);

export function usePageCrumb(crumb: string | null) {
  const set = useContext(CrumbContext);
  useEffect(() => {
    set(crumb);
    return () => set(null);
  }, [crumb, set]);
}

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function currentModule(pathname: string): PlatformModule | undefined {
  return navigationItems.find((item) => item.href !== "/" && isActive(pathname, item.href)) ??
    (pathname === "/" ? navigationItems[0] : undefined);
}

// ----------------------------------------------------------------------------------- brand

// ---------------------------------------------------------------------------- workspace

function WorkspaceSwitcher({ collapsed }: { collapsed: boolean }) {
  const { session, activeWorkspace, selectWorkspace } = useAuth();
  if (!session) return null;
  const name = activeWorkspace?.name ?? "No workspace";
  const initial = name.slice(0, 1).toUpperCase();
  const trigger = (
    <DropdownMenuTrigger
      className={cn(
        "group/ws hover:bg-sidebar-accent focus-visible:ring-ring/50 flex w-full items-center gap-2.5 rounded-lg border border-transparent text-left transition-colors outline-none hover:border-sidebar-border focus-visible:ring-3",
        collapsed ? "justify-center p-1.5" : "px-2 py-1.5",
      )}
      aria-label={`Workspace: ${name}. Switch workspace`}
    >
      <span className="bg-foreground/[0.06] text-foreground ring-foreground/10 flex size-7 shrink-0 items-center justify-center rounded-md text-xs font-semibold ring-1">
        {initial}
      </span>
      {collapsed ? null : (
        <>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[13px] font-semibold">{name}</span>
            <span className="text-muted-foreground block text-[11px] capitalize">{activeWorkspace?.role ?? ""} workspace</span>
          </span>
          <ChevronsUpDown className="text-muted-foreground size-3.5 shrink-0" aria-hidden />
        </>
      )}
    </DropdownMenuTrigger>
  );
  return (
    <DropdownMenu>
      {trigger}
      <DropdownMenuContent align="start" side={collapsed ? "right" : "bottom"} className="w-64">
        <DropdownMenuLabel className="text-muted-foreground text-xs">Workspaces</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={activeWorkspace?.id ?? ""} onValueChange={selectWorkspace}>
          {session.workspaces.map((workspace) => (
            <DropdownMenuRadioItem key={workspace.id} value={workspace.id}>
              <Building2 className="text-muted-foreground size-3.5" aria-hidden />
              <span className="truncate">{workspace.name}</span>
              <span className="text-muted-foreground ml-auto text-[11px] capitalize">{workspace.role}</span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        {session.workspaces.length === 1 ? (
          <>
            <DropdownMenuSeparator />
            <p className="text-muted-foreground px-2 py-1.5 text-xs">You belong to one workspace.</p>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// ------------------------------------------------------------------------------- navigation

function NavList({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const pathname = usePathname();
  const listRef = useRef<HTMLDivElement>(null);
  const [indicator, setIndicator] = useState<{ top: number; height: number } | null>(null);

  // One indicator glides between items instead of each item toggling its own highlight.
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const measure = () => {
      const active = list.querySelector<HTMLElement>('[aria-current="page"]');
      if (!active) return setIndicator(null);
      const base = list.getBoundingClientRect();
      const r = active.getBoundingClientRect();
      setIndicator({ top: r.top - base.top, height: r.height });
    };
    measure();
    // Fonts and the collapse transition change item positions after the first layout.
    const observer = new ResizeObserver(measure);
    observer.observe(list);
    return () => observer.disconnect();
  }, [pathname, collapsed]);

  return (
    <div ref={listRef} className="relative">
      {indicator ? (
        <span
          aria-hidden
          className="bg-sidebar-accent shadow-card ring-foreground/[0.06] pointer-events-none absolute inset-x-0 rounded-lg ring-1 transition-[transform,height] duration-300 ease-[var(--ease-out-quint)]"
          style={{ transform: `translateY(${indicator.top}px)`, height: indicator.height, top: 0 }}
        >
          <span className="bg-primary absolute top-1.5 bottom-1.5 -left-3 w-[3px] rounded-r-full" />
        </span>
      ) : null}
      {MODULE_GROUPS.map((group) => {
        const items = navigationItems.filter((item) => item.group === group);
        if (!items.length) return null;
        return (
          <div key={group} className="mb-3 last:mb-0">
            {collapsed ? (
              <div className="bg-sidebar-border mx-auto mb-2 h-px w-6 first:hidden" aria-hidden />
            ) : (
              <p className="eyebrow px-2.5 pt-1 pb-1.5">{group}</p>
            )}
            <ul className="flex flex-col gap-0.5">
              {items.map((item) => {
                const active = isActive(pathname, item.href);
                const Icon = item.icon;
                const link = (
                  <Link
                    href={item.href}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    aria-label={collapsed ? item.label : undefined}
                    className={cn(
                      "group/nav relative flex items-center gap-2.5 rounded-lg py-2 text-sm font-medium transition-colors duration-150",
                      "focus-visible:ring-ring/50 outline-none focus-visible:ring-3",
                      collapsed ? "justify-center px-0" : "px-2.5",
                      active ? "text-sidebar-accent-foreground" : "text-muted-foreground hover:text-foreground hover:bg-sidebar-accent/50",
                    )}
                  >
                    <Icon
                      className={cn(
                        "size-[18px] shrink-0 transition-colors",
                        active ? "text-primary" : "text-muted-foreground group-hover/nav:text-foreground",
                      )}
                      aria-hidden
                    />
                    {collapsed ? null : <span className="truncate">{item.label}</span>}
                  </Link>
                );
                return (
                  <li key={item.href}>
                    {collapsed ? (
                      <Tooltip>
                        <TooltipTrigger asChild>{link}</TooltipTrigger>
                        <TooltipContent side="right">{item.label}</TooltipContent>
                      </Tooltip>
                    ) : (
                      link
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
    </div>
  );
}

function SidebarBody({
  collapsed,
  onToggle,
  onNavigate,
}: {
  collapsed: boolean;
  onToggle?: () => void;
  onNavigate?: () => void;
}) {
  return (
    <div className="flex h-full flex-col">
      <div className={cn("flex h-14 items-center gap-2.5", collapsed ? "justify-center px-2" : "px-4")}>
        <Link href="/" onClick={onNavigate} className="focus-visible:ring-ring/50 flex items-center gap-2.5 rounded-lg outline-none focus-visible:ring-3" aria-label="DataPilot AI home">
          <BrandMark />
          {collapsed ? null : (
            <span className="leading-tight">
              <span className="block text-[15px] font-semibold tracking-tight">DataPilot</span>
              <span className="text-muted-foreground block text-[11px] font-medium">Governed data engineering</span>
            </span>
          )}
        </Link>
      </div>
      <div className={cn("pb-3", collapsed ? "px-2" : "px-3")}>
        <WorkspaceSwitcher collapsed={collapsed} />
      </div>
      <nav aria-label="Primary" className={cn("flex-1 overflow-y-auto pb-3", collapsed ? "px-2" : "px-3")}>
        <NavList collapsed={collapsed} onNavigate={onNavigate} />
      </nav>
      <div className={cn("border-sidebar-border space-y-1 border-t py-2", collapsed ? "px-2" : "px-3")}>
        {onToggle ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                onClick={onToggle}
                className={cn(
                  "text-muted-foreground hover:text-foreground hover:bg-sidebar-accent/60 focus-visible:ring-ring/50 flex w-full items-center gap-2.5 rounded-lg py-1.5 text-[13px] font-medium transition-colors outline-none focus-visible:ring-3",
                  collapsed ? "justify-center" : "px-2.5",
                )}
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              >
                {collapsed ? <PanelLeftOpen className="size-4" aria-hidden /> : <PanelLeftClose className="size-4" aria-hidden />}
                {collapsed ? null : (
                  <>
                    Collapse
                    <kbd className="text-muted-foreground/80 ml-auto font-mono text-[10px]">Ctrl B</kbd>
                  </>
                )}
              </button>
            </TooltipTrigger>
            {collapsed ? <TooltipContent side="right">Expand sidebar (Ctrl B)</TooltipContent> : null}
          </Tooltip>
        ) : null}
        <UserMenu compact={collapsed} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------- top bar

const THEME_ICON = { light: Sun, dark: Moon, system: Monitor };

function ThemeSwitcher() {
  const { preference, resolved, setPreference } = useTheme();
  const Icon = preference === "system" ? Monitor : resolved === "dark" ? Moon : Sun;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        className="text-muted-foreground hover:text-foreground hover:bg-muted focus-visible:ring-ring/50 inline-flex size-8 items-center justify-center rounded-lg transition-colors outline-none focus-visible:ring-3"
        aria-label={`Theme: ${preference}`}
      >
        <Icon className="size-4" aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-40">
        <DropdownMenuLabel className="text-muted-foreground text-xs">Appearance</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={preference} onValueChange={(v) => setPreference(v as ThemePreference)}>
          {(["light", "dark", "system"] as const).map((t) => {
            const I = THEME_ICON[t];
            return (
              <DropdownMenuRadioItem key={t} value={t} className="capitalize">
                <I className="size-3.5" aria-hidden /> {t}
              </DropdownMenuRadioItem>
            );
          })}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

const CONTEXT_ACTIONS: Record<string, { label: string; href: string; icon: typeof Plus }> = {
  "/pipelines": { label: "New plan", href: "/pipelines?new=1", icon: Plus },
  "/datasets": { label: "Upload dataset", href: "/datasets?upload=1", icon: Upload },
};

function TopBar({ crumb, onOpenMenu, onSearch }: { crumb: string | null; onOpenMenu: () => void; onSearch: () => void }) {
  const pathname = usePathname();
  const { activeWorkspace } = useAuth();
  const mod = currentModule(pathname);
  const action = mod ? CONTEXT_ACTIONS[mod.href] : undefined;
  return (
    <header className="glass border-border/70 sticky top-0 z-30 flex h-14 items-center gap-3 border-b px-3 md:px-5">
      <button
        type="button"
        onClick={onOpenMenu}
        className="text-muted-foreground hover:bg-muted focus-visible:ring-ring/50 inline-flex size-8 items-center justify-center rounded-lg outline-none focus-visible:ring-3 lg:hidden"
        aria-label="Open navigation"
      >
        <Menu className="size-4" aria-hidden />
      </button>
      <nav aria-label="Breadcrumb" className="min-w-0 flex-1">
        <ol className="flex min-w-0 items-center gap-1.5 text-sm">
          <li className="text-muted-foreground hidden truncate sm:block">{activeWorkspace?.name ?? "Workspace"}</li>
          {mod ? (
            <>
              <li aria-hidden className="hidden sm:block"><ChevronRight className="text-muted-foreground/60 size-3.5 shrink-0" /></li>
              <li className={cn("truncate", crumb ? "text-muted-foreground" : "font-semibold")}>
                {crumb ? <Link href={mod.href} className="hover:text-foreground transition-colors">{mod.label}</Link> : mod.label}
              </li>
            </>
          ) : null}
          {crumb ? (
            <>
              <li aria-hidden><ChevronRight className="text-muted-foreground/60 size-3.5 shrink-0" /></li>
              <li className="animate-fade-in truncate font-mono text-[13px] font-semibold" aria-current="page">
                {crumb}
              </li>
            </>
          ) : null}
        </ol>
      </nav>
      <button
        type="button"
        onClick={onSearch}
        className="text-muted-foreground hover:text-foreground hover:border-foreground/20 bg-background/60 focus-visible:ring-ring/50 shadow-control hidden h-8 w-64 items-center gap-2 rounded-lg border px-2.5 text-[13px] transition-colors outline-none focus-visible:ring-3 lg:flex"
      >
        <Search className="size-3.5" aria-hidden />
        <span className="flex-1 text-left">Search or jump to…</span>
        <kbd className="bg-muted rounded px-1.5 py-0.5 font-mono text-[10px] font-medium">Ctrl K</kbd>
      </button>
      <button
        type="button"
        onClick={onSearch}
        className="text-muted-foreground hover:bg-muted focus-visible:ring-ring/50 inline-flex size-8 items-center justify-center rounded-lg outline-none focus-visible:ring-3 lg:hidden"
        aria-label="Search"
      >
        <Search className="size-4" aria-hidden />
      </button>
      {action ? (
        <Link
          href={action.href}
          className="bg-primary text-primary-foreground shadow-control hover:bg-primary/90 focus-visible:ring-ring/50 hidden h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] font-medium transition-colors outline-none focus-visible:ring-3 sm:inline-flex"
        >
          <action.icon className="size-3.5" aria-hidden />
          {action.label}
        </Link>
      ) : null}
      <div className="bg-border mx-0.5 hidden h-5 w-px sm:block" aria-hidden />
      <ThemeSwitcher />
      <AlertBell className="size-8 rounded-lg" />
    </header>
  );
}

// ------------------------------------------------------------------------------------ shell

export function AppShell({ children }: { children: React.ReactNode }) {
  const [collapsed, setCollapsed] = useStoredFlag("dp-sidebar-collapsed", false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [crumb, setCrumb] = useState<string | null>(null);
  const palette = useCommandPalette();
  const pathname = usePathname();

  const toggle = useCallback(() => setCollapsed(!collapsed), [collapsed, setCollapsed]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b" && !e.shiftKey) {
        e.preventDefault();
        toggle();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [toggle]);
  // Close the mobile navigation after a route change (adjusted during render, not in an effect).
  const [navPath, setNavPath] = useState(pathname);
  if (navPath !== pathname) {
    setNavPath(pathname);
    setMobileOpen(false);
  }

  return (
    <>
      <CrumbContext.Provider value={setCrumb}>
        <div className="flex min-h-svh">
          <aside
            className={cn(
              "bg-sidebar text-sidebar-foreground border-sidebar-border sticky top-0 hidden h-svh shrink-0 border-r transition-[width] duration-300 ease-[var(--ease-out-quint)] lg:block",
              collapsed ? "w-[4.25rem]" : "w-64",
            )}
          >
            <SidebarBody collapsed={collapsed} onToggle={toggle} />
          </aside>

          <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
            <SheetContent side="left" className="bg-sidebar w-72 p-0" showCloseButton={false}>
              <SheetTitle className="sr-only">Navigation</SheetTitle>
              <SidebarBody collapsed={false} onNavigate={() => setMobileOpen(false)} />
            </SheetContent>
          </Sheet>

          <div className="flex min-w-0 flex-1 flex-col">
            <TopBar crumb={crumb} onOpenMenu={() => setMobileOpen(true)} onSearch={() => palette.setOpen(true)} />
            <main className="flex-1 px-4 py-5 md:px-6 md:py-6 xl:px-8">
              <div className="mx-auto w-full max-w-[1760px]">{children}</div>
            </main>
          </div>
        </div>
        <CommandPalette open={palette.open} onOpenChange={palette.setOpen} />
        <Toaster />
      </CrumbContext.Provider>
    </>
  );
}

