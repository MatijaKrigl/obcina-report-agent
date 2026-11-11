import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowLeftRight,
  Banknote,
  ChartNoAxesColumn,
  House,
  Scale,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  compareMunicipalities,
  getMunicipalityByName,
  municipalityOptions,
  type NumericDifference,
  type SampleConfidence,
} from "@/lib/municipalityComparison";
import { useLanguage } from "@/i18n/LanguageContext";
import ComparisonDimension from "./ComparisonDimension";

type Translate = (sl: string, en: string) => string;

const createFormatters = (locale: string) => ({
  currency: new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 0,
  }),
  number: new Intl.NumberFormat(locale, {
    maximumFractionDigits: 0,
  }),
  decimal: new Intl.NumberFormat(locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }),
  percentage: new Intl.NumberFormat(locale, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }),
});

type Formatters = ReturnType<typeof createFormatters>;

const confidenceOrder: Record<SampleConfidence["level"], number> = {
  low: 0,
  medium: 1,
  higher: 2,
};

const confidenceShortLabel: Record<SampleConfidence["level"], { sl: string; en: string }> = {
  low: { sl: "Nizka", en: "Low" },
  medium: { sl: "Srednja", en: "Medium" },
  higher: { sl: "Višja", en: "Higher" },
};

const confidenceClassName: Record<SampleConfidence["level"], string> = {
  low: "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200",
  medium: "border-sky-300 bg-sky-50 text-sky-900 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-200",
  higher:
    "border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200",
};

const relationWord = (difference: NumericDifference, higher: string, lower: string) => {
  if (difference.relation === "equal") return null;
  return difference.relation === "higher" ? higher : lower;
};

const formatPercentageDifference = (difference: NumericDifference, f: Formatters) =>
  difference.percentage == null ? "" : ` (${f.percentage.format(Math.abs(difference.percentage))} %)`;

const describeCurrencyDifference = (
  firstName: string,
  secondName: string,
  difference: NumericDifference,
  suffix: string,
  t: Translate,
  f: Formatters,
) => {
  const relation = relationWord(difference, t("višja", "higher"), t("nižja", "lower"));
  if (!relation)
    return t(
      `${firstName} in ${secondName} imata enako prikazano vrednost.`,
      `${firstName} and ${secondName} have the same displayed value.`,
    );

  const amount = `${f.currency.format(Math.abs(difference.absolute))}${suffix}`;
  const pct = formatPercentageDifference(difference, f);
  return t(
    `Prikazana vrednost za občino ${firstName} je za ${amount} ${relation} kot za občino ${secondName}${pct}.`,
    `The displayed value for ${firstName} is ${amount} ${relation} than for ${secondName}${pct}.`,
  );
};

const describeAffordabilityDifference = (
  firstName: string,
  secondName: string,
  difference: NumericDifference,
  t: Translate,
  f: Formatters,
) => {
  const relation = relationWord(difference, t("več", "more"), t("manj", "fewer"));
  if (!relation)
    return t(
      `Za 1 m² je v obeh občinah potrebnih enako mesečnih neto plač.`,
      `Both municipalities require the same number of monthly net salaries for 1 m².`,
    );

  const amount = f.decimal.format(Math.abs(difference.absolute));
  const pct = formatPercentageDifference(difference, f);
  return t(
    `Za 1 m² je v občini ${firstName} potrebnih za ${amount} mesečne neto plače ${relation} kot v občini ${secondName}${pct}.`,
    `In ${firstName}, 1 m² requires ${amount} ${relation} monthly net salaries than in ${secondName}${pct}.`,
  );
};

