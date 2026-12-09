import { ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { formatNumber } from "../lib/format";

/** `parse_error` style identifiers only: anything else is never echoed back. */
const CODE = /^[a-z0-9_.-]{1,64}$/i;
const MAX_LIMITATIONS = 20;

/**
 * Collapsible parse report of a project file, from `FileInfo.summary`. A parsed file
 * shows its format, component count, the parser's confidence (as stored, no new scale) and
 * up to 20 limitations. A failed file shows one generic message: the raw parser text is
 * not shown. A file still being checked has no report yet.
 */
export function ParseReport({
  status,
  summary,
}: {
  status: string;
  summary: Record<string, unknown>;
}) {
  const { t, i18n } = useTranslation();
  if (status !== "parsed" && status !== "failed") return null;

  const summaryLine = (
    <summary className="flex min-h-8 cursor-pointer list-none items-center gap-1.5 text-sm font-medium text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-ink [&::-webkit-details-marker]:hidden">
      <ChevronRight size={14} aria-hidden className="transition-transform group-open:rotate-90" />
      {t("parseReport.title")}
    </summary>
  );

  if (status === "failed") {
    const code = typeof summary.error === "string" && CODE.test(summary.error) ? summary.error : "";
    return (
      <details className="group w-full" data-testid="parse-report">
        {summaryLine}
        <div className="mt-1 flex flex-col gap-1 pl-5 text-sm">
          <p role="note" className="max-w-[70ch] text-error">
            {t("parseReport.failed")}
          </p>
          {code ? <p className="font-data text-[12.5px] text-muted">{code}</p> : null}
        </div>
      </details>
    );
  }

  const text = (v: unknown) => (typeof v === "string" && v.trim() ? v : "—");
  const components =
    typeof summary.components === "number" ? formatNumber(summary.components, i18n.language) : "—";
  const confidence =
    typeof summary.confidence === "number"
      ? new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 2 }).format(
          summary.confidence,
        )
      : "—";
  const all = Array.isArray(summary.limitations)
    ? summary.limitations.filter((l): l is string => typeof l === "string")
    : [];
  const shown = all.slice(0, MAX_LIMITATIONS);

  return (
    <details className="group w-full" data-testid="parse-report">
      {summaryLine}
      <div className="mt-1 flex flex-col gap-3 pl-5 text-sm">
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
          <dt className="text-muted">{t("parseReport.format")}</dt>
          <dd className="font-data text-[12.5px]">{text(summary.format)}</dd>
          <dt className="text-muted">{t("parseReport.components")}</dt>
          <dd className="font-data text-[12.5px]">{components}</dd>
          <dt className="text-muted">{t("parseReport.confidence")}</dt>
          <dd className="font-data text-[12.5px]">{confidence}</dd>
        </dl>
        <div>
          <p className="font-medium">{t("parseReport.limitations")}</p>
          {shown.length ? (
            <>
              <ul className="mt-1 list-disc space-y-0.5 pl-5">
                {shown.map((l, i) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: limitations may repeat; the list is static
                  <li key={i} className="max-w-[80ch] break-words">
                    {l}
                  </li>
                ))}
              </ul>
              {all.length > shown.length ? (
                <p className="mt-1 text-muted">
                  {t("parseReport.more", { count: all.length - shown.length })}
                </p>
              ) : null}
            </>
          ) : (
            <p className="mt-1 text-muted">{t("parseReport.noLimitations")}</p>
          )}
        </div>
      </div>
    </details>
  );
}
