#!/usr/bin/env python3
"""Operate the pgext-catalog API on Kubernetes.

Every event leads to the same `_reconcile`: work out what the workload should look like from
Juju's current state, and change only what differs. No handler depends on which event came
first, or on an earlier one having succeeded.
"""

import dataclasses
import logging
from urllib.parse import quote

import ops
from charms.data_platform_libs.v0.data_interfaces import DatabaseRequires

logger = logging.getLogger(__name__)

CONTAINER = "api"
SERVICE = "pgext-catalog"  # defined in the rock; the charm only adds to it
PORT = 8000
PYTHON = "/bin/python3"


@dataclasses.dataclass(frozen=True, kw_only=True)
class CharmConfig:
    rate_limit_anonymous: int
    rate_limit_authenticated: int

    def __post_init__(self):
        for field in dataclasses.fields(self):
            if getattr(self, field.name) < 1:
                raise ValueError(f"{field.name.replace('_', '-')} must be at least 1")


class PgextCatalogCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        self.container = self.unit.get_container(CONTAINER)
        self.database = DatabaseRequires(
            self, relation_name="database", database_name="pgext_catalog"
        )
        self._setup_failed = False

        workload = self.on[CONTAINER]
        for event in (
            workload.pebble_ready,
            workload.pebble_check_failed,
            workload.pebble_check_recovered,
            self.on.config_changed,
            self.on.leader_elected,
            self.on.secret_changed,  # the database password was rotated
            self.on.update_status,
            self.database.on.database_created,
            self.database.on.endpoints_changed,
            self.on["database"].relation_broken,
        ):
            framework.observe(event, self._reconcile)
        framework.observe(self.on.collect_unit_status, self._on_collect_status)
        framework.observe(self.on.create_api_key_action, self._on_create_api_key)
        framework.observe(self.on.revoke_api_key_action, self._on_revoke_api_key)

    # ---------- desired state ----------

    def _database_url(self) -> str | None:
        relation = self.model.get_relation("database")
        # During relation-broken the old credentials are still readable, but not usable.
        if not relation or not relation.active:
            return None
        data = self.database.fetch_relation_data().get(relation.id, {})
        if not all(data.get(k) for k in ("endpoints", "username", "password")):
            return None
        endpoint = data["endpoints"].split(",")[0]
        user, password = quote(data["username"], safe=""), quote(data["password"], safe="")
        return f"postgresql://{user}:{password}@{endpoint}/{self.database.database}"

    def _environment(self) -> dict[str, str] | None:
        """The workload's environment, or None while something it needs is missing."""
        try:
            config = self.load_config(CharmConfig)
        except ValueError:
            return None  # reported by _on_collect_status
        url = self._database_url()
        if url is None:
            return None
        return {
            "PGEXT_DATABASE_URL": url,
            "PGEXT_RATE_LIMIT_ANONYMOUS": str(config.rate_limit_anonymous),
            "PGEXT_RATE_LIMIT_AUTHENTICATED": str(config.rate_limit_authenticated),
        }

    def _layer(self, environment: dict[str, str]) -> ops.pebble.Layer:
        return ops.pebble.Layer(
            {
                "services": {
                    SERVICE: {
                        "override": "merge",
                        "environment": environment,
                        "on-check-failure": {"up": "restart"},
                    }
                },
                # These live here and not in the rock: until there is a database the service
                # is not running, and failing checks would be noise.
                "checks": {
                    # The process hangs: Pebble restarts it. It has no `level`, so that
                    # Kubernetes doesn't restart the whole container at the same moment.
                    "up": {
                        "override": "replace",
                        "http": {"url": f"http://localhost:{PORT}/healthz"},
                        "period": "10s",
                        "threshold": 3,
                    },
                    # The database is unreachable: a restart won't help, so only stop
                    # sending traffic here (this feeds the pod's readiness probe).
                    "ready": {
                        "override": "replace",
                        "level": "ready",
                        "http": {"url": f"http://localhost:{PORT}/readyz"},
                        "period": "10s",
                        "threshold": 3,
                    },
                },
            }
        )

    # ---------- converge ----------

    def _reconcile(self, event: ops.EventBase) -> None:
        if not self.container.can_connect():
            return  # pebble-ready will follow
        environment = self._environment()
        running = self._is_running()
        if environment is None:
            if running and self._database_url() is None:
                self.container.stop(SERVICE)
            return

        current = self.container.get_plan().services[SERVICE].environment
        changed = not running or any(current.get(k) != v for k, v in environment.items())
        try:
            if changed:
                # Every unit runs this, not only the leader. On an upgrade Kubernetes replaces
                # the highest unit first and the leader often last, so waiting for the leader
                # would leave new units down. migrations/env.py takes a database lock, so
                # units starting together take turns.
                self._run(environment, "alembic", "upgrade", "head")
            if self.unit.is_leader() and (changed or isinstance(event, ops.LeaderElectedEvent)):
                self._run(environment, "pgext_catalog.cli", "seed", "--if-empty")
        except ops.pebble.ExecError as e:
            # Not raised: the status explains it, and update-status tries again.
            logger.error("database setup failed: %s\n%s", e, e.stderr)
            self._setup_failed = True
            return

        self.container.add_layer("charm", self._layer(environment), combine=True)
        self.container.replan()
        self.unit.set_ports(PORT)

    def _is_running(self) -> bool:
        service = self.container.get_services(SERVICE).get(SERVICE)
        return service is not None and service.is_running()

    def _run(self, environment: dict[str, str], module: str, *args: str) -> str:
        process = self.container.exec(
            [PYTHON, "-m", module, *args],
            environment=environment,
            working_dir="/app",  # alembic.ini and migrations/
            timeout=600,
        )
        return process.wait_output()[0]

    # ---------- status ----------

    def _on_collect_status(self, event: ops.CollectStatusEvent) -> None:
        try:
            self.load_config(CharmConfig)
        except ValueError as e:
            event.add_status(ops.BlockedStatus(str(e)))
        relation = self.model.get_relation("database")
        if not relation or not relation.active:
            event.add_status(ops.BlockedStatus("needs a database: integrate with postgresql-k8s"))
        elif self._database_url() is None:
            event.add_status(ops.WaitingStatus("waiting for database credentials"))
        if self._setup_failed:
            event.add_status(ops.BlockedStatus("database setup failed, see juju debug-log"))
        if not self.container.can_connect():
            event.add_status(ops.MaintenanceStatus("waiting for the workload container"))
        elif self._environment() is None:
            pass  # explained above; maintenance would outrank "waiting for credentials"
        elif not self._is_running():
            event.add_status(ops.MaintenanceStatus("waiting for the API to start"))
        elif any(
            check.status == ops.pebble.CheckStatus.DOWN
            for check in self.container.get_checks().values()
        ):
            event.add_status(ops.WaitingStatus("the API is failing its health checks"))
        event.add_status(ops.ActiveStatus())

    # ---------- actions ----------

    def _on_create_api_key(self, event: ops.ActionEvent) -> None:
        # "--": a name starting with a dash must not be read as an option.
        key = self._run_action(event, "create-key", "--", event.params["name"])
        if key:
            event.set_results({"api-key": key})
            event.log("Store the key now: it cannot be shown again.")

    def _on_revoke_api_key(self, event: ops.ActionEvent) -> None:
        if self._run_action(event, "revoke-key", "--", event.params["prefix"]):
            event.set_results({"revoked": event.params["prefix"]})

    def _run_action(self, event: ops.ActionEvent, *args: str) -> str | None:
        environment = self._environment()
        if environment is None or not self.container.can_connect() or not self._is_running():
            event.fail("the API is not running, see juju status")
            return None
        try:
            return self._run(environment, "pgext_catalog.cli", *args).strip()
        except ops.pebble.ExecError as e:
            event.fail((e.stderr or "").strip() or f"exited with status {e.exit_code}")
            return None


if __name__ == "__main__":
    ops.main(PgextCatalogCharm)
