---
title: Recover after an interrupted hook or restore
sidebar_position: 1
description: Read the failed step, find a Job that a driver action left running, and request the change, backup or restore again after the agent stopped or the server could not continue.
---

## Recover after an interrupted hook or restore

The agent runs each piece of work that the server gives it as an agent
operation under a lease. It renews the lease every 10 seconds, and the
lease expires 30 seconds after the last renewal. When the agent stops,
for example because its pod is deleted, the lease expires, and the server
decides what happens to the work:

- A driver hook, a change of the deployment's resources, a `runJob`
  command and a backup storage location sync fail with `AGENT_LOST`. The
  server does not run them again.
- A backup or a restore continues from its last checkpoint when the
  checkpoint and the cluster show how far it got. Otherwise it fails with
  `RECOVERY_AMBIGUOUS`, and you recover by hand.

This page explains how to read the error, what is left in the cluster, and
how to request the work again.

### Read the failed step

Each task, backup and restore records steps. The failed step holds the
error of the work that failed.

- **A task**, for example an upgrade: on the deployment page, open the
  task and read its steps. With the CLI, run
  `styrminctl tasks get <task-id>`. The "Steps" table has an `error`
  column, and the "Task" table has a `message` column. `styrminctl tasks list`
  shows the type and deployment of each task.
- **A backup or a restore**: on the deployment page, the backup or restore
  row lists its steps under "Steps". With the CLI, run
  `styrminctl backups get <backup-id>` or
  `styrminctl backups restore-get <restore-id>`; the `Error` line shows the
  error.

When an agent operation fails, the error of the step has this form:

```text
Agent operation <operation id> (<kind>) failed [<error code>]: <message>
```

The kind names the work, for example `upgrade_instance` for the hooks of
an upgrade or `velero_restore` for a restore.

### Error codes of interrupted work

Most codes in this table are the error code of a failed agent operation.
Two are not: a task that failed with `AGENT_CUTOVER` has a message that
starts with `AGENT_CUTOVER:`, and `DEPLOYMENT_BUSY` is the error of a
request that the server refused.

