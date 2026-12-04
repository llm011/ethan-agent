"""Stable session classification shared by metadata and SQL queries."""


def is_scheduled_session(session) -> bool:
    return getattr(session, "source", "web") == "schedule" or (
        getattr(session, "title", "") or ""
    ).startswith("[定时]")


def scheduled_clause(alias: str = "s") -> str:
    return (
        f"(COALESCE({alias}.source, 'web') = 'schedule' "
        f"OR COALESCE({alias}.title, '') LIKE '[定时]%')"
    )
