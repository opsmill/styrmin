# ADR-094: Commands of a Hook Run From Component Profiles of the `previous` or `target` Instance, and the Target Is Written After the Core Hook

**Status**: Accepted
**Date**: 2026-12-20
**Source**: [specs/agent-without-prefect/research.md](../../specs/agent-without-prefect/research.md)
(R8, including the finding of T052), critique E3 and E5 in
[critique-20261220-1900.md](../../specs/agent-without-prefect/critiques/critique-20261220-1900.md)
**Related**: [ADR-073](0073-kubernetes-objects-named-and-found-by-record-id.md) (objects named
and found by record id), [ADR-093](0093-driver-actions-run-in-monty-in-the-agent.md) (driver
actions in Monty)

## Context

An upgrade hook often needs to run a command with the image and environment of the version that
runs now (for example to prepare or back up data), and then with those of the target version (for
example to migrate). Before this decision:

- `execute_commands` and `get_component_images` read the image, `env`, `envFrom` and labels from
  the live Deployment or StatefulSet. No record held the image of a version once the workload had
  moved to the next one.
- `upgrade_instance_crd` wrote the target `StyrminDeployment` before it ran the pre and core
  hooks, so a hook could not run a command against the running version while it still ran.
- An action passed an image itself, so the image could differ from the one the rendered workload
  used after Styrmin's image overrides.

## Decision drivers

- A command runs with the image that Styrmin resolved for the rendered workload, overrides
  included (FR-011). The action names no image (FR-009).
- The selection of a version stays the same for the whole operation (FR-012, FR-013).
- No literal environment value is copied into the Styrmin database (FR-017). Secret references
  stay references, and a missing Secret fails the step without falling back to an earlier value
  (FR-015, FR-016).
- An upgrade can run commands against the running version before the target is applied.

## Considered options

1. Capture a component profile per instance and component from the rendered workload when the
   instance's release is ready, store it in a Secret in the deployment namespace, and let a hook
   select `previous` or `target`.
2. Store the profiles in the database.
3. Render the Helm chart in Styrmin to compute the images.
4. Capture `previous` from the live workload when the hook runs.

## Decision

Option 1.

- **Profile.** For one instance and one component, a profile records the images of all
  containers with the component container first, the container's `env` (keeping `valueFrom` as a
  reference), the `envFrom` references, the pod template labels, the service account and the
  runtime class (`agent/profiles.py`).
- **Capture and storage.** When the operator sees the instance's `HelmRelease` become Ready, the
  agent captures the profile from the rendered workload, once. It stores it in the Secret
  `styrmin-profile-<instance_id>` of the deployment namespace, labelled with the instance id, and
  never updates it. When an upgrade starts and the profile of the active instance is missing (a
  deployment created before this change), the agent captures it from the live workload before it
  writes anything.
- **Selection.** `execute_commands(component, commands, version="target")`,
  `get_component_images(component, version)` and `get_component_labels(component, version)` read
  the profile. `previous` is the instance that was active when the upgrade started; `target` is
  the instance being installed. `previous` outside an upgrade hook raises `ValueError`. A
  component that the driver does not declare raises `ValueError`. A component with no profile in
  the selected instance fails with `COMPONENT_NOT_IN_VERSION`. When `target` is selected before
  the target is applied, the primitive waits up to 10 minutes for its profile.
- **Secrets.** Before it creates the Job, the primitive checks that every Secret and key the
  profile references exists, and fails with `REQUIRED_SECRET_MISSING`, naming the Secret and the
  key, when one is missing. The kubelet resolves the values when the Job's pod starts.
- **Upgrade order with a core hook.**
  1. pre hook, when declared;
  2. core hook. `upgrade_deployment_version` applies the target instance and waits for its release,
     or a child task of `stop_components` or `start_components` has applied it already;
  3. the target `StyrminDeployment` is written, only when the core hook has not applied it;
  4. service aliases, when the target was written;
  5. post hook, when declared.

  Without a core hook the order stays as before: write the target, pre hook, service aliases,
  post hook.
- **Child tasks.** `stop_components` and `start_components` wait up to 900 s for their child task
  (300 s before).

The concern that made the target be written first no longer holds: since #386, a write leaves a
`StyrminDeployment` that holds a higher instance sequence unchanged, and the child tasks of a hook
always have a higher sequence than the upgrade's target (research R8, finding of T052).

Option 2 would copy literal environment values from values templates, which can hold passwords,
into the database. Option 3 duplicates what Flux does. Option 4 reads a workload that may already
have changed.

## Consequences

- Good, because a hook can prepare with version A, stop, upgrade, and migrate with version B, each
  with the image and environment of its rendered workload.
- Good, because profiles travel with the namespace in a backup and a restore.
- Bad, because each instance leaves one Secret per deployment namespace, which nothing deletes
  while the namespace exists.
- Bad, because with a core hook the deployment keeps running the previous version until the core
  hook applies the target. If the core hook fails before that, the task fails and the pods keep
  running the previous version. The server ignores status reports for an instance that is not the
  active one, so the deployment stays `failed` until a later upgrade or update.
- Bad, because a hook that uses `target` before the target is applied waits up to 10 minutes and
  then fails.
- Driver authors must call `upgrade_deployment_version` (or `stop_components`) in the core hook;
  the documentation and the migration page say so.

## Confirmation

- `backend/tests/unit/agent/actions/test_component_profiles.py` covers the primitives against
  profiles, and `backend/tests/unit/test_operator_profile_capture.py` the capture.
- `backend/tests/unit/agent/handlers/test_upgrade_order.py` covers both orders of critique E3.
- The E2E test `test_agent_upgrade_previous_target.py` runs an Infrahub upgrade with commands
  against `previous` and `target`.
