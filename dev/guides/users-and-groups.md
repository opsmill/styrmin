# Users and Groups

Operator guide to user, group, and role management in Styrmin. Covers
roles, the bootstrap admin, the built-in service users, the admin UI, lockout recovery, the SDK
equivalent, and the "hide-not-disable" UI principle.

## Roles

Styrmin has three flat roles:

| Role (label / enum) | Permitted operations |
|---------------------|----------------------|
| Read-only (`READ_ONLY`) | Read every non-admin resource (deployments, environments, drivers, clusters, services, status). |
| Read/write (`READ_WRITE`) | Everything Read-only can do, plus create / edit / delete deployments, environments, env vars, backups, schedules. |
| Admin (`ADMIN`) | Everything Read/write can do, plus manage users, groups, the bootstrap admin, and every admin-only field on the `User` type. |

The UI displays the human labels ("Admin", "Read/write", "Read-only"); the
GraphQL API and SDK use the raw enum values shown in parentheses.

### Direct role vs. effective role

Every user has a **direct role** (`user.role`, set on the row). Membership
in a group also confers a role — when a user is a member of one or more
groups, the **effective role** is the maximum of the direct role and the
roles of every group the user belongs to. The GraphQL `User` type
exposes both as `role` and `effectiveRole`; the frontend authorization
predicate (`<IfRole minimum=...>`) and the backend `_requires(Role.X)`
extension both read `effectiveRole`, never `role`.

This is what lets an admin grant elevated access by adding a user to a
group (e.g., `platform-admins` with `role=ADMIN`) without changing the
user's direct role.

## Bootstrap admin

The backend bootstrap step (`backend/styrmin_backend/services/auth/bootstrap.py`)
ensures at least one active admin exists at startup.

| Env var | Effect |
|---------|--------|
| `STYRMIN_ADMIN_USERNAME` | Username of the bootstrap admin. Defaults to `admin`. |
| `STYRMIN_ADMIN_PASSWORD` | Password for the bootstrap admin. If unset, a strong random password is generated and logged once. |

When `STYRMIN_ADMIN_PASSWORD` is unset, the server logs a single line on
startup:

```
Bootstrapped admin user 'admin' with a generated password <password>
```

