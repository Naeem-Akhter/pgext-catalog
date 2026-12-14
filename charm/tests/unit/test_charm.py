"""State-transition tests: given Juju's state and one event, what does the charm do?"""

import dataclasses
from pathlib import Path

import ops
import pytest
from ops import testing

from charm import PgextCatalogCharm

ROCKCRAFT = Path(__file__).resolve().parents[3] / "rockcraft.yaml"
MIGRATE = ("/bin/python3", "-m", "alembic", "upgrade", "head")
SEED = ("/bin/python3", "-m", "pgext_catalog.cli", "seed", "--if-empty")
CLI = ("/bin/python3", "-m", "pgext_catalog.cli")
URL = "postgresql://relation-1:p%40ss%2Fword@postgresql-k8s-primary.m.svc:5432/pgext_catalog"


@pytest.fixture
def ctx():
    return testing.Context(PgextCatalogCharm)


def database(**data) -> testing.Relation:
    data = data or {
        "endpoints": "postgresql-k8s-primary.m.svc:5432",
        "username": "relation-1",
        "password": "p@ss/word",
    }
    return testing.Relation("database", interface="postgresql_client", remote_app_data=data)


def container(migrate: testing.Exec | None = None) -> testing.Container:
    return testing.Container(
        "api",
        can_connect=True,
        # The real rock's layer, so renaming the service there breaks these tests.
        layers={"rock": testing.layer_from_rockcraft(ROCKCRAFT)},
        execs={migrate or testing.Exec(MIGRATE), testing.Exec(SEED)},
    )


def commands(ctx) -> list[tuple[str, ...]]:
    return [tuple(e.command) for e in ctx.exec_history.get("api", [])]


def started(ctx, **state) -> testing.State:
    """The state after a normal start, as a base for later events."""
    c = container()
    s = testing.State(containers={c}, relations={database()}, leader=True, **state)
    out = ctx.run(ctx.on.pebble_ready(c), s)
    ctx.exec_history.clear()
    return out


def test_starts_with_credentials_from_the_relation(ctx):
    c = container()
    state = testing.State(containers={c}, relations={database()}, leader=True)
    out = ctx.run(ctx.on.pebble_ready(c), state)

    api = out.get_container("api")
    assert out.unit_status == testing.ActiveStatus()
    assert api.service_statuses["pgext-catalog"] == ops.pebble.ServiceStatus.ACTIVE
    service = api.plan.services["pgext-catalog"]
    assert service.environment["PGEXT_DATABASE_URL"] == URL  # special characters escaped
    assert service.environment["PYTHONUNBUFFERED"] == "1"  # the rock's own value survives
    assert "uvicorn" in service.command
    assert commands(ctx) == [MIGRATE, SEED]
    assert {p.port for p in out.opened_ports} == {8000}


def test_only_the_leader_seeds_but_every_unit_migrates(ctx):
    c = container()
    state = testing.State(containers={c}, relations={database()}, leader=False)
    out = ctx.run(ctx.on.pebble_ready(c), state)
    assert commands(ctx) == [MIGRATE]
    assert out.unit_status == testing.ActiveStatus()


def test_readiness_uses_the_database_but_liveness_does_not(ctx):
    checks = started(ctx).get_container("api").plan.checks
    assert checks["ready"].http["url"].endswith("/readyz")
    assert checks["ready"].level == ops.pebble.CheckLevel.READY
    assert checks["up"].http["url"].endswith("/healthz")


@pytest.mark.parametrize(
    ("relations", "status"),
    [
        (set(), testing.BlockedStatus("needs a database: integrate with postgresql-k8s")),
        (
            {database(endpoints="db:5432")},
            testing.WaitingStatus("waiting for database credentials"),
        ),
    ],
)
def test_does_not_start_without_a_database(ctx, relations, status):
    c = container()
    out = ctx.run(ctx.on.pebble_ready(c), testing.State(containers={c}, relations=relations))
    assert out.unit_status == status
    assert commands(ctx) == []


def test_failed_migration_blocks_and_is_retried(ctx):
    c = container(migrate=testing.Exec(MIGRATE, return_code=1, stderr="boom"))
    state = testing.State(containers={c}, relations={database()}, leader=True)
    out = ctx.run(ctx.on.pebble_ready(c), state)
    assert out.unit_status == testing.BlockedStatus("database setup failed, see juju debug-log")
    assert SEED not in commands(ctx)

    fixed = dataclasses.replace(out.get_container("api"), execs=container().execs)
    out = ctx.run(ctx.on.update_status(), dataclasses.replace(out, containers={fixed}))
    assert out.unit_status == testing.ActiveStatus()


def test_routine_events_change_nothing(ctx):
    ctx.run(ctx.on.update_status(), started(ctx))
    assert commands(ctx) == []


def test_config_reaches_the_workload(ctx):
    state = dataclasses.replace(started(ctx), config={"rate-limit-anonymous": 7})
    out = ctx.run(ctx.on.config_changed(), state)
    env = out.get_container("api").plan.services["pgext-catalog"].environment
    assert env["PGEXT_RATE_LIMIT_ANONYMOUS"] == "7"


def test_invalid_config_blocks_but_keeps_serving(ctx):
    state = dataclasses.replace(started(ctx), config={"rate-limit-anonymous": 0})
    out = ctx.run(ctx.on.config_changed(), state)
    assert out.unit_status == testing.BlockedStatus("rate-limit-anonymous must be at least 1")
    statuses = out.get_container("api").service_statuses
    assert statuses["pgext-catalog"] == ops.pebble.ServiceStatus.ACTIVE


def test_removing_the_database_stops_the_service(ctx):
    state = started(ctx)
    relation = next(iter(state.relations))
    out = ctx.run(ctx.on.relation_broken(relation), state)
    statuses = out.get_container("api").service_statuses
    assert statuses["pgext-catalog"] == ops.pebble.ServiceStatus.INACTIVE
    assert isinstance(out.unit_status, testing.BlockedStatus)


def with_exec(state: testing.State, exec_: testing.Exec) -> testing.State:
    c = dataclasses.replace(state.get_container("api"), execs={exec_})
    return dataclasses.replace(state, containers={c})


def test_create_api_key(ctx):
    command = (*CLI, "create-key", "--", "ci")
    state = with_exec(started(ctx), testing.Exec(command, stdout="pgx_abc_secret\n"))
    ctx.run(ctx.on.action("create-api-key", params={"name": "ci"}), state)
    assert ctx.action_results == {"api-key": "pgx_abc_secret"}


def test_revoking_an_unknown_key_fails_with_the_reason(ctx):
    command = (*CLI, "revoke-key", "--", "nope")
    failure = testing.Exec(command, return_code=1, stderr="no active key with that prefix\n")
    with pytest.raises(testing.ActionFailed, match="no active key with that prefix"):
        ctx.run(
            ctx.on.action("revoke-api-key", params={"prefix": "nope"}),
            with_exec(started(ctx), failure),
        )


def test_action_without_a_running_api_fails(ctx):
    state = testing.State(containers={container()})
    with pytest.raises(testing.ActionFailed, match="not running"):
        ctx.run(ctx.on.action("create-api-key", params={"name": "ci"}), state)
