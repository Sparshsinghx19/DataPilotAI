interface PageHeaderProps {
  title: string;
  description?: string;
  /** Rendered beside the title, e.g. a status badge. */
  meta?: React.ReactNode;
}

export function PageHeader({ title, description, meta }: PageHeaderProps) {
  return (
    <header className="mb-6 md:mb-8">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {meta}
      </div>
      {description ? <p className="text-muted-foreground mt-1.5 max-w-2xl text-sm">{description}</p> : null}
    </header>
  );
}
