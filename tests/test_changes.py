from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from pgext_catalog import repository as repo

pytestmark = pytest.mark.integration

NEW = {"name": "pg_example", "summary": "An example extension.", "category": "testing"}


def kinds(resp):
    return [(e["kind"], e["version"]) for e in resp.json()["items"]]


def walk(client, url):
    """Follow Link: rel="next" to the end; return all events and the final resume cursor."""
    events, body = [], None
    while url:
        r = client.get(url)
        assert r.status_code == 200, r.text
        body = r.json()
        events += body["items"]
        url = r.links.get("next", {}).get("url")
        assert bool(url) == body["has_more"]
    return events, body["next_cursor"]


class TestFeed:
    def test_seed_history_is_in_publication_order(self, client):
        r = client.get("/v1/changes?extension=pg_cron&limit=100")
        assert r.status_code == 200
        events = r.json()["items"]
        assert events[0]["kind"] == "extension_created"
        published = [e for e in events if e["kind"] == "version_published"]
        detail = client.get("/v1/extensions/pg_cron").json()
        # The detail lists versions newest first; the feed is oldest first.
        assert [e["version"] for e in published] == [v["version"] for v in detail["versions"]][::-1]
        assert [e["data"]["is_latest"] for e in published][-1] is True

    def test_write_lifecycle_is_logged(self, client, auth):
        assert client.post("/v1/extensions", json=NEW, headers=auth).status_code == 201
        for v in ("1.0.0", "1.1.0"):
            r = client.post(
                "/v1/extensions/pg_example/versions",
                json={"version": v, "pg_majors": [17]},
                headers=auth,
            )
            assert r.status_code == 201
        patch = {"summary": "Changed.", "license": "MIT"}
        assert client.patch("/v1/extensions/pg_example", json=patch, headers=auth).is_success
        # A PATCH that changes nothing logs nothing.
        assert client.patch("/v1/extensions/pg_example", json=patch, headers=auth).is_success
        assert client.delete("/v1/extensions/pg_example/versions/1.1.0", headers=auth).is_success
        assert client.delete("/v1/extensions/pg_example", headers=auth).is_success

        r = client.get("/v1/changes?extension=pg_example")
        assert kinds(r) == [
            ("extension_created", None),
            ("version_published", "1.0.0"),
            ("version_published", "1.1.0"),
            ("extension_updated", None),
            ("version_deleted", "1.1.0"),
            ("latest_changed", "1.0.0"),
            # The cascade-deleted 1.0.0 is covered by this one event.
            ("extension_deleted", None),
        ]
        events = r.json()["items"]
        assert events[3]["data"] == {"fields": ["license", "summary"]}
        assert events[4]["data"] == {"was_latest": True}

    def test_kind_filter(self, client):
        r = client.get("/v1/changes?kind=extension_created&limit=100")
        assert {e["kind"] for e in r.json()["items"]} == {"extension_created"}

    def test_pagination_visits_every_event_once_then_resumes(self, client, auth):
        everything, _ = walk(client, "/v1/changes?limit=100")
        paged, cursor = walk(client, "/v1/changes?limit=13")
        assert [e["id"] for e in paged] == [e["id"] for e in everything]
        assert len(paged) > 13 and cursor

        # Caught up: polling returns nothing and hands back the same position.
        r = client.get(f"/v1/changes?cursor={cursor}")
        assert r.json() == {"items": [], "next_cursor": cursor, "has_more": False, "limit": 20}
        assert "link" not in r.headers

        client.post("/v1/extensions", json=NEW, headers=auth)
        r = client.get(f"/v1/changes?cursor={cursor}")
        assert kinds(r) == [("extension_created", None)]
        assert r.json()["next_cursor"] != cursor

    def test_cursor_is_bound_to_its_filters(self, client):
        cursor = client.get("/v1/changes?kind=extension_created&limit=1").json()["next_cursor"]
        r = client.get(f"/v1/changes?kind=version_published&cursor={cursor}")
        assert r.status_code == 400

    def test_since(self, client):
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        r = client.get("/v1/changes", params={"since": future})
        assert r.status_code == 200 and r.json()["items"] == []
        assert client.get("/v1/changes?since=2026-01-01T00:00:00").status_code == 422

    def test_unknown_kind_is_422(self, client):
        assert client.get("/v1/changes?kind=nope").status_code == 422


def test_late_commit_is_not_skipped(engine):
    """The gap that a plain `id > last` cursor has, reproduced with real transactions.

    A takes the lower event id, B the higher; B commits first. A reader must not move past
    B while A is open, or A's event would be lost to it forever."""
    with engine.connect() as conn:
        last = conn.execute(
            text("SELECT xact_id::text, id FROM catalog_events ORDER BY xact_id DESC, id DESC")
        ).first()
    after = [int(last[0]), last[1]]

    def feed() -> list[str]:
        with Session(engine) as s:
            events, _ = repo.list_changes(s, repo.ChangeFilters(), 100, after)
            return [e.extension_name for e in events]

    insert = text(
        "INSERT INTO extensions (name, summary, category, source)"
        " VALUES (:n, 'gap test', 'testing', 'third_party')"
    )
    a, b = engine.connect(), engine.connect()
    try:
        a.execute(insert, {"n": "zz_gap_a"})  # A: lower xid and lower event id, still open
        b.execute(insert, {"n": "zz_gap_b"})
        b.commit()
        assert feed() == []  # B is committed but withheld behind A's open transaction
        a.commit()
        assert feed() == ["zz_gap_a", "zz_gap_b"]
    finally:
        a.rollback()
        a.close()
        b.close()
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM extensions WHERE name LIKE 'zz_gap_%'"))
            conn.execute(text("DELETE FROM catalog_events WHERE extension_name LIKE 'zz_gap_%'"))
