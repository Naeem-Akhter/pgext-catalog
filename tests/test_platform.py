"""Cross-cutting behaviour: rate limiting, metrics, request ids, health, OpenAPI."""

import pytest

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


class TestObservability:
    def test_metrics_use_route_templates(self, client):
        client.get("/v1/extensions/pg_cron")
        client.get("/v1/extensions/definitely-missing")
        text = client.get("/metrics").text
        assert 'route="/v1/extensions/{name}"' in text
        assert "definitely-missing" not in text  # no raw paths => bounded cardinality
        assert "pgext_http_request_duration_seconds_bucket" in text

    def test_metrics_scrapes_are_not_counted(self, client):
        for _ in range(3):
            client.get("/metrics")
        text = client.get("/metrics").text
        assert 'route="/metrics"' not in text
        assert 'route="__unmatched__",status="200"' not in text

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
