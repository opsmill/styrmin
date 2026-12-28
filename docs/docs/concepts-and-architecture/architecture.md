---
title: Architecture
sidebar_position: 2
description: Styrmin's components and how they connect.
---

## Architecture

Styrmin has two long-running processes: a **server**, which your tools
call, and an **agent**, which runs inside the Kubernetes cluster and
changes it. The UI, the CLI, and the SDK are clients of the server.

```text
   ┌────────────┐   GraphQL    ┌────────────┐   recorded intent   ┌────────────┐
   │  CLI / UI  │ ───────────► │   Server   │ ◄────────────────── │   Agent    │
   │   / SDK    │              │  (Python)  │   (agent claims     │ (in the    │
   └────────────┘              └─────┬──────┘    operations;      │  cluster)  │
                                     │           custom           └─────┬──────┘
                                     ▼           resources)             │
                                PostgreSQL                              ▼
                                                                 Kubernetes
                                                                 resources
```

### The server

The **server** is a Python process that runs FastAPI and a GraphQL API.
It:

- Holds the database. Styrmin stores all of its data (clusters,
  environments, deployments, drivers, backups) in a PostgreSQL database.
  Only the server reads and writes it.
- Serves the public GraphQL API at `/graphql`. The frontend, the
  `styrminctl` CLI, and the `styrmin-sdk` Python SDK all call it. The
  agent calls the same API, authenticated as the built-in `styrmin-agent`
  user.
- Records what should run. It does not change the Kubernetes cluster
  itself.
- Runs the **workflows** that a request starts, such as the workflow of an
  upgrade or a backup, and the periodic work, such as the deletion of
  expired sessions. [Stafett](https://github.com/opsmill/stafett), a library
  inside the server process, stores each run in the same PostgreSQL database
  and runs it. No other service is needed: Styrmin does not use Prefect.

### The agent

The **agent** is one container that runs inside the Kubernetes cluster.
It is the only Styrmin component that changes the cluster through the
Kubernetes API. The agent runs three services side by side:

- **An operation loop**, which claims the agent operations that the
  server records, such as writing a deployment's `StyrminDeployment`,
  running a driver's hooks or running a Velero backup, and runs them. See
  [Recorded intent](#recorded-intent-how-the-server-sends-work-to-the-agent).
- **An operator**, built on the `kopf` library, which watches Styrmin's
  custom resources and creates the Kubernetes objects they describe. See
  [The operator and `StyrminDeployment`](./operator-and-crds.md).
- **A status reporter**, which reads pod health from the cluster every
  few seconds and sends it to the server. See
  [Status reporting](./status-reporting.md).

There is exactly **one agent per cluster**. Styrmin supports one cluster
at a time; support for several clusters is on the roadmap.

### Recorded intent: how the server sends work to the agent

The server does not call the agent. It records the work, and the agent
starts it when it polls. This is called **recorded intent**. The server
records intent in two ways:

1. **Agent operations.** For one-off jobs (deploy, upgrade, backup,
   restore), the server writes a `Task` row, or a backup or restore row,
   and the run of its workflow, such as `apply_state`, in one database
   transaction. The server runs the workflow. When the workflow needs work
   in the cluster, it records an **agent operation** in the database and
   waits for its result. The agent keeps one request to the server open and
   receives a new operation as soon as it exists. It runs each operation
   under a **lease** that lasts 45 seconds, and renews it every 5 seconds.
2. **`StyrminDeployment` custom resources.** For the long-running
   desired state of a deployment, an agent operation writes a
   `StyrminDeployment` custom resource into the cluster. The agent's
   operator watches that resource and changes the cluster to match it.

This design has these effects:

- **The server decides what happens to work when the agent stops.** When
  a lease expires, the server fails the operation with `AGENT_LOST`, or,
  for a Velero backup or restore, returns it to the queue so that the next
  agent resumes it from its last checkpoint. See
  [Recover after an interrupted hook or restore](../operations/recover-interrupted-hook-or-restore.md).
- **Work continues when the server restarts.** Another server process, or
  the restarted one, runs the interrupted workflow again. The workflow reads
  what it already recorded and waits for the agent operation that it already
  started, so the agent does not run the operation twice. The agent keeps
  working while the server is away for less than the 45 seconds of the lease.
- **The server does not wait for the agent to be online.** It records the
  operation whether the agent is online, busy, or restarting. An operation
  that no agent claims within 10 minutes fails with `AGENT_UNAVAILABLE`.
- **One state-changing request runs at a time on a deployment.** A
  deployment create, update, upgrade, delete, a stop or start of
  components, a `runJob`, a backup or a restore reserves the deployment.
  A second such request fails with `DEPLOYMENT_BUSY`, and its message
  names the task, backup or restore that holds the deployment.

### Runs and their history

A run is one execution of a workflow or of an agent operation. Styrmin keeps
finished runs for 30 days in its database, with their inputs, their error
and their result. The inputs hold ids and values that are not secret.

You follow a request in the steps of its task, backup or restore, in the
frontend, the CLI or the GraphQL API. To diagnose a problem, an
administrator can also read the runs with their token:

```shell
curl -H "Authorization: Bearer $STYRMIN_TOKEN" \
  "$STYRMIN_URL/stafett/api/v1/runs?state=failed"
```

This API is read-only: it refuses to start or cancel a run.

### Driver actions and the trust boundary

The hooks of a driver's `actions.py` run inside the agent pod, in a
sandboxed Python interpreter ([Monty](https://github.com/pydantic/monty)).
A hook cannot read the agent's files, environment variables or token, and
cannot open network connections. It acts on the cluster only through the
primitives that Styrmin provides, and each primitive acts only on the
deployment of the running operation. Each hook has limits on memory,
interpreter time and total run time. See
[Hooks and actions](./hooks-and-actions.md).

The agent chart also creates a NetworkPolicy for the agent pod
(`agent.networkPolicy.enabled`, on by default). It allows outbound
connections only to DNS, the Styrmin API and the Kubernetes API server.
The policy takes effect only when the cluster's network plugin enforces
NetworkPolicies.

Known limit: a driver action can start a Kubernetes Job with
`execute_commands`. That Job runs in the deployment's namespace with the
image, environment, labels and service account of a component, and the
agent's NetworkPolicy does not apply to it. The Job can therefore connect
to the services of other deployments over the cluster network, as far as
the namespace's network policies let the component itself connect. See
[Which connections the network policies allow](./ingress-and-networking.md#which-connections-the-network-policies-allow).

### Where each component runs

| Component | Where it runs | What it does |
|-------|-------|--------------|
| Database (PostgreSQL) | Outside or next to the server | Stores all Styrmin data |
| Server | Anywhere that can reach the database | Serves the GraphQL API, records intent, runs the workflows and the periodic work |
| Agent | A pod inside the target Kubernetes cluster | Calls the Kubernetes API, runs agent operations and driver hooks, reports status |
| Drivers | Included in the server image or loaded from git | Describe how to deploy each application |

### What this means in practice

- When you deploy an application from the UI, the server writes a
  deployment row and starts a task, and the agent does the work in the
  cluster.
  The UI does not wait for a long synchronous call.
- The UI shows what the agent observed in the cluster, not the state the
  server recorded. See [Status reporting](./status-reporting.md).
- When the cluster no longer matches the declared state (someone deleted
  a pod, a node restarted), the operator detects the difference and
  reconciles it. The server is not involved.

### Next steps

- [**Reconciliation**](./reconciliation.md): the loop that makes the
  cluster match the desired state.
- [**The operator and `StyrminDeployment`**](./operator-and-crds.md):
  what the operator does inside the cluster.
