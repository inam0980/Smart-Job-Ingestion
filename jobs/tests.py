"""Tests for the ingestion service.

Nothing here touches the internet. Every external call goes through
`requests.Session.get`, which is patched by the `mock_api` helper below, so the
suite is deterministic and runs offline - a test that depends on a live third
party is a test that fails on someone else's bad day.

REQUEST_DELAY is overridden to 0 throughout, so the retry ladder is exercised
without actually sleeping.
"""

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest import mock

import requests
from django.db.utils import IntegrityError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone as django_timezone

from .models import IngestionRun, Job
from .services import normalizer
from .services.arbeitnow_source import ArbeitnowSource
from .services.base_source import SourceDataError, SourceUnavailable
from .services.greenhouse_source import GreenhouseSource
from .services.ingestion_service import configured_sources
from .services.ingestion_service import run_ingestion
from .services.remotive_source import RemotiveSource
from .services.retry import RetryExhausted, call_with_retry

FAST = dict(REQUEST_DELAY=0, MAX_RETRIES=3, RETRY_BACKOFF_FACTOR=2, INGESTION_PAGE_LIMIT=1,
            INGESTION_SOURCES=["arbeitnow", "remotive"])
# Chain including the secondary source, used by the Greenhouse tests.
FAST_FULL = dict(FAST, INGESTION_SOURCES=["arbeitnow", "greenhouse", "remotive"],
                 GREENHOUSE_BOARDS=["acme", "globex"])


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------

class FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, payload=None, status_code=200, body=None):
        self.status_code = status_code
        self._payload = payload
        self.text = body if body is not None else json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


def arbeitnow_payload(jobs):
    return {"data": jobs, "links": {}, "meta": {}}


def remotive_payload(jobs):
    return {"job-count": len(jobs), "jobs": jobs}


def valid_arbeitnow_job(slug="job-1", **overrides):
    job = {
        "slug": slug,
        "company_name": "Acme GmbH",
        "title": "Python Developer",
        "description": "<p>Build <b>things</b> with Django.</p>",
        "remote": True,
        "url": f"https://www.arbeitnow.com/jobs/{slug}",
        "tags": ["Python", "Django"],
        "job_types": ["full time"],
        "location": "Berlin",
        "created_at": 1715000000,
    }
    job.update(overrides)
    return job


def valid_remotive_job(job_id=901, **overrides):
    job = {
        "id": job_id,
        "url": f"https://remotive.com/remote-jobs/{job_id}",
        "title": "Backend Engineer",
        "company_name": "Globex",
        "category": "Software Development",
        "job_type": "full_time",
        "candidate_required_location": "Worldwide",
        "publication_date": "2024-05-06T09:00:00",
        "description": "<p>Remote backend role.</p>",
        "tags": ["python"],
    }
    job.update(overrides)
    return job


def greenhouse_payload(jobs):
    return {"jobs": jobs}


def valid_greenhouse_job(job_id=555, **overrides):
    job = {
        "id": job_id,
        "title": "Staff Engineer",
        "company_name": "Acme",
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/555",
        # location is an object here, unlike the other two sources
        "location": {"name": "Remote - EU"},
        "departments": [{"name": "Engineering"}],
        "offices": [{"name": "Remote"}],
        "first_published": "2024-05-06T09:00:00-04:00",
        "updated_at": "2024-05-09T09:00:00-04:00",
        # content arrives entity-escaped, not as raw HTML
        "content": "&lt;p&gt;Build &amp;amp; ship things.&lt;/p&gt;",
        "_board": "acme",
    }
    job.update(overrides)
    return job


