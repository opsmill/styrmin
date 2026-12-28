# Backend Architecture Overview

## Project Summary

Styrmin MVP is a **deployment orchestration platform** that manages application deployments on Kubernetes clusters. It provides a declarative approach to deploying applications through "Application Drivers" - versioned deployment specifications that define how applications should be deployed, configured, and managed.

## Technology Stack

| Layer | Technology |
|-------|------------|
| **Web Framework** | FastAPI |
| **API** | Strawberry GraphQL |
| **ORM** | SQLModel (Pydantic + SQLAlchemy) |
| **Database** | SQLite (dev) / PostgreSQL (prod) |
| **Workflow Engine** | Stafett (`vendor/stafett`) |
| **Kubernetes** | FluxCD v2 HelmRelease CRDs |
| **Logging** | Loguru |
| **Git Integration** | Dulwich |

## High-Level Architecture

```text
                           ┌─────────────────────────────────────┐
                           │         FastAPI Application         │
                           │      (styrmin_backend/server/)      │
                           └──────────────┬──────────────────────┘
                                          │
              ┌───────────────────────────┼───────────────────────────┐
              │                           │                           │
    ┌─────────▼─────────┐    ┌───────────▼───────────┐    ┌─────────▼─────────┐
    │     GraphQL        │    │     REST routes       │    │    Lifespan       │
    │     /graphql       │    │      /api/*           │    │   Management      │
    └─────────┬─────────┘    └───────────┬───────────┘    └───────────────────┘
              │                           │
              └─────────────┬─────────────┘
                            │
              ┌─────────────▼─────────────┐
              │      Services Layer       │
              │  (Business Logic / CRUD)  │
              └─────────────┬─────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
┌───────▼───────┐  ┌───────▼───────┐  ┌───────▼───────┐
│  Unit of Work │  │   Workflow    │  │    Context    │
│ (Repositories)│  │    Starter    │  │   Resolver    │
└───────┬───────┘  └───────┬───────┘  └───────────────┘
        │                   │
        │          ┌───────▼───────┐
        │◄─────────┤   Workflows   │ ──> agent operation ──> agent
        │   runs   │   (Stafett)   │     ──> StyrminDeployment CRD
        │          └───────────────┘         (operator reconciles)
        │
┌───────▼───────┐
│   Database    │
│  (SQLModel)   │
└───────────────┘
```

The server has a single GraphQL endpoint at `/graphql`; there is no separate `/internal/graphql` mount. Stafett's worker API is mounted at `/stafett`. The kopf operator and the agent worker run in a sibling process — see [`../agent/overview.md`](../agent/overview.md).

## Directory Structure

