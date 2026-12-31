"""Component profiles and the selection of ``previous`` and ``target`` (T049, research R8).

A fake Kubernetes API holds the workloads of the deployment namespace and its
Secrets. The tests capture the profile of instance A, move the workload to B,
capture B, and check what a hook selects.
"""

from __future__ import annotations

import base64
import copy
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio.client.api_client import ApiClient, ApiException

from styrmin_backend.agent import profiles
from styrmin_backend.agent.profiles import (
    LABEL_COMPONENT_PROFILE,
    LABEL_INSTANCE,
    PROFILE_DATA_KEY,
    ComponentWorkload,
    UpgradeProfiles,
    capture_profile,
    check_secret_references,
    profile_secret_name,
    read_profile,
    select_component,
    wait_for_profile,
)
from styrmin_backend.operator.config import LABEL_MANAGED_BY
from styrmin_backend.services.exceptions import (
    ComponentNotInVersionError,
    ComponentProfileNotReadyError,
    RequiredSecretMissingError,
)

NAMESPACE = "styrmin-deployment"
SERVER = ComponentWorkload("server", "service=app-server", container="server")
WORKER = ComponentWorkload("worker", "service=app-worker")
DECLARED = {"server", "worker"}

DB_PASSWORD = {
    "name": "DB_PASSWORD",
    "valueFrom": {"secretKeyRef": {"name": "app-db", "key": "password"}},
}


def _template(
    image: str,
    *,
    env: list[dict[str, Any]] | None = None,
    env_from: list[dict[str, Any]] | None = None,
    labels: dict[str, str] | None = None,
    sidecar: str | None = "registry.example/proxy:1.0",
) -> dict[str, Any]:
    containers: list[dict[str, Any]] = []
    if sidecar:
        containers.append({"name": "proxy", "image": sidecar})
    containers.append(
        {"name": "server", "image": image, "env": env or [], "envFrom": env_from or []}
    )
    return {
        "metadata": {"labels": labels or {}},
        "spec": {
            "containers": containers,
            "serviceAccountName": "app",
            "runtimeClassName": "gvisor",
        },
    }


class FakeKubernetes:
    """The workloads and Secrets of one namespace, behind AppsV1Api and CoreV1Api."""

    def __init__(self) -> None:
        self.client = ApiClient()
        self.deployments: dict[str, dict[str, Any]] = {}
        self.stateful_sets: dict[str, dict[str, Any]] = {}
        self.secrets: dict[str, kubeclient.V1Secret] = {}
        self.created: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(profiles.kubeclient, "AppsV1Api", lambda _client: self)
        monkeypatch.setattr(profiles.kubeclient, "CoreV1Api", lambda _client: self)

    def _workloads(self, store: dict[str, dict[str, Any]], selector: str) -> Any:
        items = []
        if selector in store:
            template = self.client._ApiClient__deserialize(  # noqa: SLF001
                copy.deepcopy(store[selector]), "V1PodTemplateSpec"
            )
            items.append(
                kubeclient.V1Deployment(
                    spec=kubeclient.V1DeploymentSpec(
                        selector=kubeclient.V1LabelSelector(), template=template
                    )
                )
            )
        return kubeclient.V1DeploymentList(items=items)

    async def list_namespaced_deployment(
        self, namespace: str, label_selector: str
    ) -> Any:
        assert namespace == NAMESPACE
        return self._workloads(self.deployments, label_selector)

    async def list_namespaced_stateful_set(
        self, namespace: str, label_selector: str
    ) -> Any:
        assert namespace == NAMESPACE
        return self._workloads(self.stateful_sets, label_selector)

    async def create_namespaced_secret(
        self, namespace: str, body: kubeclient.V1Secret
    ) -> None:
        name = body.metadata.name
        if name in self.secrets:
            raise ApiException(status=409)
        data = {
            key: base64.b64encode(value.encode()).decode()
            for key, value in (body.string_data or {}).items()
        }
        self.secrets[name] = kubeclient.V1Secret(metadata=body.metadata, data=data)
        self.created.append(name)

    async def read_namespaced_secret(
        self, name: str, namespace: str
    ) -> kubeclient.V1Secret:
        assert namespace == NAMESPACE
        if name not in self.secrets:
            raise ApiException(status=404)
        return self.secrets[name]

    async def list_secret_for_all_namespaces(self, label_selector: str) -> Any:
        wanted = dict(part.split("=", 1) for part in label_selector.split(","))
        items = [
            secret
            for secret in self.secrets.values()
            if wanted.items() <= (secret.metadata.labels or {}).items()
        ]
        return kubeclient.V1SecretList(items=items)

    def add_secret(self, name: str, **data: str) -> None:
        self.secrets[name] = kubeclient.V1Secret(
            metadata=kubeclient.V1ObjectMeta(name=name, namespace=NAMESPACE),
            data={k: base64.b64encode(v.encode()).decode() for k, v in data.items()},
        )


