"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { CheckCircle2, Loader2 } from "lucide-react";

import { AIProcessingSection } from "@/components/account/ai-processing";
import { WorkspaceUsageSection } from "@/components/account/workspace-usage";
import { PASSWORD_MIN_LENGTH } from "@/components/auth/auth-form";
import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { changePassword, logoutEverywhere, updateProfile } from "@/lib/api/auth";
import { ApiError } from "@/lib/api/client";

type Notice = { kind: "ok" | "error"; text: string } | null;

function NoticeLine({ notice }: { notice: Notice }) {
  if (!notice) return null;
  return (
    <p
      role={notice.kind === "error" ? "alert" : "status"}
      className={notice.kind === "error" ? "text-destructive text-sm" : "flex items-center gap-1.5 text-sm text-success"}
    >
      {notice.kind === "ok" ? <CheckCircle2 className="size-4" aria-hidden /> : null}
      {notice.text}
    </p>
  );
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : "Something went wrong. Try again.";
}

export function AccountSettings() {
  const { session, activeWorkspace, applySession, signOut } = useAuth();
  const router = useRouter();
  const [displayName, setDisplayName] = useState(session?.user.display_name ?? "");
  const [profileNotice, setProfileNotice] = useState<Notice>(null);
  const [savingProfile, setSavingProfile] = useState(false);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [passwordNotice, setPasswordNotice] = useState<Notice>(null);
  const [savingPassword, setSavingPassword] = useState(false);
  const [endingSessions, setEndingSessions] = useState(false);

  if (!session) return null;

  async function saveProfile(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSavingProfile(true);
    setProfileNotice(null);
    try {
      applySession(await updateProfile(displayName.trim() || null));
      setProfileNotice({ kind: "ok", text: "Profile saved." });
    } catch (err) {
      setProfileNotice({ kind: "error", text: errorText(err) });
    } finally {
      setSavingProfile(false);
    }
  }

  async function savePassword(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPasswordNotice(null);
    if (next.length < PASSWORD_MIN_LENGTH) {
      setPasswordNotice({ kind: "error", text: `Use at least ${PASSWORD_MIN_LENGTH} characters.` });
      return;
    }
    if (next !== confirm) {
      setPasswordNotice({ kind: "error", text: "New passwords do not match." });
      return;
    }
    setSavingPassword(true);
    try {
      await changePassword(current, next);
      setCurrent("");
      setNext("");
      setConfirm("");
      setPasswordNotice({ kind: "ok", text: "Password changed. Other sessions were signed out." });
    } catch (err) {
      setPasswordNotice({ kind: "error", text: errorText(err) });
    } finally {
      setSavingPassword(false);
    }
  }

  async function endAllSessions() {
    setEndingSessions(true);
    try {
      await logoutEverywhere();
    } finally {
      await signOut().catch(() => undefined);
      router.replace("/login");
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <WorkspaceUsageSection />
      <AIProcessingSection />
      <Card>
        <CardHeader>
          <CardTitle>Profile</CardTitle>
          <CardDescription>Your sign-in email cannot be changed yet.</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={saveProfile}>
            <div className="space-y-1.5">
              <Label htmlFor="account-email">Email</Label>
              <Input id="account-email" value={session.user.email} disabled readOnly />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="account-name">Name</Label>
              <Input
                id="account-name"
                autoComplete="name"
                maxLength={120}
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </div>
            <NoticeLine notice={profileNotice} />
            <Button type="submit" disabled={savingProfile}>
              {savingProfile ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
              Save profile
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Password</CardTitle>
          <CardDescription>Changing it signs out every other session.</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={savePassword}>
            <div className="space-y-1.5">
              <Label htmlFor="current-password">Current password</Label>
              <Input
                id="current-password"
                type="password"
                autoComplete="current-password"
                required
                value={current}
                onChange={(e) => setCurrent(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="new-password">New password</Label>
              <Input
                id="new-password"
                type="password"
                autoComplete="new-password"
                required
                minLength={PASSWORD_MIN_LENGTH}
                maxLength={128}
                value={next}
                onChange={(e) => setNext(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="confirm-password">Confirm new password</Label>
              <Input
                id="confirm-password"
                type="password"
                autoComplete="new-password"
                required
                maxLength={128}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
              />
            </div>
            <NoticeLine notice={passwordNotice} />
            <Button type="submit" disabled={savingPassword}>
              {savingPassword ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
              Change password
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Workspaces</CardTitle>
          <CardDescription>Data is isolated per workspace. Switch from the account menu.</CardDescription>
        </CardHeader>
        <CardContent>
          <ul className="divide-y text-sm">
            {session.workspaces.map((workspace) => (
              <li key={workspace.id} className="flex items-center justify-between gap-3 py-2">
                <span className="truncate">{workspace.name}</span>
                <span className="flex shrink-0 items-center gap-2">
                  {workspace.id === activeWorkspace?.id ? <Badge>Active</Badge> : null}
                  <Badge variant="outline" className="capitalize">
                    {workspace.role}
                  </Badge>
                </span>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Sessions</CardTitle>
          <CardDescription>Sign out of DataPilot on every browser and device.</CardDescription>
        </CardHeader>
        <CardContent>
          <Button variant="outline" onClick={endAllSessions} disabled={endingSessions}>
            {endingSessions ? <Loader2 className="size-4 animate-spin" aria-hidden /> : null}
            Sign out everywhere
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
