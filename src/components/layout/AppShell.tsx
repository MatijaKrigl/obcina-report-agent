import { useEffect, useRef } from "react";
import { Link, Outlet, useLocation } from "react-router-dom";
import { useLanguage } from "@/i18n/LanguageContext";
import SiteHeader from "./SiteHeader";

const pageTitles: Record<string, { sl: string; en: string }> = {
  "/": { sl: "Pregled stanovanjskega trga | Domografski vpogled", en: "Housing market overview | Domographic insight" },
  "/compare": { sl: "Primerjava občin | Domografski vpogled", en: "Municipality comparison | Domographic insight" },
  "/map": { sl: "Zemljevid občin | Domografski vpogled", en: "Municipality map | Domographic insight" },
  "/methodology": { sl: "Metodologija | Domografski vpogled", en: "Methodology | Domographic insight" },
};

const AppShell = () => {
  const location = useLocation();
  const { lang, t } = useLanguage();
  const mainRef = useRef<HTMLElement | null>(null);
  const previousPathRef = useRef(location.pathname);

  useEffect(() => {
    const normalizedPath =
      location.pathname.length > 1 ? location.pathname.replace(/\/+$/, "") : location.pathname;
    document.title =
      pageTitles[normalizedPath]?.[lang] ?? t("Stran ni najdena | Domografski vpogled", "Page not found | Domographic insight");

    if (previousPathRef.current !== location.pathname) {
      previousPathRef.current = location.pathname;
      window.requestAnimationFrame(() => mainRef.current?.focus());
    }
  }, [location.pathname, lang, t]);

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <a
        href="#main-content"
        className="fixed left-4 top-3 z-[1300] -translate-y-24 rounded-md bg-foreground px-4 py-2 text-sm font-semibold text-background shadow-lg transition-transform focus:translate-y-0"
      >
        {t("Preskoči na vsebino", "Skip to content")}
      </a>

      <SiteHeader />

      <main ref={mainRef} id="main-content" tabIndex={-1} className="flex-1 outline-none">
        <Outlet />
      </main>

      <footer className="border-t border-border/80 bg-card/60">
        <div className="mx-auto flex max-w-[1480px] flex-col gap-3 px-4 py-6 text-xs text-muted-foreground sm:flex-row sm:items-center sm:justify-between sm:px-6 lg:px-8">
          <p>
            {t(
              "Analitični prikaz občinskih podatkov ni individualna cenitev nepremičnine.",
              "This analytical view of municipal data is not an individual property valuation.",
            )}
          </p>
          <div className="flex items-center gap-4">
            <Link className="font-medium text-foreground underline-offset-4 hover:underline" to="/methodology">
              {t("Metodologija", "Methodology")}
            </Link>
            <span aria-hidden="true">·</span>
            <span>{t("Slovenija", "Slovenia")}</span>
          </div>
        </div>
      </footer>
    </div>
  );
};

export default AppShell;
