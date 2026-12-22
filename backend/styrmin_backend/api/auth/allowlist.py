"""Documented allow-list for unauthenticated GraphQL fields. See ADR-017.

Two layers consult this list: the ``RequiresAuthentication`` schema
extension at request time, and the schema-walk completeness test in CI.
A name added here is reviewable in the same PR that adds the unguarded
field — there is no externalised config that would let an unguarded
field ship through config drift.
"""

from __future__ import annotations

#: Mutation fields that may be invoked without an authenticated session.
#:
#: ``login`` is the entry point; gating it would lock everyone out.
#:
#: ``logout`` is allow-listed per ADR-017 — a deactivated user must still
#: be able to terminate their existing session. Gating logout behind
#: ``RequiresAuthentication`` would defeat deactivation; idempotent for
#: pre-auth callers (returns true and clears the cookie regardless).
#:
#: The agent-to-server fields (``callback``, ``reportPodStatuses``,
#: ``reportDeploymentStatuses``) are no longer here: they require the
#: ``styrmin-actions`` or ``styrmin-agent`` service account (issue #396).
MUTATION_ALLOW_LIST: frozenset[str] = frozenset({"login", "logout"})

#: Query fields that may be invoked without an authenticated session.
#:
#: ``currentUser`` returns null when unauthenticated so that callers booting
#: the app distinguish "logged out" from "errored" without an error branch.
#:
#: ``ok`` is the liveness probe of the GraphQL endpoint.
QUERY_ALLOW_LIST: frozenset[str] = frozenset({"currentUser", "ok"})
