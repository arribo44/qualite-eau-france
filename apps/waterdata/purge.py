from . import schema
from .duckdb_conn import get_connection


def list_years_in_db():
    with get_connection() as con:
        rows = con.execute(
            "SELECT DISTINCT annee FROM plv WHERE annee IS NOT NULL ORDER BY annee DESC"
        ).fetchall()
    return [r[0] for r in rows]


def purge_year(year):
    """Delete all rows for `year` in the year-scoped tables (PLV, RESULT).

    UDI_COM has no `annee` column - it isn't touched by a per-year purge.
    """
    counts = {}
    with get_connection() as con:
        con.execute("BEGIN TRANSACTION")
        try:
            for table in schema.YEAR_SCOPED_TABLES:
                before = con.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE annee = ?", [year]
                ).fetchone()[0]
                con.execute(f"DELETE FROM {table} WHERE annee = ?", [year])
                counts[table] = before
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    from .datagouv import mark_purged
    from .query import invalidate_cache
    mark_purged(year)
    invalidate_cache()
    return counts
