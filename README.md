# 🏠 House-Alert

**Automated Parisian rental monitor** that concurrently scrapes **18 Parisian real estate agencies & institutional landlords**, filters new listings against continuous rent/m² & metadata criteria, enriches them with **BAN geocoding + nearest Métro/RER station**, and delivers **Telegram Rich Messages** — all running serverlessly on **GitHub Actions** + **PostgreSQL**.

<p align="center">
  <img src="https://i.ibb.co/zhjQFPc/Capture-d-e-cran-2024-03-11-a-19-33-25.png" alt="Screenshot from House-Alert Telegram bot" style="width:20vw;height:auto;">
  <br>
  <em>Example notification received on Telegram</em>
</p>

---

## ✨ Key Features

- **18 Parisian agencies & institutional landlords** — strictly filtered to **Paris intra-muros (`75001`–`75020`, `75116`)** residential rentals (parkings, shops, offices, and shared flats excluded).
- **Async concurrent scraping (`httpx`)** — scrapes all agencies in parallel with connection pooling, automatic exponential-backoff retries, and two-phase enrichment (detail pages & photo galleries are only fetched for new, matching candidates).
- **Continuous rent/m² & rich filters** — evaluates a continuous `€/m²` ceiling + budget/surface bounds (no artificial 5 m² step thresholds) plus optional filters for arrondissements, furnished/unfurnished, room count, DPE rating, and bail mobilité.
- **Enriched Telegram Rich Messages** — up to **10-photo collage**, clean address, **nearest Paris Métro / RER station** (offline lookup from 318 official IDFM stations when street-level coordinates are available), surface & room count, price (`CC`/`HC` + `€/m²`), metadata badges (`Meublé · 3e étage (asc.) · DPE D`), embedded **OpenStreetMap minimap**, and a direct CTA button — with automatic fallback and **multi-recipient `CHAT_ID`** support.
- **Stateless Telegram commands** — control the bot right from Telegram (`/status`, `/criteria`, `/pause`, `/resume`, `/help`) with zero extra server required.
- **Built-in observability & health alerts** — every run logs per-agency telemetry to PostgreSQL and sends a Telegram warning (with 6h cooldown) if an agency hits consecutive errors or silently drops to 0 listings (DOM change / IP block).
- **Zero-touch PostgreSQL auto-migrations** — tables and columns (`alert`, `scraper_run`, `bot_state`) are created and migrated automatically on startup, with single-query cache preload and skipped-listing caching to avoid redundant detail-page fetches.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    GHA["GitHub Actions<br/>(VPS trigger */5 min, 8h–22h)"] --> CMD["Telegram Commands<br/>(/status /pause /resume)"]
    CMD --> SCRAPE["18 Async Scrapers<br/>(httpx + Semaphore)"]
    SCRAPE --> CACHE["Bulk DB Cache<br/>(notified & skipped)"]
    CACHE --> FILTER["Continuous Criteria<br/>& Metadata Filters"]
    FILTER --> ENRICH["Detail Enrichment<br/>(Photos, DPE, Rooms)"]
    ENRICH --> GEO["BAN Geocoding +<br/>IDFM Nearest Métro"]
    GEO --> TG["Telegram Rich Message<br/>(1..N chats)"]
    TG --> DB["PostgreSQL<br/>(alert + scraper_run)"]
    DB --> HEALTH["Anomaly Detector<br/>(Telegram Health Alerts)"]
