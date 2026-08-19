# Smart Job Ingestion

**Reliable job data ingestion with resilient multi-source fallback.**

A Django service that pulls real job listings from a public job-board API,
normalizes them into one internal shape, stores them in SQLite, and serves them
through a dashboard with search, filters and pagination. It is built around one
question: *what happens when the source you depend on breaks?*

Live demo: _add your Render URL here after deploying_

![Dashboard](docs/screenshots/dashboard-1440.png)

| Fallback in action | Dark theme | Job preview drawer |
|---|---|---|
| ![Fallback](docs/screenshots/fallback-used.png) | ![Dark](docs/screenshots/dashboard-dark.png) | ![Drawer](docs/screenshots/job-drawer.png) |

The fallback screenshot is a real run with the primary endpoint pointed at an
unresolvable host: three retries, then live data from Remotive. Mobile layout at
390px: [dashboard-390.png](docs/screenshots/dashboard-390.png).

---

## 1. Project overview

| | |
|---|---|
| **Primary source** | [Arbeitnow Job Board API](https://www.arbeitnow.com/api/job-board-api) - public, no authentication |
| **Fallback source** | [Remotive Jobs API](https://remotive.com/api/remote-jobs) - public, no authentication |
| **Storage** | SQLite via the Django ORM |
| **Frontend** | Django templates + custom CSS + vanilla JavaScript (no framework) |
| **Trigger** | Manual - a "Run Ingestion" button. No background polling. |

---

## 2. Problem statement

Job data lives on other people's servers. Those servers time out, rate-limit,
return HTML error pages instead of JSON, rename fields, and occasionally send a
listing with no title. A naive ingester does `requests.get(url).json()` and dies
on the first of those.

This project treats every one of those as an expected event:

* a slow source is **timed out and retried with backoff**, not waited on forever
* a broken source is **failed over** to a second source
* a malformed listing is **skipped**, not allowed to abort the run
* a repeated listing is **updated**, not duplicated
* a failed run is **reported as failed**, never as "success, 0 jobs"

---

## 3. Features

* Multi-source ingestion with automatic fallback, and the fallback status shown
  in the UI
* Bounded retry with exponential backoff and a hard timeout on every request
* Configurable request pacing so the free APIs are not hammered
* Field normalization across two different API shapes (unix vs ISO dates,
  `job_types[]` vs `job_type`, HTML vs plain descriptions)
* Idempotent writes keyed on `(source, external_id)`, with a deterministic
  generated id when a source has none
* Per-run statistics persisted to the database and exposed over JSON
* Dashboard with search, three filters, sorting and pagination - works with
  JavaScript disabled, enhanced without page reloads when it is enabled
* Three inline-SVG charts built by hand (no chart library): postings over time,
  rows written per run, and jobs per source
* App shell with a command palette (Ctrl/Cmd+K), a job preview drawer, grid/list
  views, removable filter chips, toasts and a persisted light/dark theme
* Django admin for inspecting stored jobs and run history
* `/health/` endpoint that actually touches the database
* 66 tests, all offline

---

## 4. Architecture

```
                          ┌──────────────────────────────┐
   Browser                │  Django (smart_job_ingestion) │
   ───────                └──────────────────────────────┘
   index.html  ── GET /              ─────►  views.index ──► filter_jobs ──┐
   app.js      ── GET /api/jobs/     ─────►  views.api_jobs ───────────────┤
               ── GET /api/stats/    ─────►  views.api_stats               │
               ── POST /api/ingest/  ─────►  views.api_ingest              │
                    (CSRF token)                  │                        │
                                                  ▼                        ▼
                                        ┌──────────────────┐        ┌────────────┐
                                        │ IngestionService │        │  SQLite    │
                                        └──────────────────┘        │  Job       │
                                                  │                 │ IngestionRun│
                          ┌───────────────────────┴──────────┐      └────────────┘
                          ▼                                  ▼             ▲
                 ┌─────────────────┐  fails after     ┌────────────────┐   │
                 │ ArbeitnowSource │  MAX_RETRIES ──► │ RemotiveSource │   │
                 │   (primary)     │                  │  (fallback)    │   │
                 └────────┬────────┘                  └───────┬────────┘   │
                          │  BaseJobSource.get_json           │            │
                          │  (timeout + retry + pacing)       │            │
                          ▼                                   ▼            │
                 arbeitnow.com/api                    remotive.com/api     │
                          │                                   │            │
                          └───────────► normalizer ◄──────────┘            │
                                     NormalizedJob ──── update_or_create ──┘
                                                        (source, external_id)
```

**Ingestion flow**

```
Run Ingestion clicked
   ↓
POST /api/ingest/  (CSRF checked)
   ↓
IngestionService.run()
   ↓
ArbeitnowSource.fetch_jobs()
   ├── HTTP GET with timeout ──► ok ──► validate shape ──► normalize each job
   │                                        │                    │
   │                                        │              bad job? skip it, keep going
   │                                        └── bad shape? ─────────────┐
   └── timeout / connection / 5xx ──► retry (1s, 2s) ──► still failing ─┤
                                                                        ▼
                                                          RemotiveSource.fetch_jobs()
                                                                        │
                                                    both failed? ───► success = false
                                                                        │
                                                                        ▼
                                          update_or_create on (source, external_id)
                                                                        ↓
                                              IngestionRun saved + stats returned
                                                                        ↓
                                                  dashboard re-renders without reload
```

---

## 4b. Dashboard & charts

The frontend is one HTML shell, one CSS file and one JS file — no framework, no
chart library, no build step.

**Progressive enhancement.** The server renders the KPIs, filters and the first
page of jobs. With JavaScript off, the filter form is a plain GET and pagination
is plain links. With it on, the same view is driven by `fetch` against
`/api/jobs/`, and the URL is kept in sync so a filtered view can be shared.

**Charts.** Three SVG charts are built with `createElementNS` from
`/api/stats/`:

| Chart | Form | Why that form |
|---|---|---|
| Job postings over time | area + line, one series | change over time; no legend, the title names the series |
| Ingestion runs | stacked bars, 3 series | composition per run — inserted vs updated vs skipped |
| Jobs by source | horizontal bars | comparison across 2+ categories (a 2-slice pie would be unreadable) |

Colour choices are validated, not eyeballed. The categorical slots were run
through a palette validator for lightness band, chroma floor, colour-blind
separation (worst adjacent ΔE 23.1 light / 19.6 dark) and contrast, in **both**
themes. Two fills sit below 3:1 on the light surface, so every chart ships
direct value labels **and** a table view toggle rather than relying on colour
alone. Source colours are the same token in the chart, the job-card chip and the
runs table, so colour always follows the entity.

**Theme.** Every colour is a CSS custom property declared once. Dark mode
re-declares only the tokens, under both `prefers-color-scheme` and an explicit
`[data-theme]` set by the toggle, and the choice is applied before first paint so
there is no white flash. Charts re-render on toggle because they resolve their
colours from the same tokens.

**Keyboard.** `Ctrl/Cmd+K` opens the command palette (run ingestion, jump to a
section, toggle theme, search the loaded jobs), `/` focuses search, `Esc` closes
any overlay, arrows and Enter drive the palette.

**Accessibility.** Landmarks and a skip link, `aria-pressed` on the view toggle,
`aria-live` on the ingestion result, visible focus rings, hit targets larger than
the marks they select, and `prefers-reduced-motion` honoured throughout.

---

## 5. Tech stack

Python 3.12+ · Django 5.2 · Django ORM · SQLite · requests · python-dotenv ·
WhiteNoise · Gunicorn · HTML · custom CSS · vanilla JavaScript.

No React/Vue/Angular, no DRF, no Celery, no Redis, no Postgres. The retry,
fallback and normalization logic is hand-written so every line is explainable.

---

## 6. Project structure

```
smart_job_ingestion/
├── manage.py
├── db.sqlite3                  # gitignored
├── requirements.txt
├── build.sh                    # Render build step
├── render.yaml                 # Render blueprint
├── Procfile / runtime.txt
├── .env.example                # .env itself is gitignored
├── README.md / DECISIONS.md
│
├── smart_job_ingestion/
│   ├── settings.py             # env-driven config + ingestion knobs
│   ├── storage.py              # WhiteNoise manifest storage, non-strict
│   ├── urls.py, wsgi.py, asgi.py
│
└── jobs/
    ├── models.py               # Job, IngestionRun, JobSource choices
    ├── views.py                # pages + JSON API + /health/
    ├── urls.py
    ├── admin.py
    ├── tests.py                # 66 tests, external APIs mocked
    ├── management/commands/
    │   └── ingest_jobs.py      # CLI ingestion, used to seed on deploy
    ├── services/
    │   ├── base_source.py      # BaseJobSource + HTTP client + error types
    │   ├── arbeitnow_source.py # primary
    │   ├── remotive_source.py  # fallback
    │   ├── normalizer.py       # one internal job shape
    │   ├── ingestion_service.py# orchestration, dedup, statistics
    │   └── retry.py            # bounded retry with exponential backoff
    ├── templates/jobs/         # base.html, index.html, job_detail.html
    └── static/jobs/            # css/style.css, js/app.js
```

---

## 7. Local setup

```bash
git clone <your-repo-url>
cd smart_job_ingestion

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # then set DEBUG=True and a SECRET_KEY
python manage.py migrate
python manage.py ingest_jobs       # optional: fetch real jobs from the CLI
python manage.py runserver
```

Open <http://127.0.0.1:8000/> and click **Run Ingestion**.

Optional admin access:

```bash
python manage.py createsuperuser
```

---

## 8. Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DEBUG` | `False` | Fails safe: production behaviour unless explicitly enabled |
| `SECRET_KEY` | dev placeholder | **Required** when `DEBUG=False`; the app refuses to start otherwise |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated. Render's hostname is appended automatically |
| `REQUEST_TIMEOUT` | `10` | Seconds before a single HTTP request is abandoned |
| `MAX_RETRIES` | `3` | Total attempts per source before falling back |
| `REQUEST_DELAY` | `1` | Minimum seconds between outbound requests; also the first backoff delay |
| `RETRY_BACKOFF_FACTOR` | `2` | Multiplier between retries |
| `INGESTION_PAGE_LIMIT` | `2` | Pages fetched per run |
| `LOG_LEVEL` | `INFO` | Level for the `jobs` logger |
| `ARBEITNOW_API_URL` / `REMOTIVE_API_URL` | public endpoints | Overridable for demos and testing |
| `SECURE_SSL_REDIRECT` | `True` in production | Set `False` if the host terminates TLS differently |

No API keys exist for either source, so there are no third-party secrets in this
project at all.

---

## 9. API endpoints

| Method | Path | Returns |
|---|---|---|
| GET | `/` | Dashboard (server-rendered, filters applied from the query string) |
| GET | `/jobs/` | Same view as `/` |
| GET | `/jobs/<id>/` | Job detail page |
| GET | `/api/jobs/` | `{results, pagination, filters}` - supports `q`, `location`, `source`, `job_type`, `sort`, `page`, `page_size` |
| GET | `/api/stats/` | Totals, per-source counts, facets, and the last run |
| POST | `/api/ingest/` | Runs ingestion. CSRF required. `200` on success, `502` when every source failed |
| GET | `/health/` | `{"status": "healthy", "database": "ok", "jobs": n}`, `503` if the DB is unreachable |

Example ingestion response:

```json
{
  "success": true,
  "source_used": "arbeitnow",
  "fallback_used": false,
  "jobs_fetched": 350,
  "jobs_inserted": 350,
  "jobs_updated": 0,
  "jobs_skipped": 0,
  "errors": [],
  "ingestion_duration": 3.66,
  "started_at": "2026-08-19T12:06:31.581970+00:00",
  "completed_at": "2026-08-19T12:06:35.242724+00:00"
}
```

---

## 10. How ingestion works

1. **Trigger** - a user clicks Run Ingestion (`POST /api/ingest/`), or you run
   `python manage.py ingest_jobs`. There is no background scheduler; ingestion
   only happens when someone asks for it.
2. **Fetch** - `ArbeitnowSource` requests up to `INGESTION_PAGE_LIMIT` pages
   through the shared client in `BaseJobSource`, which applies the timeout, the
   retry policy and the pacing delay.
3. **Validate the envelope** - the response must be a JSON object containing a
   `data` list with at least one entry. A missing key means the API shape
   changed, and that is a source failure, not an empty result.
4. **Normalize each listing individually** - inside its own `try`. HTML is
   stripped, whitespace collapsed, values truncated to the model's limits, dates
   parsed, tags de-duplicated. A listing that cannot produce a title and an
   absolute URL is skipped and counted.
5. **Deduplicate and write** - `update_or_create` keyed on
   `(source, external_id)`, each row in its own transaction. Duplicates within a
   single payload are collapsed before writing.
6. **Record** - an `IngestionRun` row is saved with counts, duration, the source
   used, whether fallback was needed, and every error encountered - including
   ones the run recovered from.

---

## 11. Retry strategy

Implemented in `services/retry.py`, applied in `BaseJobSource.get_json`.

| Setting | Value | Reasoning |
|---|---|---|
| `REQUEST_TIMEOUT` | 10s | Long enough for a cold API, short enough that a user is not staring at a spinner |
| `MAX_RETRIES` | 3 attempts | Two extra chances covers a transient blip; more just delays the fallback |
| Backoff | 1s → 2s | `REQUEST_DELAY` × `RETRY_BACKOFF_FACTOR^(n-1)` - gives a rate-limited API room to recover |
| Worst case per source | ~33s | 3 × 10s timeout + 3s of waiting, then fallback |

**What is retried:** `Timeout`, `ConnectionError`, and HTTP 429/500/502/503/504.

**What is not retried:** invalid JSON, a missing `data`/`jobs` key, and HTTP
4xx other than 429. Those responses are deterministic - asking again returns the
same broken payload - so the run falls back immediately instead of burning 30
seconds first.

---

## 12. Fallback strategy

Sources are an ordered list (`DEFAULT_SOURCES = [ArbeitnowSource, RemotiveSource]`).
The service walks it, and the first source that returns jobs wins:

* index 0 succeeds → `fallback_used: false`
* index 0 raises `SourceUnavailable` or `SourceDataError` → the error is logged
  and recorded, then index 1 is tried → `fallback_used: true`, and the dashboard
  shows **⚠ Primary source unavailable**
* all sources fail → `success: false`, HTTP 502, nothing written

Errors from a failed primary are kept in the response *even when the run
succeeded*, so a green result never hides the fact that the primary is down.

Adding a third source means writing one class and appending it to that list -
`ingestion_service.py` does not change.

---

## 13. Resilience strategy

| Failure | Handling | Result |
|---|---|---|
| Arbeitnow works | - | `source_used: arbeitnow`, `fallback_used: false` |
| Arbeitnow times out | 3 attempts, 1s/2s backoff, then Remotive | Success via fallback, error recorded |
| Arbeitnow returns HTML instead of JSON | logged, no retry, fall back | Success via fallback |
| Arbeitnow returns HTTP 503 | retried (transient) | Recovers, or falls back |
| Arbeitnow returns HTTP 404 | not retried (endpoint changed) | Falls back |
| API renames a field | the envelope check fails loudly; a per-job field just normalizes to empty | Fallback, or a job stored with a missing optional field |
| One listing has no title/URL | skipped inside its own try/except | Counted in `jobs_skipped`, run continues |
| One listing has a broken date | `posted_at` set to `None` | Job kept, sorts after dated jobs |
| Duplicate listing | `update_or_create` on `(source, external_id)` | Row updated, no duplicate |
| Duplicate inside one payload | collapsed before writing | Counted once |
| Database error | caught, logged, reported | `success: false` - never a false success |
| Both sources down | recorded with both errors | HTTP 502, UI shows the failure |

---

## 14. Testing

```bash
python manage.py test          # 66 tests, no network access required
```

Every external call goes through `requests.Session.get`, which the `mock_api`
helper patches, so the suite is deterministic offline. Coverage includes: the
health endpoint, model constraints and ordering, normalization (HTML, dates,
truncation, tag cleanup, generated ids), the retry ladder and its backoff
delays, primary success, timeout, connection error, 5xx vs 4xx handling, invalid
JSON, empty responses, malformed listings, fallback behaviour, duplicate
prevention, database-error reporting, all JSON endpoints, CSRF enforcement,
search, all three filters, sorting, and pagination edge cases.

---

## 15. Deployment (Render, free tier)

1. Push this repository to GitHub.
2. On [render.com](https://render.com): **New → Blueprint**, select the repo.
   `render.yaml` is picked up automatically. (Or **New → Web Service** with
   Build Command `./build.sh` and Start Command
   `gunicorn smart_job_ingestion.wsgi:application`.)
3. `SECRET_KEY` is generated by Render (`generateValue: true`) - it is never in
   git. `DEBUG` stays `False`, and `RENDER_EXTERNAL_HOSTNAME` is appended to
   `ALLOWED_HOSTS` automatically by `settings.py`.
4. The build runs `collectstatic`, `migrate`, and one `ingest_jobs` so the URL
   shows real jobs immediately.
5. Health check path is `/health/`.

Static files are served by WhiteNoise with hashed filenames, so no separate web
server or CDN is needed.

**Local production check:**

```bash
DEBUG=False SECRET_KEY=$(python -c "from django.core.management.utils import get_random_secret_key as g; print(g())") \
  python manage.py check --deploy
```

`check --deploy` still reports `W005` and `W021` (HSTS subdomains and preload).
Both are deliberate: the app runs on a shared `onrender.com` subdomain, and
enabling those would make HSTS claims about domains this project does not own.
`SECURE_HSTS_SECONDS` is set to one hour rather than a year for the same reason.

---

## 15b. Deployment (PythonAnywhere)

An alternative to Render. SQLite is **persistent** here, which fixes the biggest
limitation of the Render free tier, but free accounts restrict outbound
internet — see the warning below.

**1. Clone and install** (Bash console):

```bash
git clone <your-repo-url> ~/pb/Smart-Job-Ingestion
cd ~/pb/Smart-Job-Ingestion
python -m venv ~/pb/venv
source ~/pb/venv/bin/activate
pip install -r requirements.txt
```

**2. Create `.env`** in the project root (it is gitignored, so it does not
arrive with the clone; without it the app refuses to start because `SECRET_KEY`
is unset):

```
DEBUG=False
SECRET_KEY=<generate one, 50 chars>
ALLOWED_HOSTS=<username>.pythonanywhere.com
REQUEST_TIMEOUT=10
MAX_RETRIES=3
REQUEST_DELAY=1
RETRY_BACKOFF_FACTOR=2
INGESTION_PAGE_LIMIT=2
```

Generate the key with:

```bash
python -c "from django.core.management.utils import get_random_secret_key as g; print(g())"
```

**3. Migrate and collect static:**

```bash
python manage.py migrate
python manage.py collectstatic --no-input
```

**4. Web tab settings:**

| Field | Value |
|---|---|
| Source code | `/home/<username>/pb/Smart-Job-Ingestion` |
| Working directory | `/home/<username>/pb/Smart-Job-Ingestion` |
| Virtualenv | `/home/<username>/pb/venv` |
| WSGI file | replace its contents with [`deploy/pythonanywhere_wsgi.py`](deploy/pythonanywhere_wsgi.py) |
| Static files | URL `/static/` → `/home/<username>/pb/Smart-Job-Ingestion/staticfiles` |

`CSRF_TRUSTED_ORIGINS` is derived from `ALLOWED_HOSTS` automatically, so the
`POST /api/ingest/` button works over HTTPS with no extra configuration.

### ⚠ Free accounts cannot reach Arbeitnow

PythonAnywhere free accounts may only make outbound requests through
`proxy.server:3128`, and only to hosts on [their allowlist](https://www.pythonanywhere.com/whitelist/).
At the time of writing **`remotive.com` is on that allowlist and
`arbeitnow.com` is not.**

The consequence is specific and worth stating plainly: on a free account the
primary source fails on every run, the retry ladder burns its three attempts,
and **every ingestion completes through the Remotive fallback**. The pipeline
still works and the dashboard correctly reports `fallback_used: true` — but the
primary path can never be demonstrated.

Check which situation you are in from a Bash console:

```bash
python -c "import requests; print(requests.get('https://www.arbeitnow.com/api/job-board-api', timeout=15).status_code)"
```

`200` means unrestricted (paid account, or the host was allowlisted). A
connection error or timeout means the restriction applies. Options, best first:

1. **Deploy on Render instead** — no allowlist, both sources work. `render.yaml`
   is already in this repository.
2. **Ask PythonAnywhere to allowlist `arbeitnow.com`** — they accept requests
   for public HTTPS APIs, and this is one.
3. **Upgrade to a paid account** — outbound access is unrestricted.
4. **Accept the fallback-only demo** and document it; uncomment the proxy lines
   in the WSGI file so Remotive is reachable.

If HTTPS redirects loop, set `SECURE_SSL_REDIRECT=False` in `.env` — the app
already trusts `X-Forwarded-Proto`, so this is only needed if the proxy headers
differ.

---

## 16. Known limitations

* **SQLite on Render's free tier is ephemeral.** The disk is reset on every
  deploy and on instance restarts, so stored jobs do not survive a redeploy.
  Clicking Run Ingestion repopulates it in a few seconds. A persistent disk (or
  Postgres) would fix this, but both are outside the required stack; this is the
  honest trade-off of the assessment constraints.
* **Free instances sleep.** The first request after idling can take ~30 seconds
  to wake the container.
* **Ingestion is synchronous.** A run blocks its request for a few seconds (~4s
  observed, up to ~35s if the primary is fully down and it has to retry then
  fall back). With Celery excluded from the stack, a background queue was not an
  option; the UI compensates with a disabled button and a loading state.
* **Remotive's public feed is currently small** - it returned 17 listings when
  this was built, and its `limit` parameter caps but does not expand that. It is
  a genuine fallback, not a volume source.
* **Arbeitnow is a German-language board**, so many descriptions are in German
  and `job_type` values are German too (e.g. `berufserfahren`). The filters
  reflect what the source actually sends rather than a translated guess.
* **Generated `external_id`s are content-derived.** If a source changes a
  listing's URL, that listing is treated as new. Arbeitnow's `slug` and
  Remotive's `id` avoid this; the hash is only a fallback.
* **No authentication.** The dashboard and the ingest endpoint are public. That
  is acceptable for a demo, but a real deployment would rate-limit or
  authenticate `POST /api/ingest/`.

---

## 17. Responsible API usage

This project uses **public, key-free, low-risk sources only**.

It does **not**:

* log into LinkedIn or any other account
* scrape a private or authenticated account
* bypass CAPTCHA, authentication, IP blocking, or access controls
* evade anti-bot protections or spoof browser fingerprints
* use stolen or shared credentials
* scrape rendered HTML pages behind a login

What it does instead:

* calls documented public JSON endpoints that both sites publish for programmatic use
* sends an honest `User-Agent` identifying this application
* sets a timeout on every request, so no connection is left hanging
* limits itself to `MAX_RETRIES` attempts - never an infinite retry loop
* waits `REQUEST_DELAY` seconds between requests
* fetches a bounded number of pages per run
* only ingests when a human clicks the button; there is no background polling

If either source changes its terms, blocks this access method, or stops
publishing a public endpoint, the correct response is to stop calling it and
remove it from `DEFAULT_SOURCES` - not to work around the block.
