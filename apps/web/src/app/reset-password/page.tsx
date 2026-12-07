import type { Metadata } from "next";

import { ResetPassword } from "@/components/auth/recovery";

export const metadata: Metadata = { title: "Choose a new password" };

export default function Page() {
  return <ResetPassword />;
}
