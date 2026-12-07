import type { Metadata } from "next";

import { VerifyEmail } from "@/components/auth/recovery";

export const metadata: Metadata = { title: "Confirm email" };

export default function Page() {
  return <VerifyEmail />;
}