```

---

## 🏢 Monitored Agencies (18)

| Agency | CLI Slug (`--agency`) | Type / Niche | Website |
|---|---|---|---|
| **In'li** | `inli` | Logement intermédiaire (Action Logement) | [inli.fr](https://www.inli.fr/) |
| **CDC Habitat** | `cdc` | Bailleur institutionnel / loyer maîtrisé | [cdc-habitat.fr](https://www.cdc-habitat.fr/) |
| **Gestia Solidaire** | `gestia` | Location solidaire / dispositif Loc'Avantages | [gestia-solidaire.com](https://gestia-solidaire.com/liste-de-biens-location/) |
| **Pichet** | `pichet` | Promoteur / parc neuf & Pinel en gestion directe | [pichet.fr](https://www.pichet.fr/location-appartement/ile-de-france/departement-de-paris/paris-75000) |
| **Citya Immobilier** | `citya` | Gestion locative & parc investisseurs / Pinel | [citya.com](https://www.citya.com/annonces/location/appartement/paris-75) |
| **Crédit Agricole Immobilier** | `ca` | Gestion locative / résidences récentes & Pinel | [ca-immobilier.fr](https://www.ca-immobilier.fr/) |
| **Oralia** | `oralia` | Administrateur de biens historique à Paris | [oralia.fr](https://oralia.fr/location/nos-biens-a-louer/ile-de-france/paris-75) |
| **Agence Étoile** | `etoile` | Administrateur de biens familial indépendant | [agence-etoile.fr](https://www.agence-etoile.fr/vous-cherchez-un-bien-a-louer/) |
| **Paris Gestion Immobilier** | `pgi` | Gestionnaire locatif dédié Paris & lots Pinel | [paris-gestion-immobilier.com](https://www.paris-gestion-immobilier.com/) |
| **Cattalan Johnson** | `cattalanjohnson` | Agence parisienne (mandats directs) | [cattalanjohnson.com](https://www.cattalanjohnson.com/fr/) |
| **CONCORDIA** | `concordia` | Administrateur de biens parisien | [agenceconcordia.com](https://agenceconcordia.com/nos-appartements-a-la-location/) |
| **GTF** | `gtf` | Gestionnaire d'immeubles parisiens | [gtf.fr](https://www.gtf.fr/fr/liste-des-biens-loueur) |
| **Brews** | `brews` | Agence parisienne indépendante | [brews.fr](https://www.brews.fr/) |
| **Agence Dupleix** | `dupleix` | Cabinet indépendant Paris 15e | [dupleix.com](https://www.dupleix.com) |
| **Wizi** | `wizi` | Direct propriétaire sans frais d'agence | [wizi.io](https://www.wizi.io/annonces/paris-75) |
| **Laforêt** | `laforet` | Réseau parisien (API JSON structurée + GPS exact) | [laforet.com](https://www.laforet.com/) |
| **Century 21** | `century21` | Réseau parisien (mandats gestion & location) | [century21.fr](https://www.century21.fr/annonces/f/location-appartement/d-75_paris/) |
| **Immopolis** | `immopolis` | Agence indépendante & gestion locative (Paris 18/17/9…) | [immopolis.fr](https://www.immopolis.fr/annonces/locations-status/) |

---

## 🎯 Search Criteria & Filters

All search criteria live directly at the top of [`utils/utils.py`](utils/utils.py):

```python
# Continuous rent-per-m² rule
MIN_SIZE: int = 25              # Minimum surface in m²
MAX_SIZE: int | None = None     # Optional upper surface limit in m² (None = no limit)
MAX_PRICE: int = 2000           # Absolute monthly rent ceiling in €
MAX_PRICE_PER_SQM: float = 32.0 # Maximum rent per m² (€/m²)

# Optional fine-grained filters (set to None / empty set to disable)
ALLOWED_ARRONDISSEMENTS: set[int] | None = None        # e.g. {9, 10, 11, 12, 15}
EXCLUDED_ARRONDISSEMENTS: set[int] = {13, 18, 19, 20}  # Excluded arrondissements by default
FURNISHED: bool | None = None                    # True = meublé, False = vide, None = both
MIN_ROOMS: int | None = None                     # e.g. 2 for T2+
MAX_ROOMS: int | None = None
EXCLUDED_DPE: set[str] = set()                   # e.g. {"F", "G"}
EXCLUDE_COLOCATION: bool = True
EXCLUDE_BAIL_MOBILITE: bool = False
```

A listing matches when:
1. `size >= MIN_SIZE` (and `<= MAX_SIZE` if set)
2. `price <= MAX_PRICE`
3. `price / size <= MAX_PRICE_PER_SQM`
4. Every optional filter (`ALLOWED_ARRONDISSEMENTS`, `EXCLUDED_ARRONDISSEMENTS`, `FURNISHED`, `MIN_ROOMS`, `EXCLUDED_DPE`, etc.) is satisfied whenever that attribute is present on the listing.

> **Why continuous?** Unlike 5 m² step brackets, a 44 m² flat at 1 380 € (`31,4 €/m²`) is immediately matched instead of being dropped by a 40 m² / 1 280 € threshold.

---

## 💬 Telegram Bot Commands

At the start of every scheduled run, House-Alert polls pending Telegram messages from authorized `CHAT_ID` recipients (stateless `getUpdates`, no webhook or permanent server needed):

| Command | Action |
|---|---|
| `/status` | Sends a live health & 24h metrics summary for all 18 agencies |
| `/criteria` | Displays the currently active search criteria |
| `/pause` | Pauses scraping alerts until `/resume` is sent |
| `/resume` | Resumes scraping immediately |
| `/help` | Lists available commands |

---

## 🚀 Running Locally

### Prerequisites

- **Python 3.12+** (CI runs on **Python 3.13**)
- A **PostgreSQL** database (only required for normal runs & `--health-report`; `--dry-run` and `--preview` work without a DB)
- A **Telegram bot token** (from [@BotFather](https://t.me/BotFather)) and one or more target **chat IDs**

### Setup

```bash
# 1. Clone the repository
git clone https://github.com/rbiou/House-Alert.git
cd House-Alert

