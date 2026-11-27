"use client";

import Link from "next/link";
import { useState } from "react";
import { AlertCircle, Layers, Loader2 } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { login, register } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";

export const PASSWORD_MIN_LENGTH = 12;

function messageFor(err: unknown): string {
  if (!(err instanceof ApiError)) return "Something went wrong. Try again.";
  switch (err.code) {
    case "rate_limited":
      return "Too many attempts. Wait a few minutes and try again.";
    case "network_error":
    case "timeout":
      return "The DataPilot API could not be reached. Check your connection and try again.";
    case "validation_error":
      return "Check the highlighted fields and try again.";
    default:
      return err.message;
  }
}

export function AuthForm({ mode }: { mode: "login" | "register" }) {
  const { applySession } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const isRegister = mode === "register";

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (isRegister) {
      if (password.length < PASSWORD_MIN_LENGTH) {
        setError(`Password must be at least ${PASSWORD_MIN_LENGTH} characters.`);
        return;
      }
      if (password !== confirm) {
        setError("Passwords do not match.");
        return;
      }
    }
    setSubmitting(true);
    try {
      const session = isRegister
        ? await register(email, password, displayName.trim() || undefined)
        : await login(email, password);
      // AuthGate redirects to ?next= (or the dashboard) once the session is applied.
      applySession(session);
    } catch (err) {
      setError(messageFor(err));
      setSubmitting(false);
    }
  }

  return (
    <div className="bg-muted/30 flex min-h-svh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2">
        <span className="bg-primary text-primary-foreground flex size-8 items-center justify-center rounded-md">
          <Layers className="size-4" aria-hidden />
        </span>
        <span className="text-base font-semibold tracking-tight">DataPilot AI</span>
      </div>
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-lg">{isRegister ? "Create your account" : "Sign in"}</CardTitle>
          <CardDescription>
            {isRegister
              ? "You get a private workspace. Your documents and datasets are visible only to you."
              : "Use the email and password for your DataPilot account."}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={handleSubmit} noValidate={false}>
            {isRegister ? (
              <div className="space-y-1.5">
                <Label htmlFor="display_name">Name (optional)</Label>
                <Input
                  id="display_name"
                  autoComplete="name"
                  maxLength={120}
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                />
              </div>
            ) : null}
            <div className="space-y-1.5">
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                autoComplete="email"
                required
                maxLength={320}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete={isRegister ? "new-password" : "current-password"}
                required
                minLength={isRegister ? PASSWORD_MIN_LENGTH : undefined}
                maxLength={128}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                aria-describedby={isRegister ? "password-hint" : undefined}
              />
              {isRegister ? (
                <p id="password-hint" className="text-muted-foreground text-xs">
                  At least {PASSWORD_MIN_LENGTH} characters. A passphrase works well.
                </p>
              ) : null}
            </div>
            {isRegister ? (
              <div className="space-y-1.5">
                <Label htmlFor="confirm">Confirm password</Label>
                <Input
                  id="confirm"
                  type="password"
                  autoComplete="new-password"
                  required
                  maxLength={128}
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                />
              </div>
            ) : null}

            {error ? (
              <div
                role="alert"
                className="border-destructive/20 bg-destructive/5 text-destructive flex items-start gap-2 rounded-md border p-3 text-sm"
              >
                <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span>{error}</span>
              </div>
            ) : null}

            <Button type="submit" className="w-full" disabled={submitting}>
              {submitting ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
              {isRegister ? "Create account" : "Sign in"}
            </Button>
          </form>
          <p className="text-muted-foreground mt-6 text-center text-sm">
            {isRegister ? "Already have an account? " : "New to DataPilot? "}
            <Link
              href={isRegister ? "/login" : "/register"}
              className="text-foreground font-medium underline-offset-4 hover:underline"
            >
              {isRegister ? "Sign in" : "Create an account"}
            </Link>
          </p>
        </CardContent>
      </Card>
    </div>
  );
}
