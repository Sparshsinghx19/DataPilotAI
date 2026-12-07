import type { Metadata } from "next";

import { AccountSettings } from "@/components/auth/account-settings";
import { UserRound } from "lucide-react";

import { PageHeader } from "@/components/common/page-header";

export const metadata: Metadata = { title: "Account" };

export default function AccountPage() {
  return (
    <>
      <PageHeader title="Account" icon={UserRound} description="Workspace usage and limits, your profile, password and active sessions." />
      <AccountSettings />
    </>
  );
}
