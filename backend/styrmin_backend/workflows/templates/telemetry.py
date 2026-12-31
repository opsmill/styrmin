"""Daily workflow that sends the anonymous telemetry report (spec 020, research D8, D14)."""

from __future__ import annotations

from styrmin_backend import config
from styrmin_backend.orchestration.run_context import get_run_logger
from styrmin_backend.services.telemetry.payload import build_report_data
from styrmin_backend.services.telemetry.sender import send_report
from styrmin_backend.services.unit_of_work import get_unit_of_work


async def send_telemetry_report_workflow() -> bool:
    """Send one report. Return True when the endpoint accepted it; never raise.

    The schedule drops a run that starts more than an hour late.

    Each run logs one info line that says whether the report was sent.
    """
    log = get_run_logger()
    settings = config.SETTINGS.telemetry

    disabled_by = settings.disabled_by()
    if disabled_by is not None:
        log.info("Telemetry is off (%s); no report sent", disabled_by)
        return False

    try:
        async with get_unit_of_work() as uow:
            data = await build_report_data(uow)
            await uow.commit()
        return await send_report(data, settings.endpoint, log)
    except Exception as error:  # noqa: BLE001 - send_report logs its own failures and never raises
        log.warning(
            "Could not build the telemetry report: %s: %s", type(error).__name__, error
        )
        return False
