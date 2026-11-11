import AffordabilityTable from "@/components/AffordabilityTable";
import SalaryVsPriceChart from "@/components/SalaryVsPriceChart";
import { municipalityData } from "@/data/realEstateData";
import {
  ArrowRight,
  Building2,
  Database,
  Map,
  MapPin,
  WalletCards,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router-dom";
import { useLanguage } from "@/i18n/LanguageContext";

type MarketMetricProps = {
  icon: LucideIcon;
  label: string;
  value: string;
  note: string;
};

const MarketMetric = ({ icon: Icon, label, value, note }: MarketMetricProps) => (
  <div className="min-w-0 bg-card px-4 py-3.5">
    <div className="flex items-center gap-2 text-muted-foreground">
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-secondary text-primary">
        <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      </span>
      <p className="text-[0.68rem] font-semibold uppercase leading-4 tracking-[0.12em]">{label}</p>
    </div>
    <div className="mt-2 min-w-0">
      <p className="truncate text-2xl font-bold tracking-[-0.035em] text-foreground tabular-nums">{value}</p>
      <p className="mt-1 text-xs leading-5 text-muted-foreground">{note}</p>
    </div>
  </div>
);

const Index = () => {
  const { t, locale } = useLanguage();
  const numberFormatter = new Intl.NumberFormat(locale);
  const comparisonReadyMunicipalities = municipalityData.filter((row) => row.sampleCount >= 15);
  const mostAffordable = [...comparisonReadyMunicipalities]
    .sort((first, second) => first.affordabilityRatio - second.affordabilityRatio)
    .slice(0, 6);
  const leastAffordable = [...comparisonReadyMunicipalities]
    .sort((first, second) => second.affordabilityRatio - first.affordabilityRatio)
    .slice(0, 6);

  const avgPrice = Math.round(municipalityData.reduce((sum, row) => sum + row.avgPricePerM2, 0) / municipalityData.length);
  const avgSalary = Math.round(municipalityData.reduce((sum, row) => sum + row.avgNetSalary, 0) / municipalityData.length);
  const totalSamples = municipalityData.reduce((sum, row) => sum + row.sampleCount, 0);

  return (
    <div>
      <section className="border-b border-border/80 bg-secondary/20" aria-labelledby="page-title">
        <div className="mx-auto max-w-[1480px] px-4 py-5 sm:px-6 sm:py-6 lg:px-8">
          <div className="max-w-3xl">
            <p className="text-xs font-bold uppercase tracking-[0.14em] text-primary">{t("Pregled trga", "Market overview")}</p>
            <h1
              id="page-title"
              className="mt-2 text-3xl font-bold tracking-[-0.035em] text-foreground sm:text-4xl"
            >
              {t("Slovenski nepremičninski trg po občinah", "The Slovenian real estate market by municipality")}
            </h1>
            <p className="mt-3 max-w-2xl text-sm leading-6 text-muted-foreground sm:text-base sm:leading-7">
              {t(
                "Primerjajte cene stanovanj z lokalnimi plačami in preverite, koliko transakcij podpira posamezen občinski podatek.",
                "Compare housing prices with local salaries and check how many transactions support each municipal figure.",
              )}
            </p>
          </div>
        </div>
      </section>

      <section className="mx-auto max-w-[1480px] px-4 py-6 sm:px-6 sm:py-7 lg:px-8 lg:py-8" aria-labelledby="relationship-title">
        <div className="mb-4">
          <div className="flex items-center justify-between gap-4">
            <p className="text-xs font-bold uppercase tracking-[0.14em] text-primary">{t("Analitični pregled", "Analytical overview")}</p>
            <Link
              to="/methodology"
              className="inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded-md px-1 text-xs font-semibold text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-4 sm:text-sm"
            >
              {t("Metodologija", "Methodology")}
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
          <h2 id="relationship-title" className="mt-1.5 text-2xl font-bold tracking-[-0.03em] text-foreground sm:text-3xl">
            {t("Plača vs. cena stanovanj", "Salary vs. housing price")}
          </h2>
          {/* <p className="mt-2 max-w-5xl text-sm leading-6 text-muted-foreground">
            Vsaka pika je občina: neto plača (vodoravno) proti ceni na m² (navpično), velikost pike pa prikazuje
            število transakcij, barva pa cenovni razred (glej legendo pod grafom).
          </p> */}
        </div>

        <div className="overflow-hidden rounded-[1.5rem] border border-border/90 bg-card shadow-[0_24px_70px_-46px_hsl(var(--foreground)/0.4)] xl:grid xl:grid-cols-[minmax(0,1fr)_330px]">
          <div className="min-w-0 p-4 sm:p-5 lg:p-6">
            <SalaryVsPriceChart />
          </div>

          <aside className="border-t border-border/80 bg-secondary/35 p-6 sm:p-8 xl:border-l xl:border-t-0" aria-labelledby="chart-guide-title">
            <p className="text-xs font-bold uppercase tracking-[0.15em] text-primary">{t("Vodnik po prikazu", "Chart guide")}</p>
            <h3 id="chart-guide-title" className="mt-3 text-xl font-bold tracking-[-0.025em] text-foreground">
              {t("Kako brati graf", "How to read the chart")}
            </h3>

            <ol className="mt-6 space-y-6">
              <li className="grid grid-cols-[2rem_1fr] gap-3">
                <span className="flex h-8 w-8 items-center justify-center rounded-full border border-border bg-card font-mono text-xs font-bold text-primary">
                  1
                </span>
                <div>
                  <p className="text-sm font-semibold text-foreground">{t("Položaj je primerjava", "Position is comparison")}</p>
                  <p className="mt-1 text-sm leading-6 text-muted-foreground">{t("Vodoravno v desno pomeni višjo povprečno plačo, navpično in višje pa dražja cena nepremičnine na m².", "Further right means a higher average salary; higher up means a more expensive price per m².")}</p>
                </div>
              </li>
              <li className="grid grid-cols-[2rem_1fr] gap-3">
                <span className="flex h-8 w-8 items-center justify-center rounded-full border border-border bg-card font-mono text-xs font-bold text-primary">
                  2
                </span>
                <div>
                  <p className="text-sm font-semibold text-foreground">{t("Velikost pomeni vzorec", "Size means sample")}</p>
                  <p className="mt-1 text-sm leading-6 text-muted-foreground">{t("Večja pika pomeni več transakcij, kar pomeni več prodanih nepremičnin.", "A larger dot means more transactions, i.e. more properties sold.")}</p>
                </div>
              </li>
              <li className="grid grid-cols-[2rem_1fr] gap-3">
                <span className="flex h-8 w-8 items-center justify-center rounded-full border border-border bg-card font-mono text-xs font-bold text-primary">
                  3
                </span>
                <div>
                  <p className="text-sm font-semibold text-foreground">{t("Barva je cenovni razred", "Colour is the price band")}</p>
                  <p className="mt-1 text-sm leading-6 text-muted-foreground">{t("Barva predstavlja cenovni razred nepremičnine, ki je opisan pod grafom.", "Colour shows the property price band, explained below the chart.")}</p>
                </div>
              </li>
            </ol>
          </aside>
        </div>

        <div className="mt-4">
          <div className="overflow-hidden rounded-xl border border-border/90 bg-border/80">
            <div className="grid h-full grid-cols-2 gap-px xl:grid-cols-4">
              <MarketMetric
                icon={Building2}
                label={t("Cena / m²", "Price / m²")}
                value={`€${numberFormatter.format(avgPrice)}`}
                note={t("neuteženo povp. občin", "unweighted municipal avg.")}
              />
              <MarketMetric
                icon={WalletCards}
                label={t("Neto plača", "Net salary")}
                value={`€${numberFormatter.format(avgSalary)}`}
                note={t("neuteženo povp. občin", "unweighted municipal avg.")}
              />
              <MarketMetric
                icon={Database}
                label={t("Vzorec", "Sample")}
                value={numberFormatter.format(totalSamples)}
                note={t("transakcij v naboru", "transactions in the dataset")}
              />
              <MarketMetric
                icon={MapPin}
                label={t("Občine", "Municipalities")}
                value={String(municipalityData.length)}
                note={t("v primerjalnem pregledu", "in the comparison view")}
              />
            </div>
          </div>
        </div>

      </section>

      <section className="border-y border-border/80 bg-secondary/30" aria-labelledby="affordability-title">
        <div className="mx-auto max-w-[1480px] px-4 py-16 sm:px-6 sm:py-20 lg:px-8">
          <div className="mb-8 grid gap-4 lg:grid-cols-[minmax(0,1fr)_420px] lg:items-end">
            <div>
              <p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">{t("Dostopnost v kontekstu", "Affordability in context")}</p>
              <h2 id="affordability-title" className="mt-3 text-3xl font-bold tracking-[-0.035em] text-foreground sm:text-4xl">
                {t("Razmerje je začetek vprašanja.", "The ratio is where the question starts.")}
              </h2>
            </div>
            <p className="text-sm leading-6 text-muted-foreground lg:text-right">
              {t(
                "Nižje razmerje pomeni manj mesečnih neto plač za en m². Pri sklepanju vedno preverite tudi število transakcij.",
                "A lower ratio means fewer monthly net salaries per m². Always check the number of transactions before drawing conclusions.",
              )}
            </p>
          </div>

          <div className="overflow-hidden rounded-[1.5rem] border border-border/90 bg-card lg:grid lg:grid-cols-2 lg:divide-x lg:divide-border/80">
            <div className="min-w-0 p-5 sm:p-7 lg:p-8">
              <AffordabilityTable
                title={t("Nižje razmerje", "Lower ratio")}
                description={t("Najnižja razmerja med občinami z najmanj 15 transakcijami.", "Lowest ratios among municipalities with at least 15 transactions.")}
                data={mostAffordable}
                variant="affordable"
              />
            </div>
            <div className="min-w-0 border-t border-border/80 p-5 sm:p-7 lg:border-t-0 lg:p-8">
              <AffordabilityTable
                title={t("Višje razmerje", "Higher ratio")}
                description={t("Najvišja razmerja med občinami z najmanj 15 transakcijami.", "Highest ratios among municipalities with at least 15 transactions.")}
                data={leastAffordable}
                variant="expensive"
              />
            </div>
          </div>
        </div>
      </section>
    </div>
  );
};

export default Index;