Copy that password from the log — it is not persisted anywhere else and
will not be re-emitted on subsequent restarts (the bootstrap is
idempotent and only sets a password the first time the row is created).
If you lose it, see [Lockout recovery](#lockout-recovery).

## Server flows user (`styrmin-actions`)

The flows of the task-worker report the state of their flow run to the
server through the `callback` mutation. They call the API as the built-in
user `styrmin-actions`. Styrmin creates this user the first time it needs a
token for it (`ensure_actions_service_account` in
`backend/styrmin_backend/services/auth/bootstrap.py`). See
[ADR-059](../adr/0059-driver-action-api-tokens.md) and
[ADR-060](../adr/0060-steps-and-derived-task-result.md).

- Its role is `READ_WRITE`. `callback` and `recordStep` require it, and
  accept only this user. Every other user, admins included, gets
  `FORBIDDEN`. `stopComponents`, `startComponents` and
  `updateDeploymentVersion` with a `startedByStepId` also accept only this
  user.
- It has no password, and no one can log in as it, so only Styrmin's own
  flows can create sessions for it:
  - `login` rejects every password for it with `INVALID_CREDENTIALS`;
  - `resetUserPassword` and `changePassword` refuse it with `FORBIDDEN`;
  - `createUser` refuses the username `styrmin-actions` with `FORBIDDEN`.
- For each state report, the task-worker creates a session for it that
  expires after 24 hours (`action_api_token` in
  `backend/styrmin_backend/services/auth/action_token.py`), and deletes the
  session when the report is sent. Several sessions of this user can exist
  at the same time.

Driver actions no longer receive this token. They run in the agent and call
the API as [`styrmin-agent`](#agent-user-styrmin-agent), under the lease of
their agent operation.

The user appears in the Users list. Changes to it have these effects:

- Deactivating it, or setting its role to `READ_ONLY`, makes the state
  reports of the task-worker fail, so tasks no longer move to `RUNNING`,
  `SUCCESS` or `FAILED`.
- Adding it to a group with a higher role gives the task-worker that
  higher role, because the server checks the user's effective role.
- Resetting its password is refused with `FORBIDDEN`.
- Deleting it also deletes the sessions of the reports being sent. The
  next report creates the user again.

## Agent user (`styrmin-agent`)

The agent calls the API as the built-in user `styrmin-agent`: to claim,
renew and complete its agent operations, to record steps and checkpoints,
to report pod and deployment statuses, and to read a deployment's context
(`GET /deployments/{id}/context`). See
[ADR-092](../adr/0092-agent-identity-styrmin-agent-token.md).

- Its role is `READ_ONLY`. The agent API fields and the status reports
  check the username with `IsAgentServiceAccount`
  (`backend/styrmin_backend/api/auth/permissions.py`), so every other user,
  admins included, gets `FORBIDDEN` on them. Every other field keeps its
  own role check, so this user cannot change deployments, manage users or
  read administrative data.
- It has no usable password, and no one can log in as it:
  - `login` rejects every password for it with `INVALID_CREDENTIALS`;
  - `resetUserPassword` and `changePassword` refuse it with `FORBIDDEN`;
  - `createUser` refuses the username `styrmin-agent` with `FORBIDDEN`.
- Its only session is the agent token. At startup, the server reads the
  token from `STYRMIN_AGENT_TOKEN`, creates the user when it is missing,
  makes the token's session the only session of the user, with an expiry
  of 365 days from that start, and deletes every other session of the
  user (`ensure_agent_token` in
  `backend/styrmin_backend/services/auth/bootstrap.py`). Without
  `STYRMIN_AGENT_TOKEN`, the server changes nothing.

### Agent token

The `styrmin` Helm chart creates the key `agent-token` in its Secret
(`<release>-secrets`) with a random value on the first install, and keeps
the value on each upgrade. With `secrets.existingSecret`, you provide the
key yourself: a random value of at least 32 characters. Only the API server
receives it, as `STYRMIN_AGENT_TOKEN`; the task-worker does not. The agent
receives it as a read-only file, `/var/run/styrmin/agent-token`, from the
Secret named by `agent.token.existingSecret` and `agent.token.key` of the
agent chart. See `helm/styrmin/README.md` ("Agent token").

To rotate the token:

1. Change the `agent-token` value in the Secret.
2. Restart the API server. At startup it deletes the session of the
   previous token.
3. Restart the agent, so that it reads the new file.

To revoke the token, do one of these:

- Rotate it.
- Deactivate the `styrmin-agent` user. Styrmin deletes all its sessions,
  and the server does not reactivate the user at the next start, so the
  agent stays without access until an admin activates the user again and
  restarts the server.

While the agent has no valid token, no agent claims work: the server fails
each pending operation with `AGENT_UNAVAILABLE` 10 minutes after it was
created, and the status of deployments is no longer reported.

## Admin UI walkthrough

The admin UI is reached via **Settings → Access**, which exposes the
**Users** and **Groups** tabs. The Access section of Settings only
renders for users whose effective role is Admin. The direct URLs
`/users` and `/groups` continue to work as deep links, but non-admins
who navigate there directly land on an in-app access-denied page rather
than being silently redirected.

### Users

1. Open **Settings → Access → Users** (deep link: `/users`). The table
   lists every user with their direct role, active flag, and group
   memberships.
2. Click **Create user** to open the create dialog. Required: username,
   display name, password (≥ 8 chars; inline guidance below the field
   describes the policy), role. Optional: group memberships.
3. Click any row to open `/users/$id` (the detail page). Inline-edit
   display name, role, active flag, and group memberships from there.
   Username is **not** editable — see below.
4. **Reset password** opens a confirmation dialog and then issues a new
   password. *Every existing session for that user is invalidated* —
   they will be logged out everywhere.
5. **Delete user** hard-deletes the user row after an in-app
   confirmation dialog. Two guards apply:
   - `USER_HAS_REFERENCES` — the user owns deployments (or any FK
     reference). Reassign or remove those references first.
   - `LAST_ADMIN` — deleting (or deactivating, or demoting) this user
     would leave zero active admins. Promote another user first.

### Groups

1. Open **Settings → Access → Groups** (deep link: `/groups`). The
   table lists every group with its role and member count.
2. Create a group with **Create group**: name, role, optional initial
   member set.
3. Click any row to open `/groups/$id`. The member multi-select uses
   replace semantics — submitting overwrites the full member set.
4. The `LAST_ADMIN` guard applies to group changes too: removing the
   only admin-conferring membership of the last active admin is
   rejected with `LAST_ADMIN`.

### Profile

Every authenticated user (regardless of role) has a `/profile` page,
reachable from the header avatar menu. Users can edit their own display
name and change their own password from there. Username is read-only:
it is immutable for everyone, including admins (see [Usernames are
immutable](#usernames-are-immutable)).

Changing your own password from `/profile` invalidates **every other**
session you have. Your current session is preserved.

### Usernames are immutable

Usernames cannot be changed after creation — there is no
`updateUser.username` field on the GraphQL API and no UI affordance for
it. To change a user's login identity, deactivate the existing user and
create a new one with the desired username. Display name remains
editable and is what surfaces in most UI surfaces.

### Login redirect preservation

When an unauthenticated user opens a deep link (for example,
`/deployments/some-id`), the router sends them to `/login?next=<path>`.
After a successful login they are redirected back to the original
target rather than dropped on the dashboard.

## Lockout recovery

There is no recovery flow in v1. If every admin loses access:

1. Stop the backend.
2. Set `STYRMIN_ADMIN_USERNAME` and `STYRMIN_ADMIN_PASSWORD` in the
   backend environment to credentials you control.
3. Manually mark the bootstrap admin row as needing re-creation by
   deleting it from the database (or directly setting its
   `password_hash` to a new argon2id hash and `active=true`).
4. Restart the backend. The bootstrap will create (or repair) the
   admin row using the env vars.

This is intentionally crude — a self-service "forgot password" flow is
a future feature, not an v1 requirement.

## SDK equivalent

Every operation in the admin UI is also exposed on `StyrminClient.users`
and `StyrminClient.groups`. Both namespaces require an authenticated
admin session.

```python
import asyncio
import os

from styrmin_sdk import StyrminClient
from styrmin_sdk.graphql._generated.enums import Role


async def main() -> None:
    async with StyrminClient(server_address="http://localhost:8000") as client:
        await client.auth.login("admin", os.environ["STYRMIN_ADMIN_PASSWORD"])

        alice = await client.users.create(
            username="alice",
            password="hunter22!",
            display_name="Alice",
            role=Role.READ_WRITE,
        )
        await client.users.update(alice.id, role=Role.READ_ONLY)
        await client.users.reset_password(alice.id, "new-pass-123")
        await client.users.update(alice.id, active=False)
        await client.users.delete(alice.id)


asyncio.run(main())
```

See `python_sdk/examples/users_groups.py` for a ready-to-run version.

## Hide-not-disable

The frontend hides write controls from users who do not have permission
to use them; it does not show greyed-out buttons. This is deliberate:

- A grey "Create deployment" button that does nothing on click is
  noisier than the absence of a button. The UI should reflect the
  effective capability set of the current session.
- The authorisation gate is enforced on the server (the
  `_requires(Role.X)` extension on every mutation); the frontend hide
  is a UX optimisation, not a security boundary.
- The role gating uses `effectiveRole`, so a user with direct role
  `READ_ONLY` but membership in an `ADMIN` group sees the admin UI.

To inspect what a user can see, fetch `currentUser.effectiveRole`:

```graphql
query { currentUser { id username role effectiveRole } }
```

If `effectiveRole` is not what you expect, check the user's group
memberships at `/users/$id` (admin view) — `effectiveRole` is the max
of `role` and the role of every group the user belongs to.

## Known limitations / out of scope for v1

The following are deliberately out of scope for the v1 user/group/auth
surface. They are not bugs — track them as follow-up features.

- **MFA / 2FA** — there is no second factor. Username + password is the
  only credential.
- **Brute-force lockout** — `/login` does not rate-limit failed
  attempts. Run behind an upstream that enforces rate limiting if you
  need it.
- **SSO / OIDC / SAML** — no external identity provider integration.
  All users are local rows in the Styrmin database.
- **Agent credentials** — one agent token for the whole installation. There
  is no token per cluster, and no command to create or revoke an agent
  token: rotate the Secret or deactivate
  [`styrmin-agent`](#agent-user-styrmin-agent) instead.
- **Audit-log tables** — admin mutations are emitted to stdout via the
  structured audit log line. There is no queryable history table; if
  you need durable audit history, ship the stdout stream to your log
  aggregator.
