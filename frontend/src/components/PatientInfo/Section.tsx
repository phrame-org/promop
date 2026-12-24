
interface SectionProps {
  title: string;
  description?: string;
  /** Shown beside the title, taking the rest of the line. */
  aside?: React.ReactNode;
  children: React.ReactNode;
}

export default function Section({ title, description, aside, children }: SectionProps) {
  return (
    <div className="mt-8 pt-8 border-t border-portal-border first:mt-0 first:pt-0 first:border-0">
      <div className="mb-5">
        {aside ? (
          <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:gap-4">
            <h3 className="shrink-0 text-lg font-semibold text-portal-text-primary">{title}</h3>
            {aside}
          </div>
        ) : (
          <h3 className="text-lg font-semibold text-portal-text-primary">{title}</h3>
        )}
        {description && (
          <p className="mt-0.5 text-sm text-portal-text-secondary">{description}</p>
        )}
      </div>
      {children}
    </div>
  );
}