```text
backend/styrmin_backend/
├── server/              # Application entry point and lifecycle
│   └── app.py          # FastAPI app creation, startup/shutdown
│
├── api/                 # API layer
│   ├── schema/         # GraphQL Query and Mutation definitions
│   ├── definitions/    # GraphQL types per domain (cluster/, deployment/, task/, ...)
│   ├── rest/           # REST endpoints (legacy/internal HTTP routes)
│   ├── dependency.py   # Context injection (UnitOfWork via get_context)
│   ├── errors.py       # StructuredErrorExtension middleware
│   ├── resolvers.py    # Shared resolver helpers
│   └── scalars.py      # Custom GraphQL scalars (JSON, etc.)
│
├── db/                  # Database layer
│   ├── models.py       # SQLModel ORM models
│   ├── utils.py        # DB initialization, session management
│   └── constants.py    # Database configuration
│
├── repository/          # Data access layer
│   ├── base.py         # Abstract BaseRepository
│   └── [entity].py     # Repository per entity
│
├── services/            # Business logic layer (see services.md for the full list)
│   ├── [entity].py     # Core CRUD services
│   ├── unit_of_work.py # UnitOfWork pattern
│   ├── driver/         # Application driver parsing
│   ├── reconciliation/ # State diff and remediation
│   ├── backup/         # Backup/restore (see backup-restore.md)
│   ├── helm/           # Helm chart rendering helpers
│   ├── ingress_controller/, scheduling/, utilities/
│
├── orchestration/       # Stafett: how work is started, executed and settled
│   ├── tasks.py        # The Stafett tasks: workflows and agent operations
│   ├── server.py       # Storage, mounted APIs, in-process worker, schedules
│   ├── starter.py      # WorkflowStarter: starts a workflow in the caller's transaction
│   ├── dispatch.py     # Start an agent operation and wait for its result
│   ├── hooks.py        # The server's part of the primitives of driver hooks
│   └── settle.py       # Ends the records of a run that ended without writing them
│
├── workflows/           # The bodies of the server's workflows
│   ├── reconcile.py    # apply_state and run_job
│   └── templates/      # Backup, restore, clone, telemetry, session cleanup
│
├── agent/               # Agent code (lives in this package but runs in the agent process)
│   ├── runtime/        # Agent worker, API client, operation context, recovery
│   ├── handlers/       # One handler per agent operation kind
│   ├── actions/        # Action sandbox and the primitives of driver hooks
│   ├── steps/          # StepReporter: steps of an agent operation
│   ├── service/        # K8s resource builders
│   ├── tasks/          # Resources shared by the handlers (service aliases)
│   └── status/         # Periodic pod + CRD status reporter
│   # See dev/knowledge/agent/overview.md
│
├── operator/            # Kopf operator (runs in the agent process)
│   # See dev/knowledge/agent/operator.md
│
├── context/             # Deployment context resolution
│   ├── models/         # Context data models (GlobalContext, ChartInfo, ...)
│   ├── resolvers.py    # Context resolution logic
│   └── validators.py   # Context validation
│
├── domain/              # Domain models
│   ├── models.py       # Core business objects (Deployment, Instance, ...)
│   └── payloads.py     # Inter-module payloads
│
├── actions/             # Action primitives importable from driver actions
│   └── primitives.py   # stop_components, start_components, execute_commands
│
├── cli/                 # styrminctl CLI (Cyclopts-based)
│
├── entrypoint/          # Process entrypoints
│   └── combined.py     # Shared event loop: kopf + agent operation loop + status reporter
│
└── config.py            # Pydantic Settings (top-level module, not a package)
```

For the agent-side details (status reporter, operator, Kubernetes resource builders), see [`../agent/overview.md`](../agent/overview.md) and [`../agent/operator.md`](../agent/operator.md).

## Request Flow

```text
1. HTTP Request
      ↓
2. FastAPI Router (server/app.py)
      ↓
3. GraphQL Schema (api/schema/query.py or mutation.py)
      ↓
4. Context Injection (api/dependency.py → UnitOfWork)
      ↓
5. Service Layer (services/*.py)
      ↓
6. Repository Layer (repository/*.py)
      ↓
7. Database (db/models.py → SQLModel → DB)
```

For async operations (deployments, updates):

```text
5. Service Layer
      ↓
6. Workflow starter (orchestration/starter.py)
      ↓
7. Workflow, run by the server (workflows/reconcile.py)
      ↓
8. Agent operation, run by the agent (agent/handlers/*.py)
      ↓
9. Kubernetes (FluxCD HelmRelease)
```

## Module Responsibilities

