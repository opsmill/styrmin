# Backend Test Tiers

Each backend test belongs to one of four directories. The directory decides what the test may use and which CI job runs it.

| Directory | What a test may use | CI job |
|-----------|---------------------|--------|
| `backend/tests/unit/` | Python code in the pytest process and files on disk. No database, no network connection, no other process | Unit Tests |
| `backend/tests/functional/` | The GraphQL and REST API in the pytest process, with a real service layer and an in-memory SQLite database, or PostgreSQL when the test depends on its behaviour | Unit Tests |
| `backend/tests/integration/` | PostgreSQL and SQLite databases, a server or a command started by the test, `helm`, `kubectl`, a shell, a local HTTP server, a vCluster | Integration Tests |
| `backend/tests/e2e/` | A vCluster with the whole Styrmin stack. See [E2E testing](e2e-testing.md) | E2E Tests |

## Unit tests use no external dependency

A unit test never uses:

- a database, SQLite included, whether in memory or in a file;
- a network connection, including one to a server that the test itself starts on `127.0.0.1`;
- another process: the `styrmin` command, a Styrmin server, a container, `helm`, `git`, a shell, or a second Python interpreter.

The reason is speed and reliability. A unit test that starts one of these takes from a tenth of a second to several seconds, fails when the tool or Docker is missing, and depends on the load of the machine.

### How the rule is enforced

`backend/tests/unit/conftest.py` turns on a guard for the setup and the call of each unit test. The guard is a Python audit hook in `backend/tests/helpers/external_dependencies.py`. It refuses the operation and fails the test with a message that names it:

```text
ExternalDependencyError: The test opened the SQLite database ':memory:'. A unit test uses no database, no network connection and no other process. Use a fake, or move the test to backend/tests/integration/. See dev/knowledge/backend/testing.md.
```

The test also fails when the code under test catches the error, as a best-effort sender does. Do not add an exception to the guard to make a test pass.

### What to do when the guard fails a test

- **The test checks the logic of a service.** Use `FakeUnitOfWork` and the fake repositories of `backend/tests/unit/services/fakes.py`.
- **The test calls a workflow.** Call the plain function, such as `apply_state_workflow` in `workflows/reconcile.py`, and replace `run_agent_operation` or the injected `WorkflowStarter` with a fake. The Stafett tasks of `orchestration/tasks.py` only call these functions.
- **The test checks what Stafett does with a run: a restart, a cancellation, a child run, a trigger or a schedule.** Stafett needs a database. Put the test in `backend/tests/integration/orchestration/`, and use the helpers of `backend/tests/helpers/orchestration.py`.
- **The test commits to a Git repository with `dulwich`.** A commit starts a process for each hook. Clear the hooks first with `repo.hooks.clear()`.
- **The test checks a query, a constraint, a migration, an HTTP client, a chart or a command.** The external dependency is what the test is about. Put the test in `backend/tests/integration/`, in the same subdirectory as the unit tests of that code.
- **Only some tests of a file need it.** Move only those, to a file with the same name under `backend/tests/integration/`.

## Prepared databases

Building a schema for each test is slow, so `backend/tests/helpers/databases.py` builds it once. Do not call `SQLModel.metadata.create_all()` in a fixture.

- **`create_schema(connection)`** creates the tables of the models in a new, empty database. It runs the statements of `create_all()` as one script, which it compiles once per session. Use it for a test that needs the tables of the models, on SQLite or PostgreSQL.
- **`prepare(url, state, build)`** gives a new, empty database a state that takes long to build. The first call builds the state in a template. Later calls copy the template: `CREATE DATABASE ... TEMPLATE` on PostgreSQL, a file copy on SQLite. One `state` name must always go with the same `build`.

For a test of a migration, use the builders of `backend/tests/integration/db/migration_states.py`, which call `prepare()`. `at_revision(url, revision)` applies the revisions up to one revision. `up_to_date()`, `behind()`, `v0_2_6()` and the others give the states that the server can find at start.

The `postgres_url` fixture gives each test its own PostgreSQL database, on one container per pytest session. It needs Docker.

## Run the tests

```bash
uv run pytest backend/tests/unit                      # no Docker, no other tool
uv run pytest backend/tests/functional                # Docker, for the test that uses PostgreSQL
uv run pytest backend/tests/integration/db            # Docker, for PostgreSQL
uv run pytest backend/tests/integration               # Docker, vcluster, helm and kubectl
```

`uv run invoke test` runs all of them except the E2E tests.
