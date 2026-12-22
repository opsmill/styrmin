"""Component profiles: what a command needs to run as a component of one instance (research R8).

A component profile records, for one instance and one component, the resolved image
(the images of all containers, the component container first), the container's
``env`` and ``envFrom``, the pod template labels, the service account and the
runtime class. The agent captures it from the rendered Deployment or StatefulSet,
once, when the instance's release is ready, and stores it in the Secret
``styrmin-profile-<instance_id>`` of the deployment namespace ([ADR-073]: named and
found by the instance id). The Secret is created once and never updated, so a
selection made from it stays the same for the whole operation (FR-012, FR-013).

``env`` entries keep ``valueFrom`` as written in the workload, and ``envFrom`` keeps
its references: no Secret value is copied into a profile (FR-015). Before a Job is
built from a profile, :func:`check_secret_references` verifies that every Secret
and key that the profile references exists, and fails without a fallback when one
is missing (FR-016).

[ADR-073]: dev/adr/0073-kubernetes-objects-named-and-found-by-record-id.md
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any, Literal
from uuid import UUID

from fast_depends import Depends, inject
from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio.client.api_client import ApiClient, ApiException
from pydantic import BaseModel, ConfigDict, Field

from styrmin_backend.agent.service.kubernetes.dependency import get_api_client
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.operator.config import LABEL_MANAGED_BY, LABEL_MANAGED_BY_VALUE
from styrmin_backend.services.exceptions import (
    ComponentNotInVersionError,
    ComponentProfileNotReadyError,
    RequiredSecretMissingError,
)

#: The label holding the instance id of a profile Secret.
LABEL_INSTANCE = "styrmin.io/instance"
#: The label that marks a profile Secret.
LABEL_COMPONENT_PROFILE = "styrmin.io/component-profile"
LABEL_COMPONENT_PROFILE_VALUE = "true"
#: The data key of the profile document in the Secret.
PROFILE_DATA_KEY = "profile.json"
#: How long :func:`wait_for_profile` waits by default (research R8).
PROFILE_WAIT_TIMEOUT_SECONDS = 600.0
PROFILE_POLL_SECONDS = 2.0

Version = Literal["previous", "target"]
VERSIONS: tuple[Version, ...] = ("previous", "target")


def profile_secret_name(instance_id: UUID | str) -> str:
    """The name of the profile Secret of an instance, built only from its id (ADR-073)."""
    return f"styrmin-profile-{instance_id}"


def profile_label_selector(instance_id: UUID | str) -> str:
    """The label selector that finds the profile Secret of an instance."""
    return (
        f"{LABEL_INSTANCE}={instance_id},"
        f"{LABEL_COMPONENT_PROFILE}={LABEL_COMPONENT_PROFILE_VALUE}"
    )


class ComponentProfile(BaseModel):
    """What a command needs to run as one component of one instance."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    image: str
    #: The images of all containers of the pod template, the component container first.
    images: list[str]
    env: list[dict[str, Any]] = Field(default_factory=list)
    env_from: list[dict[str, Any]] = Field(default_factory=list, alias="envFrom")
    labels: dict[str, str] = Field(default_factory=dict)
    service_account_name: str | None = Field(default=None, alias="serviceAccountName")
    runtime_class_name: str | None = Field(default=None, alias="runtimeClassName")


class InstanceProfile(BaseModel):
    """The component profiles of one instance, as stored in its profile Secret."""

    model_config = ConfigDict(frozen=True)

    instance_id: str
    captured_at: datetime
    components: dict[str, ComponentProfile]

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True)


@dataclass(frozen=True)
class ComponentWorkload:
    """How to find a component's workload: its label selector and component container."""

    name: str
    label_selector: str
    container: str | None = None


def component_workloads(context: GlobalContext) -> list[ComponentWorkload]:
    """The workloads of every component the driver declares, read from an instance context."""
    if context.components is None:
        return []
    return [
        ComponentWorkload(
            name=name,
            label_selector=component.config.identifier.label.label_selectable(),
            container=component.config.container,
        )
        for name, component in context.components.items()
    ]


def profile_from_pod_template(
    template: Mapping[str, Any], container: str | None = None
) -> ComponentProfile:
    """Build a component profile from a pod template in Kubernetes API (camelCase) form.

    The component container is ``container`` when the pod template has it, else the
    first container. ``valueFrom`` and ``envFrom`` are kept as references.
    """
    spec = template.get("spec") or {}
    containers: list[dict[str, Any]] = list(spec.get("containers") or [])
    if not containers:
        raise ValueError("The pod template has no container")
    source = next((c for c in containers if c.get("name") == container), containers[0])
    # Stable sort: only the component container moves; the others keep their order.
    ordered = sorted(containers, key=lambda c: c is not source)
    metadata = template.get("metadata") or {}
    return ComponentProfile(
        image=source["image"],
        images=[c["image"] for c in ordered],
        env=list(source.get("env") or []),
        envFrom=list(source.get("envFrom") or []),
        labels=dict(metadata.get("labels") or {}),
        serviceAccountName=spec.get("serviceAccountName"),
        runtimeClassName=spec.get("runtimeClassName"),
    )