| Module | Responsibility |
|--------|----------------|
| **server/** | Application bootstrap, lifecycle management |
| **api/** | GraphQL schema, types, routing, context injection |
| **db/** | ORM models, database connections |
| **repository/** | CRUD operations on domain entities |
| **services/** | Business logic, orchestration, validation |
| **orchestration/** | Stafett tasks, the worker of the server, the worker API for the agent |
| **workflows/** | The bodies of the server's workflows |
| **agent/** | Kubernetes resource creation via FluxCD |
| **context/** | Deployment context resolution and validation |
| **domain/** | Core domain models and business objects |
| **config/** | Configuration from environment/files |

## Key Concepts

### Application Driver

A versioned specification that defines how to deploy an application:

- Helm chart configuration
- Component definitions
- Custom actions (hooks)
- Configuration templates

### Deployment

Represents the **desired state** of an application in an environment. Tracks:

- Application version to deploy
- Configuration overrides
- Component settings
- Associated tasks

### Application Instance

The **runtime representation** of a deployed application. Created when a deployment is reconciled.

### Task

An async operation tracked by the system. `TaskType` values:

- NOOP (reconciliation produced no remediation)
- CREATE_INSTANCE, DELETE_INSTANCE
- UPDATE_INSTANCE, UPGRADE_INSTANCE
- STOP_COMPONENTS, START_COMPONENTS, RUN_JOB

### Context

A resolved set of configuration values passed to deployments, containing:

- Cluster configuration
- Environment configuration
- Deployment configuration
- Component configurations

## Entry Point

The application starts in `server/app.py`:

```python
def create_app() -> FastAPI:
    app = FastAPI(title="OpsMill Styrmin-MVP Platform", lifespan=lifespan)
    app.include_router(init_rest_router())
    app.include_router(init_graphql_router(), prefix="/graphql")
    return app
```

Startup sequence (`app_initialization`):

<!-- Extracted from specs/020-backend-telemetry on 2026-10-10 -->

1. Load the settings (`SETTINGS.initialize_and_exit()`)
2. Configure logging with Loguru, with the redaction patcher installed before any sink
3. Log the telemetry state line at INFO (`services/telemetry/state.py::startup_message`), before the database wait, so it appears even when the database is down
4. Wait for the database, then bring it to the latest revision with `migrate_database()` (`db/migrate.py`), on SQLite or PostgreSQL. It applies the pending Alembic revisions in one transaction, or, with `STYRMIN_DB_MIGRATE_ON_START=false`, only checks the recorded revision; a `DatabaseMigrationError` stops the start. `styrmin server start` runs the same function before uvicorn starts, so this step then finds nothing to apply. See [ADR-091](../../adr/0091-server-applies-migrations-at-start.md) and [`dev/guides/database-migrations.md`](../../guides/database-migrations.md#how-the-server-applies-revisions)
5. Create the default admin user when it does not exist ([ADR-016](../../adr/0016-authentication-and-sessions.md))
6. Create the telemetry install ID when it does not exist (`services/telemetry/install.py::ensure_install_id`), whether telemetry is on or off; a failure logs a warning and startup continues
7. Initialize infrastructure utilities
8. Initialize the internal drivers (the ingress controller driver)
9. Start the Stafett worker of the server and declare its schedules (`orchestration/server.py::orchestration_running`)

### Settings loading

`config.SETTINGS` (`backend/styrmin_backend/config.py`) holds the settings for the whole process, and each process parses them once:

- Entrypoints that accept `--config-file` (`styrmin server start`, `styrmin db ...`) call `SETTINGS.initialize(path)` before any code reads a setting.
- `styrmin agent start` calls `SETTINGS.initialize_and_exit()` before it imports the operator's handler modules, which read settings at import, so invalid settings print a validation summary instead of a traceback. It passes the loaded `Settings` to `entrypoint/combined.py::main`, which gives the status reporter its GraphQL URL and poll interval as arguments.
- Every other process (Alembic) loads the settings on first access, from the file named by `STYRMIN_CONFIG` (default `styrmin.toml` in the working directory). Without that file, only environment variables and defaults apply.
- A value set in `styrmin.toml` takes precedence over its `STYRMIN_*` environment variable. A setting that the file does not set is read from the environment, then falls back to its default.
- Each section (`database`, `kubernetes`, `driver`, `agent_code`, `agent`, `operator`, `url`, `telemetry`) reads its environment variables when the settings load, not when the module is imported.
- `Settings` reads its environment through `GroupSkippingEnvSettingsSource`, which reads no `STYRMIN_<SECTION>` variable for a section. Without it, pydantic-settings reads `STYRMIN_TELEMETRY` (the `styrminctl` opt-out) or `STYRMIN_AGENT` as the whole section, and any value stops the process with "Input should be a valid dictionary".
- `SETTINGS.initialize(path)` raises `InitializationError` when the settings were already loaded from another file, so a call made too late cannot silently ignore the requested file.
- Settings classes with aliased fields (`Settings`, `DatabaseSettings`, `KubernetesSettings`, `OperatorSettings`, `TelemetrySettings`) set `populate_by_name=True`, so `styrmin.toml` sets those fields by their field name, the name `styrmin config show` writes. A test loads the output of `styrmin config show` back as a config file.
- `styrmin config show` leaves out the fields listed in `config.SECRET_FIELDS`:
  - `admin_password`
  - `[database]` `db_password` and `db_url`, because the Helm chart builds `db_url` with the database password in it
  - the `token` field of `[kubernetes]`, `[driver]` and `[agent_code]`

  An operator who saves that output as `styrmin.toml` therefore keeps setting these credentials through the environment, and rotating a credential in the environment still takes effect. Add any new credential field to `SECRET_FIELDS`.
- `STYRMIN_WORKFLOW_ENABLE` (`WorkflowSettings.enable`) is declared and the Helm chart renders it, but no code reads it, so setting it to `false` turns off no flow, including the daily telemetry flow. Operators turn telemetry off with the telemetry settings ([ADR-061](../../adr/0061-server-anonymous-daily-telemetry.md)). <!-- Extracted from specs/020-backend-telemetry on 2026-10-10 -->

Read configuration through `config.SETTINGS`, not `os.environ`. `AgentSettings` holds the `STYRMIN_AGENT_POLL_*` and `STYRMIN_AGENT_STATUS_POLL_INTERVAL` settings, the limits of the action sandbox (`STYRMIN_AGENT_ACTIONS_*`), `STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS`, and the token of the built-in `styrmin-agent` user: the server reads it from `STYRMIN_AGENT_TOKEN` (`token`, left out of `styrmin config show`), and the agent reads it from the file named by `STYRMIN_AGENT_TOKEN_FILE` (`token_file`) ([ADR-092](../../adr/0092-agent-identity-styrmin-agent-token.md)). `KubernetesSettings.kubeconfig` reads `KUBECONFIG`. `RemoteAgentCodeSettings` holds `STYRMIN_AGENT_SOURCE_*`. `OperatorSettings` holds `STYRMIN_OPERATOR_*`, `DELETED_CR_TTL_HOURS` and `STYRMIN_JANITOR_INTERVAL`. `TelemetrySettings` holds `STYRMIN_TELEMETRY_ENABLED`, `STYRMIN_TELEMETRY_ENDPOINT`, `STYRMIN_TELEMETRY` and `DO_NOT_TRACK`; its `disabled_by()` names the setting that turned telemetry off, for the startup log line, `styrmin telemetry show` and the daily telemetry flow. `STYRMIN_TELEMETRY` and `DO_NOT_TRACK` are left out of `styrmin config show`, which prints `enabled = false` when one of them turns telemetry off ([ADR-061](../../adr/0061-server-anonymous-daily-telemetry.md)). Kopf timer intervals are read when their modules are imported, so they take the values present when the agent process starts.

`DriverSettings` holds the `STYRMIN_DRIVER_*` settings. Its `show_logos` setting (`STYRMIN_DRIVER_SHOW_LOGOS`, default `true`, Helm value `styrmin.driver.showLogos`) controls whether the API returns the logo URL of driver versions. `ApplicationDriverVersion.from_instance` reads it each time it returns a driver version: when it is `false`, `icon` is `null`, each viewer's browser requests no logo, and the driver pages show a generic icon. The stored URLs are not changed, so setting it back to `true` shows the logos again ([ADR-067](../../adr/0067-driver-logos-loaded-by-the-viewer-browser.md)).

<!-- Extracted from specs/020-driver-info-display on 2026-10-13 -->

<!-- Extracted from specs/023-per-component-replicas on 2026-10-16 -->

`Settings.max_replica_count` (`STYRMIN_MAX_REPLICA_COUNT`, default 20, from 1 to 2147483647; Helm value `styrmin.maxReplicaCount` in `helm/styrmin/templates/configmap.yaml`) is the highest replica override a user can set on a component. `_validate_replica_overrides` in `services/deployment.py` reads it through `config.SETTINGS.max_replica_count` and passes it to `validate_replica_overrides`, which rejects an added or changed override above it with `REPLICA_COUNT_ABOVE_MAXIMUM`. A stored count sent again unchanged is kept, so lowering the setting does not block other writes. Driver defaults are not limited. Only the server reads the setting: the context models check only the Kubernetes `int32` range (`MAX_REPLICA_COUNT`), because the agent parses stored contexts without the server's settings ([ADR-070](../../adr/0070-replica-overrides-and-retired-parameters.md) §5).

The agent process is a separate entrypoint (`entrypoint/combined.py`) that runs the kopf operator, the agent operation loop (which claims agent operations from the API server under a lease), and the status reporter together — see [`../agent/overview.md`](../agent/overview.md).
