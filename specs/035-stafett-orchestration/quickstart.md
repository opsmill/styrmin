# Quickstart

## Get the source code

```bash
git clone --recurse-submodules https://github.com/opsmill/styrmin.git
```

In an existing clone:

```bash
git submodule update --init
```

```bash
uv sync
```

## Check the orchestration without a cluster

```bash
uv run pytest backend/tests/integration/orchestration -v
```

These tests start Stafett with a real database, execute the workflows with a fake agent and stop the workers during work.

## Check with a cluster

```bash
uv run pytest backend/tests/e2e/test_server_restart_recovery.py -v -s --pdb
```
