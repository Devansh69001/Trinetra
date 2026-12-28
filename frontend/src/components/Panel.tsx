import type { ReactNode } from "react";

export function Panel({
  title,
  note,
  children,
  className = "",
  bodyClassName = "",
}: {
  title?: string;
  note?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={`rounded-lg border border-ink-600 bg-ink-800 ${className}`}>
      {title && (
        <h2 className="flex items-center gap-3 border-b border-ink-600 px-4 py-2.5 text-[12px] font-semibold uppercase tracking-wider text-fg-muted">
          {title}
          {note && (
            <span className="ml-auto text-[11.5px] font-normal normal-case tracking-normal text-fg-dim">
              {note}
            </span>
          )}
        </h2>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="px-4 py-10 text-center text-[13px] text-fg-dim">{children}</div>;
}
