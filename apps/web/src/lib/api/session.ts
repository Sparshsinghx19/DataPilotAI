/**
 * Browser-side session state shared by the API client.
 *
 * The session itself is an HttpOnly cookie set by the API; JavaScript never sees the token.
 * This module only remembers which workspace the user selected (sent as `X-Workspace-Id`,
 * which the API membership-checks) and lets the client signal "session ended".
 */

const WORKSPACE_KEY = "datapilot.workspace";
export const SESSION_EXPIRED_EVENT = "datapilot:session-expired";

let activeWorkspaceId: string | null = null;

export function getActiveWorkspaceId(): string | null {
  if (activeWorkspaceId === null && typeof window !== "undefined") {
    try {
      activeWorkspaceId = window.localStorage.getItem(WORKSPACE_KEY);
    } catch {
      activeWorkspaceId = null;
    }
  }
  return activeWorkspaceId;
}

export function setActiveWorkspaceId(id: string | null): void {
  activeWorkspaceId = id;
  if (typeof window === "undefined") return;
  try {
    if (id) window.localStorage.setItem(WORKSPACE_KEY, id);
    else window.localStorage.removeItem(WORKSPACE_KEY);
  } catch {
    // Storage may be unavailable (private mode); the in-memory value still applies.
  }
}

export function notifySessionExpired(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}

/*
 * Session check gate. The protected page tree is rendered (hidden) before the session is known
 * so the route can be prerendered and validated; its data requests must not run until the
 * check settles (they would carry no session or a stale workspace), and must not run at all
 * when there is no session.
 */
export type SessionState = "pending" | "active" | "none" | "unknown";

let sessionState: SessionState = "unknown";
let authCheck: { promise: Promise<void>; resolve: () => void } | null = null;

/** Called by the auth provider before its children render. Idempotent. */
export function beginAuthCheck(): void {
  if (authCheck) return;
  let resolve!: () => void;
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  authCheck = { promise, resolve };
  sessionState = "pending";
}

/**
 * Record the session outcome and release waiting requests: `active` (signed in), `none`
 * (signed out; data requests fail locally without a network call) or `unknown` (the API could
 * not be reached; requests proceed and surface their own errors).
 */
export function setSessionState(state: Exclude<SessionState, "pending">): void {
  sessionState = state;
  authCheck?.resolve();
}

/** Waits for the initial session check, then reports whether data requests may be sent. */
export async function sessionAllowsRequests(): Promise<boolean> {
  if (authCheck) await authCheck.promise;
  return sessionState !== "none";
}
