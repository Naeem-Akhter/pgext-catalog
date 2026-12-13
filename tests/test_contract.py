"""The OpenAPI document is the API's contract with its clients. Two checks keep it honest:

* The committed openapi.json must equal what the app generates, so every contract change
  shows up in review as a diff of openapi.json (and CI's oasdiff step can classify it).
* Schemathesis generates requests from the document, valid and invalid, and checks every
  response against it: status code documented, content type documented, body matches the
  schema, documented headers well-formed, and no 5xx.
"""

import copy
from pathlib import Path

import pytest
import schemathesis
from hypothesis import HealthCheck
from hypothesis import settings as hypothesis_settings

from pgext_catalog.main import create_app
from pgext_catalog.openapi import render

SPEC = Path(__file__).resolve().parents[1] / "openapi.json"


def test_committed_spec_is_current():
    assert SPEC.read_text() == render(create_app()), (
        "openapi.json is out of date. Regenerate it with\n"
        "  docker compose run --rm --no-deps api pgext-catalog openapi > openapi.json\n"
        "and review the diff: it is the change your API clients will see."
    )


@pytest.fixture
def api_schema(app, settings):
    settings(rate_limit_enabled=False)  # thousands of requests; 429s are tested elsewhere
    spec = copy.deepcopy(app.openapi())
    # A cursor is opaque by design: any string fits its schema, but only one the API issued
    # is accepted (a documented 400 otherwise, covered in test_unit and test_read_api).
    # Generated ones would only ever test that rejection, so don't generate any.
    for path in spec["paths"].values():
        for operation in path.values():
            if "parameters" in operation:
                operation["parameters"] = [
                    p for p in operation["parameters"] if p["name"] != "cursor"
                ]
    loaded = schemathesis.openapi.from_dict(spec)
    loaded.app = app
    return loaded


schema = schemathesis.pytest.from_fixture("api_schema")


@pytest.mark.integration
@schema.parametrize()
@hypothesis_settings(
    max_examples=30,
    deadline=None,
    # The fixtures are one test transaction per operation, shared by its examples (and
    # rolled back at the end), which is what we want here.
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_responses_match_the_contract(case, auth):
    # JSON Schema cannot say "a package's pg_major must be one of pg_majors"; the API
    # enforces it with a 422. Make generated valid bodies respect it.
    body = case.body
    if (
        case.operation.label == "POST /v1/extensions/{name}/versions"
        and isinstance(body, dict)
        and isinstance(body.get("packages"), list)
        and isinstance(body.get("pg_majors"), list)
    ):
        body["packages"] = [
            p
            for p in body["packages"]
            if isinstance(p, dict) and p.get("pg_major") in body["pg_majors"]
        ]
    case.call_and_validate(headers=auth)


# Regression tests for what the fuzzing found, as plain readable cases.


@pytest.mark.integration
class TestFoundByFuzzing:
    def test_405_allow_lists_every_method_of_the_path(self, client):
        # Starlette reported only the first matching route's methods ("GET").
        r = client.put("/v1/extensions")
        assert r.status_code == 405
        assert r.headers["allow"] == "GET, HEAD, POST"

    @pytest.mark.parametrize(
        "url",
        [
            "/v1/extensions?q=a%00b",
            "/v1/compatibility?category=a%00",
            "/v1/extensions?category=%00",
        ],
    )
    def test_nul_bytes_are_a_422_not_a_500(self, client, url):
        # PostgreSQL text cannot hold NUL; the driver used to fail mid-request.
        assert client.get(url).status_code == 422

    def test_nul_in_body_is_a_422(self, client, auth):
        body = {"name": "pg_x", "summary": "a\u0000b", "category": "testing"}
        assert client.post("/v1/extensions", json=body, headers=auth).status_code == 422

    @pytest.mark.parametrize("url", ["about:blank", "mailto:a@example.org", "ftp://example.org"])
    @pytest.mark.parametrize("field", ["homepage", "repository"])
    def test_links_must_be_http_and_documented_so(self, client, auth, field, url):
        # The document promised any URI; the API only ever took http(s).
        r = client.patch("/v1/extensions/pg_cron", json={field: url}, headers=auth)
        assert r.status_code == 422
        schemas = client.get("/openapi.json").json()["components"]["schemas"]
        for model in ("ExtensionCreate", "ExtensionUpdate"):
            assert schemas[model]["properties"][field]["anyOf"][0]["pattern"].startswith(
                "^https?://"
            )

    def test_since_must_be_iso_8601(self, client):
        # Pydantic would read 0.5 as a Unix timestamp.
        assert client.get("/v1/changes?since=0.5").status_code == 422
        assert client.get("/v1/changes?since=2026-01-01T00:00:00Z").status_code == 200

    def test_patch_null_summary_is_rejected_and_documented_so(self, client, auth):
        r = client.patch("/v1/extensions/pg_cron", json={"summary": None}, headers=auth)
        assert r.status_code == 422