# 2. Create a virtual environment & install dependencies
python -m venv .venv
source .venv/bin/activate
pip install --prefer-binary -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Edit .env with your DB_URI, TELEGRAM_KEY, and CHAT_ID
```

### CLI Usage

```bash
# Full run (commands + concurrent scrape + DB + Telegram + health check)
python main.py

# Dry run: scrape & evaluate criteria without touching DB or Telegram
python main.py --dry-run

# Target one or several specific agencies
python main.py --dry-run --agency laforet,inli,oralia

# Send up to 3 live sample Rich Messages to Telegram without touching the DB
python main.py --preview
python main.py --preview --agency century21

# Send an on-demand health report of all agencies to Telegram
python main.py --health-report

# List all registered agency slugs
python main.py --list-agencies
```

---

## 🔐 Environment Variables

| Variable | Required for | Description |
|---|---|---|
| `DB_URI` | Default run, `--health-report` | PostgreSQL connection URI (`postgresql://user:pass@host:5432/db`) |
| `TELEGRAM_KEY` | Default run, `--preview`, `--health-report` | Telegram Bot API token |
| `CHAT_ID` | Default run, `--preview`, `--health-report` | Target Telegram chat ID — supports multiple comma-separated IDs (e.g. `123456,789012`) |

> **Never commit `.env` to Git.** It is ignored by `.gitignore`; use `.env.example` as a template.

---

## 🗄️ Database Schema & Auto-Migrations

Tables are **automatically created and safely migrated** (`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`) on startup via [`utils/db.py`](utils/db.py):

- **`public.alert`** — tracks both `notified` and `skipped` listings (`unique_id`, `provider`, `creation_date`, `status`, `price_eur`, `size_m2`). Preloaded in a single query per run; skipped listings are re-evaluated automatically if you loosen your criteria later.
- **`public.scraper_run`** — stores per-agency execution telemetry (`run_at`, `duration_ms`, `listings_found`, `listings_matched`, `listings_notified`, `status`, `error_message`), automatically pruned after 14 days.
- **`public.bot_state`** — persists lightweight key-value state (`paused`, `telegram_update_offset`, and per-agency health alert cooldown timestamps).

---

## 🩺 Observability & Health Alerts

Every run prints a structured per-agency summary table in logs (`Agency | Status | Found | Match | Sent | Time`) and checks for two failure modes:

1. **Consecutive errors** — 3 hard failures in a row on the same agency.
2. **Silent DOM breakage / IP block** — 6 consecutive runs returning `0` listings on an agency that returned listings in the last 7 days.

When an anomaly is detected, House-Alert sends a warning on Telegram (throttled to at most once every **6 hours** per agency). If **all** agencies fail in a run, the process exits with code `1` so GitHub Actions flags the failure.

---

## ⚙️ GitHub Actions

