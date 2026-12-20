import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import de from "../locales/de.json";
import en from "../locales/en.json";
import pl from "../locales/pl.json";

const KEY = "bomagent.lang";

export type Lang = "pl" | "en" | "de";
const ORDER: Lang[] = ["pl", "en", "de"];

/** The language the picker switches to next (pl -> en -> de -> pl). */
export function nextLanguage(current: string): Lang {
  const i = ORDER.indexOf(current.slice(0, 2) as Lang);
  return ORDER[(i + 1) % ORDER.length] as Lang;
}

function initial(): Lang {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "pl" || saved === "en" || saved === "de") return saved;
  } catch {
    /* no storage */
  }
  const browser = navigator.language.toLowerCase();
  if (browser.startsWith("pl")) return "pl";
  return browser.startsWith("de") ? "de" : "en";
}

void i18n.use(initReactI18next).init({
  resources: { pl: { translation: pl }, en: { translation: en }, de: { translation: de } },
  lng: typeof window === "undefined" ? "pl" : initial(),
  fallbackLng: "en",
  interpolation: { escapeValue: false },
});

i18n.on("languageChanged", (lng) => {
  document.documentElement.lang = lng;
  try {
    localStorage.setItem(KEY, lng);
  } catch {
    /* no storage */
  }
});
if (typeof document !== "undefined") document.documentElement.lang = i18n.language;

export default i18n;
