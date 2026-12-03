import Link from "next/link";
import { ArrowRight } from "lucide-react";

import { PageHeader } from "@/components/common/page-header";
import { SystemStatus } from "@/components/dashboard/system-status";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { platformModules } from "@/lib/navigation";

export default function DashboardPage() {
  return (
    <>
      <PageHeader
        title="Dashboard"
        description="DataPilot AI combines a grounded knowledge assistant with governed, human-approved data pipeline automation."
      />

      <div className="grid gap-6 lg:grid-cols-3">
        <SystemStatus className="lg:col-span-1 lg:self-start" />

        <section aria-labelledby="modules-heading" className="lg:col-span-2">
          <h2 id="modules-heading" className="mb-3 text-sm font-medium">
            Platform modules
          </h2>
          <ul className="grid gap-4 sm:grid-cols-2">
            {platformModules.map((platformModule) => {
              const Icon = platformModule.icon;
              return (
                <li key={platformModule.href}>
                  <Link
                    href={platformModule.href}
                    className="group block h-full rounded-xl outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
                  >
                    <Card className="h-full transition-shadow group-hover:shadow-md">
                      <CardHeader>
                        <div className="mb-1 flex items-center justify-between gap-2">
                          <span className="bg-muted text-muted-foreground flex size-8 items-center justify-center rounded-md">
                            <Icon className="size-4" aria-hidden />
                          </span>
                          <Badge variant="outline">
                            {platformModule.status === "available" ? "Available" : `Planned · Milestone ${platformModule.milestone}`}
                          </Badge>
                        </div>
                        <CardTitle className="flex items-center gap-1.5">
                          {platformModule.label}
                          <ArrowRight
                            className="text-muted-foreground size-3.5 transition-transform group-hover:translate-x-0.5"
                            aria-hidden
                          />
                        </CardTitle>
                        <CardDescription>{platformModule.summary}</CardDescription>
                      </CardHeader>
                    </Card>
                  </Link>
                </li>
              );
            })}
          </ul>
        </section>
      </div>
    </>
  );
}
