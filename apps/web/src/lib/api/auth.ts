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

/** Public sign-up and recovery capabilities of the deployment (GET /auth/options). */
export interface AuthOptions {
  registration_enabled: boolean;
  email_verification_required: boolean;
  password_reset_available: boolean;
  turnstile_site_key: string | null;
}

/** `verification_required`: no session yet; a confirmation link was emailed. */
export interface RegisterResponse {
  verification_required: boolean;
  session: SessionResponse | null;
  message: string | null;
}

export interface AcceptedResponse {
  status: "accepted";
  message: string;
}

export function getAuthOptions(signal?: AbortSignal): Promise<AuthOptions> {
  return apiRequest<AuthOptions>("/api/v1/auth/options", { signal, cache: "no-store" });
}

export function register(
  email: string,
  password: string,
  displayName?: string,
  captchaToken?: string | null,
): Promise<RegisterResponse> {
  return apiRequest<RegisterResponse>("/api/v1/auth/register", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({
      email,
      password,
      display_name: displayName || null,
      captcha_token: captchaToken ?? null,
    }),
  });
}

export function verifyEmail(token: string): Promise<void> {
  return apiRequest<void>("/api/v1/auth/verify-email", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ token }),
  });
}

export function resendVerification(email: string, captchaToken?: string | null): Promise<AcceptedResponse> {
  return apiRequest<AcceptedResponse>("/api/v1/auth/verify-email/resend", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ email, captcha_token: captchaToken ?? null }),
  });
}

export function requestPasswordReset(email: string, captchaToken?: string | null): Promise<AcceptedResponse> {
  return apiRequest<AcceptedResponse>("/api/v1/auth/password-reset", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ email, captcha_token: captchaToken ?? null }),
  });
}

export function confirmPasswordReset(token: string, newPassword: string): Promise<void> {
  return apiRequest<void>("/api/v1/auth/password-reset/confirm", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ token, new_password: newPassword }),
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
