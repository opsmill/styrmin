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

On 2026-12-20 the Styrmin container image (`docker/Dockerfile`, shared by the server and the agent) was not built, because the build host had 1.6 GB of free disk space. T106 built it on 2026-12-21 at the base commit and on this branch; see "Comparison of the measurements" below. The image grew by 68.5 MiB, from 1052.5 MiB to 1121.0 MiB. The installed files of `pydantic-monty` are about 46.5 MiB of that; the measurement does not show which layers account for the rest.

## Agent measurements before and after the change (T004, T106)

How to take them:

```bash
export KUBECONFIG=<kubeconfig of the cluster that runs the agent>
export STYRMIN_TOKEN=<token of a Styrmin user that can upgrade the deployment>
uv run invoke benchmark-agent --label after \
  --styrmin-url <Styrmin server URL> \
  --deployment-id <deployment id> --version <application version to upgrade to> \
  --image <local Styrmin image>
```

The task writes one section per label below and replaces it when it runs again with the same label. On a cluster that runs the code before the change, add `--latency-source prefect`, `--commit <commit>` and `--agent-chart <that checkout>/helm/agent`.

On 2026-12-20 (T004) only the settings and Secrets of the agent chart were measured: the build host had 1.6 GB of free disk space, which is not enough to build the Styrmin image, so no stack could run. T106 took every measurement again on 2026-12-21, and the "before" section below replaces the T004 output.

### How T106 took the measurements

- Host: linux/amd64 (x86_64), the same host as T001, with 43 GB of free disk space.
- Stack: for each side, one vCluster on Docker created by the E2E session fixtures (`backend/tests/e2e/conftest.py`), with the Styrmin chart and the values of `backend/tests/e2e/fixtures/styrmin-values.yaml` at that side's commit. A temporary test, not committed, requested the fixtures `deployed_simple_app` and `simple_app_image_v2` and paused, so the stack ran one simple-app deployment at version 0.1.0.
  - Before: commit `1cf77673` (the base of this branch) in a temporary git worktree, image tag `bench-before`, vCluster `pytest-ef45aa62-8cbf-49c8-a526-a8372ed8a404`.
  - After: commit `6a170294` on this branch, image tag `bench-after`, vCluster `pytest-e6042126-034e-4542-b7a5-7aff3b75d67a`.
- Workload: the task upgraded the simple-app deployment from 0.1.0 to 0.2.0 through the SDK while it sampled the agent container's memory once a second. Both upgrades succeeded.
- Commands, run from this branch against each cluster:

  ```bash
  uv run invoke benchmark-agent --label before --latency-source prefect \
    --styrmin-url <port-forwarded URL> --deployment-id <id> --version 0.2.0 \
    --image registry.opsmill.io/opsmill/styrmin:bench-before \
    --commit 1cf77673 --agent-chart <base worktree>/helm/agent
  uv run invoke benchmark-agent --label after \
    --styrmin-url <port-forwarded URL> --deployment-id <id> --version 0.2.0 \
    --image registry.opsmill.io/opsmill/styrmin:bench-after
  ```

### Comparison of the measurements

| Measurement | Before (`1cf77673`) | After (`6a170294`) |
| --- | --- | --- |
| Styrmin image size | 1052.5 MiB | 1121.0 MiB |
| Settings the agent chart passes to the agent container | 3 | 6 |
| Secrets the agent pod reads | 0 | 1 (the agent token) |
| Agent memory, idle (median) | 212.1 MiB | 157.8 MiB |
| Agent memory during one upgrade (median / peak) | 654.1 MiB / 910.3 MiB | 158.8 MiB / 159.3 MiB |
| Operation start latency (median, min to max) | 7.51 s, 5.76 s to 7.74 s (7 flow runs) | 1.92 s, 0.44 s to 1.99 s (3 agent operations) |

Limits of the comparison:

- The two latencies measure different steps, because the change replaces the step. Before: from `arun_deployment` creating a Prefect flow run to the flow run entering RUNNING. After: from the server creating an agent operation to an agent claiming it (`created_at` to `claimed_at` of the `agentoperation` rows, both written by the database clock).
- Before the change, the agent container ran each flow run, including the driver's upgrade hooks, in its own process. After it, the driver actions run in Monty worker processes inside the agent container, so their memory is counted, and the commands that a hook runs as a component run in Kubernetes Jobs, so their memory is not counted.
- Each value comes from one upgrade on one host. No threshold applies (research R14).
- The three new settings `STYRMIN_AGENT_ACTIONS_*` have defaults in the chart; an installation does not have to set them.

<!-- benchmark-agent:begin before -->
## Agent measurements: before

- Measured at: 2026-12-21T18:37:07+00:00
- Git commit: 1cf77673
- Command: `uv run invoke benchmark-agent --label before`

### Container image

- `registry.opsmill.io/opsmill/styrmin:bench-before`: 1052.5 MiB (`docker image inspect`)

### Settings and Secrets of the agent chart

- Settings the chart passes to the agent container: 3
  - env PREFECT_API_URL
  - env STYRMIN_URL_API
  - option --work-pool
- Secrets the agent pod reads: 0

### Agent memory (container working set)

- Idle: median 212.1 MiB, peak 212.3 MiB (10 samples, cgroup v2)
- During one upgrade: median 654.1 MiB, peak 910.3 MiB (72 samples, cgroup v2); upgrade task 4d659c57-94b1-49b5-ab03-299940463ad7 to version 0.2.0 succeeded

### Operation start latency

- From `arun_deployment` creating a flow run to the flow run entering RUNNING: median 7.51 s, min 5.76 s, max 7.74 s (7 flow runs)
<!-- benchmark-agent:end before -->

<!-- benchmark-agent:begin after -->
## Agent measurements: after

- Measured at: 2026-12-21T18:29:02+00:00
- Git commit: 6a170294
- Command: `uv run invoke benchmark-agent --label after`

### Container image

- `registry.opsmill.io/opsmill/styrmin:bench-after`: 1121.0 MiB (`docker image inspect`)

### Settings and Secrets of the agent chart

- Settings the chart passes to the agent container: 6
  - env STYRMIN_URL_API
  - env STYRMIN_AGENT_TOKEN_FILE
  - env STYRMIN_AGENT_MAX_CONCURRENT_OPERATIONS
  - env STYRMIN_AGENT_ACTIONS_MAX_MEMORY_MB
  - env STYRMIN_AGENT_ACTIONS_MAX_CPU_SECONDS
  - env STYRMIN_AGENT_ACTIONS_TIMEOUT_SECONDS
- Secrets the agent pod reads: 1
  - volume agent-token from Secret styrmin-secrets

### Agent memory (container working set)

- Idle: median 157.8 MiB, peak 158.4 MiB (10 samples, cgroup v2)
- During one upgrade: median 158.8 MiB, peak 159.3 MiB (54 samples, cgroup v2); upgrade task e23a3be6-9e50-47aa-9074-783142945d41 to version 0.2.0 succeeded

### Operation start latency

- From the server creating an agent operation to an agent claiming it: median 1.92 s, min 0.44 s, max 1.99 s (3 agent operations)
<!-- benchmark-agent:end after -->
