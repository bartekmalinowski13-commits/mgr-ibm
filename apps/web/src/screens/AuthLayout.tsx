import type { ReactNode } from "react";
import { BmpLogo } from "./BmpLogo";

/** Sign-in and onboarding: the product's one large typographic moment, then the form. */
export function AuthLayout({
  title,
  lead,
  children,
}: {
  title: string;
  lead: string;
  children: ReactNode;
}) {
  return (
    <main className="grid min-h-screen place-items-center px-4 py-10">
      <div className="w-full max-w-[560px]">
        <p className="mb-10 flex items-center gap-4">
          <BmpLogo className="h-10" />
          <span className="border-l border-line pl-4 text-[15px] font-semibold text-muted">
            BOM Agent
          </span>
        </p>
        <h1 className="font-display text-[40px] leading-[1.05] sm:text-[52px]">{title}</h1>
        <p className="mt-4 max-w-[60ch] text-[17px] leading-relaxed text-muted">{lead}</p>
        <div className="mt-8">{children}</div>
      </div>
    </main>
  );
}
