import threading
from contextlib import contextmanager

import duckdb
from django.conf import settings

_schema_lock = threading.Lock()
_schema_ready = set()  # chemins des bases dont le schéma est déjà créé


class DatabaseUnavailable(Exception):
    """La base DuckDB est momentanément inaccessible (verrou détenu par un
    autre processus, typiquement pendant un import)."""


def _ensure_schema_once(con, path):
    """Crée les tables au premier accès du processus seulement, au lieu
    d'émettre un CREATE TABLE à chaque requête web."""
    if path in _schema_ready:
        return
    with _schema_lock:
        if path not in _schema_ready:
            from . import schema
            schema.ensure_schema(con)
            _schema_ready.add(path)


@contextmanager
def get_connection():
    """Open a fresh DuckDB connection and close it on exit.

    DuckDB allows a single writer process on a file-backed database, so
    connections are opened per call rather than kept alive for the process
    lifetime - this avoids holding a lock between unrelated web requests.

    Toutes les connexions sont ouvertes avec la même configuration
    (lecture-écriture) : DuckDB refuse, dans un même processus, de mélanger
    une connexion read_only et une connexion read-write sur le même fichier,
    ce qui ferait échouer un import dès qu'un visiteur consulte le site.
    """
    path = str(settings.DUCKDB_PATH)
    settings.DUCKDB_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = duckdb.connect(path)
    except (duckdb.IOException, duckdb.ConnectionException) as exc:
        raise DatabaseUnavailable(str(exc)) from exc
    try:
        _ensure_schema_once(con, path)
        yield con
    finally:
        con.close()
