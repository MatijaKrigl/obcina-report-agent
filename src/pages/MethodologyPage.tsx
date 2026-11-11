import { Link } from "react-router-dom";
import { ArrowRight, Calculator, Database, Info, ShieldCheck, TriangleAlert } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useLanguage } from "@/i18n/LanguageContext";

const dimensions = [
  {
    number: "01",
    title: { sl: "Cena / m²", en: "Price / m²" },
    body: {
      sl: "Povprečna cena za kvadratni meter, zapisana v primerjalnem občinskem naboru. Ker nabor ne vsebuje obdobja, je ne predstavljamo kot trenutno tržno ceno.",
      en: "Average price per square metre as recorded in the municipal comparison dataset. Because the dataset has no time period, we do not present it as the current market price.",
    },
  },
  {
    number: "02",
    title: { sl: "Lokalna neto plača", en: "Local net salary" },
    body: {
      sl: "Povprečna mesečna neto plača iz istega nabora. Vir, leto in pomen lokalnosti niso dokumentirani, zato je podatek orientacijski.",
      en: "Average monthly net salary from the same dataset. The source, year and meaning of “local” are not documented, so the figure is indicative only.",
    },
  },
  {
    number: "03",
    title: { sl: "Razmerje dostopnosti", en: "Affordability ratio" },
    body: {
      sl: "Povprečno ceno/m² delimo s povprečno mesečno neto plačo. Rezultat pove, koliko mesečnih neto plač je potrebnih za 1 m²; nižje je dostopnejše.",
      en: "Average price/m² divided by average monthly net salary. The result tells how many monthly net salaries are needed for 1 m²; lower is more affordable.",
    },
  },
  {
    number: "04",
    title: { sl: "Število transakcij", en: "Number of transactions" },
    body: {
      sl: "Število zapisov, uporabljenih v občinskem agregatu. V primerjavi pokažemo tudi absolutno razliko med občinama.",
      en: "Number of records used in the municipal aggregate. The comparison also shows the absolute difference between the two municipalities.",
    },
  },
  {
    number: "05",
    title: { sl: "Kakovost vzorca", en: "Sample quality" },
    body: {
      sl: "Opisni razred, ki temelji samo na številu transakcij: manj kot 5 nizka, od 5 do 14 srednja, 15 ali več višja kakovost vzorca.",
      en: "A descriptive class based only on the number of transactions: fewer than 5 is low, 5 to 14 medium, 15 or more higher sample quality.",
    },
  },
];

