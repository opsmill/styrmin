"""SQL expressions for the database clock, so no client clock enters a lease time.

``db_now()`` and ``db_now_plus(seconds)`` compile to ``now()`` on PostgreSQL
and to an equivalent ``strftime`` on SQLite, the development backend. The
SQLite form uses the same text layout as SQLAlchemy's SQLite ``DateTime``, so
stored values compare correctly as strings.
"""

from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.expression import FunctionElement

_SQLITE_FORMAT = "'%Y-%m-%d %H:%M:%f'"


class db_now_plus(FunctionElement):  # noqa: N801 - SQL function naming
    """The database's current time plus a whole number of seconds."""

    type = DateTime(timezone=True)
    # The offset is not part of SQLAlchemy's cache key, so caching would reuse
    # the SQL compiled for another offset.
    inherit_cache = False

    def __init__(self, seconds: int = 0) -> None:
        self.seconds = int(seconds)
        super().__init__()


def db_now() -> db_now_plus:
    """The database's current time."""
    return db_now_plus(0)


@compiles(db_now_plus)
def _compile_default(element: db_now_plus, compiler: Any, **kw: Any) -> str:
    if element.seconds == 0:
        return "now()"
    return f"(now() + interval '{element.seconds} seconds')"


@compiles(db_now_plus, "sqlite")
def _compile_sqlite(element: db_now_plus, compiler: Any, **kw: Any) -> str:
    return f"strftime({_SQLITE_FORMAT}, 'now', '{element.seconds:+d} seconds')"