const describeTransactionDifference = (
  firstName: string,
  secondName: string,
  difference: NumericDifference,
  t: Translate,
  f: Formatters,
) => {
  const relation = relationWord(difference, t("več", "more"), t("manj", "fewer"));
  if (!relation)
    return t(
      `Oba občinska agregata temeljita na enakem številu transakcij.`,
      `Both municipal aggregates are based on the same number of transactions.`,
    );

  const amount = f.number.format(Math.abs(difference.absolute));
  return t(
    `Agregat za občino ${firstName} vsebuje ${amount} transakcij ${relation} kot agregat za občino ${secondName}.`,
    `The aggregate for ${firstName} contains ${amount} ${relation} transactions than the aggregate for ${secondName}.`,
  );
};

const describeConfidenceDifference = (
  firstName: string,
  secondName: string,
  first: SampleConfidence,
  second: SampleConfidence,
  t: Translate,
) => {
  if (first.level === second.level) {
    const label = t(confidenceShortLabel[first.level].sl, confidenceShortLabel[first.level].en);
    return t(
      `${firstName} in ${secondName} sta v istem razredu kakovosti vzorca: ${label.toLocaleLowerCase("sl")}.`,
      `${firstName} and ${secondName} are in the same sample quality class: ${label.toLowerCase()}.`,
    );
  }

  const isHigher = confidenceOrder[first.level] > confidenceOrder[second.level];
  return t(
    `${firstName} je po velikosti vzorca v ${isHigher ? "višjem" : "nižjem"} kakovostnem razredu kot ${secondName}.`,
    `By sample size, ${firstName} is in a ${isHigher ? "higher" : "lower"} quality class than ${secondName}.`,
  );
};

const ConfidenceBadge = ({ confidence }: { confidence: SampleConfidence }) => {
  const { lang } = useLanguage();
  return (
    <Badge variant="outline" className={`px-3 py-1 text-sm ${confidenceClassName[confidence.level]}`}>
      {confidenceShortLabel[confidence.level][lang]}
    </Badge>
  );
};

