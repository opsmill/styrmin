"""Write a StyrminDeployment unless it holds a later instance (#386).

The ``create_instance``, ``update_instance`` and ``upgrade_instance`` handlers
write the StyrminDeployment of their instance with :func:`write_styrmin_deployment`.
The write is conditional on the resource version that was read, and leaves a
resource whose instance sequence is higher than the one written in place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from http import HTTPStatus

from kubernetes_asyncio import client as kubeclient
from kubernetes_asyncio.client.api_client import ApiException

from styrmin_backend.agent.service.kubernetes.exceptions import (
    CustomResourceWriteConflictError,
)
from styrmin_backend.agent.service.kubernetes.primitives import (
    apply_kubernetes_namespace,
    create_event,
    json_pointer_token,
    patch_custom_resource,
    replace_spec_keys_json_patch,
    upsert_custom_resource,
)
from styrmin_backend.agent.service.kubernetes.styrmin_deployment import (
    read_styrmin_deployment,
)
from styrmin_backend.agent.steps.reporter import ReportedStep, StepRecorder
from styrmin_backend.context.models.contexts import GlobalContext
from styrmin_backend.context.namespace_labels import (
    NAMESPACE_LABEL_PREFIX,
    build_namespace_labels as _build_labels,
)
from styrmin_backend.operator.config import (
    ANNOTATION_INSTANCE_SEQUENCE,
    CRD_GROUP,
    CRD_KIND,
    CRD_PLURAL,
    CRD_VERSION,
    EVENT_NEWER_INSTANCE_KEPT,
)

#: Attempts at a StyrminDeployment write while other writes keep changing it.
_CRD_WRITE_ATTEMPTS = 5
_EVENT_COMPONENT = "styrmin-agent"
_SEQUENCE_ANNOTATION_PATH = (
    f"/metadata/annotations/{json_pointer_token(ANNOTATION_INSTANCE_SEQUENCE)}"
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KeptInstance:
    """A newer instance that a write found on the StyrminDeployment and left in place."""

    instance_id: str | None
    sequence: int
    resource_uid: str | None


def build_namespace_labels(
    context: GlobalContext, label_prefix: str = NAMESPACE_LABEL_PREFIX
) -> dict[str, str]:
    """Build Kubernetes namespace labels from context labels."""
    return _build_labels(context.labels, label_prefix)


async def apply_styrmin_deployment_crd(
    *, body: dict, namespace: str
) -> KeptInstance | None:
    """Create or update the StyrminDeployment unless it holds a higher instance sequence.

    Returns the newer instance it left in place, or None when it wrote ``body`` (#386).
    """
    name = body["metadata"]["name"]
    for _ in range(_CRD_WRITE_ATTEMPTS):
        live = await read_styrmin_deployment(name=name, namespace=namespace)
        if live is None:
            try:
                await upsert_custom_resource(
                    plurals=CRD_PLURAL,
                    body=body,
                    group=CRD_GROUP,
                    version=CRD_VERSION,
                    namespace=namespace,
                    update=False,
                )
            except ApiException as exc:
                if exc.status != HTTPStatus.CONFLICT:  # Created by another write.
                    raise
                continue
            return None
        kept = _kept_instance(live, body)
        if kept is not None:
            return kept
        read_version = live["metadata"]["resourceVersion"]
        try:
            await patch_custom_resource(
                plural=CRD_PLURAL,
                reference=name,
                group=CRD_GROUP,
                version=CRD_VERSION,
                namespace=namespace,
                patch=_conditional_patch(live, body),
            )
        except ApiException as exc:
            # A failed resourceVersion test and a schema violation both return 422.
            if exc.status != HTTPStatus.CONFLICT and not (
                exc.status == HTTPStatus.UNPROCESSABLE_CONTENT
                and await _changed_since(read_version, name=name, namespace=namespace)
            ):
                raise
            continue
        return None
    raise CustomResourceWriteConflictError(
        f"Could not write StyrminDeployment {namespace}/{name}: another write "
        f"changed it between each read and write, {_CRD_WRITE_ATTEMPTS} times in a "
        "row. The next change to the deployment writes it again."
    )


async def _changed_since(read_version: str, *, name: str, namespace: str) -> bool:
    live = await read_styrmin_deployment(name=name, namespace=namespace)
    return live is None or live["metadata"]["resourceVersion"] != read_version


def _kept_instance(live: dict, body: dict) -> KeptInstance | None:
    live_sequence = instance_sequence(live)
    sequence = instance_sequence(body)
    if live_sequence is None or sequence is None or live_sequence <= sequence:
        return None
    return KeptInstance(
        instance_id=live["spec"].get("instanceId"),
        sequence=live_sequence,
        resource_uid=live["metadata"].get("uid"),
    )


def _conditional_patch(live: dict, body: dict) -> list[dict]:
    """The patch that writes ``body`` only over the version of the resource that was read."""
    live_metadata = live["metadata"]
    live_annotations = live_metadata.get("annotations") or {}
    annotations = body["metadata"].get("annotations") or {}
    patch: list[dict] = [
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": live_metadata["resourceVersion"],
        }
    ]
    # A per-key annotation ``add`` needs the map to exist.
    if annotations and not live_annotations:
        patch.append({"op": "add", "path": "/metadata/annotations", "value": {}})
    # A sequence left in place would describe the previous spec.
    if (
        ANNOTATION_INSTANCE_SEQUENCE in live_annotations
        and ANNOTATION_INSTANCE_SEQUENCE not in annotations
    ):
        patch.append({"op": "remove", "path": _SEQUENCE_ANNOTATION_PATH})
    return patch + replace_spec_keys_json_patch(body)


def instance_sequence(resource: dict) -> int | None:
    """The sequence of the resource's instance, from its annotation; None when unknown."""
    annotations = resource["metadata"].get("annotations") or {}
    try:
        return int(annotations[ANNOTATION_INSTANCE_SEQUENCE])
    except KeyError, ValueError:
        return None


async def write_styrmin_deployment(
    reporter: StepRecorder,
    step: ReportedStep,
    *,
    body: dict,
    namespace: str,
    namespace_labels: dict[str, str],
) -> bool:
    """Write the StyrminDeployment; False, recorded on the step, when it holds a newer instance."""
    # The namespace is missing when the create operation stopped before it (#313).
    await apply_kubernetes_namespace(namespace=namespace, labels=namespace_labels)
    kept = await apply_styrmin_deployment_crd(body=body, namespace=namespace)
    if kept is None:
        return True
    name = body["metadata"]["name"]
    message = (
        f"Left StyrminDeployment {namespace}/{name} unchanged: it holds instance "
        f"{kept.instance_id} (sequence {kept.sequence}) of a later change. This "
        f"task's instance is {body['spec'].get('instanceId')} (sequence "
        f"{instance_sequence(body)})."
    )
    logger.info(message)
    await reporter.record_output(step.id, message, truncated=False)
    try:
        await create_event(
            involved_object=kubeclient.V1ObjectReference(
                api_version=f"{CRD_GROUP}/{CRD_VERSION}",
                kind=CRD_KIND,
                name=name,
                namespace=namespace,
                uid=kept.resource_uid,
            ),
            reason=EVENT_NEWER_INSTANCE_KEPT,
            message=message,
            component=_EVENT_COMPONENT,
        )
    except ApiException as exc:
        logger.warning(
            "Could not record the %s event on StyrminDeployment %s/%s: %s",
            EVENT_NEWER_INSTANCE_KEPT,
            namespace,
            name,
            exc.reason,
        )
    return False
