import { cn } from "@bomagent/ui";
import { useId } from "react";

/**
 * BMP monogram (preview of the BMP brand): the letters "measured" by a dimension line above,
 * Lawenda → Miedź gradient, lavender left tick, copper right tick.
 */
export function BmpLogo({
  className,
  tone = "light",
  label = "BMP",
}: {
  className?: string;
  /** light: Oberżyna letters on Mgła; dark: white letters on Oberżyna */
  tone?: "light" | "dark";
  label?: string;
}) {
  const id = useId();
  return (
    // biome-ignore lint/a11y/noSvgWithoutTitle: named through aria-label, or hidden when decorative
    <svg
      viewBox="0 0 120 62"
      {...(label ? { role: "img", "aria-label": label } : { "aria-hidden": true })}
      className={cn("h-9 w-auto", className)}
    >
      <defs>
        <linearGradient id={id} x1="0" x2="1" y1="0" y2="0">
          <stop offset="0" stopColor="#b3a3f2" />
          <stop offset="1" stopColor="#d9784a" />
        </linearGradient>
      </defs>
      <rect x="2" y="2" width="3" height="14" fill="#b3a3f2" />
      <rect x="2" y="7.5" width="116" height="3" fill={`url(#${id})`} />
      <rect x="115" y="2" width="3" height="14" fill="#d9784a" />
      <text
        x="60"
        y="58"
        textAnchor="middle"
        fontFamily="Instrument Sans, system-ui, sans-serif"
        fontWeight={700}
        fontSize="44"
        letterSpacing="-0.5"
        fill={tone === "dark" ? "#ffffff" : "#2a1b2d"}
      >
        BMP
      </text>
    </svg>
  );
}
