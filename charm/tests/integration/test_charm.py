"""Deploy the packed charm and rock next to the real PostgreSQL charm.

Needs a bootstrapped Kubernetes controller, and the rock imported into the cluster:
    CHARM_PATH=./pgext-catalog-k8s_arm64.charm ROCK_IMAGE=pgext-catalog:0.1.0 \\
        uv run --group integration pytest tests/integration
"""

import json
import os
import platform
import urllib.error
import urllib.request

import jubilant
import pytest

APP = "pgext-catalog-k8s"
DB = "postgresql-k8s"


@pytest.fixture(scope="module")
def juju():
    with jubilant.temp_model() as juju:
        juju.wait_timeout = 20 * 60
        # Juju asks for amd64 nodes by default, so pods never schedule on an arm64 cluster.
        arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
        juju.cli("set-model-constraints", f"arch={arch}")
        yield juju
        print(juju.debug_log(limit=300))


def request(juju: jubilant.Juju, unit: int, path: str, *, key: str | None = None, body=None):
    address = juju.status().apps[APP].units[f"{APP}/{unit}"].address
    req = urllib.request.Request(f"http://{address}:8000{path}")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_blocked_until_integrated(juju):
    juju.deploy(os.environ["CHARM_PATH"], APP, resources={"api-image": os.environ["ROCK_IMAGE"]})
    juju.wait(lambda s: jubilant.all_blocked(s, APP), error=jubilant.any_error)


def test_serves_the_catalogue_once_integrated(juju):
    juju.deploy(DB, channel=os.environ.get("POSTGRESQL_CHANNEL", "16/stable"), trust=True)
    juju.integrate(APP, DB)
    juju.wait(lambda s: jubilant.all_active(s, APP, DB))
    status, body = request(juju, 0, "/v1/extensions?q=postgiss")
    assert status == 200 and body["suggestions"] == ["postgis"]


def test_api_key_action_gives_write_access(juju):
    new = {"name": "pg_charmed", "summary": "Created by the test.", "category": "testing"}
    assert request(juju, 0, "/v1/extensions", body=new)[0] == 401
    key = juju.run(f"{APP}/0", "create-api-key", {"name": "test"}).results["api-key"]
    assert request(juju, 0, "/v1/extensions", key=key, body=new)[0] == 201

    juju.run(f"{APP}/0", "revoke-api-key", {"prefix": key.split("_")[1]})
    assert request(juju, 0, "/v1/extensions", key=key, body=new)[0] == 401


def test_scales_out_on_one_database(juju):
    juju.cli("scale-application", APP, "3")
    juju.wait(lambda s: len(s.apps[APP].units) == 3 and jubilant.all_active(s, APP))
    for unit in range(3):
        assert request(juju, unit, "/v1/extensions/pg_charmed")[0] == 200


def test_upgrade_replaces_every_unit(juju):
    """Kubernetes replaces the highest unit first, so new units must not need the leader."""

    def addresses(status: jubilant.Status) -> set[str]:
        return {u.address for u in status.apps[APP].units.values()}

    before = addresses(juju.status())
    juju.refresh(
        APP, path=os.environ["CHARM_PATH"], resources={"api-image": os.environ["ROCK_IMAGE"]}
    )
    juju.wait(
        lambda s: addresses(s).isdisjoint(before) and jubilant.all_active(s, APP),
        error=jubilant.any_error,
    )
    for unit in range(3):
        assert request(juju, unit, "/v1/extensions/pg_charmed")[0] == 200


def test_removing_the_database_blocks_again(juju):
    juju.remove_relation(APP, DB)
    juju.wait(lambda s: jubilant.all_blocked(s, APP), error=jubilant.any_error)