The workflow at [`.github/workflows/main.yml`](.github/workflows/main.yml):
- Triggered every **5 minutes** between **08:00 and 22:00 (`Europe/Paris`)** via `workflow_dispatch` from an external VPS `systemd` timer (avoiding GitHub Actions `schedule` delays) on `ubuntu-latest` with **Python 3.13**, pip caching, and a `concurrency` guard (`cancel-in-progress: false`).
- Supports manual `workflow_dispatch` triggers with 4 inputs:
  - `preview` (boolean) — send up to 3 sample Rich Messages without DB writes
  - `dry_run` (boolean) — inspect matches in logs without DB or Telegram
  - `health_report` (boolean) — send the agency health summary to Telegram
  - `agency` (string) — optional comma-separated agency slugs (e.g. `laforet,inli`)
- Reads `DB_URI`, `TELEGRAM_KEY`, and `CHAT_ID` from **Repository → Settings → Secrets and variables → Actions**.

---

## 🧩 Adding a New Agency Scraper

Adding a new agency takes a single class in `agencies/` and one line in [`agencies/__init__.py`](agencies/__init__.py):

```python
from agencies.base import AgencyScraper
from utils.http import fetch_soup
from utils.models import Listing

class MyAgencyScraper(AgencyScraper):
    slug = "myagency"
    provider = "My Agency"

    async def scrape(self, client) -> list[Listing]:
        soup = await fetch_soup(client, "https://example.com/paris-rentals")
        # Parse cards into Listing(...) objects
        return []

    async def enrich(self, client, listing: Listing) -> Listing | None:
        # Optional: fetch detail page for missing fields, DPE/rooms, or full gallery
        return listing
```

Then register `MyAgencyScraper()` in `ALL_SCRAPERS` inside [`agencies/__init__.py`](agencies/__init__.py) and verify it live with:

```bash
python main.py --dry-run --agency myagency
```

---

## 📁 Project Structure

```text
House-Alert/
├── .github/
│   └── workflows/
│       └── main.yml             # External 5-min VPS dispatch (8h–22h) & manual workflow
├── agencies/
│   ├── __init__.py              # Central registry of all 18 scrapers
│   ├── base.py                  # AgencyScraper abstract contract
│   ├── brews.py                 # Brews
│   ├── ca.py                    # Crédit Agricole Immobilier
│   ├── cattalanjohnson.py       # Cattalan Johnson
│   ├── cdc.py                   # CDC Habitat
│   ├── century21.py             # Century 21
│   ├── citya.py                 # Citya Immobilier
│   ├── concordia.py             # CONCORDIA
│   ├── dupleix.py               # Agence Dupleix
│   ├── etoile.py                # Agence Étoile
│   ├── gestia.py                # Gestia Solidaire
│   ├── gtf.py                   # GTF
│   ├── immopolis.py             # Immopolis
│   ├── inli.py                  # In'li
│   ├── laforet.py               # Laforêt (JSON API)
│   ├── oralia.py                # Oralia
│   ├── pgi.py                   # Paris Gestion Immobilier
│   ├── pichet.py                # Pichet
│   └── wizi.py                  # Wizi
├── utils/
│   ├── data/
│   │   └── paris_metro.json     # 318 official IDFM Paris Métro & RER stations
│   ├── commands.py              # Stateless Telegram command handler (/status, /pause…)
│   ├── db.py                    # Auto-migrations, bulk cache, telemetry & health checks
│   ├── db_connexion.py          # Lazy PostgreSQL connection helper
│   ├── geocode.py               # Async BAN geocoding + nearest Métro/RER lookup
│   ├── http.py                  # Async httpx client pool, retries & image downloader
│   ├── models.py                # Listing & ScraperRunResult dataclasses
│   ├── notify.py                # Async Telegram Rich Message & health alert sender
│   ├── parsing.py               # Shared Paris address, price/size & metadata extractors
│   └── utils.py                 # Continuous search criteria, rich filters & logging
├── main.py                      # Async orchestrator & CLI entry point
├── requirements.txt             # Pinned Python dependencies
├── .env.example                 # Environment variables template
└── LICENSE                      # Apache 2.0 License
```

---

## 📄 License

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

Licensed under the **Apache 2.0** License — see [LICENSE](LICENSE) for details.

## 📬 Contact

Questions or feedback? Reach out on [LinkedIn](https://www.linkedin.com/in/remibiou/).
