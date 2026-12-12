"""Cross-cutting behaviour: rate limiting, metrics, request ids, health, OpenAPI."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from pgext_catalog.ratelimit import pg_limiter

pytestmark = pytest.mark.integration


class TestRateLimit:
    def test_headers_present(self, client):
        r = client.get("/v1/extensions?limit=1")
        assert int(r.headers["ratelimit-limit"]) > 0
        assert int(r.headers["ratelimit-remaining"]) >= 0

    def test_429_after_budget(self, client, settings):
        settings(rate_limit_anonymous=3)
        codes = [client.get("/v1/categories").status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        r = client.get("/v1/categories")
        assert r.headers["content-type"] == "application/problem+json"
        assert r.json()["type"] == "/problems/rate-limited"
        assert int(r.headers["retry-after"]) >= 1

    def test_api_key_gets_own_bigger_bucket(self, client, auth, settings):
        settings(rate_limit_anonymous=1, rate_limit_authenticated=5)
        assert client.get("/v1/categories").status_code == 200
        assert client.get("/v1/categories").status_code == 429
        r = client.get("/v1/categories", headers=auth)
        assert r.status_code == 200 and r.headers["ratelimit-limit"] == "5"

    def test_health_and_metrics_not_limited(self, client, settings):
        settings(rate_limit_anonymous=1)
        for _ in range(3):
            assert client.get("/healthz").status_code == 200
            assert client.get("/metrics").status_code == 200

    def test_memory_backend_still_works(self, client, settings):
        settings(rate_limit_backend="memory", rate_limit_anonymous=2)
        codes = [client.get("/v1/categories").status_code for _ in range(3)]
        assert codes == [200, 200, 429]


class TestSharedRateLimit:
    """The Postgres backend, exercised with separate committed sessions the way separate
    replicas would use it."""

    @pytest.fixture
    def key(self, engine):
        k = f"test:{uuid.uuid4()}"
        yield k
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM rate_limit_buckets WHERE key = :k"), {"k": k})

    def test_one_limit_across_replicas(self, engine, key):
        with Session(engine) as a, Session(engine) as b:
            results = [pg_limiter.hit(s, key, 3) for s in (a, b, a, b)]
        assert [r[0] for r in results] == [True, True, True, False]
        assert [r[1] for r in results] == [2, 1, 0, 0]

    def test_concurrent_requests_never_overspend(self, engine, key):
        def one(_):
            with Session(engine) as s:
                return pg_limiter.hit(s, key, 5)[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            allowed = list(pool.map(one, range(20)))
        assert allowed.count(True) == 5

    def test_retry_after_is_time_to_next_token(self, db):
        key = f"test:{uuid.uuid4()}"  # inside the test transaction: rolled back
        for _ in range(60):
            assert pg_limiter.hit(db, key, 60)[0]
        allowed, remaining, retry = pg_limiter.hit(db, key, 60)  # 60/min: 1 token/s
        assert not allowed and remaining == 0
        assert 0.5 < retry <= 1.0


class TestObservability:
    def test_metrics_use_route_templates(self, client):
        client.get("/v1/extensions/pg_cron")
        client.get("/v1/extensions/definitely-missing")
        text = client.get("/metrics").text
        assert 'route="/v1/extensions/{name}"' in text
        assert "definitely-missing" not in text  # no raw paths => bounded cardinality
        assert "pgext_http_request_duration_seconds_bucket" in text

    def test_metrics_scrapes_are_not_counted(self, client):
        # The registry is process-wide and other tests fetch unrouted pages such as
        # /openapi.json, so compare before and after rather than assume a clean slate.
        def unmatched_ok() -> str:
            text = client.get("/metrics").text
            return "".join(
                line for line in text.splitlines() if 'route="__unmatched__",status="200"' in line
            )

        before = unmatched_ok()
        for _ in range(3):
            client.get("/metrics")
        assert unmatched_ok() == before
        assert 'route="/metrics"' not in client.get("/metrics").text

    def test_request_id_generated_and_echoed(self, client):
        assert len(client.get("/healthz").headers["x-request-id"]) == 32
        r = client.get("/healthz", headers={"X-Request-ID": "trace-abc"})
        assert r.headers["x-request-id"] == "trace-abc"

    def test_readyz(self, client):
        assert client.get("/readyz").json() == {"status": "ok"}

    def test_unknown_route_is_problem_json(self, client):
        r = client.get("/v2/nothing")
        assert r.status_code == 404 and r.json()["type"] == "/problems/not-found"

    def test_method_not_allowed(self, client):
        r = client.put("/v1/extensions/pg_cron", json={})
        assert r.status_code == 405 and r.headers["content-type"] == "application/problem+json"

    def test_cors_for_public_reads(self, client):
        r = client.get("/v1/categories", headers={"Origin": "https://example.com"})
        assert r.headers["access-control-allow-origin"] == "*"


def test_openapi_documents_auth_and_errors(client):
    spec = client.get("/openapi.json").json()
    post = spec["paths"]["/v1/extensions"]["post"]
    assert post["security"] == [{"HTTPBearer": []}]
    assert {"401", "409", "422"} <= set(post["responses"])
    assert "get" in spec["paths"]["/v1/extensions/{name}/compatibility"]