@pytest.fixture
async def kube(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeKubernetes]:
    fake = FakeKubernetes()
    fake.install(monkeypatch)
    yield fake
    await fake.client.close()


async def _capture(
    kube: FakeKubernetes, instance_id: Any, *components: ComponentWorkload
) -> Any:
    return await capture_profile(
        instance_id, NAMESPACE, list(components or (SERVER, WORKER)), client=kube.client
    )


async def _upgrade_from_a_to_b(
    kube: FakeKubernetes,
) -> tuple[UpgradeProfiles, Any, Any]:
    """Version A runs server only; version B adds the worker."""
    a, b = uuid4(), uuid4()
    kube.deployments[SERVER.label_selector] = _template(
        "registry.example/app:1.0",
        env=[{"name": "MODE", "value": "a"}, DB_PASSWORD],
        env_from=[{"secretRef": {"name": "app-env"}}],
        labels={"app": "server", "version": "a"},
    )
    profile_a = await _capture(kube, a)
    kube.deployments[SERVER.label_selector] = _template(
        "registry.example/app:2.0",
        env=[{"name": "MODE", "value": "b"}, DB_PASSWORD],
        env_from=[{"configMapRef": {"name": "app-b"}}],
        labels={"app": "server", "version": "b"},
    )
    kube.stateful_sets[WORKER.label_selector] = _template(
        "registry.example/worker:2.0", sidecar=None
    )
    profile_b = await _capture(kube, b)
    return UpgradeProfiles(previous=profile_a, target=profile_b), a, b


# ─── Capture and storage ─────────────────────────────────────────────


async def test_the_profile_is_stored_in_a_secret_named_and_labelled_by_the_instance_id(
    kube: FakeKubernetes,
) -> None:
    instance_id = uuid4()
    kube.deployments[SERVER.label_selector] = _template("registry.example/app:1.0")

    await _capture(kube, instance_id, SERVER)

    secret = kube.secrets[profile_secret_name(instance_id)]
    assert secret.metadata.name == f"styrmin-profile-{instance_id}"
    assert secret.metadata.labels == {
        LABEL_MANAGED_BY: "styrmin",
        LABEL_INSTANCE: str(instance_id),
        LABEL_COMPONENT_PROFILE: "true",
    }
    assert PROFILE_DATA_KEY in secret.data
    stored = await read_profile(instance_id, client=kube.client)
    assert stored is not None
    assert stored.components["server"].service_account_name == "app"
    assert stored.components["server"].runtime_class_name == "gvisor"


