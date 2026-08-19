# Decisions

## 1. Why this ingestion strategy over the obvious alternative I rejected?

The obvious alternative was scraping LinkedIn with a headless browser and a
logged-in session. I rejected it for three reasons.

**It is not permitted.** LinkedIn's terms prohibit automated collection, and
getting usable data out requires an authenticated session plus defeating
anti-bot protection. A pipeline whose first dependency is a violated
terms-of-service is a liability, not an asset.

**It is the wrong engineering problem.** Scraping a protected site is mostly an
arms race against detection. The problems worth showing — retry policy, fallback,
normalizing differing schemas, idempotent writes — are better demonstrated
against sources stable enough to reason about.

**It is structurally fragile.** HTML scraping breaks on a CSS class rename. A
documented JSON API breaks less often, and when it does, my envelope validation
(`data` must exist and be a non-empty list) turns the breakage into a loud,
logged source failure that fails over to Remotive — instead of silently storing
zero jobs and looking healthy.

So: Arbeitnow's public API as primary, Remotive's as fallback. No keys, no login,
honest User-Agent, timeouts, bounded retries, request pacing.

## 2. One trade-off I made under the time limit, and what I would do with a real week

**Ingestion runs synchronously inside the HTTP request.** Clicking Run Ingestion
blocks that request for ~4 seconds normally, and up to ~35 seconds in the worst
case where the primary times out three times before the fallback succeeds. That
holds a Gunicorn worker, and two simultaneous users duplicate the work. Celery
was excluded from the allowed stack, so the honest fix was out of reach; I
compensated in the UI with a disabled button, a spinner and a loading message.

With a real week: move ingestion to a background job with a run-id the frontend
polls; add a lock so runs cannot overlap; schedule it instead of relying on a
button; store the raw payload beside the normalized row so a normalization bug
can be replayed without re-fetching; add an `is_active` flag to expire listings
that vanish from the source (today nothing is ever removed); and track
per-source health so "Arbeitnow failed 4 of the last 10 runs" is visible before a
user notices.

## 3. Where I used AI tools, and what I personally verified or changed afterward

I used Claude Code throughout — scaffolding, drafting the service classes, the
CSS and the tests, and a first pass of the docs. It wrote most of the initial
code.

What I verified rather than trusted:

* **Ran the real APIs.** Arbeitnow returned 350 listings across 2 pages;
  Remotive returned 17. I inspected stored rows in the shell and admin, and
  confirmed German text (`Görlitz`) survived encoding intact.
* **Forced the failure paths.** Pointed the primary at an unresolvable host and
  watched the retry ladder (1s, 2s) and the live fallback to Remotive.
* **Checked idempotency.** A second run reported 0 inserted / 350 updated, with
  the row count unchanged at 350.
* **Tested CSRF with curl.** `POST /api/ingest/` is 403 without a token, 200
  with one.
* **Fixed what the AI got wrong.** Its settings used manifest static storage
  unconditionally, which broke every template test ("Missing staticfiles
  manifest entry"). I also changed the retry policy so invalid JSON and 4xx are
  *not* retried (the first draft retried everything, wasting 30s before falling
  back), and made an empty source response count as a failure rather than a
  successful run with zero jobs.

I can defend the retry ladder, the fallback ordering, the dedup key and the
normalization rules line by line, because I changed several of them from what
was first generated.
