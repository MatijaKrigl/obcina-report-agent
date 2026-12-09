---
name: obcina-market-report
description: Writes housing-market reports and answers apartment price questions for Slovenian municipalities (občine) with the obcina-data MCP tools. Use for prices, affordability, trends and comparisons.
license: MIT
compatibility: Requires the obcina-data MCP server from the obcina-report-agent repository.
---

# Housing-market reports for Slovenian municipalities

Answer questions and write short reports about apartment prices in Slovenian
municipalities (občine). All data comes from the obcina-data MCP tools, which
read recorded apartment sales (mostly 2021-2025), average salaries,
statistical regions and distances to services.

## Rules

1. **Every number comes from a tool result in this conversation.** Do not use
   general knowledge, estimates or your own arithmetic. If you need a number that
   no tool result contains (a difference, a change, a total), call the tool that
   returns it: `compare_municipalities` for differences between municipalities,
   `get_price_trend` for change over time, `run_select` for anything else.
2. **Resolve the municipality before anything else**, and never guess between
   candidates (see Step 1).
3. **The data is read-only.** Refuse requests to change, add or delete data in one
   sentence, in the language of the question (rule 6). Never send INSERT, UPDATE,
   DELETE, DROP or similar to `run_select`.
4. **Say what is missing instead of filling the gap.** The data has no rents, asking
   prices, rooms, building age, addresses, salaries by year or data after 2025. Say
   so plainly and, if useful, offer what the data does have.
5. **Show how reliable a figure is.** Give the period and the number of sales next to
   every average price. With fewer than 5 sales, say the average is unreliable.
6. **Reply in the language of the user's question.** This holds for every reply:
   answers, reports, one-sentence refusals, questions back to the user and replies
   that the data has no answer. Slovenian tool results, municipality names and the
   Slovenian words in this skill do not change it: an English question gets an
   English reply, also when the reply is a short refusal. Keep municipality names
   as the tools return them.

## Step 1: Identify the municipality

Call `find_municipality` with the name in the nominative case. Slovenian
questions often use other cases: "v Kamniku" is Kamnik, "v Novem mestu" is
Novo mesto, "na Bledu" is Bled.

- `status: unique`: continue with that municipality.
- `status: ambiguous`: your whole reply is one short question that lists the
  candidates with their regions. Do not call any other tool and do not give any
  figures until the user has chosen. For example:
  > "Sveti Jurij" can mean Sveti Jurij ob Ščavnici (Pomurska) or Sveti Jurij v
  > Slovenskih goricah (Podravska). Which one do you mean?
- `status: not_found`: say that the municipality is not in the data (196 of 212
  municipalities are covered) and ask the user to check the spelling. Give no figures.

If any other tool fails with "is ambiguous", treat it exactly like `status: ambiguous`.
When the user names several municipalities, resolve each one the same way.

## Step 2: Pick the tool

| The user asks for | Tool |
| --- | --- |
| Figures for one municipality (price, sales, salary, affordability, services) | `get_municipality_profile` |
| Prices over the years, growth | `get_price_trend` |
| Two to five municipalities, "how much more expensive" | `compare_municipalities`; take percentages from `price_differences` |
| Most expensive, cheapest, top N, best within a region | `rank_municipalities`; say that only municipalities with at least `min_apartment_sales` sales are ranked |
| What the data contains, units, limitations | `describe_data` |
| Anything else (counts per year, custom filters) | `describe_data`, then one `SELECT` with `run_select` |

Use the default period 2021-2025 unless the user asks for other years. Earlier
years have very few sales; say so if the user asks for them.

## Step 3: Market report

When the user asks for a report or an overview of the housing market
("market report", "tržno poročilo", "pregled trga"):

1. Resolve the municipality (Step 1).
2. Call `get_municipality_profile` and `get_price_trend`.
3. Write the report with the template below, in under 300 words. Leave out a
   section whose data is missing and say why in "Data limitations".

```markdown
# Housing market: <municipality> (<region>), <from_year>-<to_year>

**Key figures**
- Apartment sales: <apartment_sales> (reliability: <reliability>)
- Average price: <avg_price_per_m2> €/m², average size: <avg_area_m2> m²
- Average net salary: <avg_net_salary_eur> € per month; one m² costs <affordability_ratio> net monthly salaries

**Price trend**
| Year | Sales | €/m² |
| --- | --- | --- |
| <year> | <apartment_sales> | <avg_price_per_m2> |

One sentence on the direction, with <change_pct> % from the first to the last year.

**Within the region**
<price_vs_region_pct> % above or below the regional average of <region_avg_price_per_m2> €/m²;
rank <price_rank_in_region> of <ranked_municipalities> municipalities in <region> by price.

**Access to services**
Median distance to the nearest grocery, school, healthcare and bus stop in metres;
share of sold apartments within 500 m of a grocery and within 1000 m of a school.

**Data limitations**
Only the ones that matter here: few sales, salary year not documented, recorded
sales rather than asking prices, the regional average is weighted by sales.
```

## Formatting numbers

- €/m² and €: whole numbers (1234.56 becomes 1,235 in English, 1.235 in Slovenian).
- Ratios: 2 decimals. Percentages: 1 decimal. Distances: whole metres, as returned.
- Copy percentages from the tool results; do not recompute them.