async def test_previous_and_target_select_the_image_env_env_from_and_labels_of_a_and_b(
    kube: FakeKubernetes,
) -> None:
    """FR-010, FR-012."""
    selection, _, _ = await _upgrade_from_a_to_b(kube)

    previous = select_component(selection, "server", "previous", DECLARED)
    target = select_component(selection, "server", "target", DECLARED)

    assert previous.image == "registry.example/app:1.0"
    assert previous.images == ["registry.example/app:1.0", "registry.example/proxy:1.0"]
    assert previous.env == [{"name": "MODE", "value": "a"}, DB_PASSWORD]
    assert previous.env_from == [{"secretRef": {"name": "app-env"}}]
    assert previous.labels == {"app": "server", "version": "a"}
    assert target.image == "registry.example/app:2.0"
    assert target.env == [{"name": "MODE", "value": "b"}, DB_PASSWORD]
    assert target.env_from == [{"configMapRef": {"name": "app-b"}}]
    assert target.labels == {"app": "server", "version": "b"}


async def test_the_selection_stays_the_same_after_the_live_workload_changes(
    kube: FakeKubernetes,
) -> None:
    """FR-013: a profile is created once and never updated."""
    selection, a, _ = await _upgrade_from_a_to_b(kube)

    # The workload now runs B; capturing A again leaves A's profile as it was.
    again = await _capture(kube, a)
    stored = await read_profile(a, namespace=NAMESPACE, client=kube.client)

    assert again == selection.previous
    assert stored == selection.previous
    assert (
        select_component(
            UpgradeProfiles(previous=stored, target=selection.target),
            "server",
            "previous",
            DECLARED,
        ).image
        == "registry.example/app:1.0"
    )
    assert kube.created.count(profile_secret_name(a)) == 1


async def test_a_component_only_in_b_fails_with_previous_naming_the_component_and_version(
    kube: FakeKubernetes,
) -> None:
    """FR-014."""
    selection, a, _ = await _upgrade_from_a_to_b(kube)

    with pytest.raises(ComponentNotInVersionError) as info:
        select_component(selection, "worker", "previous", DECLARED)

    assert info.value.error_code == "COMPONENT_NOT_IN_VERSION"
    assert info.value.component == "worker"
    assert info.value.version == "previous"
    assert "'worker'" in str(info.value)
    assert "previous" in str(info.value)
    assert str(a) in str(info.value)
    assert select_component(selection, "worker", "target", DECLARED).image == (
        "registry.example/worker:2.0"
    )


async def test_value_from_stays_a_reference(kube: FakeKubernetes) -> None:
    """FR-015: no Secret value is copied into the profile."""
    kube.add_secret("app-db", password="s3cr3t-value")
    selection, a, _ = await _upgrade_from_a_to_b(kube)

    previous = select_component(selection, "server", "previous", DECLARED)

    assert DB_PASSWORD in previous.env
    raw = base64.b64decode(kube.secrets[profile_secret_name(a)].data[PROFILE_DATA_KEY])
    assert b"s3cr3t-value" not in raw
    assert b"secretKeyRef" in raw


@pytest.mark.parametrize(
    "image",
    [
        "registry.example/app:2.0",
        "registry.example/app@sha256:" + "a" * 64,
        "registry.example:5000/app:2.0@sha256:" + "b" * 64,
        "mirror.example/override/app:custom",
    ],
    ids=["tagged", "digest", "port-and-digest", "overridden"],
)
async def test_tagged_digest_pinned_and_overridden_images_resolve(
    kube: FakeKubernetes, image: str
) -> None:
    """FR-011: the profile holds the image of the rendered workload, as rendered."""
    instance_id = uuid4()
    kube.deployments[SERVER.label_selector] = _template(image)

    profile = await _capture(kube, instance_id, SERVER)

    selected = select_component(
        UpgradeProfiles(target=profile), "server", "target", DECLARED
    )
    assert selected.image == image
    assert selected.images[0] == image


async def test_a_named_image_is_refused(kube: FakeKubernetes) -> None:
    """FR-009."""
    selection, _, _ = await _upgrade_from_a_to_b(kube)

    with pytest.raises(ValueError, match="cannot name an image"):
        select_component(
            selection, "server", "target", DECLARED, image="registry.example/app:9.9"
        )


