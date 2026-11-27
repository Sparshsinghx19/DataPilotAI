import { apiRequest } from "@/lib/api/client";

/** Mirrors app/schemas/auth.py. */
export type WorkspaceRole = "owner" | "admin" | "member" | "viewer";

export interface User {
  id: string;
  email: string;
  display_name: string | null;
  created_at: string;
}

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  role: WorkspaceRole;
  is_personal: boolean;
}

export interface SessionResponse {
  user: User;
  workspaces: Workspace[];
  default_workspace_id: string | null;
}

const JSON_HEADERS = { "Content-Type": "application/json" } as const;

export function getSession(signal?: AbortSignal): Promise<SessionResponse> {
  return apiRequest<SessionResponse>("/api/v1/auth/me", { signal, cache: "no-store" });
}

export function login(email: string, password: string): Promise<SessionResponse> {
  return apiRequest<SessionResponse>("/api/v1/auth/login", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ email, password }),
  });
}

export function register(
  email: string,
  password: string,
  displayName?: string,
): Promise<SessionResponse> {
  return apiRequest<SessionResponse>("/api/v1/auth/register", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ email, password, display_name: displayName || null }),
  });
}

export function logout(): Promise<void> {
  return apiRequest<void>("/api/v1/auth/logout", { method: "POST" });
}

export function logoutEverywhere(): Promise<void> {
  return apiRequest<void>("/api/v1/auth/logout-all", { method: "POST" });
}

export function updateProfile(displayName: string | null): Promise<SessionResponse> {
  return apiRequest<SessionResponse>("/api/v1/auth/me", {
    method: "PATCH",
    headers: JSON_HEADERS,
    body: JSON.stringify({ display_name: displayName }),
  });
}

export function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  return apiRequest<void>("/api/v1/auth/password", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}
