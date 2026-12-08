import { cn } from "@bomagent/ui";

export interface Kpi {
  label: string;
  value: string;
  /** the one highlighted figure: gradient bar under it (at most one per screen) */
  highlight?: boolean;
}

/**
 * BMP "Liczby": 1-3 key figures on a 2 px Oberżyna line, regular weight, tight tracking,
 * a short bar under each (gradient under the highlighted one, faint ink under the rest).
 */
export function BmpKpis({
  items,
  label,
  className,
}: {
  items: Kpi[];
  label: string;
  className?: string;
}) {
  return (
    <dl
      aria-label={label}
      className={cn("grid grid-cols-1 border-t-2 border-ink sm:grid-cols-3", className)}
    >
      {items.map((k, i) => (
        <div
          key={k.label}
          className={cn(
            "flex flex-col-reverse pt-5 pr-6 pb-1",
            i > 0 && "max-sm:border-t max-sm:border-line sm:border-l sm:border-line sm:pl-6",
          )}
        >
          <dt className="mt-3 text-[14px] text-muted">{k.label}</dt>
          <dd className="flex flex-col">
            <span className="whitespace-nowrap text-[44px] leading-[0.95] tracking-[-0.035em] tabular-nums sm:text-[56px]">
              {k.value}
            </span>
            <span
              aria-hidden
              className={cn("mt-4 h-1.5 w-[120px]", k.highlight ? "bg-bmp-gradient" : "bg-ink/15")}
            />
          </dd>
        </div>
      ))}
    </dl>
  );
}