# ─── Capture and read ────────────────────────────────────────────────


async def _workload_pod_template(
    apps_api: kubeclient.AppsV1Api, namespace: str, label_selector: str
) -> Any | None:
    deployments = await apps_api.list_namespaced_deployment(
        namespace=namespace, label_selector=label_selector
    )
    if deployments.items:
        return deployments.items[0].spec.template
    stateful_sets = await apps_api.list_namespaced_stateful_set(
        namespace=namespace, label_selector=label_selector
    )
    if stateful_sets.items:
        return stateful_sets.items[0].spec.template
    return None


def _profile_secret_body(
    profile: InstanceProfile, namespace: str
) -> kubeclient.V1Secret:
    return kubeclient.V1Secret(
        metadata=kubeclient.V1ObjectMeta(
            name=profile_secret_name(profile.instance_id),
            namespace=namespace,
            labels={
                LABEL_MANAGED_BY: LABEL_MANAGED_BY_VALUE,
                LABEL_INSTANCE: profile.instance_id,
                LABEL_COMPONENT_PROFILE: LABEL_COMPONENT_PROFILE_VALUE,
            },
        ),
        type="Opaque",
        string_data={PROFILE_DATA_KEY: profile.to_json()},
    )


def _profile_from_secret(secret: Any) -> InstanceProfile:
    data = secret.data or {}
    raw = data.get(PROFILE_DATA_KEY)
    if raw is None:
        raise ValueError(
            f"Secret {secret.metadata.namespace}/{secret.metadata.name} has no "
            f"{PROFILE_DATA_KEY}"
        )
    return InstanceProfile.model_validate(json.loads(base64.b64decode(raw)))


@inject
async def capture_profile(
    instance_id: UUID | str,
    namespace: str,
    components: Sequence[ComponentWorkload],
    client: ApiClient = Depends(get_api_client),
) -> InstanceProfile:
    """Capture the profiles of an instance's components and store them, once.

    Reads the rendered Deployment or StatefulSet of each component. A component with
    no workload gets no entry, so selecting it fails with ``COMPONENT_NOT_IN_VERSION``
    (FR-014). The Secret is created, never updated: when a profile of the instance
    already exists, it is left unchanged and returned (FR-013).
    """
    existing = await read_profile(instance_id, namespace=namespace, client=client)
    if existing is not None:
        return existing

    apps_api = kubeclient.AppsV1Api(client)
    captured: dict[str, ComponentProfile] = {}
    for component in components:
        template = await _workload_pod_template(
            apps_api, namespace, component.label_selector
        )
        if template is None:
            continue
        captured[component.name] = profile_from_pod_template(
            client.sanitize_for_serialization(template), component.container
        )
    profile = InstanceProfile(
        instance_id=str(instance_id),
        captured_at=datetime.now(tz=UTC),
        components=captured,
    )

    core_api = kubeclient.CoreV1Api(client)
    try:
        await core_api.create_namespaced_secret(
            namespace=namespace, body=_profile_secret_body(profile, namespace)
        )
    except ApiException as exc:
        if exc.status != HTTPStatus.CONFLICT:
            raise
        # Another capture of the same instance created it first: keep that one.
        stored = await read_profile(instance_id, namespace=namespace, client=client)
        if stored is not None:
            return stored
        raise
    return profile


@inject
async def read_profile(
    instance_id: UUID | str,
    namespace: str | None = None,
    client: ApiClient = Depends(get_api_client),
) -> InstanceProfile | None:
    """The stored profile of an instance, or None when it has not been captured.

    With ``namespace``, reads the Secret by its name. Without it, finds the Secret
    by its instance label in every namespace.
    """
    core_api = kubeclient.CoreV1Api(client)
    if namespace is not None:
        try:
            secret = await core_api.read_namespaced_secret(
                name=profile_secret_name(instance_id), namespace=namespace
            )
        except ApiException as exc:
            if exc.status == HTTPStatus.NOT_FOUND:
                return None
            raise
        return _profile_from_secret(secret)
    secrets = await core_api.list_secret_for_all_namespaces(
        label_selector=profile_label_selector(instance_id)
    )
    if not secrets.items:
        return None
    return _profile_from_secret(secrets.items[0])


