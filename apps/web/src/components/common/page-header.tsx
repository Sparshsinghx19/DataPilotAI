import type { LucideIcon } from "lucide-react";

interface PageHeaderProps {
  title: string;
  description?: string;
  /** Rendered beside the title, e.g. a status badge. */
  meta?: React.ReactNode;
  /** Module icon shown in a tile beside the title. */
  icon?: LucideIcon;
  /** Right-aligned page actions. */
  actions?: React.ReactNode;
}

export function PageHeader({ title, description, meta, icon: Icon, actions }: PageHeaderProps) {
  return (
    <header className="animate-fade-up mb-6 flex flex-wrap items-start gap-x-6 gap-y-3">
      <div className="flex min-w-0 flex-1 items-start gap-3.5">
        {Icon ? (
          <span className="bg-card text-primary ring-foreground/[0.08] shadow-card mt-0.5 hidden size-10 shrink-0 items-center justify-center rounded-xl ring-1 sm:flex">
            <Icon className="size-5" aria-hidden />
          </span>
        ) : null}
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl leading-tight font-semibold tracking-tight text-balance">{title}</h1>
            {meta}
          </div>
          {description ? (
            <p className="text-muted-foreground mt-1 max-w-3xl text-[14.5px] leading-relaxed text-pretty">{description}</p>
          ) : null}
        </div>
      </div>
      {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
    </header>
  );
}