@contextmanager
def mock_api(arbeitnow=None, remotive=None, greenhouse=None):
    """Patch requests.Session.get and route by URL.

    Each argument is a list of FakeResponse objects or exceptions, consumed in
    order (the last entry repeats), which is how the retry ladder is tested.
    Returns a dict recording the calls made to each source.
    """
    plans = {
        "arbeitnow": list(arbeitnow) if arbeitnow else [],
        "greenhouse": list(greenhouse) if greenhouse else [],
        "remotive": list(remotive) if remotive else [],
    }
    record = {"arbeitnow": [], "greenhouse": [], "remotive": []}

    def fake_get(self, url, params=None, headers=None, timeout=None, **kwargs):
        if "arbeitnow" in url:
            key = "arbeitnow"
        elif "greenhouse" in url:
            key = "greenhouse"
        else:
            key = "remotive"
        record[key].append({"url": url, "params": params, "timeout": timeout, "headers": headers})
        plan = plans[key]
        if not plan:
            raise AssertionError(f"unexpected call to {key}")
        result = plan.pop(0) if len(plan) > 1 else plan[0]
        if isinstance(result, Exception):
            raise result
        return result

    with mock.patch.object(requests.Session, "get", fake_get):
        yield record


def make_job(**overrides):
    fields = {
        "external_id": "abc-1",
        "source": "arbeitnow",
        "title": "Python Developer",
        "company": "Acme",
        "location": "Berlin",
        "description": "Nice role",
        "job_url": "https://example.com/job/1",
        "job_type": "full time",
        "tags": ["python"],
        "posted_at": django_timezone.now(),
        "fetched_at": django_timezone.now(),
    }
    fields.update(overrides)
    return Job.objects.create(**fields)


# ---------------------------------------------------------------------------
# 1. Health endpoint
# ---------------------------------------------------------------------------

