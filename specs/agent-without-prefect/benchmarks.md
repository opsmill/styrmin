# Measurements: agent without Prefect

**Feature**: [spec.md](spec.md) · **Decisions**: [research.md](research.md) R7, R14 · **Critique**: [critique-20261220-1900.md](critiques/critique-20261220-1900.md) E12

No threshold gates the release (research R14). This file records each measurement before the change and after it, and says which measurements were not taken and why.

## Size of the new dependency `pydantic-monty` (T001, critique E12)

The change adds `pydantic-monty==1.7.0` to `backend/pyproject.toml`. `uv lock` adds three packages and no other transitive dependency:

- `pydantic-monty` 1.7.0
- `pydantic-monty-client` 1.7.0
- `pydantic-monty-runtime` 1.7.0

`uv sync` installed all three on linux/amd64 (x86_64, CPython 3.14.6) on 2026-12-20.

Installed size in the virtual environment, measured with `ls -l` and `du`:

| File or directory | Size |
| --- | --- |
| `bin/monty` (the interpreter binary that runs the sandboxed worker processes) | 34.7 MiB |
| `pydantic_monty/` (including the extension module `_monty.cpython-314-x86_64-linux-gnu.so`, 10.6 MiB) | 10.8 MiB |
| `pydantic_monty_client-1.7.0.dist-info/` and `pydantic_monty_runtime-1.7.0.dist-info/` (mostly CycloneDX SBOM files) | 1.0 MiB |
| `pydantic_monty-1.7.0.dist-info/` | 0.04 MiB |
| **Total added** | **about 46.5 MiB** |

The Styrmin container image (`docker/Dockerfile`, shared by the server and the agent) was not built before and after the change. The build host had 1.6 GB of free disk space (the root file system was 100% used), which is not enough for the frontend build stage and the Python build stage. The image size should grow by about the installed size above, because the Dockerfile installs the locked dependencies with `uv sync --frozen --no-default-groups` and `pydantic-monty` is a runtime dependency of `styrmin-backend`. Build the image on `develop` and on this branch with `uv run invoke agent.build-image` and compare `docker image inspect --format '{{.Size}}'` to confirm it.

## Agent measurements before the change (T004)

How to take them:

```bash
export KUBECONFIG=<kubeconfig of the cluster that runs the agent>
export STYRMIN_TOKEN=<token of a Styrmin user that can upgrade the deployment>
uv run invoke benchmark-agent --label before \
  --styrmin-url http://localhost:8000 \
  --deployment-id <deployment id> --version <application version to upgrade to>
```

The task writes the section below and replaces it when it runs again with the same label. Run it with `--label after` on this branch once the change is complete.

What was not measured on 2026-12-20, and why:

- Agent memory, idle and during one upgrade: not measured. It needs a running Styrmin stack (the dev stack or a vCluster E2E session), and both need the Styrmin image to be built. The build host had 1.6 GB of free disk space, which is not enough to build the image.
- Time from `arun_deployment` to the flow run reaching RUNNING: not measured, for the same reason.

The settings and Secrets of the agent chart do not need a cluster, so they were measured. The section below is the output of `uv run invoke benchmark-agent --label before` without a cluster.

<!-- benchmark-agent:begin before -->
## Agent measurements: before

- Measured at: 2026-12-20T21:41:56+00:00
- Git commit: 1cf77673
- Command: `uv run invoke benchmark-agent --label before`

### Settings and Secrets of the agent chart

- Settings the chart passes to the agent container: 3
  - env PREFECT_API_URL
  - env STYRMIN_URL_API
  - option --work-pool
- Secrets the agent pod reads: 0

### Agent memory (container working set)

- Not measured: kubectl get pods -l app.kubernetes.io/component=agent -o jsonpath={.items[*].metadata.name} failed: The connection to the server localhost:8080 was refused - did you specify the right host or port?

### Operation start latency

- From `arun_deployment` creating a flow run to the flow run entering RUNNING: not measured: kubectl get pods -l app.kubernetes.io/component=agent -o jsonpath={.items[*].metadata.name} failed: The connection to the server localhost:8080 was refused - did you specify the right host or port?
<!-- benchmark-agent:end before -->
