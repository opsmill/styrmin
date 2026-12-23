"""Build the Styrmin image and Helm chart of the working tree for an E2E install."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
STYRMIN_CHART = PROJECT_ROOT / "helm" / "styrmin"
AGENT_CHART = PROJECT_ROOT / "helm" / "agent"


def build_local_styrmin() -> None:
    """Build the Styrmin image with ``docker compose build`` and the chart's dependencies.

    ``docker compose build`` tags the image ``registry.opsmill.io/opsmill/styrmin:latest``, or
    with ``$STYRMIN_IMAGE_VER`` when it is set. The vCluster uses that local image because the
    chart's ``pullPolicy`` is ``IfNotPresent``.
    """
    subprocess.run(["docker", "compose", "build"], cwd=str(PROJECT_ROOT), check=True)
    # Build agent chart dependencies (prefect-worker) before installing styrmin
    subprocess.run(["helm", "dependency", "update", str(AGENT_CHART)], check=True)
    # Refresh the parent chart's bundled subchart .tgz files. `--dependency-update`
    # on `helm upgrade --install` won't refresh an already-cached `styrmin-agent-X.tgz`
    # that's now out-of-step with the local `helm/agent` source, which causes the
    # agent pod to render with a stale (sometimes registry-less) image reference.
    subprocess.run(["helm", "dependency", "update", str(STYRMIN_CHART)], check=True)


def local_image_tag_args() -> list[str]:
    """Return the ``helm`` arguments that select the image that ``build_local_styrmin()`` built.

    In CI we tag the built image with a per-runner, per-commit value to
    avoid `:latest` collisions on shared self-hosted runners (see
    `.github/workflows/ci.yml` and `tasks/agent.py`). Propagate that
    tag to the chart and the agent subchart so the helm install
    references the same image `docker compose build` just produced.
    Without ``$STYRMIN_IMAGE_VER``, ``fixtures/styrmin-values.yaml`` selects ``latest``.
    """
    image_ver = os.environ.get("STYRMIN_IMAGE_VER")
    if not image_ver:
        return []
    return [
        "--set",
        f"image.tag={image_ver}",
        "--set",
        f"styrmin-agent.image.tag={image_ver}",
    ]