class HealthEndpointTests(TestCase):
    def test_health_reports_healthy(self):
        response = self.client.get(reverse("jobs:health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "healthy")

    def test_health_reports_job_count(self):
        make_job()
        self.assertEqual(self.client.get(reverse("jobs:health")).json()["jobs"], 1)


# ---------------------------------------------------------------------------
# 2. Job model
# ---------------------------------------------------------------------------

class JobModelTests(TestCase):
    def test_str_includes_title_company_and_source(self):
        job = make_job()
        self.assertIn("Python Developer", str(job))
        self.assertIn("Acme", str(job))
        self.assertIn("arbeitnow", str(job))

    def test_same_external_id_on_different_sources_is_allowed(self):
        make_job(external_id="shared", source="arbeitnow")
        make_job(external_id="shared", source="remotive")
        self.assertEqual(Job.objects.filter(external_id="shared").count(), 2)

    def test_duplicate_source_and_external_id_is_rejected(self):
        make_job(external_id="dup", source="arbeitnow")
        with self.assertRaises(IntegrityError):
            make_job(external_id="dup", source="arbeitnow")

    def test_tag_list_survives_a_non_list_value(self):
        job = make_job(tags="not-a-list")
        self.assertEqual(job.tag_list, [])

    def test_default_ordering_is_newest_first(self):
        older = make_job(external_id="a", posted_at=datetime(2024, 1, 1, tzinfo=timezone.utc))
        newer = make_job(external_id="b", posted_at=datetime(2024, 6, 1, tzinfo=timezone.utc))
        self.assertEqual(list(Job.objects.all()), [newer, older])


# ---------------------------------------------------------------------------
# 3. Normalization
# ---------------------------------------------------------------------------

class NormalizerTests(TestCase):
    def test_html_is_stripped_and_entities_decoded(self):
        job = normalizer.normalize_job(
            source="arbeitnow", title="Dev", company="Acme",
            job_url="https://example.com/1",
            description="<p>Build&nbsp;<b>things</b></p>", description_is_html=True,
        )
        self.assertNotIn("<b>", job.description)
        self.assertIn("Build", job.description)
        self.assertIn("things", job.description)

    def test_unix_timestamp_is_parsed(self):
        self.assertEqual(normalizer.parse_timestamp(1715000000).year, 2024)

    def test_iso_string_is_parsed_and_made_timezone_aware(self):
        parsed = normalizer.parse_timestamp("2024-05-06T09:00:00")
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(parsed.month, 5)

    def test_malformed_date_returns_none_instead_of_raising(self):
        for bad in ["not-a-date", "", None, {}, "2024-13-45"]:
            self.assertIsNone(normalizer.parse_timestamp(bad))

    def test_missing_title_is_rejected(self):
        with self.assertRaises(normalizer.InvalidJobError):
            normalizer.normalize_job(source="arbeitnow", title=None, company="Acme",
                                     job_url="https://example.com/1")

    def test_missing_or_relative_url_is_rejected(self):
        for bad_url in [None, "", "/jobs/1", "javascript:alert(1)"]:
            with self.assertRaises(normalizer.InvalidJobError):
                normalizer.normalize_job(source="arbeitnow", title="Dev", company="Acme",
                                         job_url=bad_url)

    def test_missing_company_falls_back_instead_of_dropping_the_job(self):
        job = normalizer.normalize_job(source="arbeitnow", title="Dev", company=None,
                                       job_url="https://example.com/1")
        self.assertEqual(job.company, "Unknown company")

    def test_long_values_are_truncated_to_model_limits(self):
        job = normalizer.normalize_job(source="arbeitnow", title="x" * 500, company="y" * 400,
                                       job_url="https://example.com/1")
        self.assertEqual(len(job.title), normalizer.MAX_TITLE)
        self.assertEqual(len(job.company), normalizer.MAX_COMPANY)

    def test_tags_are_cleaned_deduplicated_and_capped(self):
        tags = normalizer.normalize_tags(["Python", "python", " Django ", None, 42])
        self.assertEqual(tags[:3], ["Python", "Django", "42"])
        self.assertLessEqual(len(normalizer.normalize_tags([f"t{i}" for i in range(50)])),
                             normalizer.MAX_TAGS)

    def test_generated_external_id_is_deterministic_and_source_scoped(self):
        first = normalizer.build_external_id("arbeitnow", "https://x.com/1", "Dev")
        second = normalizer.build_external_id("arbeitnow", "https://x.com/1", "Dev")
        other = normalizer.build_external_id("remotive", "https://x.com/1", "Dev")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)

    def test_job_without_external_id_gets_a_generated_one(self):
        job = normalizer.normalize_job(source="remotive", title="Dev", company="Acme",
                                       job_url="https://example.com/1", external_id=None)
        self.assertTrue(job.external_id.startswith("remotive-"))

    def test_both_sources_map_onto_the_same_field_names(self):
        arbeitnow = ArbeitnowSource()._parse_job(valid_arbeitnow_job())
        remotive = RemotiveSource()._parse_job(valid_remotive_job())
        for job in (arbeitnow, remotive):
            self.assertTrue(job.title and job.company and job.job_url)
            self.assertIsInstance(job.tags, list)
            self.assertIsNotNone(job.posted_at)
        # Remotive spells job types with underscores; we normalize the spelling.
        self.assertEqual(remotive.job_type, "full time")


# ---------------------------------------------------------------------------
# 4. Retry utility
# ---------------------------------------------------------------------------

class RetryTests(TestCase):
    def test_returns_result_without_retrying_on_success(self):
        calls = []
        result = call_with_retry(lambda: calls.append(1) or "ok", max_attempts=3,
                                 retry_on=ValueError, sleep=lambda _: None)
        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 1)

    def test_stops_after_max_attempts(self):
        calls = []

        def always_fails():
            calls.append(1)
            raise ValueError("boom")

        with self.assertRaises(RetryExhausted):
            call_with_retry(always_fails, max_attempts=3, retry_on=ValueError, sleep=lambda _: None)
        self.assertEqual(len(calls), 3)

    def test_backoff_delays_grow_exponentially(self):
        delays = []

        def always_fails():
            raise ValueError("boom")

        with self.assertRaises(RetryExhausted):
            call_with_retry(always_fails, max_attempts=4, retry_on=ValueError,
                            base_delay=1, backoff_factor=2, sleep=delays.append)
        self.assertEqual(delays, [1, 2, 4])

    def test_unlisted_exception_is_not_retried(self):
        calls = []

        def raises_type_error():
            calls.append(1)
            raise TypeError("not retryable")

        with self.assertRaises(TypeError):
            call_with_retry(raises_type_error, max_attempts=3, retry_on=ValueError,
                            sleep=lambda _: None)
        self.assertEqual(len(calls), 1)


# ---------------------------------------------------------------------------
# 5-8. Sources: success, failure, malformed data
# ---------------------------------------------------------------------------

