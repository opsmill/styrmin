# Report: Stafett replaces Prefect in Styrmin

**Date**: 2026-12-28
**Branches**: `claude/loving-curie-fszmig` in `opsmill/styrmin`, `claude/styrmin-orchestration` in `opsmill/stafett`. No pull request is open.

## Summary

- An operator who installs this branch runs no Prefect server, no Prefect worker, no task manager and no second database. Styrmin and its agent use Stafett, a library in the submodule `vendor/stafett`.
- Driver hooks run in the Monty sandbox on the agent, with the action format of [pull request 661](https://github.com/opsmill/styrmin/pull/661). A driver written for `develop` imports Prefect in `actions.py`, so its author must migrate it.
- An upgrade continues after the server pod is deleted. An end-to-end test on k3s checks it: the hook and its Job run once.
- The branch cannot be merged as it is, because CI needs a token for the private Stafett repository. See [Actions before the merge](#actions-before-the-merge).

## Actions before the merge

1. Create the CI secret `STAFETT_READ_TOKEN`, with read access to `opsmill/stafett`. The action `.github/actions/checkout-stafett` uses it, and without it these CI jobs fail. GitHub does not give secrets to pull requests from forks, so their CI fails even with the secret.
2. Choose the licence of Stafett, and whether its repository becomes public. `opsmill/styrmin` is public. A person without access to Stafett cannot build it from source.
3. Merge the Stafett branch and move the submodule to a commit of its `main` branch.
4. Run the whole end-to-end suite on vCluster. Only a part ran here, on another cluster. See [local-validation.md](local-validation.md).
5. Adapt the bug-agent workflows (`.github/workflows/bug-agent-*`) if they must build Styrmin. They do not check out Stafett.

## What runs where

| Part | Where it runs | What it does |
|---|---|---|
| Stafett tables | Styrmin database | Keep each run, its state, its attempts and its result |
| Workflows | API server process | Apply a state, back up, restore, clone, run a job, delete old records, send telemetry |
| Agent work | Agent pod, over HTTPS | Change the cluster, run Velero, run hooks in Monty |

A user requests an upgrade. The server saves the task and the workflow run in one transaction. The workflow starts agent work and waits. The agent asks the server for work, runs the hook in Monty and records each step. When a hook stops components, the agent starts a server task and waits for its result. The server, not the agent, decides which deployment that task changes.

If the server stops, another server process executes the workflow again and finds the agent work that is already running. If the agent stops during an upgrade, the task fails with an error and the deployment accepts new requests. Backups and restores continue from their last checkpoint.

## Main decisions and their cost

[research.md](research.md) has all 27 decisions, with the options that were refused.

| Decision | Reason | Cost |
|---|---|---|
| Start from pull request 661 and replace its runtime | Its Monty host, handlers and tests are what the request asks to keep | The branch contains the changes of that pull request, so the difference from `develop` is large |
| Run workflows in the API server process | Workflows wait and use little CPU. Operators have one Deployment less to size and monitor | A server restart interrupts every workflow, so each one must be safe to execute again |
| Do not repeat agent work, except Velero | A driver hook must not run twice | An agent that stops during an upgrade fails it, and the user requests it again |
| Keep the reservation table | A second request receives `DEPLOYMENT_BUSY` at once | After a failed child task of a hook, the deployment is released about 5 seconds later |
| Give the agent its secrets on request | Stafett saves inputs and results as plain text | The agent keeps three GraphQL requests beside the Stafett API |
| Use a submodule, as requested | Both repositories change together | Each checkout and image build needs access to Stafett |

## Changes to Stafett

Five features were missing. They are on the Stafett branch with tests, documentation and two decision records:

- A run can save a checkpoint, which the next attempt reads.
- An application can check that a request comes from the current attempt of a run.
- A worker can run inside another program. The agent also runs the Kubernetes operator.
- A child run can have a limit for its start. Agent work fails after 10 minutes without an agent.
- A workflow can start a child run inside its own database transaction.

## What users and operators lose or must do

- **The Prefect web interface is gone.** Users view tasks and steps in Styrmin. An administrator can read the runs through a read-only API at `/stafett/api/v1/runs`. There is no page for it.
- **Unfinished work fails during the upgrade.** The database change marks running tasks, backups and restores as failed. The upgrade guide tells the operator to wait until no work runs.
- **Helm values and GraphQL fields were removed.** The upgrade guide lists the values. The changelog entries list the changes.
- **Drivers with the earlier action format no longer load.** The page "Migrating driver actions" explains the change. This comes from pull request 661.
- **Server and agent must be upgraded together.** The server gives no work to an agent of another protocol version.

## Known limits

- At most 8 creations and 8 upgrades are in progress at once in an installation. The number is a constant in the code.
- Storage keys and job environment values are plain text in the database. The storage keys were plain text before.
- An environment clone that is interrupted while it creates deployments does not continue. It ends with an error for each missing deployment.
- The documentation of Stafett calls it a prototype. Styrmin now depends on it for each change to a cluster.
- Two Prefect columns stay in the database without use. The previous release reads them while the new server starts. Drop them in the next release (task T029).
- The `styrmin-actions` account and `recordStep` stay, although no Styrmin process uses them (task T030).
- Two decision records have the number 0091. They came from two branches, and neither was renumbered.

## Size of the change

| Compared with | Backend source | Whole repository |
|---|---|---|
| Pull request 661 | 2,630 lines added, 5,375 removed | 8,110 lines added, 17,779 removed |
| `develop` | 9,493 lines added, 6,776 removed | 34,719 lines added, 23,112 removed |

`uv.lock` has 158 packages, against 200 in pull request 661 and 197 in `develop`.

## Evidence

[local-validation.md](local-validation.md) has the results of each suite, the end-to-end tests that ran and how their cluster differs from CI.

- The unit, functional, SDK and frontend suites pass. In the integration suite, 11 tests need vCluster or a blocked registry and did not run. Two CLI tests cannot pass as root.
- 29 end-to-end tests pass through the SDK. They cover each kind of agent work, the loss of the server, the loss of the agent during an upgrade, a backup and three restores, hostile hooks, and an environment clone.
- 125 end-to-end tests exist in this variant. One was skipped. The other 95, the browser variant and the image build of `docker/Dockerfile` did not run.

The end-to-end tests found two faults that the other suites did not:

- **Two upgrades could wait for each other without end.** The first upgrade waited for a task that its hook started. The second one took the slot that this task needed, and waited for a hook interpreter that the first one kept. Styrmin now limits creations and upgrades to 8 each at once (decision D27).
- **`runJob` pulled a `latest` image for each job.** Prefect used the image that the node already had. The Jobs do the same again.
