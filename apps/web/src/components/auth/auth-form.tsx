"use client";

import Link from "next/link";
import { useState } from "react";
import { AlertCircle, Box, ListChecks, Loader2, ShieldCheck, Stamp } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { BrandMark } from "@/components/layout/brand";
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
    <div className="grid min-h-svh lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <aside className="bg-canvas relative hidden overflow-hidden border-r lg:flex lg:flex-col lg:justify-between lg:p-12">
        <div className="brand-gradient pointer-events-none absolute -top-40 -left-40 size-[28rem] rounded-full opacity-[0.14] blur-3xl" aria-hidden />
        <div className="relative flex items-center gap-2.5">
          <BrandMark />
          <span className="text-base font-semibold tracking-tight">DataPilot AI</span>
        </div>
        <div className="relative max-w-md">
          <h2 className="text-3xl leading-tight font-semibold tracking-tight text-balance">Governed data pipelines, from requirement to approved run.</h2>
          <ul className="mt-8 space-y-5">
            {PRINCIPLES.map((p) => (
              <li key={p.title} className="flex gap-3.5">
                <span className="bg-card text-primary ring-foreground/[0.08] shadow-card flex size-9 shrink-0 items-center justify-center rounded-lg ring-1">
                  <p.icon className="size-4" aria-hidden />
                </span>
                <span>
                  <span className="block text-sm font-semibold">{p.title}</span>
                  <span className="text-muted-foreground block text-[13px] leading-relaxed">{p.text}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
        <p className="text-muted-foreground relative text-xs">Each workspace is isolated. Your documents and datasets are visible only to its members.</p>
      </aside>
      <main className="flex flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5 lg:hidden">
        <BrandMark />
        <span className="text-base font-semibold tracking-tight">DataPilot AI</span>
      </div>
      <Card className="animate-fade-up w-full max-w-sm">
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
      </main>
    </div>
  );
}

const PRINCIPLES = [
  { icon: ListChecks, title: "Structured plans, allowlisted operations", text: "The model proposes a typed specification. Deterministic code validates and compiles it." },
  { icon: ShieldCheck, title: "Validated before it can run", text: "Requirement coverage, policy compliance and synthetic tests decide readiness." },
  { icon: Stamp, title: "Your approval is required", text: "Nothing executes without a recorded approval of the exact version." },
  { icon: Box, title: "Isolated execution", text: "Runs happen in a restricted sandbox with no network access." },
];
