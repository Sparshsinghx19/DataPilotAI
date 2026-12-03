import Link from "next/link";
import { Layers } from "lucide-react";

import { UserMenu } from "@/components/auth/user-menu";
import { SidebarNav } from "@/components/layout/sidebar-nav";
import { AlertBell } from "@/components/operations/alert-bell";

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2 rounded-md outline-none focus-visible:ring-3 focus-visible:ring-ring/50">
      <span className="bg-primary text-primary-foreground flex size-7 items-center justify-center rounded-md">
        <Layers className="size-4" aria-hidden />
      </span>
      <span className="text-sm font-semibold tracking-tight">DataPilot AI</span>
    </Link>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-svh">
      <aside className="bg-sidebar text-sidebar-foreground hidden w-60 shrink-0 flex-col border-r md:flex">
        <div className="flex h-14 items-center justify-between border-b px-4">
          <Brand />
          <AlertBell />
        </div>
        <div className="flex-1 overflow-y-auto p-3">
          <SidebarNav />
        </div>
        <div className="border-t p-3">
          <UserMenu />
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="bg-sidebar border-b px-4 pt-3 md:hidden">
          <div className="mb-2 flex items-center justify-between gap-2">
            <Brand />
            <div className="flex items-center gap-1">
              <AlertBell />
              <UserMenu compact />
            </div>
          </div>
          <SidebarNav orientation="horizontal" />
        </header>
        <main className="flex-1 px-4 py-6 md:px-8 md:py-8">
          <div className="mx-auto w-full max-w-6xl">{children}</div>
        </main>
      </div>
    </div>
  );
}
