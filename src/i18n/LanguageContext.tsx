import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

export type Lang = "sl" | "en";

const STORAGE_KEY = "app-language";

/** Pick the string for the given language. Usable outside React components. */
export const tr = (lang: Lang, sl: string, en: string) => (lang === "en" ? en : sl);

/** Locale for Intl number/date formatting. */
export const localeFor = (lang: Lang) => (lang === "en" ? "en-GB" : "sl-SI");

type LanguageContextValue = {
  lang: Lang;
  setLang: (lang: Lang) => void;
  toggleLang: () => void;
  /** t("slovensko besedilo", "English text") */
  t: (sl: string, en: string) => string;
  locale: string;
};

const LanguageContext = createContext<LanguageContextValue | null>(null);

const readStoredLang = (): Lang => {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "en" || stored === "sl") return stored;
  } catch {
    // storage unavailable
  }
  return "sl";
};

export const LanguageProvider = ({ children }: { children: ReactNode }) => {
  const [lang, setLangState] = useState<Lang>(readStoredLang);

  useEffect(() => {
    document.documentElement.lang = lang;
    try {
      window.localStorage.setItem(STORAGE_KEY, lang);
    } catch {
      // storage unavailable
    }
  }, [lang]);

  const setLang = useCallback((next: Lang) => setLangState(next), []);
  const toggleLang = useCallback(() => setLangState((prev) => (prev === "sl" ? "en" : "sl")), []);

  const value = useMemo<LanguageContextValue>(
    () => ({
      lang,
      setLang,
      toggleLang,
      t: (sl, en) => tr(lang, sl, en),
      locale: localeFor(lang),
    }),
    [lang, setLang, toggleLang],
  );

  return <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>;
};

export const useLanguage = () => {
  const context = useContext(LanguageContext);
  if (!context) throw new Error("useLanguage must be used inside LanguageProvider");
  return context;
};
