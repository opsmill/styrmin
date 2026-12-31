"""E2E: move a deployment across overlapping driver versions (reselection).

Covers the headline flow of driver-version reselection: load a fresher
driver build whose ``supported_versions`` specifier overlaps the one a
deployment is already on, re-run the upgrade at the **same** application
version, and observe the binding move onto the new build (latest-wins).
Then pin back to the original build via the explicit ``driver_version_id``
selector.

Dual-entrypoint: ``upgrade_deployment`` and ``load_driver_version`` are
ScenarioDriver methods, so the ``[ui-chromium]`` variant exercises the
upgrade dialog's driver-version picker end-to-end while ``[api-chromium]``
goes through the SDK. Binding assertions read through the SDK in both modes
(observation, like the kubectl/http checks in ``test_deploy_app.py``).

The second driver build is published by cloning the harness's simple-app
git repo (helm location already rewritten to the in-cluster chart server),
bumping ``spec.version`` to the next integer with the supported range unchanged, and
pushing the commit as a new branch — a distinct provenance fingerprint per
spec 013, hence a second ApplicationDriverVersion row on the same driver.

Each build stores the text of its ``actions.py`` when it is loaded, and the
agent runs a deployment's hooks from the text of the build the deployment is
bound to (agent without Prefect, research R10), so loading a second build does
not change the first one's actions (#375). The second build's upgrade action
prints a marker that the original build's does not; after the deployment is
pinned back to the original build, an upgrade to another application version
runs the upgrade hook, and its output must be the original build's.

The session driver version comes from the driver directory
``drivers/simple-app`` of the ``driver-collection`` repository: the test checks
that it stores that driver directory and its commit, and that the setup hooks of
the session deployment's create succeeded. A second test loads
``drivers/failing-actions`` from the same commit and checks that it stores its
own driver directory and the same commit.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

import kr8s.asyncio
import pytest
import yaml
from dulwich import porcelain
from kr8s.asyncio.objects import Service as AsyncService
from playwright.async_api import expect
from styrmin_sdk import StyrminClient
from styrmin_sdk._queries import load_query

from tests.e2e.conftest import _portforward
from tests.e2e.drivers import ScenarioDriver
from tests.e2e.drivers.api_driver import ApiScenarioDriver
from tests.e2e.pages.drivers_list import DriversListPage

if TYPE_CHECKING:
    from playwright.async_api import Page

pytestmark = [
    pytest.mark.shard_general,
]

SESSION_DRIVER_DIRECTORY = "drivers/simple-app"
SECOND_DRIVER_DIRECTORY = "drivers/failing-actions"


#: The first line that simple-app's ``upgrade`` action prints.
UPGRADE_START_LINE = "Starting simple-app upgrade to"
UPGRADE_CORE_HOOK = "hook:upgrade:core"


def _build_marker(branch: str) -> str:
    """The text a published build's upgrade action prints before its first line."""
    return f"[build {branch}]"


async def _publish_driver_version(
    *, vcluster: dict, tmp_path: Path, offset: int, branch: str
) -> str:
    """Push a build of simple-app with ``spec.version`` = fixture + ``offset``.

    Clones the already-rewritten repo from the in-cluster git server (so the
    helm chart location keeps pointing at the chart server), sets
    ``spec.version``, makes the upgrade action print ``_build_marker(branch)``
    so this build's actions text differs from the original one's, and pushes
    the commit to ``branch``. Returns the branch name to load.
    """
    repo_dir = tmp_path / f"simple-app-{branch}"
    kr8s_api = await kr8s.asyncio.api(kubeconfig=vcluster["kubeconfig_path"])
    git_svc = await AsyncService.get("git-server", namespace="default", api=kr8s_api)
    async with _portforward(git_svc, remote_port=9418) as local_port:
        local_url = f"git://localhost:{local_port}/simple-app.git"
        await asyncio.to_thread(porcelain.clone, local_url, str(repo_dir))

        spec_path = repo_dir / "driver.styrmin.yml"
        spec = yaml.safe_load(spec_path.read_text())
        # Bump relative to the fixture so example-driver version bumps don't break this.
        version = str(int(spec["spec"]["version"]) + offset)
        spec["spec"]["version"] = version
        # supported_versions intentionally untouched — the overlap is the point.
        spec_path.write_text(yaml.dump(spec, default_flow_style=False))

        actions_path = repo_dir / "actions.py"
        actions = actions_path.read_text()
        assert UPGRADE_START_LINE in actions, actions
        actions_path.write_text(
            actions.replace(
                UPGRADE_START_LINE, f"{_build_marker(branch)} {UPGRADE_START_LINE}"
            )
        )

        await asyncio.to_thread(
            porcelain.add, str(repo_dir), paths=["driver.styrmin.yml", "actions.py"]
        )
        await asyncio.to_thread(
            porcelain.commit,
            str(repo_dir),
            message=f"set driver version to {version} (same supported range)".encode(),
            author=b"test <test@test.com>",
            committer=b"test <test@test.com>",
        )
        await asyncio.to_thread(
            porcelain.push,
            str(repo_dir),
            remote_location=local_url,
            refspecs=[f"HEAD:refs/heads/{branch}".encode()],
        )
    return branch