const MethodologyPage = () => {
  const { lang, t } = useLanguage();

  return (
  <div className="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6 sm:py-10 lg:px-8">
    <header className="max-w-3xl">
      <Badge variant="outline" className="mb-3 gap-1.5 bg-card">
        <Info aria-hidden="true" className="h-3.5 w-3.5" />
        {t("Metodologija", "Methodology")}
      </Badge>
      <h1 className="text-3xl font-bold tracking-tight text-foreground sm:text-4xl">
        {t("Kako brati primerjavo občin", "How to read the municipality comparison")}
      </h1>
      <p className="mt-3 text-base leading-7 text-muted-foreground sm:text-lg">
{t(
          "Primerjava namerno ne združuje petih dimenzij v skupno oceno. Tako ostanejo predpostavke, razlike in omejitve podatkov vidne.",
          "The comparison deliberately does not combine the five dimensions into an overall score. This keeps the assumptions, differences and data limitations visible.",
        )}
      </p>
    </header>

    <Alert className="mt-7 border-amber-300 bg-amber-50/70 text-amber-950 dark:border-amber-900 dark:bg-amber-950/25 dark:text-amber-100">
      <TriangleAlert aria-hidden="true" className="h-4 w-4" />
      <AlertTitle>{t("Rezultati so orientacijski", "Results are indicative")}</AlertTitle>
      <AlertDescription>
{t(
          "Primerjalni nabor ne dokumentira obdobja, izvora ali postopka zbiranja. Zato iz njega ni mogoče zanesljivo sklepati o trenutnem trgu ali vzročnih razlikah med občinami.",
          "The comparison dataset does not document its period, source or collection process. It therefore cannot reliably support conclusions about the current market or causal differences between municipalities.",
        )}
      </AlertDescription>
    </Alert>

    <div className="mt-7 grid gap-5 lg:grid-cols-[minmax(0,1.2fr)_minmax(18rem,0.8fr)]">
      <Card>
        <CardHeader>
          <div
            aria-hidden="true"
            className="mb-2 flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10 text-primary"
          >
            <Database className="h-5 w-5" />
          </div>
          <CardTitle>{t("Podatkovna osnova tega MVP-ja", "Data basis of this MVP")}</CardTitle>
          <CardDescription>{t("En vir za vseh pet prikazanih dimenzij.", "One source for all five dimensions shown.")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 text-sm leading-6 text-muted-foreground">
          <p>
            {t("Primerjava uporablja agregirane vrstice iz", "The comparison uses aggregated rows from")}{" "}
            <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">realEstateData.ts</code>
            {t(
              ", ker je to edini trenutni projektni nabor, ki za isto občinsko vrstico vsebuje ceno, plačo in število transakcij.",
              ", because it is the only current project dataset that contains price, salary and transaction count in the same municipal row.",
            )}
          </p>
          <p>
            {t(
              "Dve prepoznani skrajšani podvojitvi občinskih imen sta iz primerjave izločeni. Nasprotujočih vrednosti ne združujemo, ker nabor nima izvora, ki bi upravičil izbiro ali tehtano povprečje.",
              "Two identified abbreviated duplicates of municipality names are excluded from the comparison. We do not merge conflicting values, because the dataset has no source that would justify picking one or a weighted average.",
            )}
          </p>
          <p>
            {t("Zemljevid uporablja ločen nabor", "The map uses a separate dataset,")}{" "}
            <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">municipalityAccessibilityLatest.ts</code>.{" "}
            {t(
              "Ta vsebuje leta cen in podatke o dostopnosti storitev, vendar nima plač. Občinske primerjave na zemljevidu omejimo na najnovejše leto v tem naboru, naborov pa ne združujemo, saj bi s tem povezali časovno neopredeljene plače z drugimi cenami. Referenčno povprečje cene na zemljevidu je tehtano s številom transakcij v prikazanih občinskih agregatih.",
              "It contains price years and service accessibility data, but no salaries. Municipal comparisons on the map are limited to the latest year in this dataset, and the datasets are not merged, since that would link undated salaries with different prices. The reference average price on the map is weighted by the number of transactions in the displayed municipal aggregates.",
            )}
          </p>
          <p>
            {t(
              "Za metodološko močnejšo prihodnjo različico morajo cene in plače imeti naveden vir, isto primerljivo obdobje ter jasno definicijo vrste nepremičnine.",
              "For a methodologically stronger future version, prices and salaries need a stated source, the same comparable period and a clear definition of property type.",
            )}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <div
            aria-hidden="true"
            className="mb-2 flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10 text-primary"
          >
            <Calculator className="h-5 w-5" />
          </div>
          <CardTitle>{t("Formula dostopnosti", "Affordability formula")}</CardTitle>
          <CardDescription>{t("Mesečnih neto plač za 1 m².", "Monthly net salaries per 1 m².")}</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="rounded-xl border bg-muted/40 p-4 text-center">
            <div className="text-sm font-medium text-foreground">{t("povprečna cena / m²", "average price / m²")}</div>
            <div aria-hidden="true" className="mx-auto my-2 h-px w-40 bg-foreground/40" />
            <div className="text-sm font-medium text-foreground">{t("povprečna mesečna neto plača", "average monthly net salary")}</div>
          </div>
          <p className="mt-4 text-sm leading-6 text-muted-foreground">
            {t(
              "Primer: rezultat 2,00 pomeni dve povprečni mesečni neto plači za 1 m². Razmerje ne upošteva velikosti stanovanja, prihrankov, kredita, obresti ali drugih življenjskih stroškov. Prikazane vrednosti in njihove razlike so zaokrožene na dve decimalki.",
              "Example: a result of 2.00 means two average monthly net salaries per 1 m². The ratio does not account for dwelling size, savings, mortgage, interest or other living costs. Displayed values and their differences are rounded to two decimals.",
            )}
          </p>
        </CardContent>
      </Card>
    </div>

    <section aria-labelledby="dimensions-title" className="mt-9">
      <div className="max-w-3xl">
        <h2 id="dimensions-title" className="text-2xl font-semibold tracking-tight text-foreground">
          {t("Pet ločenih dimenzij", "Five separate dimensions")}
        </h2>
        <p className="mt-2 text-sm leading-6 text-muted-foreground">
          {t(
            "Pri številskih dimenzijah je razlika vedno izračunana kot občina A minus občina B; odstotek je glede na občino B.",
            "For numeric dimensions, the difference is always calculated as municipality A minus municipality B; the percentage is relative to municipality B.",
          )}
        </p>
      </div>

      <div className="mt-5 grid gap-4 md:grid-cols-2">
        {dimensions.map((dimension, index) => (
          <article
            key={dimension.number}
            className={`rounded-xl border bg-card p-5 shadow-sm ${index === dimensions.length - 1 ? "md:col-span-2" : ""}`}
          >
            <div className="flex items-start gap-4">
              <span
                aria-hidden="true"
                className="font-mono text-xs font-semibold tracking-widest text-primary"
              >
                {dimension.number}
              </span>
              <div>
                <h3 className="font-semibold text-foreground">{dimension.title[lang]}</h3>
                <p className="mt-1 text-sm leading-6 text-muted-foreground">{dimension.body[lang]}</p>
              </div>
            </div>
          </article>
        ))}
      </div>
    </section>

    <section aria-labelledby="confidence-title" className="mt-9">
      <Card>
        <CardHeader>
          <div
            aria-hidden="true"
            className="mb-2 flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10 text-primary"
          >
            <ShieldCheck className="h-5 w-5" />
          </div>
          <CardTitle id="confidence-title">
            {t("Kaj “kakovost vzorca” pomeni — in česa ne", "What “sample quality” means — and what it doesn’t")}
          </CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 text-sm leading-6 text-muted-foreground md:grid-cols-3">
          <div className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-950 dark:border-amber-900 dark:bg-amber-950/25 dark:text-amber-100">
            <p className="font-semibold">{t("Nizka", "Low")} · n &lt; 5</p>
            <p className="mt-1">{t("Zelo majhen vzorec; rezultat je predvsem orientacija.", "Very small sample; the result is mainly a rough guide.")}</p>
          </div>
          <div className="rounded-lg border border-sky-300 bg-sky-50 p-4 text-sky-950 dark:border-sky-900 dark:bg-sky-950/25 dark:text-sky-100">
            <p className="font-semibold">{t("Srednja", "Medium")} · n = 5–14</p>
            <p className="mt-1">{t("Primerjava je uporabna, vendar občutljiva na posamezne transakcije.", "The comparison is useful but sensitive to individual transactions.")}</p>
          </div>
          <div className="rounded-lg border border-emerald-300 bg-emerald-50 p-4 text-emerald-950 dark:border-emerald-900 dark:bg-emerald-950/25 dark:text-emerald-100">
            <p className="font-semibold">{t("Višja", "Higher")} · n ≥ 15</p>
            <p className="mt-1">{t("Večji vzorec je stabilnejši, a še vedno ni dokaz reprezentativnosti.", "A larger sample is more stable, but still no proof of representativeness.")}</p>
          </div>
          <p className="md:col-span-3">
            {t(
              "Ti razredi niso statistični intervali zaupanja. Ne merijo razpršenosti cen, pristranskosti izbora, popolnosti zajema ali primerljivosti prodanih stanovanj.",
              "These classes are not statistical confidence intervals. They do not measure price dispersion, selection bias, coverage completeness or comparability of the dwellings sold.",
            )}
          </p>
        </CardContent>
      </Card>
    </section>

    <section aria-labelledby="limitations-title" className="mt-9 rounded-xl border bg-card p-5 shadow-sm sm:p-6">
      <h2 id="limitations-title" className="text-xl font-semibold text-foreground">
        {t("Pri interpretaciji upoštevaj", "Keep in mind when interpreting")}
      </h2>
      <ul className="mt-4 grid gap-3 text-sm leading-6 text-muted-foreground md:grid-cols-2">
        <li className="rounded-lg bg-muted/45 p-4">{t("Neznano obdobje pomeni, da vrednosti niso nujno časovno primerljive.", "An unknown period means values are not necessarily comparable over time.")}</li>
        <li className="rounded-lg bg-muted/45 p-4">{t("“Lokalna plača” v viru ni natančno definirana.", "“Local salary” is not precisely defined in the source.")}</li>
        <li className="rounded-lg bg-muted/45 p-4">{t("Povprečje je lahko občutljivo na izjemno drage ali poceni prodaje.", "The average can be sensitive to exceptionally expensive or cheap sales.")}</li>
        <li className="rounded-lg bg-muted/45 p-4">{t("Več transakcij ne odpravi pristranskosti ali razlik v tipu stanovanj.", "More transactions do not remove bias or differences in dwelling type.")}</li>
      </ul>
    </section>

    <div className="mt-9 flex flex-col gap-3 rounded-xl border bg-primary/5 p-5 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p className="font-semibold text-foreground">{t("Primerjaj brez skupne ocene", "Compare without an overall score")}</p>
        <p className="mt-1 text-sm text-muted-foreground">{t("Vrni se k petim dimenzijam in preveri konkretni občini.", "Go back to the five dimensions and check two specific municipalities.")}</p>
      </div>
      <Button asChild className="shrink-0">
        <Link to="/compare">
          {t("Odpri primerjavo", "Open comparison")}
          <ArrowRight aria-hidden="true" />
        </Link>
      </Button>
    </div>
  </div>
  );
};

export default MethodologyPage;
