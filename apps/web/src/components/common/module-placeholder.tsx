import { CircleDashed } from "lucide-react";

import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getModule } from "@/lib/navigation";

/**
 * Honest empty state for a module that is not implemented yet. It describes what is
 * planned and when; it must not render controls that appear to work.
 */
export function ModulePlaceholder({ href }: { href: string }) {
  const platformModule = getModule(href);
  const Icon = platformModule.icon;

  return (
    <>
      <PageHeader
        title={platformModule.label}
        description={platformModule.summary}
        meta={<Badge variant="outline">Planned · Milestone {platformModule.milestone}</Badge>}
      />
      <Card>
        <CardHeader>
          <div className="bg-muted text-muted-foreground mb-2 flex size-10 items-center justify-center rounded-lg">
            <Icon className="size-5" aria-hidden />
          </div>
          <CardTitle>This module is not available yet</CardTitle>
          <CardDescription>
            {platformModule.label} is scheduled for Milestone {platformModule.milestone}. Nothing on this page is
            functional until then.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <h2 className="mb-3 text-sm font-medium">Planned capabilities</h2>
          <ul className="grid gap-2 sm:grid-cols-2">
            {platformModule.capabilities.map((capability) => (
              <li key={capability} className="text-muted-foreground flex items-start gap-2 text-sm">
                <CircleDashed className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span>{capability}</span>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </>
  );
}