SETUP_HOOKS = ("hook:setup:pre", "hook:setup:post")


async def _assert_setup_hooks_succeeded(
    client: StyrminClient, deployment_id: str, timeout: float = 180.0
) -> None:
    """The first create of the deployment ran its pre and post setup hooks.

    The agent ran them from the ``actions.py`` text stored with the session
    driver version, loaded from its driver directory.
    """
    reader = ApiScenarioDriver(client)
    deadline = time.monotonic() + timeout
    while True:
        creates = [
            entry
            for entry in await reader.get_deployment_timeline(
                deployment_id=deployment_id
            )
            if entry.task_type == "create_instance"
        ]
        statuses = {
            step.key: step.status
            for entry in creates[-1:]
            for step in entry.steps
            if step.key in SETUP_HOOKS
        }
        if all(statuses.get(key) == "SUCCEEDED" for key in SETUP_HOOKS):
            return
        assert time.monotonic() < deadline, (
            f"the setup hooks of {deployment_id}'s create did not succeed: {statuses}"
        )
        await asyncio.sleep(5)


async def _upgrade_hook_output(
    client: StyrminClient,
    deployment_id: str,
    version: str,
    known_task_ids: set[str],
    timeout: float = 300.0,
) -> str:
    """The output of the core upgrade hook of the new upgrade to ``version``.

    The upgrade is the task at ``version`` that no step started and that is
    not in ``known_task_ids``.
    """
    reader = ApiScenarioDriver(client)
    deadline = time.monotonic() + timeout
    while True:
        upgrades = [
            entry
            for entry in await reader.get_deployment_timeline(
                deployment_id=deployment_id
            )
            if entry.application_version == version
            and entry.started_by is None
            and entry.task_id not in known_task_ids
        ]
        hooks = [
            step
            for entry in upgrades
            for step in entry.steps
            if step.key == UPGRADE_CORE_HOOK
        ]
        assert all(hook.status != "FAILED" for hook in hooks), hooks
        if hooks and hooks[-1].status == "SUCCEEDED":
            output = await client.tasks.step_output(hooks[-1].id)
            return output.output or ""
        assert time.monotonic() < deadline, (
            f"the upgrade hook of {deployment_id} to {version} did not succeed: "
            f"{upgrades}"
        )
        await asyncio.sleep(5)


async def _task_ids(client: StyrminClient, deployment_id: str) -> set[str]:
    timeline = await ApiScenarioDriver(client).get_deployment_timeline(
        deployment_id=deployment_id
    )
    return {entry.task_id for entry in timeline}


