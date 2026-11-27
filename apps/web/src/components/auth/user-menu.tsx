"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Building2, ChevronsUpDown, Gauge, LogOut, UserRound } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

function initials(name: string): string {
  const parts = name.replace(/@.*/, "").split(/[\s._-]+/).filter(Boolean);
  return (parts[0]?.[0] ?? "?").toUpperCase() + (parts[1]?.[0] ?? "").toUpperCase();
}

export function UserMenu({ compact = false }: { compact?: boolean }) {
  const { session, activeWorkspace, selectWorkspace, signOut } = useAuth();
  const router = useRouter();
  const [signingOut, setSigningOut] = useState(false);
  if (!session) return null;

  const { user, workspaces } = session;
  const label = user.display_name || user.email;

  async function handleSignOut() {
    setSigningOut(true);
    try {
      await signOut();
    } finally {
      router.replace("/login");
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        className={cn(
          "hover:bg-sidebar-accent/60 focus-visible:ring-ring/50 flex items-center gap-2.5 rounded-md text-left outline-none focus-visible:ring-3",
          compact ? "p-1" : "w-full px-2 py-1.5",
        )}
        aria-label="Account menu"
      >
        <span className="bg-primary/10 text-primary flex size-7 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold">
          {initials(label)}
        </span>
        {compact ? null : (
          <>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{label}</span>
              <span className="text-muted-foreground block truncate text-xs">
                {activeWorkspace?.name ?? "No workspace"}
              </span>
            </span>
            <ChevronsUpDown className="text-muted-foreground size-3.5 shrink-0" aria-hidden />
          </>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align={compact ? "end" : "start"} side={compact ? "bottom" : "top"} className="w-64">
        <DropdownMenuLabel className="font-normal">
          <span className="block truncate text-sm font-medium">{label}</span>
          {user.display_name ? (
            <span className="text-muted-foreground block truncate text-xs">{user.email}</span>
          ) : null}
        </DropdownMenuLabel>
        {workspaces.length > 1 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="text-muted-foreground text-xs">Workspace</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={activeWorkspace?.id ?? ""} onValueChange={selectWorkspace}>
              {workspaces.map((workspace) => (
                <DropdownMenuRadioItem key={workspace.id} value={workspace.id}>
                  <Building2 className="text-muted-foreground size-3.5" aria-hidden />
                  <span className="truncate">{workspace.name}</span>
                  <span className="text-muted-foreground ml-auto text-[11px] capitalize">{workspace.role}</span>
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/account">
            <UserRound className="size-4" aria-hidden />
            Account settings
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/account#usage">
            <Gauge className="size-4" aria-hidden />
            Usage and limits
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={handleSignOut} disabled={signingOut}>
          <LogOut className="size-4" aria-hidden />
          {signingOut ? "Signing out…" : "Sign out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
