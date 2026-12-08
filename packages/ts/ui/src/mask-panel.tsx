import type { ElementType, ReactNode } from "react";
import { cn } from "./cn";

function Hole({ className }: { className: string }) {
  return (
    <span
      aria-hidden
      className={cn(
        "absolute size-[22px] rounded-full border-[5px] border-gold bg-silk",
        className,
      )}
    />
  );
}

/**
 * The board panel (ADR-0019, BMP colours): Oberżyna "solder mask", white silkscreen, copper
 * mounting holes.
 * Only where a conclusion is shown (A/B verdict, part location map). At most one per screen.
 */
export function MaskPanel({
  children,
  as: Tag = "section",
  holes = true,
  className,
  ...rest
}: {
  children: ReactNode;
  as?: ElementType;
  holes?: boolean;
  className?: string;
  "aria-labelledby"?: string;
  "aria-label"?: string;
}) {
  return (
    <Tag
      className={cn(
        "relative rounded-mask bg-mask text-silk",
        "[&_:focus-visible]:outline-lavender",
        className,
      )}
      {...rest}
    >
      {holes ? (
        <>
          <Hole className="left-4 top-4" />
          <Hole className="right-4 top-4" />
          <Hole className="bottom-4 left-4" />
          <Hole className="bottom-4 right-4" />
        </>
      ) : null}
      {children}
    </Tag>
  );
}

/** Meta line on the dark panel (context, never all-caps): tekst-2 on Oberżyna. */
export function Silk({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn("text-[14px] font-semibold text-muted-dark", className)}>{children}</p>;
}