@pytest.mark.ci
async def test_driver_version_reselection(
    scenario_driver: ScenarioDriver,
    deployed_simple_app: dict,
    scenario_environment_id: str,
    styrmin_resources: dict,
    git_server: dict[str, str],
    vcluster: dict,
    tmp_path: Path,
    simple_app_image_v2: str,  # noqa: ARG001 — the v0.2.0 image of step 3
) -> None:
    client: StyrminClient = styrmin_resources["client"]
    deployment_id = deployed_simple_app["deployment_id"]
    scenario_driver.attach_to_deployment(environment_id=scenario_environment_id)

    # Snapshot the current binding and application version. The shared
    # session deployment may have been upgraded by a sibling test — the
    # scenario only assumes "running at some 0.x version on some build".
    deployment = await client.deployments.get(deployment_id)
    original_binding = str(deployment.application_driver_version_id)
    app_version = deployment.application_version
    assert app_version is not None
    assert deployment.application_driver_version is not None
    original_commit = deployment.application_driver_version.source_commit_sha
    assert original_commit is not None

    # The session driver version stores its driver directory, and its actions
    # run from that folder of the clone.
    raw = await client._transport.execute(  # type: ignore[attr-defined]
        load_query("get_application_driver_versions"),
        {"applicationDriverId": styrmin_resources["driver_id"]},
    )
    assert "errors" not in raw, raw
    session_version = next(
        version
        for version in raw["data"]["applicationDriver"]["versions"]
        if version["id"] == styrmin_resources["driver_version_id"]
    )
    assert session_version["sourcePath"] == SESSION_DRIVER_DIRECTORY, session_version
    assert session_version["sourceCommitSha"] is not None, session_version
    await _assert_setup_hooks_succeeded(client, deployment_id)

    # Publish the next driver version with the same supported range and load it.
    branch = await _publish_driver_version(
        vcluster=vcluster, tmp_path=tmp_path, offset=1, branch="reselect-next"
    )
    new_version = await scenario_driver.load_driver_version(
        git_url=git_server["simple-app"], ref=branch
    )
    assert new_version.id != original_binding

    # 1) Latest-wins: re-running the upgrade at the SAME application version
    # moves the binding onto the newly loaded build — the gap this feature
    # closes (previously a no-op while the current build still matched).
    await scenario_driver.upgrade_deployment(
        deployment_id=deployment_id, version=app_version
    )
    await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
    deployment = await client.deployments.get(deployment_id)
    assert str(deployment.application_driver_version_id) == new_version.id
    assert deployment.application_version == app_version

    # Each build is pinned to the commit it was loaded from, not the branch tip.
    assert deployment.application_driver_version is not None
    new_commit = deployment.application_driver_version.source_commit_sha
    assert new_commit is not None
    assert new_commit != original_commit

    # 2) Explicit pin: move back onto the original build even though a newer
    # matching build exists.
    await scenario_driver.upgrade_deployment(
        deployment_id=deployment_id,
        version=app_version,
        driver_version_id=original_binding,
    )
    await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
    deployment = await client.deployments.get(deployment_id)
    assert str(deployment.application_driver_version_id) == original_binding
    assert deployment.application_version == app_version

    # 3) #375: the second build's actions text did not replace the original
    # build's. An upgrade to another application version on the original
    # build runs the original upgrade action, without the second build's
    # marker. Then go back to the version the test started with, so sibling
    # tests find the deployment as they left it.
    other_version = "0.1.0" if app_version == "0.2.0" else "0.2.0"
    for version in (other_version, app_version):
        known_task_ids = await _task_ids(client, deployment_id)
        await scenario_driver.upgrade_deployment(
            deployment_id=deployment_id,
            version=version,
            driver_version_id=original_binding,
        )
        await scenario_driver.wait_for_deployment_running(deployment_id=deployment_id)
        output = await _upgrade_hook_output(
            client, deployment_id, version, known_task_ids
        )
        assert f"{UPGRADE_START_LINE} {version}" in output, output
        assert _build_marker(branch) not in output, output
        deployment = await client.deployments.get(deployment_id)
        assert str(deployment.application_driver_version_id) == original_binding
        assert deployment.application_version == version


