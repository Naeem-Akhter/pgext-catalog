"""Pure unit tests: no database, run in milliseconds."""

import pytest
from pydantic import ValidationError

from pgext_catalog.api.common import etag_matches
from pgext_catalog.auth import generate_key, parse_key
from pgext_catalog.config import Settings
from pgext_catalog.pagination import InvalidCursor, decode_cursor, encode_cursor, query_fingerprint
from pgext_catalog.ratelimit import TokenBucketLimiter
from pgext_catalog.schemas import ExtensionUpdate, VersionCreate
from pgext_catalog.seed_data import SEEDS, Seed, packages_for


class TestCursor:
    def test_round_trip(self):
        fp = query_fingerprint(q="cron", pg=17)
        cur = encode_cursor("rank", [0.0607927, "pg_cron"], fp)
        assert decode_cursor(cur, "rank", fp) == [0.0607927, "pg_cron"]

    def test_is_url_safe_and_unpadded(self):
        cur = encode_cursor("name", ["x" * 37], "abc")
        assert "=" not in cur and "+" not in cur and "/" not in cur

    @pytest.mark.parametrize(
        "bad", ["", "!!!", "bm90IGpzb24", encode_cursor("name", ["a"], "x")[:-3]]
    )
    def test_garbage_rejected(self, bad):
        with pytest.raises(InvalidCursor):
            decode_cursor(bad, "name", "x")

    def test_bound_to_sort_and_filters(self):
        cur = encode_cursor("name", ["a"], query_fingerprint(pg=17))
        with pytest.raises(InvalidCursor):
            decode_cursor(cur, "rank", query_fingerprint(pg=17))
        with pytest.raises(InvalidCursor):
            decode_cursor(cur, "name", query_fingerprint(pg=16))

    def test_fingerprint_ignores_param_order(self):
        assert query_fingerprint(a=1, b=2) == query_fingerprint(b=2, a=1)


class TestTokenBucket:
    def make(self):
        t = [1000.0]
        return TokenBucketLimiter(clock=lambda: t[0]), t

    def test_burst_then_block(self):
        lim, _ = self.make()
        results = [lim.hit("c", 3)[0] for _ in range(4)]
        assert results == [True, True, True, False]

    def test_refills_over_time(self):
        lim, t = self.make()
        for _ in range(60):
            lim.hit("c", 60)
        allowed, _, retry = lim.hit("c", 60)
        assert not allowed and retry == pytest.approx(1.0)
        t[0] += 1.0  # 60/min = 1 token per second
        assert lim.hit("c", 60)[0]

    def test_clients_are_independent(self):
        lim, _ = self.make()
        lim.hit("a", 1)
        assert not lim.hit("a", 1)[0]
        assert lim.hit("b", 1)[0]

    def test_memory_bounded(self):
        lim = TokenBucketLimiter(clock=lambda: 0.0, max_clients=10)
        for i in range(10):
            lim.hit(f"c{i}", 5)
        lim._buckets["c0"].tokens = 5  # pretend c0 has fully refilled
        lim.hit("new", 5)
        assert "c0" not in lim._buckets and len(lim._buckets) == 10


class TestApiKeys:
    def test_generate_and_parse(self):
        full, prefix, digest = generate_key()
        assert full.startswith(f"pgx_{prefix}_")
        assert parse_key(full) == (prefix, full.split("_", 2)[2])
        assert len(digest) == 32

    def test_secret_may_contain_underscores(self):
        assert parse_key("pgx_abcdef12_a_b_c") == ("abcdef12", "a_b_c")

    @pytest.mark.parametrize("bad", ["", "pgx_", "abc_abcdef12_x", "pgx_short_x", "pgx_abcdef12_"])
    def test_malformed(self, bad):
        assert parse_key(bad) is None


class TestSchemas:
    def test_packages_must_match_supported_majors(self):
        with pytest.raises(ValidationError, match="not in pg_majors"):
            VersionCreate(
                version="1.0",
                pg_majors=[17],
                packages=[
                    {
                        "pg_major": 16,
                        "format": "deb",
                        "repository": "pgdg-apt",
                        "package_name": "postgresql-16-x",
                    }
                ],
            )

    def test_pg_majors_deduplicated_and_sorted(self):
        assert VersionCreate(version="1.0", pg_majors=[18, 16, 18]).pg_majors == [16, 18]

    def test_patch_cannot_null_required_field(self):
        with pytest.raises(ValidationError, match="valid string"):
            ExtensionUpdate(summary=None)
        assert "null" not in str(ExtensionUpdate.model_json_schema()["properties"]["summary"])
        assert ExtensionUpdate(license=None).model_fields_set == {"license"}

    def test_unknown_fields_rejected(self):
        with pytest.raises(ValidationError):
            ExtensionUpdate(nmae="typo")


class TestSeedData:
    def test_names_unique(self):
        names = [s.name for s in SEEDS]
        assert len(names) == len(set(names)) >= 50

    def test_newest_version_per_major_gets_packages(self):
        s = Seed(
            "x",
            "x",
            "c",
            (("2.0", (17, 18)), ("1.0", (16, 17))),
            packages=(("deb", "pgdg-apt", "postgresql-{pg}-x", None),),
        )
        pk = packages_for(s)
        assert [p[0] for p in pk["2.0"]] == [17, 18]
        assert [p[0] for p in pk["1.0"]] == [16]
        assert pk["1.0"][0][3] == "postgresql-16-x"

    def test_format_built_for_fewer_majors(self):
        # rum-style: the deb exists for every supported major, the rpm stops a major earlier.
        s = Seed(
            "x",
            "x",
            "c",
            (("1.0", (17, 18)),),
            packages=(
                ("deb", "pgdg-apt", "postgresql-{pg}-x", None),
                ("rpm", "pgdg-yum", "x_{pg}", (17,)),
            ),
        )
        assert [(p[0], p[1]) for p in packages_for(s)["1.0"]] == [
            (17, "deb"),
            (17, "rpm"),
            (18, "deb"),
        ]

    def test_seed_packages_only_for_supported_majors(self):
        for s in SEEDS:
            supported = {pg for _, pgs in s.versions for pg in pgs}
            for *_, built_for in s.packages:
                assert built_for is None or set(built_for) <= supported, s.name


class TestConfig:
    @pytest.mark.parametrize(
        "given",
        [
            "postgres://u:p@ep-x.eu-central-1.aws.neon.tech/db?sslmode=require",
            "postgresql://u:p@ep-x.eu-central-1.aws.neon.tech/db?sslmode=require",
            "postgresql+psycopg://u:p@ep-x.eu-central-1.aws.neon.tech/db?sslmode=require",
        ],
    )
    def test_provider_urls_normalised_to_psycopg3(self, given):
        url = Settings(database_url=given).database_url
        assert url == "postgresql+psycopg://u:p@ep-x.eu-central-1.aws.neon.tech/db?sslmode=require"


@pytest.mark.parametrize(
    "header,expected",
    [
        ('"abc"', True),
        ('W/"abc"', True),  # weak comparison, as RFC 9110 requires for If-None-Match
        ('"x", W/"abc"', True),
        ("*", True),
        ('"abd"', False),
        ("", False),
    ],
)
def test_etag_matching(header, expected):
    assert etag_matches(header, '"abc"') is expected