async def test_an_undeclared_component_is_refused(kube: FakeKubernetes) -> None:
    """FR-009."""
    selection, _, _ = await _upgrade_from_a_to_b(kube)

    with pytest.raises(ValueError, match="'database' is not declared"):
        select_component(selection, "database", "target", DECLARED)


async def test_an_unknown_version_and_previous_in_a_setup_hook_are_refused(
    kube: FakeKubernetes,
) -> None:
    selection, _, _ = await _upgrade_from_a_to_b(kube)

    with pytest.raises(ValueError, match="Unknown version"):
        select_component(selection, "server", "latest", DECLARED)
    with pytest.raises(ValueError, match="only in an upgrade hook"):
        select_component(
            UpgradeProfiles(target=selection.target), "server", "previous", DECLARED
        )


# ─── Secret references (FR-016) ──────────────────────────────────────


async def test_existing_secrets_and_keys_pass_the_check(kube: FakeKubernetes) -> None:
    kube.add_secret("app-db", password="x")
    kube.add_secret("app-env", TOKEN="y")
    selection, _, _ = await _upgrade_from_a_to_b(kube)

    previous = select_component(selection, "server", "previous", DECLARED)
    await check_secret_references(NAMESPACE, previous, client=kube.client)


async def test_a_missing_secret_fails_before_the_job_is_created(
    kube: FakeKubernetes,
) -> None:
    kube.add_secret("app-db", password="x")
    selection, _, _ = await _upgrade_from_a_to_b(kube)
    previous = select_component(selection, "server", "previous", DECLARED)

    with pytest.raises(RequiredSecretMissingError) as info:
        await check_secret_references(NAMESPACE, previous, client=kube.client)

    assert info.value.error_code == "REQUIRED_SECRET_MISSING"
    assert info.value.secret_name == "app-env"
    assert info.value.key is None
    assert "app-env" in str(info.value)


async def test_a_missing_key_fails_with_no_fallback(kube: FakeKubernetes) -> None:
    # The Secret exists, but without the key: no earlier value is used.
    kube.add_secret("app-db", username="x")
    kube.add_secret("app-env", TOKEN="y")
    selection, _, _ = await _upgrade_from_a_to_b(kube)
    target = select_component(selection, "server", "target", DECLARED)

    with pytest.raises(RequiredSecretMissingError) as info:
        await check_secret_references(NAMESPACE, target, client=kube.client)

    assert info.value.secret_name == "app-db"
    assert info.value.key == "password"
    assert "'password'" in str(info.value)


async def test_optional_references_are_not_checked(kube: FakeKubernetes) -> None:
    instance_id = uuid4()
    kube.deployments[SERVER.label_selector] = _template(
        "registry.example/app:1.0",
        env=[
            {
                "name": "OPTIONAL",
                "valueFrom": {
                    "secretKeyRef": {"name": "absent", "key": "k", "optional": True}
                },
            }
        ],
        env_from=[{"secretRef": {"name": "absent-too", "optional": True}}],
    )
    profile = await _capture(kube, instance_id, SERVER)

    await check_secret_references(
        NAMESPACE, profile.components["server"], client=kube.client
    )


# ─── Waiting for the target profile ──────────────────────────────────


async def test_wait_for_profile_returns_once_the_profile_exists(
    kube: FakeKubernetes,
) -> None:
    instance_id = uuid4()
    kube.deployments[SERVER.label_selector] = _template("registry.example/app:2.0")
    captured = await _capture(kube, instance_id, SERVER)

    profile = await wait_for_profile(instance_id, timeout=1, client=kube.client)

    assert profile == captured


async def test_wait_for_profile_fails_and_says_to_apply_the_target_first(
    kube: FakeKubernetes,
) -> None:
    with pytest.raises(
        ComponentProfileNotReadyError, match="upgrade_deployment_version"
    ):
        await wait_for_profile(
            uuid4(), timeout=0.05, poll_interval=0.01, client=kube.client
        )
