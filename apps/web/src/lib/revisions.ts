import type { TFunction } from "i18next";

/** "v3" -> "version 3" / "wersja 3"; a custom label ("rev C") is shown as it is. */
export function revisionName(label: string | null | undefined, t: TFunction): string {
  if (!label) return t("revisions.beforeVersions");
  const m = /^v(\d+)$/.exec(label);
  return m ? t("revisions.versionN", { n: Number(m[1]) }) : label;
}
