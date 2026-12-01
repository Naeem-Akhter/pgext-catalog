import pytest

from pgext_catalog.cli import seed
from pgext_catalog.seed_data import SEEDS

pytestmark = pytest.mark.integration

NEW = {
    "name": "pg_example",
    "summary": "An example extension.",
    "category": "testing",
    "license": "MIT",
    "homepage": "https://example.org/pg_example",
}
V1 = {
    "version": "1.0.0",
    "pg_majors": [16, 17],
    "packages": [
        {
            "pg_major": 17,
            "format": "deb",
            "repository": "pgdg-apt",
            "package_name": "postgresql-17-example",
        },
    ],
}


class TestAuth:
    def test_write_without_key_is_401(self, client):
        r = client.post("/v1/extensions", json=NEW)
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Bearer")
        assert r.headers["content-type"] == "application/problem+json"

    @pytest.mark.parametrize(
        "header",
        ["Bearer pgx_deadbeef_nope", "Bearer not-a-key", "Basic dXNlcjpwYXNz", "pgx_deadbeef_x"],
    )
    def test_bad_keys_rejected(self, client, header):
        assert (
            client.post("/v1/extensions", json=NEW, headers={"Authorization": header}).status_code
            == 401
        )

    def test_bad_key_on_read_is_also_401(self, client):
        # Otherwise a made-up key would buy the authenticated rate limit for free.
        r = client.get("/v1/extensions", headers={"Authorization": "Bearer pgx_deadbeef_nope"})
        assert r.status_code == 401

    def test_revoked_key_rejected(self, client, auth, db):
        from sqlalchemy import text

        db.execute(text("UPDATE api_keys SET revoked_at = now()"))
        assert client.post("/v1/extensions", json=NEW, headers=auth).status_code == 401

    def test_last_used_is_recorded(self, client, auth, db):
        from sqlalchemy import text

        client.get("/v1/extensions?limit=1", headers=auth)
        assert db.execute(text("SELECT last_used_at FROM api_keys")).scalar() is not None


class TestExtensionCrud:
    def test_create_returns_201_location_and_body(self, client, auth):
        r = client.post("/v1/extensions", json=NEW, headers=auth)
        assert r.status_code == 201, r.text
        assert r.headers["location"] == "/v1/extensions/pg_example"
        assert r.headers["cache-control"] == "no-store"
        body = r.json()
        assert body["homepage"] == "https://example.org/pg_example"
        assert body["versions"] == [] and body["latest_version"] is None
        assert client.get("/v1/extensions/pg_example").status_code == 200

    def test_duplicate_is_409(self, client, auth):
        r = client.post("/v1/extensions", json={**NEW, "name": "pg_cron"}, headers=auth)
        assert r.status_code == 409 and r.json()["type"] == "/problems/conflict"

    @pytest.mark.parametrize(
        "patch",
        [
            {"name": "Bad Name"},
            {"summary": ""},
            {"category": "Has Space"},
            {"homepage": "ftp://x"},
            {"surprise": 1},
        ],
    )
    def test_create_validation(self, client, auth, patch):
        r = client.post("/v1/extensions", json={**NEW, **patch}, headers=auth)
        assert r.status_code == 422, r.text

    def test_patch_partial_update(self, client, auth):
        client.post("/v1/extensions", json=NEW, headers=auth)
        before = client.get("/v1/extensions/pg_example").json()
        r = client.patch(
            "/v1/extensions/pg_example", json={"license": None, "summary": "New."}, headers=auth
        )
        assert r.status_code == 200
        body = r.json()
        assert body["license"] is None and body["summary"] == "New."
        assert body["category"] == "testing"  # untouched
        assert body["updated_at"] >= before["updated_at"]

    def test_patch_updates_search_index(self, client, auth):
        client.patch("/v1/extensions/hll", json={"summary": "zebracorn counting"}, headers=auth)
        assert [i["name"] for i in client.get("/v1/extensions?q=zebracorn").json()["items"]] == [
            "hll"
        ]

    def test_patch_missing_is_404(self, client, auth):
        assert (
            client.patch("/v1/extensions/nope", json={"summary": "x"}, headers=auth).status_code
            == 404
        )

    def test_delete_cascades(self, client, auth, db):
        from sqlalchemy import text

        assert client.delete("/v1/extensions/pg_partman", headers=auth).status_code == 204
        assert client.get("/v1/extensions/pg_partman").status_code == 404
        orphans = db.execute(
            text(
                "SELECT count(*) FROM extension_versions v "
                "WHERE NOT EXISTS (SELECT 1 FROM extensions e WHERE e.id = v.extension_id)"
            )
        ).scalar()
        assert orphans == 0


