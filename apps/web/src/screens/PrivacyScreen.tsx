import { useTranslation } from "react-i18next";
import { BmpLogo } from "./BmpLogo";

const SECTIONS = ["who", "data", "where", "use", "delete"] as const;

/** Public privacy notice (no sign-in): Google needs its URL to publish the OAuth app. */
export function PrivacyScreen() {
  const { t } = useTranslation();
  return (
    <main className="mx-auto max-w-[680px] px-4 py-10">
      <BmpLogo className="mb-10 h-10" />
      <h1 className="font-display text-[40px] leading-[1.05]">{t("privacy.title")}</h1>
      <p className="mt-4 text-[17px] leading-relaxed text-muted">{t("privacy.lead")}</p>
      {SECTIONS.map((s) => (
        <section key={s} className="mt-8">
          <h2 className="text-[20px] font-semibold">{t(`privacy.${s}.h`)}</h2>
          <p className="mt-2 leading-relaxed">{t(`privacy.${s}.p`)}</p>
        </section>
      ))}
      <p className="mt-10">
        <a href="/login" className="font-medium underline underline-offset-4">
          {t("privacy.back")}
        </a>
      </p>
    </main>
  );
}