async def wait_for_profile(
    instance_id: UUID | str,
    timeout: float = PROFILE_WAIT_TIMEOUT_SECONDS,
    namespace: str | None = None,
    poll_interval: float = PROFILE_POLL_SECONDS,
    client: ApiClient | None = None,
) -> InstanceProfile:
    """Wait until the profile of an instance exists, and return it.

    Raises:
        ComponentProfileNotReadyError: No profile within ``timeout`` seconds. The
            target instance's release has not been applied: an upgrade hook must
            call ``upgrade_deployment_version`` before it selects ``target``.
    """
    deadline = time.monotonic() + timeout
    while True:
        if client is None:
            profile = await read_profile(instance_id, namespace=namespace)
        else:
            profile = await read_profile(
                instance_id, namespace=namespace, client=client
            )
        if profile is not None:
            return profile
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ComponentProfileNotReadyError(
                f"Instance {instance_id} has no component profile after {timeout:g} s: "
                "its release has not been applied. Call upgrade_deployment_version "
                "before selecting the target version."
            )
        await asyncio.sleep(min(poll_interval, remaining))


# ─── Selection of `previous` and `target` ────────────────────────────


@dataclass(frozen=True)
class UpgradeProfiles:
    """The profiles that one operation selects from, fixed when the operation starts.

    ``previous`` is None in a setup hook, where only ``target`` exists.
    """

    target: InstanceProfile
    previous: InstanceProfile | None = None


def select_component(
    profiles: UpgradeProfiles,
    component: str,
    version: str,
    declared_components: Collection[str],
    image: str | None = None,
) -> ComponentProfile:
    """The profile of ``component`` in the selected version.

    Raises:
        ValueError: The request names an image (FR-009, Styrmin resolves the image),
            names a component the driver does not declare (FR-009), names an
            unknown version, or selects ``previous`` outside an upgrade.
        ComponentNotInVersionError: The selected instance does not render the
            component; the error names the component and the version (FR-014).
    """
    if image is not None:
        raise ValueError(
            "A command cannot name an image: Styrmin runs it with the image of the "
            "component in the selected version"
        )
    if version not in VERSIONS:
        raise ValueError(f"Unknown version {version!r}: select 'previous' or 'target'")
    if component not in declared_components:
        raise ValueError(
            f"Component {component!r} is not declared by the driver. Declared "
            f"components: {', '.join(sorted(declared_components)) or 'none'}"
        )
    instance = profiles.previous if version == "previous" else profiles.target
    if instance is None:
        raise ValueError(
            "The previous version exists only in an upgrade hook; select 'target'"
        )
    selected = instance.components.get(component)
    if selected is None:
        raise ComponentNotInVersionError(
            component, instance.instance_id, version=version
        )
    return selected


# ─── Secret references (FR-015, FR-016) ──────────────────────────────


@dataclass(frozen=True)
class SecretReference:
    """A Secret, or one key of it, that a component's environment needs."""

    name: str
    key: str | None = None


def secret_references(profile: ComponentProfile) -> list[SecretReference]:
    """The required Secret references of a profile, in order, without duplicates.

    A reference marked ``optional: true`` is left out: the kubelet starts the pod
    without it.
    """
    references: list[SecretReference] = []
    for entry in profile.env:
        ref = (entry.get("valueFrom") or {}).get("secretKeyRef")
        if ref and not ref.get("optional"):
            references.append(SecretReference(ref["name"], ref.get("key")))
    for entry in profile.env_from:
        ref = entry.get("secretRef")
        if ref and not ref.get("optional"):
            references.append(SecretReference(ref["name"]))
    return list(dict.fromkeys(references))


@inject
async def check_secret_references(
    namespace: str,
    profile: ComponentProfile,
    client: ApiClient = Depends(get_api_client),
) -> None:
    """Fail when a Secret or key that the profile references does not exist.

    Called before the Job is created. Values are never read into the Job: the
    references stay references, and the kubelet resolves them when the pod starts.

    Raises:
        RequiredSecretMissingError: Naming the first missing Secret, and key.
    """
    core_api = kubeclient.CoreV1Api(client)
    keys_by_secret: dict[str, set[str] | None] = {}
    for reference in secret_references(profile):
        if reference.name not in keys_by_secret:
            try:
                secret = await core_api.read_namespaced_secret(
                    name=reference.name, namespace=namespace
                )
            except ApiException as exc:
                if exc.status == HTTPStatus.NOT_FOUND:
                    raise RequiredSecretMissingError(reference.name, namespace) from exc
                raise
            keys_by_secret[reference.name] = set(secret.data or {}) | set(
                getattr(secret, "string_data", None) or {}
            )
        keys = keys_by_secret[reference.name]
        if reference.key is not None and keys is not None and reference.key not in keys:
            raise RequiredSecretMissingError(
                reference.name, namespace, key=reference.key
            )