@override_settings(**FAST)
class ArbeitnowSourceTests(TestCase):
    def test_successful_fetch_returns_normalized_jobs(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a"), valid_arbeitnow_job("b")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            jobs = ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].source, "arbeitnow")
        self.assertEqual(jobs[0].external_id, "a")
        self.assertIn("Remote", jobs[0].location)

    def test_every_request_is_sent_with_a_timeout_and_user_agent(self):
        payload = arbeitnow_payload([valid_arbeitnow_job()])
        with mock_api(arbeitnow=[FakeResponse(payload)]) as record:
            ArbeitnowSource().fetch_jobs()
        call = record["arbeitnow"][0]
        self.assertIsNotNone(call["timeout"])
        self.assertIn("SmartJobIngestion", call["headers"]["User-Agent"])

    def test_timeout_is_retried_up_to_max_retries(self):
        with mock_api(arbeitnow=[requests.exceptions.Timeout("timed out")]) as record:
            with self.assertRaises(SourceUnavailable):
                ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(record["arbeitnow"]), 3)

    def test_connection_error_is_retried_then_gives_up(self):
        with mock_api(arbeitnow=[requests.exceptions.ConnectionError("refused")]) as record:
            with self.assertRaises(SourceUnavailable):
                ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(record["arbeitnow"]), 3)

    def test_server_error_is_retried_but_client_error_is_not(self):
        with mock_api(arbeitnow=[FakeResponse(status_code=503, body="down")]) as record:
            with self.assertRaises(SourceUnavailable):
                ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(record["arbeitnow"]), 3)

        with mock_api(arbeitnow=[FakeResponse(status_code=404, body="gone")]) as record:
            with self.assertRaises(SourceDataError):
                ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(record["arbeitnow"]), 1)

    def test_invalid_json_is_not_retried(self):
        broken = FakeResponse(payload=None, body="<html>maintenance</html>")
        with mock_api(arbeitnow=[broken]) as record:
            with self.assertRaises(SourceDataError):
                ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(record["arbeitnow"]), 1)

    def test_a_transient_failure_followed_by_success_recovers(self):
        payload = arbeitnow_payload([valid_arbeitnow_job()])
        plan = [requests.exceptions.Timeout("t"), FakeResponse(payload)]
        with mock_api(arbeitnow=plan) as record:
            jobs = ArbeitnowSource().fetch_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(record["arbeitnow"]), 2)

    def test_missing_data_key_is_a_data_error(self):
        with mock_api(arbeitnow=[FakeResponse({"results": []})]):
            with self.assertRaises(SourceDataError):
                ArbeitnowSource().fetch_jobs()

    def test_empty_response_is_treated_as_failure_not_silent_success(self):
        with mock_api(arbeitnow=[FakeResponse(arbeitnow_payload([]))]):
            with self.assertRaises(SourceDataError):
                ArbeitnowSource().fetch_jobs()

    def test_malformed_listings_are_skipped_and_the_rest_survive(self):
        payload = arbeitnow_payload([
            valid_arbeitnow_job("good-1"),
            "this is a string, not a job",
            None,
            {"title": "No URL here"},
            valid_arbeitnow_job("good-2", created_at="nonsense-date"),
        ])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            source = ArbeitnowSource()
            jobs = source.fetch_jobs()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(source.skipped, 3)
        # The job with the unreadable date is kept, just without a date.
        self.assertIsNone(jobs[1].posted_at)


@override_settings(**FAST)
class RemotiveSourceTests(TestCase):
    def test_successful_fetch_maps_remotive_fields(self):
        payload = remotive_payload([valid_remotive_job()])
        with mock_api(remotive=[FakeResponse(payload)]):
            jobs = RemotiveSource().fetch_jobs()
        job = jobs[0]
        self.assertEqual(job.source, "remotive")
        self.assertEqual(job.company, "Globex")
        self.assertEqual(job.location, "Worldwide")
        self.assertEqual(job.external_id, "901")
        self.assertIn("Software Development", job.tags)

    def test_missing_jobs_key_is_a_data_error(self):
        with mock_api(remotive=[FakeResponse({"job-count": 0})]):
            with self.assertRaises(SourceDataError):
                RemotiveSource().fetch_jobs()


