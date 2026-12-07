"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { AlertCircle, Loader2 } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { AppShell } from "@/components/layout/app-shell";
import { Button } from "@/components/ui/button";

/** Routes reachable without a session. Everything else requires one. */
export const PUBLIC_ROUTES = ["/login", "/register", "/forgot-password", "/reset-password", "/verify-email"];
/** Account-recovery links work whether or not someone is signed in (no redirect, no shell). */
const RECOVERY_ROUTES = ["/forgot-password", "/reset-password", "/verify-email"];

function matches(routes: string[], pathname: string): boolean {
  return routes.some((route) => pathname === route || pathname.startsWith(`${route}/`));
}

export function isPublicRoute(pathname: string): boolean {
  return matches(PUBLIC_ROUTES, pathname);
}

/** Only same-origin relative paths are accepted as a post-login destination. */
export function safeNext(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) return "/";
  return isPublicRoute(raw) ? "/" : raw;
}

function FullScreen({ children }: { children: React.ReactNode }) {
  return <div className="flex min-h-svh items-center justify-center px-4">{children}</div>;
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const { status, error, retry, activeWorkspace } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const isPublic = isPublicRoute(pathname);
  const isRecovery = matches(RECOVERY_ROUTES, pathname);

  useEffect(() => {
    if (status === "anonymous" && !isPublic) {
      const next = `${pathname}${window.location.search}`;
      router.replace(next === "/" ? "/login" : `/login?next=${encodeURIComponent(next)}`);
    }
    if (status === "authenticated" && isPublic && !isRecovery) {
      router.replace(safeNext(new URLSearchParams(window.location.search).get("next")));
    }
  }, [status, isPublic, isRecovery, pathname, router]);

  // The page segment is always part of the rendered tree: the server (and Cache Components'
  // prerender/instant-navigation validation) has no session, so dropping `children` there
  // would drop the route segment. Until a session is confirmed the tree stays `hidden` and
  // `inert`, and its data requests wait for the session check (lib/api/session.ts). Only the
  // route's static markup is in that tree; per-user data is fetched with the session cookie
  // after authentication, so nothing private is prerendered or cached.
  if (isRecovery || (isPublic && status !== "authenticated")) {
    return <>{children}</>;
  }
  if (isPublic || status !== "authenticated") {
    return (
      <>
        {status === "error" ? (
          <FullScreen>
            <div className="flex max-w-sm flex-col items-center gap-3 text-center">
              <AlertCircle className="text-destructive size-6" aria-hidden />
              <p className="text-sm font-medium">Unable to verify your session</p>
              <p className="text-muted-foreground text-sm">{error}</p>
              <Button variant="outline" size="sm" onClick={retry}>
                Try again
              </Button>
            </div>
          </FullScreen>
        ) : (
          <FullScreen>
            <Loader2 className="text-muted-foreground size-5 animate-spin" aria-label="Loading" />
          </FullScreen>
        )}
        <div hidden inert>
          {children}
        </div>
      </>
    );
  }
  // Remount page state when the workspace changes so no data from the previous one lingers.
  return (
    <AppShell>
      <div key={activeWorkspace?.id ?? "none"} className="contents">
        {children}
      </div>
    </AppShell>
  );
}