| Error code | What happened | What to do |
|------------|---------------|------------|
| `AGENT_LOST` | The agent stopped renewing the lease of the operation. A backup or a restore gets this code after the agent was lost 3 times while running it. | Check that the agent pod runs, then request the work again (see below). |
| `AGENT_UNAVAILABLE` | No agent claimed the operation within 10 minutes. The message says to check that the agent is installed and running, that its token is valid, and that its version matches the server. | Check the agent pod and its logs, then request the work again. |
| `PARENT_ENDED` | The task, backup or restore that waited for the operation ended first, for example because its flow run on the task-worker crashed. The server cleared the lease, so the agent stops the operation. | Read the error of the task, backup or restore, then request the work again. |
| `RECOVERY_AMBIGUOUS` | A backup or a restore was interrupted, and the server could not tell from its last checkpoint and the cluster how far it got. The message starts with "The server cannot tell how far the interrupted operation got. Manual recovery is required." and names what did not match. | Follow [Recover a backup or a restore by hand](#recover-a-backup-or-a-restore-by-hand). |
| `AGENT_CUTOVER` | The task waited on work that the agent ran with Prefect before Styrmin was upgraded to an agent without Prefect. That work no longer runs. | Request the change again. |
| `DEPLOYMENT_BUSY` | The request was refused because another task, backup or restore is in progress on the deployment. Nothing changed. | Wait until the named work ends, then send the request again. |
| `ACTION_LIMIT_EXCEEDED` | A driver hook exceeded a limit of the action sandbox: memory, interpreter time, total sleep, number of primitive calls or wall-clock time. | Change the action. The administrator can raise the memory, interpreter-time and wall-clock limits: `styrmin-agent.agent.actions.maxMemoryMb`, `maxCpuSeconds` and `timeoutSeconds` in the `styrmin` chart, or `agent.actions.*` when the agent chart is installed on its own. The sleep limit (60 seconds) and the primitive-call limit (500) are fixed. |
| `ACTION_REFUSED` | The action sandbox refused what a driver hook asked for, such as a module, a file, the environment or a name such as `__globals__`, or the server refused a primitive call outside the hook's deployment. | Change the action. See [Creating a driver](../drivers/creating-a-driver.md). |
| `HANDLER_ERROR` | A driver hook raised an error, a primitive it called failed, or the agent produced a result that it cannot send to the server (the message names the problem). | Read the step's error and the output of the hook step, fix the cause, then request the change again. |
| `INVALID_RESULT` | The agent finished the operation, but its result does not match the result that the operation kind defines. The message names the fields that do not match. This usually means the agent and the server are from different releases. | Install the agent of the same release as the server, then request the work again. |

### What an interrupted hook leaves

When the agent stops while a driver hook runs, during the create or the
upgrade of a deployment:

- The hook step and the task fail with `AGENT_LOST`, within about
  40 seconds of the agent stopping.
- The steps that completed before the interruption stay completed.
- The hook is not run again, not even by the next agent.
- A Kubernetes Job that the hook started with `execute_commands` keeps
  running, because the Job does not depend on the agent.

#### Find a Job left running

Each deployment runs in its own namespace, `styrmin-<deployment id>`. A Job
that a driver action started has the label `styrmin.io/action-job=true`:

```shell
kubectl get jobs -n styrmin-<deployment id> -l styrmin.io/action-job=true
kubectl logs -n styrmin-<deployment id> job/<job name>
```

The Job of a `runJob` task is named `job-run-<task id>` and has the label
`styrmin.io/task-id=<task id>`:

```shell
kubectl get jobs -n styrmin-<deployment id> -l styrmin.io/task-id=<task id>
```

Kubernetes deletes a finished `runJob` Job one hour after it ends.

When the next action of the deployment calls `execute_commands`, Styrmin
deletes the earlier action Job if it has ended. If the earlier Job is still
running, the action fails, and its error says to wait until the Job ends
and request the change again. Wait for the Job to end, or delete it if its
work is no longer needed:

```shell
kubectl delete job -n styrmin-<deployment id> <job name>
```

#### An upgrade whose core hook failed

When the driver declares an upgrade core hook, the upgrade runs in this
order:

1. The upgrade pre-hook, when the driver declares one.
2. The upgrade core hook. Its call to `upgrade_deployment_version`, or the
   task that `stop_components` or `start_components` starts, applies the
   target version in the cluster.
3. The write of the target version, only when the hook did not apply it.
4. The service aliases.
5. The upgrade post-hook, when the driver declares one.

When the core hook fails before the target version is applied, the
deployment shows `failed`, while its pods keep running the previous
version. The server ignores the status reports of an instance that is
not the deployment's active instance, and the active instance is already
the target one, so the running pods do not change the deployment's status.

To recover:

- Fix the cause of the failure, for example with a new driver version,
  then upgrade again. An upgrade to the same version with the same driver
  version and configuration resolves to the same instance, so Styrmin
  starts no task for it.
- Or upgrade back to the previous version. Styrmin runs the upgrade hooks
  again, with the previous version as the target.

### Recover a backup or a restore by hand

Before each step that creates or deletes something, the agent records a
checkpoint on the server. When an interrupted backup or restore runs again,
the agent reports what it finds in the cluster, and the server compares it
with the last checkpoint:

- A backup continues to watch a Velero `Backup` that is still running,
  creates the `Backup` when the checkpoint shows it was not created, and
  collects the result of a `Backup` that has ended.
- A restore waits for a namespace that is being deleted, creates the
  Velero `Restore` when the checkpoint shows that this restore asked to
  delete the namespace and the namespace is gone, watches a `Restore` that
  is running, and finishes the restore when Velero has completed it. The
  namespace is never deleted a second time.

When the checkpoint and the cluster do not match one of these cases, the
operation fails with `RECOVERY_AMBIGUOUS`, and Styrmin changes nothing more
in the cluster. The message names what did not match, for example:

- "A Velero Backup with this backup's id exists, but this operation never
  asked to create one."
- "The Velero Backup was created but no longer exists in the cluster."
- "The namespace is gone and no Velero Restore exists, but this operation
  never asked to delete the namespace."
- "The namespace is active although this operation asked to delete it."
- "The Velero Restore was created but no longer exists in the cluster."

Velero objects that Styrmin creates have the label `styrmin.io/backup-id`
or `styrmin.io/restore-id`. To check what is in the cluster:

```shell
kubectl get backups.velero.io -A -l styrmin.io/backup-id=<backup id>
kubectl get restores.velero.io -A -l styrmin.io/restore-id=<restore id>
kubectl get namespace <namespace>
```

For a restore into the deployment itself, the namespace is
`styrmin-<deployment id>`. For a restore into another deployment, it is the
`Target namespace` that `styrminctl backups restore-get` prints.

Then:

- **A backup**: start a new backup. The failed backup stays in the backup
  history as failed.
- **A restore, with the namespace present and active**: the deployment
  runs as before the restore. Start the restore again when you still need
  it.
- **A restore, with the namespace gone and no Velero `Restore`**: the
  deployment has no resources in the cluster. Start the restore again from
  the same backup.
- **A restore, with a Velero `Restore` that is running or has ended**: wait
  until Velero has ended the `Restore`, then start the restore again. Check
  that no other restore of the deployment runs first.

### Work that the task-worker stopped running

The server-side part of a task, a backup or a restore runs as a Prefect flow
run on the task-worker. When the flow run of a task crashes, for example
because its process was killed, the task fails, and its agent operations
fail with `PARENT_ENDED`.

The flow run cannot end its task, backup or restore in these cases:

- the whole task-worker pod stops;
- the request that reports the end of a task's flow run to the server is
  lost;
- the flow run of a backup or a restore crashes.

An automation that the server registers in Prefect marks a flow run as
crashed when the flow run has sent no heartbeat for three heartbeat
intervals, for example because its worker stopped. The server checks every
10 seconds, and ends the work when both of these are true:

- the work has held the deployment for at least 5 minutes;
- no agent operation of the deployment is pending or running.

What the server does depends on the work:

- **A task.** When the task's flow run has been in a final state for at
  least 2 minutes, the task gets that state: a completed flow run ends the
  task as succeeded, any other final state ends it as failed. The message
  says that the server never received the state. When the flow run no
  longer exists, the task fails, and the message says to request the change
  again.
- **A backup or a restore.** When no unfinished flow run of the backup or
  the restore exists, it fails. The message says that its workflow stopped
  without recording its result, and to create the backup or start the
  restore again.

Ending the work releases the deployment. Until then, the deployment refuses
every other state-changing request with `DEPLOYMENT_BUSY`, naming the
work. A task that has no Prefect flow run recorded is not ended this way.

### One state-changing request per deployment

A deployment accepts one top-level state-changing request at a time: a
create, update, upgrade or delete, `stopComponents` or `startComponents`
without a starting step, `runJob`, a backup or a restore. A second request
fails with `DEPLOYMENT_BUSY` and changes nothing. The message names the
work in progress:

```text
The deployment is busy: <task, backup or restore> <id> (<type of work>) is in progress on it. Wait until it ends, then start this request again.
```

The tasks that a driver hook starts through `stop_components`,
`start_components` and `upgrade_deployment_version` run under the request
that started the hook, so they are not refused. Requests that only read,
such as status, steps, logs and lists, are never refused.

The server releases the deployment when the work ends and none of its agent
operations still runs. An operation that the agent still runs keeps the
deployment until its lease expires.