class TestVersions:
    @pytest.fixture
    def ext(self, client, auth):
        assert client.post("/v1/extensions", json=NEW, headers=auth).status_code == 201
        return "pg_example"

    def test_publish_first_version(self, client, auth, ext):
        r = client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["latest_version"] == "1.0.0"
        assert body["versions"][0]["pg_majors"] == [16, 17]
        assert body["versions"][0]["packages"][0]["package_name"] == "postgresql-17-example"
        assert "pg_example" in [
            i["name"] for i in client.get("/v1/extensions?pg=16&limit=100").json()["items"]
        ]

    def test_new_latest_demotes_previous(self, client, auth, ext):
        client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        r = client.post(
            f"/v1/extensions/{ext}/versions",
            json={"version": "1.1.0", "pg_majors": [17, 18]},
            headers=auth,
        )
        versions = r.json()["versions"]
        assert [(v["version"], v["is_latest"]) for v in versions] == [
            ("1.1.0", True),
            ("1.0.0", False),
        ]

    def test_non_latest_backport(self, client, auth, ext):
        client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        r = client.post(
            f"/v1/extensions/{ext}/versions",
            json={"version": "0.9.5", "pg_majors": [15], "latest": False},
            headers=auth,
        )
        assert r.json()["latest_version"] == "1.0.0"

    def test_duplicate_version_409(self, client, auth, ext):
        client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        r = client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        assert r.status_code == 409

    def test_package_for_unsupported_major_422(self, client, auth, ext):
        bad = {**V1, "pg_majors": [16]}
        r = client.post(f"/v1/extensions/{ext}/versions", json=bad, headers=auth)
        assert r.status_code == 422 and "pg_majors" in r.text

    def test_delete_latest_promotes_previous(self, client, auth, ext):
        client.post(f"/v1/extensions/{ext}/versions", json=V1, headers=auth)
        client.post(
            f"/v1/extensions/{ext}/versions",
            json={"version": "1.1.0", "pg_majors": [17]},
            headers=auth,
        )
        assert (
            client.delete(f"/v1/extensions/{ext}/versions/1.1.0", headers=auth).status_code == 204
        )
        assert client.get(f"/v1/extensions/{ext}").json()["latest_version"] == "1.0.0"

    def test_delete_missing_version_404(self, client, auth, ext):
        assert client.delete(f"/v1/extensions/{ext}/versions/9.9", headers=auth).status_code == 404

    def test_db_enforces_single_latest(self, db):
        """Defence in depth: even a buggy code path can't create two 'latest' rows."""
        from sqlalchemy import text
        from sqlalchemy.exc import IntegrityError

        with (
            pytest.raises(IntegrityError, match="extension_versions_one_latest"),
            db.begin_nested(),
        ):
            db.execute(
                text(
                    "UPDATE extension_versions SET is_latest = true "
                    "WHERE extension_id = (SELECT id FROM extensions WHERE name = 'pg_cron')"
                )
            )


class TestSeedReplace:
    def test_replace_reloads_catalogue_and_drops_extras(self, client, db, auth):
        assert client.post("/v1/extensions", json=NEW, headers=auth).status_code == 201
        assert seed(db, replace=True) == len(SEEDS)

        assert client.get(f"/v1/extensions/{NEW['name']}").status_code == 404
        expected = next(s.versions[0][0] for s in SEEDS if s.name == "pg_cron")
        assert client.get("/v1/extensions/pg_cron").json()["latest_version"] == expected
        # API keys are not part of the catalogue: the key made before the reseed still works.
        assert client.post("/v1/extensions", json=NEW, headers=auth).status_code == 201
