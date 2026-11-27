import Link from "next/link";

import { PageHeader } from "@/components/common/page-header";
import { Button } from "@/components/ui/button";

export default function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" description="The page you requested does not exist." />
      <Button asChild variant="outline">
        <Link href="/">Back to dashboard</Link>
      </Button>
    </>
  );
}
