"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { navigationItems } from "@/lib/navigation";
import { cn } from "@/lib/utils";

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

interface SidebarNavProps {
  orientation?: "vertical" | "horizontal";
}

export function SidebarNav({ orientation = "vertical" }: SidebarNavProps) {
  const pathname = usePathname();
  const vertical = orientation === "vertical";

  return (
    <nav aria-label="Primary">
      <ul className={cn(vertical ? "flex flex-col gap-0.5" : "flex gap-1 overflow-x-auto pb-1")}>
        {navigationItems.map((item) => {
          const active = isActive(pathname, item.href);
          const Icon = item.icon;
          return (
            <li key={item.href} className="shrink-0">
              <Link
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors",
                  "focus-visible:ring-ring/50 outline-none focus-visible:ring-3",
                  active
                    ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                    : "text-muted-foreground hover:bg-sidebar-accent/60 hover:text-foreground",
                )}
              >
                <Icon className="size-4 shrink-0" aria-hidden />
                <span>{item.label}</span>
                {vertical && item.status === "planned" ? (
                  <span
                    className="text-muted-foreground ml-auto text-[11px] tabular-nums"
                    title={`Planned for Milestone ${item.milestone}`}
                  >
                    M{item.milestone}
                  </span>
                ) : null}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
