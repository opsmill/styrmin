import pytest

from styrmin_backend.agent.service.kubernetes.resources.builders.application import (
    ApplicationHelmReleaseBuilder,
)


@pytest.fixture
def render_without_prefect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Render Helm values with the plain function: calling the task starts a Prefect server."""
    monkeypatch.setattr(
        ApplicationHelmReleaseBuilder,
        "render_value_template",
        staticmethod(ApplicationHelmReleaseBuilder.render_value_template.fn),
    )
