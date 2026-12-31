"""A fake Prefect client that serves flow run logs."""

from prefect.client.schemas.filters import LogFilter
from prefect.client.schemas.objects import Log
from prefect.client.schemas.sorting import LogSort


class FakePrefectClient:
    """A Prefect client whose ``read_logs`` serves ``logs`` as the Prefect API does.

    It keeps the logs that match the filter's flow runs and lowest level, sorts
    them by timestamp and returns at most ``limit``. With ``error`` set, every
    read raises it.
    """

    def __init__(self, logs: list[Log], error: Exception | None = None) -> None:
        self.logs = logs
        self.error = error
        self.reads = 0

    async def __aenter__(self) -> "FakePrefectClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def read_logs(
        self,
        log_filter: LogFilter | None = None,
        limit: int | None = None,
        offset: int | None = None,
        sort: LogSort | None = None,
    ) -> list[Log]:
        self.reads += 1
        if self.error is not None:
            raise self.error
        logs = list(self.logs)
        if log_filter is not None and log_filter.flow_run_id is not None:
            flow_run_ids = log_filter.flow_run_id.any_ or []
            logs = [log for log in logs if log.flow_run_id in flow_run_ids]
        if log_filter is not None and log_filter.level is not None:
            lowest = log_filter.level.ge_ or 0
            logs = [log for log in logs if log.level >= lowest]
        logs.sort(key=lambda log: log.timestamp, reverse=sort == LogSort.TIMESTAMP_DESC)
        return logs[offset or 0 :][:limit]
