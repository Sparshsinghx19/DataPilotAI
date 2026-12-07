"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, Loader2 } from "lucide-react";

import { PASSWORD_MIN_LENGTH, useAuthOptions } from "@/components/auth/auth-form";
import { Turnstile } from "@/components/auth/turnstile";
import { BrandMark } from "@/components/layout/brand";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { confirmPasswordReset, requestPasswordReset, verifyEmail } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";

/** Tokens arrive in the URL fragment (never sent to servers or logged); read and clear it. */
function useFragmentToken(): string | null | undefined {
  const [token, setToken] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    const value = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (value) window.history.replaceState(null, "", window.location.pathname);
    // Read once on mount from the browser-only fragment.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setToken(value);
  }, []);
  return token;
}

function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.code === "rate_limited") return "Too many attempts. Wait a few minutes and try again.";
    if (err.code === "captcha_failed") return "The human check did not pass. Complete it and try again.";
    return err.message;
  }
  return "Something went wrong. Try again.";
}

function Shell({ title, description, children }: { title: string; description: string; children: React.ReactNode }) {
  return (
    <main className="flex min-h-svh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5">
        <BrandMark />
        <span className="text-base font-semibold tracking-tight">DataPilot AI</span>
      </div>
      <Card className="animate-fade-up w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-lg">{title}</CardTitle>
          <CardDescription>{description}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">{children}</CardContent>
      </Card>
      <p className="text-muted-foreground mt-6 text-sm">
        <Link href="/login" className="text-foreground font-medium underline-offset-4 hover:underline">
          Back to sign in
        </Link>
      </p>
    </main>
  );
}

function Notice({ tone, children }: { tone: "error" | "success"; children: React.ReactNode }) {
  const error = tone === "error";
  const Icon = error ? AlertCircle : CheckCircle2;
  return (
    <div
      role={error ? "alert" : "status"}
      className={
        error
          ? "border-destructive/20 bg-destructive/5 text-destructive flex items-start gap-2 rounded-md border p-3 text-sm"
          : "border-success/25 bg-success/5 flex items-start gap-2 rounded-md border p-3 text-sm"
      }
    >
      <Icon className={error ? "mt-0.5 size-4 shrink-0" : "text-success mt-0.5 size-4 shrink-0"} aria-hidden />
      <span>{children}</span>
    </div>
  );
}

export function ForgotPassword() {
  const options = useAuthOptions();
  const siteKey = options?.turnstile_site_key ?? null;
  const [email, setEmail] = useState("");
  const [captcha, setCaptcha] = useState<string | null>(null);
  const [resetKey, setResetKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const onToken = useCallback((t: string | null) => setCaptcha(t), []);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (siteKey && !captcha) return setError("Complete the human check first.");
    setBusy(true);
    try {
      setDone((await requestPasswordReset(email.trim(), captcha)).message);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
      setResetKey((k) => k + 1);
    }
  }

  return (
    <Shell title="Reset your password" description="We email a single-use link to the address on your account.">
      {done ? (
        <Notice tone="success">{done}</Notice>
      ) : options && !options.password_reset_available ? (
        <Notice tone="error">Password reset is not available on this deployment.</Notice>
      ) : (
        <form className="space-y-4" onSubmit={submit}>
          <div className="space-y-1.5">
            <Label htmlFor="email">Email</Label>
            <Input id="email" type="email" autoComplete="email" required maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          {siteKey ? <Turnstile siteKey={siteKey} onToken={onToken} resetKey={resetKey} /> : null}
          {error ? <Notice tone="error">{error}</Notice> : null}
          <Button type="submit" className="w-full" disabled={busy}>
            {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
            Send reset link
          </Button>
        </form>
      )}
    </Shell>
  );
}

export function ResetPassword() {
  const token = useFragmentToken();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    if (password.length < PASSWORD_MIN_LENGTH) return setError(`Password must be at least ${PASSWORD_MIN_LENGTH} characters.`);
    if (password !== confirm) return setError("Passwords do not match.");
    if (!token) return;
    setBusy(true);
    try {
      await confirmPasswordReset(token, password);
      setDone(true);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Shell title="Choose a new password" description="Every signed-in session of your account is signed out.">
      {token === undefined ? (
        <Loader2 className="text-muted-foreground mx-auto size-5 animate-spin" aria-label="Loading" />
      ) : done ? (
        <>
          <Notice tone="success">Your password was changed. Sign in with the new password.</Notice>
          <Button asChild className="w-full"><Link href="/login">Sign in</Link></Button>
        </>
      ) : !token ? (
        <Notice tone="error">
          This link is incomplete. Open the link from the email again, or <Link href="/forgot-password" className="underline">request a new one</Link>.
        </Notice>
      ) : (
        <form className="space-y-4" onSubmit={submit}>
          <div className="space-y-1.5">
            <Label htmlFor="password">New password</Label>
            <Input id="password" type="password" autoComplete="new-password" required minLength={PASSWORD_MIN_LENGTH} maxLength={128} value={password} onChange={(e) => setPassword(e.target.value)} />
            <p className="text-muted-foreground text-xs">At least {PASSWORD_MIN_LENGTH} characters. A passphrase works well.</p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="confirm">Confirm password</Label>
            <Input id="confirm" type="password" autoComplete="new-password" required maxLength={128} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          </div>
          {error ? <Notice tone="error">{error}</Notice> : null}
          <Button type="submit" className="w-full" disabled={busy}>
            {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
            Set new password
          </Button>
        </form>
      )}
    </Shell>
  );
}

export function VerifyEmail() {
  const token = useFragmentToken();
  const [state, setState] = useState<"working" | "done" | "error">("working");
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (token === undefined || started.current) return;
    started.current = true;
    if (!token) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setState("error");
      setError("This link is incomplete. Open the link from the email again.");
      return;
    }
    verifyEmail(token)
      .then(() => setState("done"))
      .catch((err: unknown) => {
        setError(errorText(err));
        setState("error");
      });
  }, [token]);

  return (
    <Shell title="Confirm your email" description="Confirming the address activates your account.">
      {state === "working" ? (
        <p className="text-muted-foreground flex items-center gap-2 text-sm">
          <Loader2 className="size-4 animate-spin" aria-hidden /> Confirming…
        </p>
      ) : state === "done" ? (
        <>
          <Notice tone="success">Your email is confirmed. You can sign in now.</Notice>
          <Button asChild className="w-full"><Link href="/login">Sign in</Link></Button>
        </>
      ) : (
        <Notice tone="error">{error}</Notice>
      )}
    </Shell>
  );
}
