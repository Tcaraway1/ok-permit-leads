# Oklahoma construction leads

Pulls construction projects from across Oklahoma every day, merges them into
one list of jobs and the companies working them, and feeds a private map
in Claude for prospecting commercial insurance accounts.

## What it pulls

| Source | Coverage | What you get |
|---|---|---|
| **DEQ construction stormwater (OKR10)**, active + pending | Statewide, every site disturbing 1+ acre | Project name, permittee / site operator (usually the GC or developer), county, GPS, SIC code, dates. Pending notices of intent are the earliest signal a job is about to start. |
| **ODOT notices of contract award** | Statewide road, bridge and city-street work | Prime contractor and home city, contract amount, counties, description, all bidders when ODOT posts the bid report. |
| **ODOT lettings**: advertised list, bid opening report, award notice | Statewide highway, bridge, turnpike and county-road work | Projects out for bid weeks ahead, engineer's estimate, **every bidder and their bid**, planholders who didn't bid, design firm, prime contractor, award amount. Award totals are reconciled against each PDF's printed total. |
| **City / county permit feeds** (`config/sources.yml`) | Any jurisdiction that publishes permits as ArcGIS, CSV or JSON | Permit type, valuation, address, owner, contractor, trade subs. |

| **Oklahoma City permits** (Accela Citizen Access public search) | OKC city limits | Commercial building, demolition, commercial pool, fire suppression and elevator permits: date, permit #, project name, address, and a link to the record. Applicant, licensed contractor and job value are on each record's page, which blocks automated reads, so the map links to it instead. |
| **Norman monthly permit reports** (PDF) | Norman city limits | Every residential and non-residential permit: date, address, square feet, subdivision, **contractor**, tenant, **valuation**. |

There is no statewide building-permit database in Oklahoma. Each city runs its own
system. As of December 2026:

* **Tulsa** (Tyler EnerGov self-service) refused both cloud servers and a regular browser (HTTP 403),
  and its open-data portal has no permit dataset. Options: an open-records request for a recurring
  permit export (drop the CSV into a `csv` feed in `config/sources.yml`), or revisit if the portal opens up.
* **Oklahoma City** record pages (contractor, value) sit behind a Cloudflare bot check. The pipeline
  does not try to get past it.
* Edmond and Broken Arrow publish no permit data on their public GIS servers.

## How it runs

* `.github/workflows/pull.yml` runs every morning (about 5–6am Central) and on demand
  (Actions → pull-permits → Run workflow). It commits fresh files to `data/`:
  * `projects.json`: one record per job, with a lead score from 0 to 100
  * `contractors.json`: every company, with job count, value won and counties
  * `new_leads.csv`: jobs first seen in the last 7 days, best first (opens in Excel)
  * `meta.json`: per-source counts and any errors
* `.github/workflows/probe-sources.yml` checks candidate URLs and saves raw responses
  to the `probe-results` branch. Use it when adding a source.
* `web/index.html` is the map page. `scripts/stage_site.py` assembles it with the data into `site/`.
  Claude publishes that as a private artifact (Oklahoma Construction Leads), and a daily
  Claude scheduled task (about 6:49am Central) republishes the fresh data after the morning pull.
  Lead status and notes on the page are stored in the artifact's shared database, not in this repo.

## Lead score

The score adds up four parts, and each project's detail view shows the breakdown:

* **Line-of-business fit:** up to 30 points. Commercial, multifamily and subdivisions, and public works score highest; energy and industrial score lower; single-family scores lowest.
* **Size:** up to 30 points, from contract value. When there's no value, acres disturbed are used instead.
* **Freshness:** up to 25 points. It drops about 1 point every two weeks.
* **Stage:** up to 15 points. Pending NOIs and fresh awards score highest.

Tune the weights in `pipeline/common.py` (`PRIORITY`, `score`).

## Run locally

```bash
pip install -r requirements.txt
python scripts/build_basemap.py      # once
python -m pipeline.run --since 2025-06-01
```
