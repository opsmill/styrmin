"""Task results calculated from a task's family read from the database (spec 019, T065)."""

from styrmin_backend.domain.models import (
    TaskResult,
)
from styrmin_backend.services.steps.results import (
    get_task_result,
    load_families,
)
from styrmin_backend.services.unit_of_work import SqlModelUnitOfWork
from tests.integration.steps.conftest import Parents
from tests.unit.steps.test_results import Upgrade


async def test_loaded_family_gives_the_same_result(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    upgrade = Upgrade()
    upgrade.tasks = [
        task.model_copy(update={"deployment_id": parents.deployment_id})
        for task in upgrade.tasks
    ]
    # Foreign keys: started tasks need the hook step, superseded steps their task.
    await uow.tasks.save(upgrade.tasks[0])
    await uow.session.flush()
    await uow.steps.insert_if_absent(upgrade.hook)
    for task in upgrade.tasks[1:]:
        await uow.tasks.save(task)
    await uow.session.flush()
    for step in upgrade.steps:
        await uow.steps.insert_if_absent(step)
    await uow.commit()

    families = await load_families([upgrade.upgrade], uow)

    assert set(families.steps_by_task) == {task.id for task in upgrade.tasks}
    assert {task.id for task in families.started_by_step[upgrade.hook.id]} == {
        upgrade.stop.id,
        upgrade.version.id,
        upgrade.start.id,
    }
    assert await get_task_result(upgrade.upgrade, uow) is TaskResult.SUCCEEDED
    assert await get_task_result(upgrade.stop, uow) is TaskResult.SUPERSEDED


async def test_loaded_task_without_steps_falls_back_to_its_status(
    uow: SqlModelUnitOfWork, parents: Parents
) -> None:
    await uow.commit()

    assert await get_task_result(parents.task, uow) is TaskResult.RUNNING
