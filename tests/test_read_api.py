import pytest

pytestmark = pytest.mark.integration


def names(resp):
    return [i["name"] for i in resp.json()["items"]]


def walk(client, url):
    """Follow next_cursor to the end, returning all names and the number of pages."""
    seen, pages = [], 0
    while url:
        r = client.get(url)
        assert r.status_code == 200, r.text
        body = r.json()
        seen += [i["name"] for i in body["items"]]
        pages += 1
        url = r.links.get("next", {}).get("url")
        assert bool(url) == bool(body["next_cursor"])
    return seen, pages


class TestList:
    def test_sorted_by_name_with_summary_fields(self, client):
        r = client.get("/v1/extensions?limit=5")
        assert r.status_code == 200
        body = r.json()
        assert names(r) == sorted(names(r))
        assert body["limit"] == 5 and body["next_cursor"]
        item = body["items"][0]
        assert set(item) >= {"name", "summary", "latest_version", "pg_majors", "url"}
        assert item["url"] == f"/v1/extensions/{item['name']}"

    def test_keyset_pagination_visits_every_row_once(self, client):
        everything = names(client.get("/v1/extensions?limit=100"))
        seen, pages = walk(client, "/v1/extensions?limit=7")
        assert seen == everything
        assert pages == -(-len(everything) // 7)

    def test_pagination_is_stable_under_concurrent_inserts(self, client, auth):
        first = client.get("/v1/extensions?limit=5").json()
        # Insert a row that sorts *before* the cursor: OFFSET would now repeat a row.
        client.post(
            "/v1/extensions",
            headers=auth,
            json={"name": "aaa_new", "summary": "x", "category": "testing"},
        )
        second = client.get(f"/v1/extensions?limit=5&cursor={first['next_cursor']}").json()
        assert not set(names_of(first)) & set(names_of(second))
        assert names_of(second)[0] > names_of(first)[-1]

    @pytest.mark.parametrize(
        "query,expected_in,expected_out",
        [
            ("pg=19", "pg_cron", "timescaledb"),  # no TimescaleDB build for PG 19 yet
            ("pg=19", "pgaudit", "rum"),  # pgaudit has a 19 branch; rum stops at 18
            ("category=security", "pgaudit", "pg_cron"),
            ("source=contrib", "pg_trgm", "postgis"),
            ("format=rpm", "pg_cron", "oracle_fdw"),  # Oracle client licensing: deb only
            ("format=deb&pg=18", "pg_cron", "pg_auth_mon"),  # rpm only
            ("format=rpm&pg=18", "pg_cron", "rum"),  # rum's rpm stops at 17, its deb at 18
            ("format=deb&pg=18", "rum", "pg_auth_mon"),
        ],
    )
    def test_filters(self, client, query, expected_in, expected_out):
        found = walk(client, f"/v1/extensions?{query}&limit=100")[0]
        assert expected_in in found and expected_out not in found

    def test_unknown_filter_value_is_empty_not_error(self, client):
        r = client.get("/v1/extensions?category=nonexistent")
        assert r.status_code == 200 and r.json() == {
            "items": [],
            "next_cursor": None,
            "limit": 20,
            "suggestions": [],
        }

    @pytest.mark.parametrize("query", ["limit=0", "limit=101", "pg=9", "format=zip", "source=x"])
    def test_invalid_params_are_problem_422(self, client, query):
        r = client.get(f"/v1/extensions?{query}")
        assert r.status_code == 422
        assert r.headers["content-type"] == "application/problem+json"
        assert r.json()["errors"][0]["location"].startswith("query.")

    def test_cursor_from_other_query_rejected(self, client):
        cur = client.get("/v1/extensions?limit=2").json()["next_cursor"]
        r = client.get(f"/v1/extensions?limit=2&pg=17&cursor={cur}")
        assert r.status_code == 400 and r.json()["type"] == "/problems/invalid-cursor"


def names_of(body):
    return [i["name"] for i in body["items"]]


class TestSearch:
    def test_name_match_ranks_first(self, client):
        r = client.get("/v1/extensions?q=cron")
        assert names(r)[0] == "pg_cron"
        assert r.json()["items"][0]["score"] > 0

    def test_stemming_on_prose(self, client):
        # "partitions" -> stem "partit", matches "partition management" in the summary.
        assert "pg_partman" in names(client.get("/v1/extensions?q=partitions"))

    def test_name_tokens_split_on_underscore(self, client):
        assert "pg_stat_statements" in names(client.get("/v1/extensions?q=statements"))

    def test_websearch_syntax(self, client):
        with_fdw = names(client.get("/v1/extensions?q=foreign data wrapper&limit=100"))
        assert "postgres_fdw" in with_fdw
        without = names(client.get("/v1/extensions?q=foreign data wrapper -mysql&limit=100"))
        assert "mysql_fdw" in with_fdw and "mysql_fdw" not in without

    def test_hostile_input_never_500(self, client):
        for q in ["'", "&|!:*", "a & (", "\\", "%00", '"unterminated', "the"]:
            assert client.get("/v1/extensions", params={"q": q}).status_code == 200

    def test_search_pagination_by_rank(self, client):
        everything = names(client.get("/v1/extensions?q=index&limit=100"))
        assert len(everything) > 3
        seen, _ = walk(client, "/v1/extensions?q=index&limit=2")
        assert seen == everything

    def test_search_combines_with_filters(self, client):
        found = names(client.get("/v1/extensions?q=statistics&source=contrib"))
        assert "pg_stat_statements" in found
        assert "pg_stat_kcache" not in found


class TestSuggestions:
    @pytest.mark.parametrize(
        ("typo", "meant"),
        [
            ("postgiss", "postgis"),
            ("pgcron", "pg_cron"),  # a missing separator is a miss for full-text search too
            ("PG_STAT_STATMENTS", "pg_stat_statements"),
            ("time scale db", "timescaledb"),
        ],
    )
    def test_typo_suggests_the_name(self, client, typo, meant):
        body = client.get("/v1/extensions", params={"q": typo}).json()
        assert body["items"] == [] and body["next_cursor"] is None
        assert body["suggestions"][0] == meant
        assert len(body["suggestions"]) <= 3

    @pytest.mark.parametrize("q", ["kubernetes", "xqzwvk", "%", "_"])
    def test_unrelated_query_suggests_nothing(self, client, q):
        assert client.get("/v1/extensions", params={"q": q}).json()["suggestions"] == []

    def test_empty_when_the_search_matched_or_there_was_none(self, client):
        assert client.get("/v1/extensions?q=cron").json()["suggestions"] == []
        assert client.get("/v1/extensions?category=no-such").json()["suggestions"] == []

    def test_filters_apply_to_suggestions(self, client):
        # pg_cron is third-party, so following it with source=contrib would be a dead end.
        assert "pg_cron" in client.get("/v1/extensions?q=pgcron").json()["suggestions"]
        contrib = client.get("/v1/extensions?q=pgcron&source=contrib").json()
        assert "pg_cron" not in contrib["suggestions"]

    def test_every_name_is_findable_so_no_suggestion_is_a_dead_end(self, client):
        every_name, _ = walk(client, "/v1/extensions?limit=100")
        for name in every_name:
            assert name in names(client.get("/v1/extensions", params={"q": name, "limit": 100}))


class TestDetail:
    def test_detail_has_versions_newest_first_with_packages(self, client):
        r = client.get("/v1/extensions/pg_partman")
        assert r.status_code == 200
        body = r.json()
        assert [v["version"] for v in body["versions"]] == ["5.5.1", "5.3.1", "5.2.4", "4.7.4"]
        assert body["latest_version"] == "5.5.1"
        latest = body["versions"][0]
        assert {
            "pg_major": 18,
            "format": "deb",
            "repository": "pgdg-apt",
            "package_name": "postgresql-18-partman",
        } in latest["packages"]
        # Older version only ships for majors the newer one doesn't cover: none here.
        assert body["versions"][1]["packages"] == []

    def test_etag_and_304(self, client):
        r = client.get("/v1/extensions/vector")
        etag = r.headers["etag"]
        assert r.headers["cache-control"].startswith("public")
        r2 = client.get("/v1/extensions/vector", headers={"If-None-Match": etag})
        assert r2.status_code == 304 and r2.content == b""
        assert r2.headers["ratelimit-limit"]

    def test_weak_etag_from_proxy_still_gets_304(self, client):
        # Compressing proxies/CDNs (e.g. Render's edge) hand clients W/"..." instead.
        etag = client.get("/v1/extensions/vector").headers["etag"]
        r = client.get("/v1/extensions/vector", headers={"If-None-Match": f"W/{etag}"})
        assert r.status_code == 304

    def test_head_mirrors_get_without_body(self, client):
        get = client.get("/v1/extensions/pg_cron")
        head = client.head("/v1/extensions/pg_cron")
        assert head.status_code == 200 and head.content == b""
        assert head.headers["etag"] == get.headers["etag"]
        assert head.headers["content-length"] == get.headers["content-length"]
        assert client.head("/v1/extensions/nope").status_code == 404
        assert client.head("/healthz").status_code == 200

    def test_etag_changes_after_write(self, client, auth):
        before = client.get("/v1/extensions/vector").headers["etag"]
        client.patch("/v1/extensions/vector", headers=auth, json={"summary": "changed"})
        r = client.get("/v1/extensions/vector", headers={"If-None-Match": before})
        assert r.status_code == 200 and r.headers["etag"] != before

    def test_not_found_problem(self, client):
        r = client.get("/v1/extensions/does-not-exist")
        assert r.status_code == 404
        body = r.json()
        assert body["type"] == "/problems/not-found"
        assert body["instance"] == "/v1/extensions/does-not-exist"
        assert body["request_id"] == r.headers["x-request-id"]

    def test_invalid_name_is_422(self, client):
        assert client.get("/v1/extensions/UPPER").status_code == 422

    def test_versions_endpoint(self, client):
        r = client.get("/v1/extensions/pg_cron/versions")
        assert [v["version"] for v in r.json()] == ["1.6.8", "1.6.7", "1.6.4"]


class TestCompatibility:
    def test_per_extension_matrix(self, client):
        body = client.get("/v1/extensions/pgaudit/compatibility").json()
        assert body["pg_majors"] == [14, 15, 16, 17, 18, 19]
        assert body["recommended"] == {
            "14": "1.6.4",
            "15": "1.7.2",
            "16": "16.2",
            "17": "17.2",
            "18": "18.1",
            "19": "19.0",
        }
        row = next(r for r in body["matrix"] if r["version"] == "17.2")
        assert row["supported"] == {str(pg): pg == 17 for pg in range(14, 20)}

    def test_catalog_matrix(self, client):
        body = client.get("/v1/compatibility?pg=18&pg=19&limit=100").json()
        assert body["pg_majors"] == [18, 19]
        rows = {r["name"]: r["versions"] for r in body["items"]}
        assert rows["timescaledb"] == {"18": "2.32.2", "19": None}
        assert rows["pgaudit"] == {"18": "18.1", "19": "19.0"}
        assert rows["pg_partman"] == {"18": "5.5.1", "19": "5.5.1"}

    def test_catalog_matrix_paginates(self, client):
        seen, pages = walk(client, "/v1/compatibility?limit=10")
        assert len(seen) == len(set(seen)) >= 50 and pages >= 5

    def test_categories(self, client):
        cats = {c["category"]: c["count"] for c in client.get("/v1/categories").json()}
        assert cats["observability"] >= 5 and sum(cats.values()) >= 50