# ---------------------------------------------------------------------------
# 9. Ingestion service: fallback, dedup, statistics
# ---------------------------------------------------------------------------

@override_settings(**FAST)
class IngestionServiceTests(TestCase):
    def test_primary_success_stores_jobs_and_reports_no_fallback(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a"), valid_arbeitnow_job("b")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            result = run_ingestion()

        self.assertTrue(result["success"])
        self.assertEqual(result["source_used"], "arbeitnow")
        self.assertFalse(result["fallback_used"])
        self.assertEqual(result["jobs_inserted"], 2)
        self.assertEqual(Job.objects.count(), 2)

    def test_fallback_is_used_when_primary_times_out(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("timed out")],
            remotive=[FakeResponse(remotive_payload([valid_remotive_job()]))],
        ) as record:
            result = run_ingestion()

        self.assertTrue(result["success"])
        self.assertEqual(result["source_used"], "remotive")
        self.assertTrue(result["fallback_used"])
        # Primary was retried the configured number of times before falling back.
        self.assertEqual(len(record["arbeitnow"]), 3)
        self.assertEqual(Job.objects.filter(source="remotive").count(), 1)

    def test_fallback_is_used_when_primary_returns_invalid_json(self):
        with mock_api(
            arbeitnow=[FakeResponse(payload=None, body="<html>502</html>")],
            remotive=[FakeResponse(remotive_payload([valid_remotive_job()]))],
        ) as record:
            result = run_ingestion()

        self.assertTrue(result["fallback_used"])
        # Invalid JSON is not retried - one attempt, then fall back.
        self.assertEqual(len(record["arbeitnow"]), 1)

    def test_errors_from_the_primary_are_reported_even_on_a_successful_run(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("timed out")],
            remotive=[FakeResponse(remotive_payload([valid_remotive_job()]))],
        ):
            result = run_ingestion()
        self.assertTrue(result["success"])
        self.assertTrue(any("arbeitnow" in error for error in result["errors"]))

    def test_all_sources_failing_is_reported_as_failure(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("t")],
            remotive=[requests.exceptions.ConnectionError("refused")],
        ):
            result = run_ingestion()

        self.assertFalse(result["success"])
        self.assertEqual(result["jobs_inserted"], 0)
        self.assertEqual(Job.objects.count(), 0)
        self.assertEqual(len(result["errors"]), 2)

    def test_running_twice_updates_instead_of_duplicating(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            first = run_ingestion()

        changed = arbeitnow_payload([valid_arbeitnow_job("a", title="Senior Python Developer")])
        with mock_api(arbeitnow=[FakeResponse(changed)]):
            second = run_ingestion()

        self.assertEqual(first["jobs_inserted"], 1)
        self.assertEqual(second["jobs_inserted"], 0)
        self.assertEqual(second["jobs_updated"], 1)
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(Job.objects.get().title, "Senior Python Developer")

    def test_duplicates_inside_one_payload_are_collapsed(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a"), valid_arbeitnow_job("a")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            result = run_ingestion()
        self.assertEqual(result["jobs_inserted"], 1)
        self.assertEqual(result["jobs_skipped"], 1)
        self.assertEqual(Job.objects.count(), 1)

    def test_malformed_jobs_are_skipped_without_stopping_the_run(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a"), {"broken": True}, None])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            result = run_ingestion()
        self.assertTrue(result["success"])
        self.assertEqual(result["jobs_inserted"], 1)
        self.assertEqual(result["jobs_skipped"], 2)
        self.assertEqual(result["jobs_fetched"], 3)

    def test_database_error_is_reported_and_not_counted_as_success(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            with mock.patch(
                "jobs.models.Job.objects.update_or_create",
                side_effect=__import__("django.db", fromlist=["DatabaseError"]).DatabaseError("disk I/O error"),
            ):
                result = run_ingestion()

        self.assertFalse(result["success"])
        self.assertTrue(any("database error" in error for error in result["errors"]))

    def test_statistics_are_persisted_for_later_inspection(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("a")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            run_ingestion()

        run = IngestionRun.objects.first()
        self.assertIsNotNone(run)
        self.assertTrue(run.success)
        self.assertEqual(run.source_used, "arbeitnow")
        self.assertGreaterEqual(run.duration_seconds, 0)
        self.assertIsNotNone(run.completed_at)


# ---------------------------------------------------------------------------
# 10. API endpoints, search, filters, pagination
# ---------------------------------------------------------------------------

@override_settings(**FAST)
class ApiEndpointTests(TestCase):
    def setUp(self):
        make_job(external_id="1", title="Python Developer", company="Acme",
                 location="Berlin", source="arbeitnow", job_type="full time")
        make_job(external_id="2", title="Frontend Engineer", company="Globex",
                 location="Remote", source="remotive", job_type="contract")
        make_job(external_id="3", title="Senior Python Engineer", company="Initech",
                 location="Bangalore, India", source="arbeitnow", job_type="part time")

    def test_api_jobs_returns_all_jobs_with_pagination_metadata(self):
        data = self.client.get(reverse("jobs:api_jobs")).json()
        self.assertEqual(len(data["results"]), 3)
        self.assertEqual(data["pagination"]["total"], 3)
        self.assertEqual(data["pagination"]["page"], 1)

    def test_search_matches_title_and_company(self):
        by_title = self.client.get(reverse("jobs:api_jobs"), {"q": "python"}).json()
        self.assertEqual(by_title["pagination"]["total"], 2)
        by_company = self.client.get(reverse("jobs:api_jobs"), {"q": "globex"}).json()
        self.assertEqual(by_company["pagination"]["total"], 1)

    def test_filter_by_source(self):
        data = self.client.get(reverse("jobs:api_jobs"), {"source": "remotive"}).json()
        self.assertEqual(data["pagination"]["total"], 1)
        self.assertEqual(data["results"][0]["source"], "remotive")

    def test_unknown_source_is_ignored_rather_than_returning_nothing(self):
        data = self.client.get(reverse("jobs:api_jobs"), {"source": "linkedin"}).json()
        self.assertEqual(data["pagination"]["total"], 3)

    def test_filter_by_location_and_job_type(self):
        self.assertEqual(
            self.client.get(reverse("jobs:api_jobs"), {"location": "india"}).json()["pagination"]["total"], 1)
        self.assertEqual(
            self.client.get(reverse("jobs:api_jobs"), {"job_type": "full"}).json()["pagination"]["total"], 1)

    def test_filters_combine(self):
        data = self.client.get(reverse("jobs:api_jobs"),
                               {"q": "python", "source": "arbeitnow", "location": "berlin"}).json()
        self.assertEqual(data["pagination"]["total"], 1)

    def test_pagination_splits_results_and_clamps_page_size(self):
        page1 = self.client.get(reverse("jobs:api_jobs"), {"page_size": 2}).json()
        self.assertEqual(len(page1["results"]), 2)
        self.assertTrue(page1["pagination"]["has_next"])

        page2 = self.client.get(reverse("jobs:api_jobs"), {"page_size": 2, "page": 2}).json()
        self.assertEqual(len(page2["results"]), 1)
        self.assertTrue(page2["pagination"]["has_previous"])

        clamped = self.client.get(reverse("jobs:api_jobs"), {"page_size": 5000}).json()
        self.assertLessEqual(clamped["pagination"]["page_size"], 50)

    def test_out_of_range_page_returns_the_last_page_not_an_error(self):
        response = self.client.get(reverse("jobs:api_jobs"), {"page": 999})
        self.assertEqual(response.status_code, 200)

    def test_invalid_pagination_values_fall_back_to_defaults(self):
        data = self.client.get(reverse("jobs:api_jobs"), {"page": "abc", "page_size": "xyz"}).json()
        self.assertEqual(data["pagination"]["page"], 1)
        self.assertEqual(data["pagination"]["page_size"], 12)

    def test_sort_order_can_be_reversed(self):
        Job.objects.all().delete()
        make_job(external_id="old", title="Old", posted_at=datetime(2024, 1, 1, tzinfo=timezone.utc))
        make_job(external_id="new", title="New", posted_at=datetime(2024, 9, 1, tzinfo=timezone.utc))
        newest = self.client.get(reverse("jobs:api_jobs")).json()
        oldest = self.client.get(reverse("jobs:api_jobs"), {"sort": "oldest"}).json()
        self.assertEqual(newest["results"][0]["title"], "New")
        self.assertEqual(oldest["results"][0]["title"], "Old")

    def test_api_stats_reports_totals_and_facets(self):
        data = self.client.get(reverse("jobs:api_stats")).json()
        self.assertEqual(data["total_jobs"], 3)
        self.assertEqual(data["source_count"], 2)
        self.assertIn("job_types", data["facets"])

    def test_ingest_endpoint_rejects_get(self):
        self.assertEqual(self.client.get(reverse("jobs:api_ingest")).status_code, 405)

    def test_ingest_endpoint_requires_a_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        self.assertEqual(csrf_client.post(reverse("jobs:api_ingest")).status_code, 403)

    def test_ingest_endpoint_runs_ingestion_and_returns_stats(self):
        payload = arbeitnow_payload([valid_arbeitnow_job("new-1")])
        with mock_api(arbeitnow=[FakeResponse(payload)]):
            response = self.client.post(reverse("jobs:api_ingest"))
        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body["success"])
        self.assertEqual(body["jobs_inserted"], 1)
        self.assertIn("stats", body)

    def test_ingest_endpoint_returns_502_when_every_source_fails(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("t")],
            remotive=[requests.exceptions.Timeout("t")],
        ):
            response = self.client.post(reverse("jobs:api_ingest"))
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.json()["success"])


# ---------------------------------------------------------------------------
# 11. HTML pages
# ---------------------------------------------------------------------------

class PageTests(TestCase):
    def test_dashboard_renders_jobs_server_side(self):
        make_job(title="Python Developer")
        response = self.client.get(reverse("jobs:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Python Developer")
        self.assertContains(response, "Run Ingestion")

    def test_dashboard_shows_an_empty_state_when_there_are_no_jobs(self):
        response = self.client.get(reverse("jobs:index"))
        self.assertContains(response, "No jobs stored yet")

    def test_dashboard_applies_filters_from_the_query_string(self):
        make_job(external_id="1", title="Python Developer")
        make_job(external_id="2", title="Java Developer")
        response = self.client.get(reverse("jobs:index"), {"q": "python"})
        self.assertContains(response, "Python Developer")
        self.assertNotContains(response, "Java Developer")

    def test_job_list_url_serves_the_same_dashboard(self):
        self.assertEqual(self.client.get(reverse("jobs:job_list")).status_code, 200)

    def test_job_detail_shows_the_job(self):
        job = make_job(title="Python Developer", company="Acme")
        response = self.client.get(reverse("jobs:job_detail", args=[job.pk]))
        self.assertContains(response, "Python Developer")
        self.assertContains(response, "Acme")

    def test_missing_job_returns_404(self):
        self.assertEqual(self.client.get(reverse("jobs:job_detail", args=[999999])).status_code, 404)


# ---------------------------------------------------------------------------
# 12. Greenhouse source and the three-source chain
# ---------------------------------------------------------------------------

@override_settings(**FAST_FULL)
class GreenhouseSourceTests(TestCase):
    def test_successful_fetch_maps_greenhouse_fields(self):
        payload = greenhouse_payload([valid_greenhouse_job()])
        with mock_api(greenhouse=[FakeResponse(payload)]):
            jobs = GreenhouseSource().fetch_jobs()
        job = jobs[0]
        self.assertEqual(job.source, "greenhouse")
        self.assertEqual(job.external_id, "555")
        self.assertEqual(job.company, "Acme")
        # location arrives as {"name": ...} and must be flattened
        self.assertEqual(job.location, "Remote - EU")
        self.assertIn("Engineering", job.tags)
        self.assertIsNotNone(job.posted_at)

    def test_entity_escaped_html_is_unescaped_before_tags_are_stripped(self):
        payload = greenhouse_payload([valid_greenhouse_job()])
        with mock_api(greenhouse=[FakeResponse(payload)]):
            job = GreenhouseSource().fetch_jobs()[0]
        # The markup must not survive as visible text.
        self.assertNotIn("<p>", job.description)
        self.assertNotIn("&lt;", job.description)
        self.assertIn("Build & ship things.", job.description)

    def test_board_without_company_name_falls_back_to_the_board_slug(self):
        job = valid_greenhouse_job(company_name=None, _board="big-corp")
        with mock_api(greenhouse=[FakeResponse(greenhouse_payload([job]))]):
            parsed = GreenhouseSource().fetch_jobs()[0]
        self.assertEqual(parsed.company, "Big Corp")

    def test_one_failing_board_does_not_lose_the_others(self):
        # First board 404s, second returns jobs. Two boards are configured.
        plan = [FakeResponse(status_code=404, body="gone"),
                FakeResponse(greenhouse_payload([valid_greenhouse_job()]))]
        with mock_api(greenhouse=plan) as record:
            source = GreenhouseSource()
            jobs = source.fetch_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(record["greenhouse"]), 2)
        self.assertTrue(any("404" in error for error in source.errors))

    def test_no_boards_configured_is_a_data_error(self):
        with override_settings(GREENHOUSE_BOARDS=[]):
            with self.assertRaises(SourceDataError):
                GreenhouseSource().fetch_jobs()

    def test_malformed_listings_are_skipped(self):
        # One board, so the counts below describe exactly one payload.
        payload = greenhouse_payload([valid_greenhouse_job(), "junk", {"title": "no url"}])
        with override_settings(GREENHOUSE_BOARDS=["acme"]):
            with mock_api(greenhouse=[FakeResponse(payload)]):
                source = GreenhouseSource()
                jobs = source.fetch_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(source.skipped, 2)

    def test_every_configured_board_is_fetched(self):
        payload = greenhouse_payload([valid_greenhouse_job()])
        with mock_api(greenhouse=[FakeResponse(payload)]) as record:
            GreenhouseSource().fetch_jobs()
        # FAST_FULL configures two boards, so two requests go out.
        self.assertEqual(len(record["greenhouse"]), 2)
        self.assertIn("acme", record["greenhouse"][0]["url"])
        self.assertIn("globex", record["greenhouse"][1]["url"])


@override_settings(**FAST_FULL)
class SourceChainTests(TestCase):
    def test_primary_failure_falls_through_to_the_secondary_not_the_last(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("t")],
            greenhouse=[FakeResponse(greenhouse_payload([valid_greenhouse_job()]))],
        ) as record:
            result = run_ingestion()

        self.assertTrue(result["success"])
        self.assertEqual(result["source_used"], "greenhouse")
        self.assertTrue(result["fallback_used"])
        # Remotive is never reached because Greenhouse answered first.
        self.assertEqual(record["remotive"], [])

    def test_chain_continues_to_the_last_source_when_two_fail(self):
        with mock_api(
            arbeitnow=[requests.exceptions.Timeout("t")],
            greenhouse=[FakeResponse(status_code=503, body="down")],
            remotive=[FakeResponse(remotive_payload([valid_remotive_job()]))],
        ):
            result = run_ingestion()
        self.assertEqual(result["source_used"], "remotive")
        self.assertEqual(len(result["errors"]), 2)

    def test_source_order_is_configurable_without_a_code_change(self):
        # This is what lets a host that cannot reach Arbeitnow put a reachable
        # source first (see README 15b).
        with override_settings(INGESTION_SOURCES=["greenhouse", "remotive"]):
            with mock_api(greenhouse=[FakeResponse(greenhouse_payload([valid_greenhouse_job()]))]):
                result = run_ingestion()
        self.assertEqual(result["source_used"], "greenhouse")
        # First in the chain, so it is not a fallback.
        self.assertFalse(result["fallback_used"])

    def test_unknown_source_names_are_ignored_rather_than_crashing(self):
        with override_settings(INGESTION_SOURCES=["typo", "remotive"]):
            self.assertEqual([s.name for s in configured_sources()], ["remotive"])

    def test_empty_configuration_falls_back_to_the_built_in_order(self):
        with override_settings(INGESTION_SOURCES=[]):
            self.assertEqual(
                [s.name for s in configured_sources()],
                ["arbeitnow", "greenhouse", "remotive"],
            )