@pytest.mark.ci
async def test_drivers_of_one_repository_keep_their_own_actions(
    scenario_driver: ScenarioDriver,
    styrmin_resources: dict,
    git_server: dict[str, str],
) -> None:
    """FR-010: a second driver loaded from another driver directory of the session
    driver's commit stores its own driver directory and the same commit, and the
    session driver version keeps its own."""
    client: StyrminClient = styrmin_resources["client"]

    loaded = await scenario_driver.load_driver_version(
        git_url=git_server["driver-collection"],
        ref="master",
        driver_directory=SECOND_DRIVER_DIRECTORY,
    )
    assert loaded.driver_name == "failing-actions"
    assert loaded.application_driver_id != styrmin_resources["driver_id"]

    versions: dict[str, dict] = {}
    for driver_id in (styrmin_resources["driver_id"], loaded.application_driver_id):
        raw = await client._transport.execute(  # type: ignore[attr-defined]
            load_query("get_application_driver_versions"),
            {"applicationDriverId": driver_id},
        )
        assert "errors" not in raw, raw
        versions |= {v["id"]: v for v in raw["data"]["applicationDriver"]["versions"]}
    session_version = versions[styrmin_resources["driver_version_id"]]
    second_version = versions[loaded.id]
    assert second_version["sourcePath"] == SECOND_DRIVER_DIRECTORY, second_version
    commit = session_version["sourceCommitSha"]
    assert commit is not None
    assert second_version["sourceCommitSha"] == commit, (
        session_version,
        second_version,
    )
    assert session_version["sourcePath"] == SESSION_DRIVER_DIRECTORY, session_version


@pytest.mark.ci
@pytest.mark.ui_only(
    reason="Asserts how the drivers list renders a long version history "
    "(3-newest cap, truncation strip) and that the detail page's version "
    "picker is searchable. Both are rendering concerns with no SDK equivalent."
)
async def test_drivers_list_caps_long_histories(
    styrmin_resources: dict,
    git_server: dict[str, str],
    vcluster: dict,
    tmp_path: Path,
    session_ui_page: "Page",
) -> None:
    """A driver with more versions than the cap shows 3 + one truncation row.

    Shares this module's session-scoped stack. Counts are read from the page
    (``DriverResource`` exposes no read operation), asserting the invariant
    rows + hidden == loaded.
    """
    client: StyrminClient = styrmin_resources["client"]

    # The cap needs >3 versions to fire. simple-app carries one; add three.
    newest = None
    for offset in (2, 3, 4):
        branch = await _publish_driver_version(
            vcluster=vcluster,
            tmp_path=tmp_path,
            offset=offset,
            branch=f"caplist-{offset}",
        )
        newest = await client.drivers.load_version(
            repository_url=git_server["simple-app"], branch=branch
        )
    assert newest is not None
    driver_id = str(newest.application_driver_id)

    drivers_list = DriversListPage(session_ui_page)
    await drivers_list.open()

    # The header states how many versions are loaded in total.
    header = await drivers_list.versions_loaded_label("simple-app")
    match = re.search(r"(\d+) driver versions? loaded", header)
    assert match, f"group header should state the loaded count, got {header!r}"
    total = int(match.group(1))
    assert total > 3, f"cap needs >3 versions to fire, header reports {total}"

    # 1) The group renders the 3 newest versions, not the whole history.
    visible = await drivers_list.visible_version_count("simple-app")
    assert visible == 3, f"expected the 3 newest versions, rendered {visible}"

    # 2) The strip accounts for every hidden version: rows + hidden == loaded.
    label = await drivers_list.older_versions_label("simple-app")
    assert label is not None, "a truncated group must show the older-versions strip"
    assert f"{total - visible} older version" in label, (
        f"strip should account for every hidden version ({total - visible}), "
        f"got {label!r}"
    )
    assert "Open driver" in label

    # 3) The strip is the link: it opens the driver, unpinned.
    opened = await drivers_list.open_driver_from_older_versions("simple-app")
    assert opened == driver_id

    # 4) The detail picker filters down to the searched version.
    await session_ui_page.get_by_label("Switch version").click()
    search = session_ui_page.get_by_label("Search versions")
    await search.wait_for()
    await search.fill(newest.version)
    await expect(
        session_ui_page.locator("[data-value]").filter(has_text=newest.version)
    ).to_have_count(1)
