# FMCSA new-carrier signals

Finds motor carriers that registered with FMCSA in the last few days, sorts them by fleet size, and estimates when each one faces its first federal safety audit. The output is a CSV that can feed a CRM, Clay or an outreach tool.

New carriers have to set up drug and alcohol testing, driver files and motor vehicle record (MVR) checks before they can run safely and pass that audit. That makes the registration date a useful, public, timely signal for compliance software teams.

## How it works

1. **Pull.** Queries FMCSA's Company Census File through the DOT open data API (Socrata, dataset `az4n-8mr2`, updated daily). The filter runs on the API side, and results page 50,000 rows at a time.
2. **Tier.** Uses driver count (or power units when drivers are missing) to sort each carrier into a tier and a sales motion:

   | Tier | Drivers | Motion |
   |---|---|---|
   | Owner-operator | 1 | Self-serve |
   | Small fleet | 2 to 10 | Self-serve |
   | Mid-size | 11 to 100 | Sales |
   | Large | 101+ | Sales |

3. **Check.** Fails loudly instead of guessing:
   - Carriers with no driver or truck count go to `Unknown` / `Review`.
   - Self-reported counts that can't both be right (for example 600 drivers and 2 trucks) go to `Check counts` / `Review` and never route to sales.
4. **Time.** For interstate carriers, estimates the new-entrant safety audit date: 12 months after registration for property carriers and 120 days for passenger carriers (49 CFR Part 385). It also suggests an outreach window. Intrastate carriers get no estimate.
5. **Write.** Saves a CSV sorted by tier and fleet size, with a link to each carrier's SAFER snapshot.

## Usage

Python 3.8+, standard library only.

```bash
python3 new_carriers.py                          # carriers added in the last 10 days
python3 new_carriers.py --seen routed.csv        # only carriers not routed on an earlier run
python3 new_carriers.py --days 3                 # last 3 days
python3 new_carriers.py --since 2026-12-04 --states CA,NV,AZ --interstate-only
python3 new_carriers.py --min-drivers 11         # mid-size and up
python3 new_carriers.py --input saved.csv        # re-run on a saved file, no API call
```

No API key is needed. For a higher rate limit, create a free app token on data.transportation.gov and set `SODA_APP_TOKEN`.

## Example run

The query for carriers added Dec 4 to 6, 2026 returned 495 active carriers:

| Tier | Carriers | Motion |
|---|---|---|
| Owner-operator | 229 | Self-serve |
| Small fleet (2 to 10) | 222 | Self-serve |
| Mid-size (11 to 100) | 14 | Sales |
| Large (101+) | 0 | Sales |
| Check counts | 7 | Review |
| Unknown | 23 | Review |

264 of the 495 were interstate carriers, so each got an estimated audit date.

## Why a 10-day lookback

FMCSA loads some carriers days after their add date. A pull on Dec 7, 2026 found 495 active carriers added Dec 4 to 6. By Dec 9, the same dates showed 685. So 190 carriers (28%) weren't in the data yet on the first pull, including 94 of the 98 added on Dec 6.

A daily "added since yesterday" job would miss those carriers for good. So the script looks back 10 days by default. `--seen` keeps a file of the USDOT numbers already routed, so a daily run returns only carriers it hasn't sent before, including late arrivals:

```bash
python3 new_carriers.py --seen routed.csv --out today.csv
```

- **Only routed carriers get recorded.** A carrier is added to the seen file only after it's written to the output, so a filtered-out carrier can still be picked up later.
- **No stale files.** When nothing is new, the script still writes a file with just the header, so an old output file is never mistaken for today's results.
- **A broken seen file stops the run.** If the seen file has no `usdot_number` column, the script stops instead of guessing what was already routed.

## Data handling

Contact fields (company officer, email, phone, cell phone) are **off by default** and are only added with `--include-contacts`. For one-truck carriers these are often personal details. If you use them for outreach, follow CAN-SPAM for email and get consent where the TCPA requires it for calls and texts. Keep output files out of shared folders. They're ignored by `.gitignore`.

## Tests

The tests replace the API call with fictional records, so they run offline:

```bash
python3 -m unittest discover -s tests -v
```

They cover query building, the 10-day default, contact fields staying off by default, tiers, the review paths for missing and mismatched counts, audit windows for property, passenger and intrastate carriers, post-pull filters, month-end date math, and the seen file: first run, repeat runs that return only late arrivals, filtered carriers left unrecorded, header-only output, and a broken seen file stopping the run.

## Limits

- Counts are self-reported on the carrier's registration (MCS-150), so they can be stale or wrong.
- Audit dates are estimates. FMCSA doesn't publish the scheduled date.
- The tier cutoffs are a starting point. Tune them to the team's own routing rules.