const MunicipalityComparison = () => {
  const { t, locale } = useLanguage();
  const f = useMemo(() => createFormatters(locale), [locale]);
  const [firstName, setFirstName] = useState("Ljubljana");
  const [secondName, setSecondName] = useState("Maribor");

  const comparison = useMemo(() => {
    const first = getMunicipalityByName(firstName);
    const second = getMunicipalityByName(secondName);
    return first && second ? compareMunicipalities(first, second) : null;
  }, [firstName, secondName]);

  const swapMunicipalities = () => {
    setFirstName(secondName);
    setSecondName(firstName);
  };

  if (!comparison) {
    return (
      <Alert variant="destructive">
        <AlertTitle>{t("Primerjave ni mogoče prikazati", "The comparison cannot be displayed")}</AlertTitle>
        <AlertDescription>
          {t("Izbrani občini nista v primerjalnem naboru.", "The selected municipalities are not in the comparison dataset.")}
        </AlertDescription>
      </Alert>
    );
  }

  const { first, second } = comparison;

  return (
    <div className="space-y-5">
      <Alert className="border-amber-300 bg-amber-50/70 text-amber-950 dark:border-amber-900 dark:bg-amber-950/25 dark:text-amber-100">
        <TriangleAlert aria-hidden="true" className="h-4 w-4" />
        <AlertTitle>{t("Pomembna omejitev podatkov", "Important data limitation")}</AlertTitle>
        <AlertDescription>
          {t(
            "Primerjalni nabor ne navaja obdobja ali izvora. Zemljevid uporablja ločen, časovno označen nabor brez podatkov o plačah, zato teh dveh naborov namenoma ne združujemo. Rezultate uporabljaj kot orientacijo.",
            "The comparison dataset does not state its period or source. The map uses a separate, dated dataset without salary data, so the two datasets are deliberately not merged. Use the results as a rough guide.",
          )}{" "}
          <Link className="font-medium underline underline-offset-4 hover:no-underline" to="/methodology">
            {t("Preberi metodologijo", "Read the methodology")}
          </Link>
          .
        </AlertDescription>
      </Alert>

      <Card>
        <CardHeader>
          <CardTitle className="text-xl">{t("Izberi občini", "Choose two municipalities")}</CardTitle>
          <CardDescription>
            {t(
              "Razlike so izračunane kot občina A glede na občino B. Zamenjava občin obrne smer primerjave.",
              "Differences are calculated as municipality A relative to municipality B. Swapping them reverses the direction of the comparison.",
            )}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid items-end gap-3 md:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">
            <div className="space-y-2">
              <label className="text-sm font-medium text-foreground" htmlFor="municipality-a">
                {t("Občina A", "Municipality A")}
              </label>
              <Select
                value={firstName}
                onValueChange={(value) => value !== secondName && setFirstName(value)}
              >
                <SelectTrigger id="municipality-a" aria-label={t("Izberi občino A", "Choose municipality A")}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {municipalityOptions.map((row) => (
                    <SelectItem
                      key={row.municipality}
                      disabled={row.municipality === secondName}
                      value={row.municipality}
                    >
                      {row.municipality}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <Button
              aria-label={t("Zamenjaj občini A in B", "Swap municipalities A and B")}
              className="w-full md:w-11 md:px-0"
              onClick={swapMunicipalities}
              size="default"
              title={t("Zamenjaj občini", "Swap municipalities")}
              type="button"
              variant="outline"
            >
              <ArrowLeftRight aria-hidden="true" />
              <span className="md:sr-only">{t("Zamenjaj občini", "Swap municipalities")}</span>
            </Button>

            <div className="space-y-2">
              <label className="text-sm font-medium text-foreground" htmlFor="municipality-b">
                {t("Občina B", "Municipality B")}
              </label>
              <Select
                value={secondName}
                onValueChange={(value) => value !== firstName && setSecondName(value)}
              >
                <SelectTrigger id="municipality-b" aria-label={t("Izberi občino B", "Choose municipality B")}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {municipalityOptions.map((row) => (
                    <SelectItem
                      key={row.municipality}
                      disabled={row.municipality === firstName}
                      value={row.municipality}
                    >
                      {row.municipality}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
        </CardContent>
      </Card>

      <div className="flex flex-col gap-2 rounded-xl border bg-muted/35 px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between">
        <p className="font-medium text-foreground">
          {first.municipality} <span className="text-muted-foreground">{t("proti", "vs.")}</span> {second.municipality}
        </p>
        <p className="text-muted-foreground">
          {t("Pet ločenih pogledov · brez skupne ocene ali zmagovalca", "Five separate views · no overall score or winner")}
        </p>
      </div>

      <p aria-live="polite" className="sr-only">
        {t(
          `Primerjava občine ${first.municipality} z občino ${second.municipality} je posodobljena.`,
          `Comparison of ${first.municipality} with ${second.municipality} has been updated.`,
        )}
      </p>

      <div className="grid gap-4 xl:grid-cols-2">
        <ComparisonDimension
          id="price-per-square-metre"
          icon={House}
          title={t("Cena / m²", "Price / m²")}
          description={t("Povprečna cena za kvadratni meter v primerjalnem naboru.", "Average price per square metre in the comparison dataset.")}
          first={{
            name: first.municipality,
            value: (
              <>
                {f.currency.format(comparison.pricePerM2.first)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">/ m²</span>
              </>
            ),
          }}
          second={{
            name: second.municipality,
            value: (
              <>
                {f.currency.format(comparison.pricePerM2.second)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">/ m²</span>
              </>
            ),
          }}
          difference={describeCurrencyDifference(
            first.municipality,
            second.municipality,
            comparison.pricePerM2.difference,
            "/m²",
            t,
            f,
          )}
        />

        <ComparisonDimension
          id="local-net-salary"
          icon={Banknote}
          title={t("Lokalna neto plača", "Local net salary")}
          description={t("Povprečna mesečna neto plača, kot je zapisana v istem primerjalnem naboru.", "Average monthly net salary as recorded in the same comparison dataset.")}
          first={{
            name: first.municipality,
            value: (
              <>
                {f.currency.format(comparison.localNetSalary.first)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">{t("/ mesec", "/ month")}</span>
              </>
            ),
          }}
          second={{
            name: second.municipality,
            value: (
              <>
                {f.currency.format(comparison.localNetSalary.second)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">{t("/ mesec", "/ month")}</span>
              </>
            ),
          }}
          difference={describeCurrencyDifference(
            first.municipality,
            second.municipality,
            comparison.localNetSalary.difference,
            "",
            t,
            f,
          )}
          footnote={t("Nabor ne pojasni leta plače niti tega, ali meri delovna mesta ali prebivalce občine.", "The dataset does not explain the salary year, nor whether it measures jobs or residents of the municipality.")}
        />

        <ComparisonDimension
          id="affordability-ratio"
          icon={Scale}
          title={t("Razmerje dostopnosti", "Affordability ratio")}
          description={t("Mesečnih neto plač za 1 m². Nižje razmerje pomeni večjo dostopnost.", "Monthly net salaries per 1 m². A lower ratio means better affordability.")}
          first={{
            name: first.municipality,
            value: (
              <>
                {f.decimal.format(comparison.affordabilityRatio.first)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">{t("neto plače", "net salaries")}</span>
              </>
            ),
          }}
          second={{
            name: second.municipality,
            value: (
              <>
                {f.decimal.format(comparison.affordabilityRatio.second)}
                <span className="ml-1 text-sm font-normal text-muted-foreground">{t("neto plače", "net salaries")}</span>
              </>
            ),
          }}
          difference={describeAffordabilityDifference(
            first.municipality,
            second.municipality,
            comparison.affordabilityRatio.difference,
            t,
            f,
          )}
          footnote={t("Formula: povprečna cena/m² ÷ povprečna mesečna neto plača.", "Formula: average price/m² ÷ average monthly net salary.")}
        />

        <ComparisonDimension
          id="transaction-count"
          icon={ChartNoAxesColumn}
          title={t("Število transakcij", "Number of transactions")}
          description={t("Število zapisov, na katerih temelji prikazani občinski agregat.", "Number of records the displayed municipal aggregate is based on.")}
          first={{
            name: first.municipality,
            value: f.number.format(comparison.transactionCount.first),
          }}
          second={{
            name: second.municipality,
            value: f.number.format(comparison.transactionCount.second),
          }}
          difference={describeTransactionDifference(
            first.municipality,
            second.municipality,
            comparison.transactionCount.difference,
            t,
            f,
          )}
          footnote={t("Več transakcij navadno pomeni stabilnejši agregat, ne pa nujno reprezentativnega vzorca.", "More transactions usually mean a more stable aggregate, but not necessarily a representative sample.")}
        />

        <div className="xl:col-span-2">
          <ComparisonDimension
            id="sample-confidence"
            icon={ShieldCheck}
            title={t("Kakovost vzorca", "Sample quality")}
            description={t("Okvirna kakovost agregata, določena izključno s številom transakcij.", "Approximate quality of the aggregate, determined solely by the number of transactions.")}
            first={{
              name: first.municipality,
              value: <ConfidenceBadge confidence={comparison.sampleConfidence.first} />,
            }}
            second={{
              name: second.municipality,
              value: <ConfidenceBadge confidence={comparison.sampleConfidence.second} />,
            }}
            difference={describeConfidenceDifference(
              first.municipality,
              second.municipality,
              comparison.sampleConfidence.first,
              comparison.sampleConfidence.second,
              t,
            )}
            footnote={t("Pragovi: manj kot 5 nizka, od 5 do 14 srednja, 15 ali več višja kakovost vzorca. To ni statistični interval zaupanja.", "Thresholds: fewer than 5 is low, 5 to 14 medium, 15 or more higher sample quality. This is not a statistical confidence interval.")}
          />
        </div>
      </div>
    </div>
  );
};

export default MunicipalityComparison;
