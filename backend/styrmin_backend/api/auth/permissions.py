"""Per-resolver role permissions. See ADR-017.

A field with no ``RequiresRole`` requires only the authenticated baseline
from ``RequiresAuthentication``. Fields needing READ_WRITE or ADMIN
declare it explicitly with ``PermissionExtension([RequiresRole(...)])``.
"""

from __future__ import annotations

from typing import Any

from strawberry import Info
from strawberry.permission import BasePermission

from styrmin_backend.db.models import Role, User
from styrmin_backend.services.auth.bootstrap import (
    ACTIONS_SERVICE_ACCOUNT_USERNAME,
    AGENT_SERVICE_ACCOUNT,
)
from styrmin_backend.services.auth.roles import effective_role


class RequiresRole(BasePermission):
    """Reject when ``effective_role(caller) < required_role``.

    The caller is the authenticated user on ``info.context['current_user']``.
    ``RequiresAuthentication`` runs first, so by the time this permission
    fires the user is guaranteed non-None — but we defensively check anyway
    in case a field opts out of the authentication extension while keeping
    a role gate.
    """

    message = "Insufficient permissions"
    error_extensions = {"code": "FORBIDDEN"}

    def __init__(self, role: Role) -> None:
        self.required_role = role

    def has_permission(
        self,
        source: Any,
        info: Info,
        **kwargs: Any,
    ) -> bool:
        del source, kwargs
        context = info.context
        current_user: User | None = (
            context.get("current_user") if isinstance(context, dict) else None
        )
        if current_user is None:
            self.message = "Authentication is required"
            self.error_extensions = {"code": "UNAUTHENTICATED"}
            return False
        return effective_role(current_user) >= self.required_role


class IsSelfOrRole(BasePermission):
    """Permit when the caller is reading their own ``User`` record OR has
    ``effective_role >= required_role``.

    Used on per-field gates of the ``User`` GraphQL type so that a user can
    always see their own ``role`` / ``effectiveRole`` / ``groups`` /
    ``active`` (needed for frontend role gating), while still hiding the
    same fields on *other* users from non-admin callers.

    ``source`` is the parent ``User`` object that Strawberry resolved; for
    ``currentUser`` that's the caller themselves, so the equality check
    short-circuits the role check.
    """

    message = "Insufficient permissions"
    error_extensions = {"code": "FORBIDDEN"}

    def __init__(self, role: Role) -> None:
        self.required_role = role

    def has_permission(
        self,
        source: Any,
        info: Info,
        **kwargs: Any,
    ) -> bool:
        del kwargs
        context = info.context
        current_user: User | None = (
            context.get("current_user") if isinstance(context, dict) else None
        )
        if current_user is None:
            self.message = "Authentication is required"
            self.error_extensions = {"code": "UNAUTHENTICATED"}
            return False
        source_id = getattr(source, "id", None)
        if source_id is not None and source_id == current_user.id:
            return True
        return effective_role(current_user) >= self.required_role


class IsActionsServiceAccount(BasePermission):
    """Permit only the built-in ``styrmin-actions`` user (ADR-059).

    Used after ``RequiresRole(Role.READ_WRITE)`` on ``recordStep``, so that
    no person, admins included, can change the record of what happened.
    Every other caller gets ``FORBIDDEN``; the role gate before it rejects
    unauthenticated callers with ``UNAUTHENTICATED``. The username is enough
    because only ``action_api_token`` creates sessions for this user: login,
    password changes and resets, and ``createUser`` refuse it.
    """

    message = "Only the actions service account can record steps"
    error_extensions = {"code": "FORBIDDEN"}

    def has_permission(
        self,
        source: Any,
        info: Info,
        **kwargs: Any,
    ) -> bool:
        del source, kwargs
        context = info.context
        current_user: User | None = (
            context.get("current_user") if isinstance(context, dict) else None
        )
        return (
            current_user is not None
            and current_user.username == ACTIONS_SERVICE_ACCOUNT_USERNAME
        )


class IsAgentServiceAccount(BasePermission):
    """Permit only the built-in ``styrmin-agent`` user (research R2).

    Used after ``RequiresRole(Role.READ_ONLY)`` on the fields only the agent
    calls: the status reports and the agent API. Every other caller, admins
    included, gets ``FORBIDDEN``; the role gate before it rejects
    unauthenticated callers with ``UNAUTHENTICATED``. The username is enough
    because only the server's startup creates sessions for this user, from
    ``STYRMIN_AGENT_TOKEN``: login, password changes and resets, and
    ``createUser`` refuse it. The protocol header of agent requests is
    checked when the request context is built (``api/auth/agent_protocol.py``).
    """

    message = "Only the agent service account can call this field"
    error_extensions = {"code": "FORBIDDEN"}

    def has_permission(
        self,
        source: Any,
        info: Info,
        **kwargs: Any,
    ) -> bool:
        del source, kwargs
        context = info.context
        current_user: User | None = (
            context.get("current_user") if isinstance(context, dict) else None
        )
        return (
            current_user is not None and current_user.username == AGENT_SERVICE_ACCOUNT
        )


class StartedByStepRequiresActionsServiceAccount(IsActionsServiceAccount):
    """Permit ``startedByStepId`` only from the built-in ``styrmin-actions`` user.

    Used after ``RequiresRole(Role.READ_WRITE)`` on the mutations that take
    the argument. A call without it passes. With it, the new task joins the
    hook step's started tasks and changes its task's result, so only the
    driver action primitives, which run with the action token, can send it.
    """

    message = "Only the actions service account can set startedByStepId"

    def has_permission(
        self,
        source: Any,
        info: Info,
        **kwargs: Any,
    ) -> bool:
        if kwargs.get("started_by_step_id") is None:
            return True
        return super().has_permission(source, info)
