"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { getSession, logout, type SessionResponse, type Workspace } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";
import {
  beginAuthCheck,
  setSessionState,
  getActiveWorkspaceId,
  SESSION_EXPIRED_EVENT,
  setActiveWorkspaceId,
} from "@/lib/api/session";

export type AuthStatus = "loading" | "authenticated" | "anonymous" | "error";

interface AuthContextValue {
  status: AuthStatus;
  session: SessionResponse | null;
  /** Message shown when the session could not be checked (API unreachable). */
  error: string | null;
  activeWorkspace: Workspace | null;
  /** Called after login/register/profile updates with the API's session payload. */
  applySession: (session: SessionResponse) => void;
  selectWorkspace: (workspaceId: string) => void;
  signOut: () => Promise<void>;
  retry: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function pickWorkspace(session: SessionResponse): string | null {
  const stored = getActiveWorkspaceId();
  if (stored && session.workspaces.some((w) => w.id === stored)) return stored;
  return session.default_workspace_id;
}

/**
 * Client-side view of the server session. It decides what to render, never what is allowed:
 * every API call is authenticated and authorised by the backend.
 */
export function AuthProvider({ children }: { children: React.ReactNode }) {
  // Runs during the first render, before any child effect can issue a data request.
  useState(beginAuthCheck);
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [session, setSession] = useState<SessionResponse | null>(null);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  const applySession = useCallback((next: SessionResponse) => {
    const chosen = pickWorkspace(next);
    setActiveWorkspaceId(chosen);
    setSessionState("active");
    setWorkspaceId(chosen);
    setSession(next);
    setError(null);
    setStatus("authenticated");
  }, []);

  const clearSession = useCallback(() => {
    setSessionState("none");
    setSession(null);
    setStatus("anonymous");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    getSession(controller.signal)
      .then(applySession)
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 401) {
          clearSession();
        } else {
          setSessionState("unknown");
          setError(err instanceof ApiError ? err.message : "The API could not be reached.");
          setStatus("error");
        }
      });
    return () => controller.abort();
  }, [applySession, clearSession, attempt]);

  useEffect(() => {
    window.addEventListener(SESSION_EXPIRED_EVENT, clearSession);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, clearSession);
  }, [clearSession]);

  const selectWorkspace = useCallback(
    (id: string) => {
      if (!session?.workspaces.some((w) => w.id === id)) return;
      setActiveWorkspaceId(id);
      setWorkspaceId(id);
    },
    [session],
  );

  const signOut = useCallback(async () => {
    try {
      await logout();
    } finally {
      setActiveWorkspaceId(null);
      clearSession();
    }
  }, [clearSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      session,
      error,
      activeWorkspace: session?.workspaces.find((w) => w.id === workspaceId) ?? null,
      applySession,
      selectWorkspace,
      signOut,
      retry: () => {
        setStatus("loading");
        setAttempt((n) => n + 1);
      },
    }),
    [status, session, error, workspaceId, applySession, selectWorkspace, signOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
